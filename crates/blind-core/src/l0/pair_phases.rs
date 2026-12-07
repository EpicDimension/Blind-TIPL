use core::cmp::Ordering;

use blind_bigint::{BitBudget, Nat};
use blind_ir::CompactOp;
use rustc_hash::FxHashMap;

use super::{add_row, clr, flat_to_mat, mk_res, shift_res, PairPhasePlan};
use crate::d0::{MaskKey, NatMatrix};
use crate::l0::bounds::try_prove_never_after_horizon;
use crate::l0::dynamic::eval_l0_dynamic;
use crate::l0::positive_fir::{add_deb_mul, ceil_div_nat, pow_reservoir_step, sq_md, step_md};
use crate::literal::check_state_budget;
use crate::types::{EvalError, EvalResult};

#[derive(Clone)]
struct ResOp {
    mat: NatMatrix,
    debit: Vec<Vec<Nat>>,
}

struct PairPhase {
    mode: Vec<u8>,
    active: MaskKey,
    nodes: FxHashMap<MaskKey, (MaskKey, bool, ResOp)>,
    blocks: FxHashMap<Vec<MaskKey>, ResOp>,
}

struct PairRoute(Vec<MaskKey>, Option<Vec<MaskKey>>, Option<MaskKey>);

struct Ctx<'a> {
    ops: &'a [CompactOp],
    p: &'a PairPhasePlan,
    res: &'a [usize],
    bgt: &'a BitBudget,
}

#[inline]
fn sat_vec(s: &[Nat], cap: &Nat) -> Vec<Nat> {
    s.iter().map(|v| v.min_ref(cap).clone()).collect()
}

impl PairPhasePlan {
    #[inline]
    fn excess(&self, mode: &[u8], m: usize) -> bool {
        mode[m / 2] == if (m & 1) != 0 { 2 } else { 0 }
    }

    #[inline]
    fn pos(&self, mode: &[u8], act: &MaskKey, v: usize, m: &MaskKey) -> bool {
        if let Some(mem) = self.lookup[v] {
            return self.excess(mode, mem) || m.test(self.pairs[mem / 2].0);
        }
        self.rindex[v].map_or_else(|| m.test(v), |r| act.test(r))
    }

    fn targets(&self, op: &CompactOp) -> [(usize, u8); 2] {
        let mut out = [(usize::MAX, 0u8); 2];
        for &t in op.target_slice() {
            if let Some(m) = self.lookup[t as usize] {
                let sl = usize::from(out[0].0 != usize::MAX && out[0].0 != m / 2);
                (out[sl].0, out[sl].1) = (m / 2, out[sl].1 | if (m & 1) != 0 { 1 } else { 2 });
            }
        }
        out
    }

    fn pack(&self, vals: &mut [Nat]) -> Vec<u8> {
        self.pairs
            .iter()
            .map(|&(u, l)| match vals[u].cmp(&vals[l]) {
                Ordering::Less => {
                    vals[l] = vals[l].sub_checked(&vals[u]).unwrap();
                    0
                }
                Ordering::Equal => {
                    vals[l] = Nat::ZERO;
                    1
                }
                Ordering::Greater => {
                    let d = vals[u].sub_checked(&vals[l]).unwrap();
                    (vals[u], vals[l]) = (vals[l].clone(), d);
                    2
                }
            })
            .collect()
    }

    fn unpack(&self, mode: &[u8], vals: &mut [Nat]) {
        for (i, &(u, l)) in self.pairs.iter().enumerate() {
            if mode[i] == 1 {
                vals[l] = vals[u].clone();
                continue;
            }
            let uv = vals[u].clone();
            vals[l].add_assign_ref(&uv);
            if mode[i] == 2 {
                vals.swap(u, l);
            }
        }
    }

    #[inline]
    fn visible(&self, mode: &[u8], var: usize) -> Option<usize> {
        self.lookup[var].map_or(Some(var), |m| {
            (!self.excess(mode, m)).then_some(self.pairs[m / 2].0)
        })
    }
}

impl ResOp {
    fn sat(&self, cap: &Nat) -> Self {
        let mat = NatMatrix::from_dense(self.mat.rows, self.mat.cols, sat_vec(&self.mat.data, cap));
        Self {
            mat,
            debit: self.debit.iter().map(|r| sat_vec(r, cap)).collect(),
        }
    }

    fn compose(&self, last: &Self, bgt: &BitBudget) -> Result<Self, EvalError> {
        let mat = last.mat.mul_mat(&self.mat, bgt)?;
        let mut debit = self.debit.clone();
        add_deb_mul(&mut debit, &last.debit, &self.mat, None, bgt)?;
        Ok(Self { mat, debit })
    }

    fn apply_pow(
        &self,
        vs: &mut Vec<Nat>,
        cs: &mut [Nat],
        cnt: &Nat,
        cap: Option<&Nat>,
        b: &BitBudget,
    ) -> Result<(), EvalError> {
        let ub = BitBudget::unbounded();
        let base = cap.map_or_else(|| self.clone(), |c| self.sat(c));
        let (nv, deb) = pow_reservoir_step(
            base.mat,
            base.debit,
            vs,
            cnt,
            cap,
            if cap.is_some() { &ub } else { b },
        )?;
        *vs = nv;
        for (c, d) in cs.iter_mut().zip(&deb) {
            c.add_assign_owned(d);
            if let Some(cp) = cap {
                *c = c.min_ref(cp).clone();
            } else {
                b.check_value_bits(c.bit_len())?;
            }
        }
        Ok(())
    }
}

fn build_edge(
    ctx: &Ctx<'_>,
    mode: &[u8],
    act: &MaskKey,
    input: &MaskKey,
) -> Result<(MaskKey, bool, ResOp), EvalError> {
    let (p, n) = (ctx.p, ctx.p.lookup.len());
    let mut nxt = input.clone();
    let mut flat = vec![Nat::ZERO; n * n];
    for i in 0..n {
        flat[i * n + i] = Nat::ONE;
    }
    let mut deb = vec![vec![Nat::ZERO; n]; ctx.res.len()];
    let mut bar = false;
    for op in ctx.ops {
        if op
            .guard_slice()
            .iter()
            .any(|&g| !p.pos(mode, act, g as usize, &nxt))
        {
            continue;
        }
        let (s0, mem) = (op.sources[0] as usize, p.lookup[op.sources[0] as usize]);
        let low_un = !op.is_delta() && mem.is_some();
        if low_un && mode[mem.unwrap() / 2] == 0 {
            bar = true;
            break;
        }
        if op
            .src_slice()
            .iter()
            .any(|&s| !p.pos(mode, act, s as usize, &nxt))
        {
            continue;
        }
        let ts = op.target_slice();
        let (mut res, mut hbar) = (None, ts.iter().any(|&t| p.rindex[t as usize].is_some()));
        for &s in op.src_slice() {
            if let Some(at) = p.rindex[s as usize] {
                hbar |= res.is_some() || !op.is_delta();
                res = Some(at);
            }
        }
        let src = if let Some(m) = mem {
            hbar |= low_un && mode[m / 2] == 1;
            p.pairs[m / 2].0
        } else if op.is_delta() && p.rindex[s0].is_some() {
            op.sources[1] as usize
        } else {
            s0
        };
        let touched = p.targets(op);
        if hbar
            || touched
                .iter()
                .any(|&(pi, b)| pi != usize::MAX && (b == 2 || (b == 1 && mode[pi] == 1)))
        {
            bar = true;
            break;
        }
        let amt = flat[src * n..][..n].to_vec();
        flat[src * n..][..n].fill(Nat::ZERO);
        clr(&mut nxt, src);
        let mut push_dst = |d: usize| -> Result<(), EvalError> {
            add_row(&mut flat[d * n..][..n], &amt, ctx.bgt)?;
            nxt.set(d);
            Ok(())
        };
        if low_un {
            push_dst(p.pairs[mem.unwrap() / 2].1)?;
        }
        if op.is_delta() && mem.is_none() {
            if let Some(r) = res {
                add_row(&mut deb[p.pairs.len() + r], &amt, ctx.bgt)?;
            }
        }
        for &t in ts {
            if p.lookup[t as usize].is_none() {
                push_dst(t as usize)?;
            }
        }
        for &(pi, bits) in &touched {
            if pi != usize::MAX && bits != 0 {
                let (u, l) = p.pairs[pi];
                push_dst(if bits == 3 || mode[pi] == 0 { u } else { l })?;
                if bits == 1 && mode[pi] == 0 {
                    add_row(&mut deb[pi], &amt, ctx.bgt)?;
                }
            }
        }
    }
    let mat = flat_to_mat(flat, n, ctx.bgt)?;
    Ok((nxt, bar, ResOp { mat, debit: deb }))
}

#[inline]
fn pair_safe(res: &[usize], vals: &[Nat], costs: &[Nat]) -> bool {
    costs
        .iter()
        .enumerate()
        .all(|(i, c)| c.is_zero() || c < &vals[res[i]])
}

impl PairPhase {
    fn edge(&mut self, ctx: &Ctx<'_>, m: &MaskKey) -> Result<&(MaskKey, bool, ResOp), EvalError> {
        if !self.nodes.contains_key(m) {
            let n = build_edge(ctx, &self.mode, &self.active, m)?;
            self.nodes.insert(m.clone(), n);
        }
        Ok(self.nodes.get(m).unwrap())
    }

    fn block(&mut self, ctx: &Ctx<'_>, masks: &[MaskKey]) -> Result<ResOp, EvalError> {
        if let Some(op) = self.blocks.get(masks) {
            return Ok(op.clone());
        }
        let mut acc: Option<ResOp> = None;
        for m in masks {
            let e = self.edge(ctx, m)?.2.clone();
            acc = Some(match acc {
                None => e,
                Some(p) => p.compose(&e, ctx.bgt)?,
            });
        }
        let w = ctx.p.lookup.len();
        let op = acc.unwrap_or_else(|| ResOp {
            mat: NatMatrix::identity(w),
            debit: vec![vec![Nat::ZERO; w]; ctx.res.len()],
        });
        self.blocks.insert(masks.to_vec(), op.clone());
        Ok(op)
    }

    fn route(
        &mut self,
        ctx: &Ctx<'_>,
        start: &MaskKey,
        hor: &Nat,
        stop: Option<usize>,
        vals: &[Nat],
        cap: &Nat,
    ) -> Result<PairRoute, EvalError> {
        let (mut cur, mut path, mut pos) = (start.clone(), Vec::new(), FxHashMap::default());
        let (mut probe, mut costs) = (sat_vec(vals, cap), vec![Nat::ZERO; ctx.res.len()]);
        loop {
            if let Some(&beg) = pos.get(&cur) {
                let cyc = path.split_off(beg);
                return Ok(PairRoute(path, Some(cyc), None));
            }
            let (nxt, bar, op) = self.edge(ctx, &cur)?.clone();
            if bar
                || hor.to_u64() == Some(path.len() as u64)
                || stop.is_some_and(|sv| !cur.test(sv))
            {
                return Ok(PairRoute(path, None, Some(cur)));
            }
            let (np, extra) = step_md(&op.mat, &op.debit, &probe, Some(cap));
            for (c, e) in costs.iter_mut().zip(&extra) {
                *c = c.add_ref(e).min_ref(cap).clone();
            }
            if !pair_safe(ctx.res, vals, &costs) {
                return Ok(PairRoute(path, None, Some(cur)));
            }
            probe = np;
            pos.insert(cur.clone(), path.len());
            path.push(cur);
            cur = nxt;
        }
    }

    fn shadow(
        &mut self,
        ctx: &Ctx<'_>,
        rt: &PairRoute,
        input: &[Nat],
        cnt: &Nat,
        cap: Option<&Nat>,
    ) -> Result<(Vec<Nat>, Vec<Nat>), EvalError> {
        let (mut vs, mut cs, mut left) =
            (input.to_vec(), vec![Nat::ZERO; ctx.res.len()], cnt.clone());
        let pre = rt.0.len().min(left.to_usize().unwrap_or(usize::MAX));
        if pre > 0 {
            self.block(ctx, &rt.0[..pre])?
                .apply_pow(&mut vs, &mut cs, &Nat::ONE, cap, ctx.bgt)?;
            left = left.sub_u64_checked(pre as u64).unwrap();
        }
        if !left.is_zero() {
            let cyc = rt.1.as_ref().unwrap();
            let (q, r) = left.div_rem_u64(cyc.len() as u64);
            if !q.is_zero() {
                self.block(ctx, cyc)?
                    .apply_pow(&mut vs, &mut cs, &q, cap, ctx.bgt)?;
            }
            if r > 0 {
                self.block(ctx, &cyc[..r as usize])?.apply_pow(
                    &mut vs,
                    &mut cs,
                    &Nat::ONE,
                    cap,
                    ctx.bgt,
                )?;
            }
        }
        Ok((vs, cs))
    }

    fn event(
        &mut self,
        ctx: &Ctx<'_>,
        rt: &PairRoute,
        vals: &[Nat],
        lim: &Nat,
        cap: &Nat,
    ) -> Result<Option<Nat>, EvalError> {
        let (pre, mut low, mut high) = (Nat::from_u64(rt.0.len() as u64), Nat::ONE, lim.clone());
        let is_safe = |ph: &mut Self, k: &Nat| -> Result<bool, EvalError> {
            Ok(pair_safe(
                ctx.res,
                vals,
                &ph.shadow(ctx, rt, vals, k, Some(cap))?.1,
            ))
        };
        if lim <= &pre {
            if lim.is_zero() || is_safe(self, lim)? {
                return Ok(None);
            }
        } else if rt.1.is_none() {
            if pre.is_zero() || is_safe(self, &pre)? {
                let ev = pre.add_u64(1);
                return Ok((&ev <= lim).then_some(ev));
            }
            high = pre;
        } else {
            let st = self.shadow(ctx, rt, vals, &pre, Some(cap))?;
            if !pair_safe(ctx.res, vals, &st.1) {
                high = pre;
            } else {
                let cyc = rt.1.as_ref().unwrap();
                let op = self.block(ctx, cyc)?;
                if step_md(&op.mat, &op.debit, &st.0, Some(cap))
                    .1
                    .iter()
                    .all(Nat::is_zero)
                {
                    return Ok(None);
                }
                let fuel: Vec<Nat> = ctx
                    .res
                    .iter()
                    .enumerate()
                    .map(|(i, &r)| vals[r].sub_checked(&st.1[i]).unwrap())
                    .collect();
                let clen = Nat::from_u64(cyc.len() as u64);
                let max_c = ceil_div_nat(&lim.sub_checked(&pre).unwrap(), &clen);
                let safe = lift_cycles(&op, &st.0, &fuel, &max_c, cap)?;
                if safe >= max_c {
                    return Ok(None);
                }
                low = safe.mul_ref(&clen).add_ref(&pre).add_u64(1);
                if &low > lim {
                    return Ok(None);
                }
                high = low.add_u64((cyc.len() - 1) as u64).min(lim.clone());
                if is_safe(self, &high)? {
                    return Ok(None);
                }
            }
        }
        while low < high {
            let mid = low.add_ref(&high).div_rem_u64(2).0;
            if !is_safe(self, &mid)? {
                high = mid;
            } else {
                low = mid.add_u64(1);
            }
        }
        Ok(Some(low))
    }
}

fn lift_cycles(
    base: &ResOp,
    input: &[Nat],
    init_fuel: &[Nat],
    lim: &Nat,
    cap: &Nat,
) -> Result<Nat, EvalError> {
    let ub = BitBudget::unbounded();
    let (mut vals, mut fuel) = (sat_vec(input, cap), init_fuel.to_vec());
    let (mut pows, mut w) = (vec![base.sat(cap)], Nat::ONE);
    let ok_deb = |deb: &[Nat], fl: &[Nat]| deb.iter().zip(fl).all(|(c, f)| c.is_zero() || c < f);
    while &w <= lim {
        let last = pows.last().unwrap();
        if !ok_deb(&step_md(&last.mat, &last.debit, &vals, Some(cap)).1, &fuel) {
            break;
        }
        let (nm, nd) = sq_md(&last.mat, &last.debit, Some(cap), &ub)?;
        pows.push(ResOp { mat: nm, debit: nd });
        w = w.mul_ref(&Nat::from_u64(2));
    }
    let mut taken = Nat::ZERO;
    for (bit, p) in pows.iter().enumerate().rev() {
        let next = taken.add_ref(&Nat::from_u64(2).pow_u64_budget(bit as u64, &ub).unwrap());
        if &next > lim {
            continue;
        }
        let (nv, deb) = step_md(&p.mat, &p.debit, &vals, Some(cap));
        if !ok_deb(&deb, &fuel) {
            continue;
        }
        vals = nv;
        fuel.iter_mut()
            .zip(&deb)
            .for_each(|(f, c)| *f = f.sub_checked(c).unwrap());
        taken = next;
    }
    Ok(taken)
}

fn pair_zero(rt: &PairRoute, var: usize) -> Option<Nat> {
    let i = rt.0.iter().position(|m| !m.test(var)).or_else(|| {
        rt.1.as_ref()
            .map_or_else(
                || rt.2.as_ref().filter(|t| !t.test(var)).map(|_| 0),
                |c| c.iter().position(|m| !m.test(var)),
            )
            .map(|k| rt.0.len() + k)
    })?;
    Some(Nat::from_u64(i as u64))
}

fn add_to_pair(md: &mut u8, mv: &mut Nat, gp: &mut Nat, amt: &Nat, up: bool) {
    let dir = if up { 2 } else { 0 };
    if *md == 1 {
        (*md, *gp) = (dir, amt.clone());
    } else if (*md == 2) == up {
        gp.add_assign_owned(amt);
    } else if amt < gp {
        mv.add_assign_owned(amt);
        *gp = gp.sub_checked(amt).unwrap();
    } else {
        mv.add_assign_owned(gp);
        *gp = amt.sub_checked(gp).unwrap();
        *md = if gp.is_zero() { 1 } else { dir };
    }
}

fn pair_replay(
    ops: &[CompactOp],
    p: &PairPhasePlan,
    mode: &mut [u8],
    vals: &mut [Nat],
    bgt: &BitBudget,
) -> Result<(), EvalError> {
    for op in ops {
        let g_ok = op.guard_slice().iter().all(|&g| {
            p.lookup[g as usize].map_or_else(
                || !vals[g as usize].is_zero(),
                |m| !vals[p.pairs[m / 2].0].is_zero() || p.excess(mode, m),
            )
        });
        if !g_ok {
            continue;
        }
        let (s0, mem) = (op.sources[0] as usize, p.lookup[op.sources[0] as usize]);
        let amt = match (op.is_delta(), mem) {
            (true, Some(m)) => vals[p.pairs[m / 2].0].clone(),
            (true, None) => vals[s0].min_ref(&vals[op.sources[1] as usize]).clone(),
            (false, Some(m)) => {
                let (u, l) = p.pairs[m / 2];
                if p.excess(mode, m) {
                    vals[u].add_ref(&vals[l])
                } else {
                    vals[u].clone()
                }
            }
            (false, None) => vals[s0].clone(),
        };
        if amt.is_zero() {
            continue;
        }
        if let Some(m) = mem {
            let (i, (u, l)) = (m / 2, p.pairs[m / 2]);
            let uv = core::mem::replace(&mut vals[u], Nat::ZERO);
            if !op.is_delta() {
                if mode[i] == 2 {
                    vals[l].add_assign_owned(&uv);
                } else {
                    mode[i] = if uv.is_zero() { 1 } else { 2 };
                    vals[l] = uv;
                }
            }
        } else {
            for &s in op.src_slice() {
                vals[s as usize].sub_assign_ref(&amt);
            }
        }
        for &t in op.target_slice() {
            if p.lookup[t as usize].is_none() {
                vals[t as usize].add_assign_owned(&amt);
            }
        }
        for &(i, bits) in &p.targets(op) {
            if i == usize::MAX || bits == 0 {
                continue;
            }
            let (u, l) = p.pairs[i];
            if bits == 3 {
                vals[u].add_assign_owned(&amt);
            } else {
                let (mut mv, mut gv) = (vals[u].clone(), vals[l].clone());
                add_to_pair(&mut mode[i], &mut mv, &mut gv, &amt, bits == 1);
                (vals[u], vals[l]) = (mv, gv);
            }
        }
    }
    check_state_budget(vals, bgt)
}

fn ap_sh(
    c: &Ctx<'_>,
    p: &mut PairPhase,
    rt: &PairRoute,
    vs: &[Nat],
    k: &Nat,
) -> Result<Vec<Nat>, EvalError> {
    let (mut nv, cs) = p.shadow(c, rt, vs, k, None)?;
    for (i, &r) in c.res.iter().enumerate() {
        nv[r] = nv[r].sub_checked(&cs[i]).unwrap();
    }
    Ok(nv)
}

/// Evaluate generalized pair-phase compression (`pair_phases.inc`) with strict `BitBudget` gating.
///
/// Falls back cleanly (`Ok(None)`) whenever pair-phase preconditions or resource acyclicity
/// certificates are not satisfied.
pub fn try_eval_generalized_pair_phases(
    ops: &[CompactOp],
    w: usize,
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    bgt: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    if w == 0 || ops.is_empty() || steps.is_zero() || !ops.iter().any(CompactOp::is_delta) {
        return Ok(None);
    }
    check_state_budget(init, bgt)?;
    if sv.is_some_and(|s| init[s].is_zero()) {
        return Ok(Some(mk_res(init.to_vec(), Nat::ZERO, sv, Some(true))));
    }
    bgt.check_matrix_dims(w, w)?;
    let Some(plan) = PairPhasePlan::try_new(ops, w) else {
        return Ok(None);
    };
    let mut res: Vec<usize> = plan.pairs.iter().map(|&(_, l)| l).collect();
    res.extend_from_slice(&plan.resources);
    let ctx = Ctx {
        ops,
        p: &plan,
        res: &res,
        bgt,
    };
    let (mut vals, mut phases) = (init.to_vec(), FxHashMap::default());
    let (mut elapsed, mut rem, mut iters) = (Nat::ZERO, steps.clone(), 0usize);
    let mut mode = plan.pack(&mut vals);
    let finish = |vs: &mut Vec<Nat>,
                  md: &[u8],
                  st: Nat,
                  hit: Option<bool>|
     -> Result<Option<EvalResult>, EvalError> {
        plan.unpack(md, vs);
        check_state_budget(vs, bgt)?;
        let h = if hit == Some(false)
            && sv.is_some_and(|s| try_prove_never_after_horizon(ops, w, vs, s, bgt))
        {
            None
        } else {
            hit
        };
        Ok(Some(mk_res(vs.clone(), st, sv, h)))
    };

    while !rem.is_zero() {
        let obs = sv.and_then(|s| plan.visible(&mode, s));
        if obs.is_some_and(|o| vals[o].is_zero()) {
            return finish(&mut vals, &mode, elapsed, Some(true));
        }
        if iters >= 1024 {
            plan.unpack(&mode, &mut vals);
            check_state_budget(&vals, bgt)?;
            return Ok(Some(shift_res(
                eval_l0_dynamic(ops, w, &vals, &rem, sv, bgt)?,
                &elapsed,
            )));
        }
        let mut act = MaskKey::zeros(plan.resources.len().max(1));
        for (i, &r) in plan.resources.iter().enumerate() {
            if !vals[r].is_zero() {
                act.set(i);
            }
        }
        let ph = phases
            .entry((mode.clone(), act.clone()))
            .or_insert_with(|| PairPhase {
                mode: mode.clone(),
                active: act,
                nodes: FxHashMap::default(),
                blocks: FxHashMap::default(),
            });
        let mut cap = Nat::ZERO;
        for (i, &(_, l)) in plan.pairs.iter().enumerate() {
            if mode[i] == 0 && vals[l] > cap {
                cap = vals[l].clone();
            }
        }
        for &r in &plan.resources {
            if vals[r] > cap {
                cap = vals[r].clone();
            }
        }
        cap = cap.add_u64(1);
        let rt = ph.route(&ctx, &MaskKey::from_state(&vals), &rem, obs, &vals, &cap)?;
        let z = obs.and_then(|o| pair_zero(&rt, o));
        let has_z = z.as_ref().is_some_and(|t| t <= &rem);
        let lim = if has_z { z.as_ref().unwrap() } else { &rem };
        let Some(ev) = ph.event(&ctx, &rt, &vals, lim, &cap)? else {
            let proven_never = !has_z
                && sv.is_some()
                && z.is_none()
                && rt.1.as_ref().is_some_and(|cyc| {
                    let pre = Nat::from_u64(rt.0.len() as u64);
                    if rem < pre {
                        return false;
                    }
                    let Ok(st) = ph.shadow(&ctx, &rt, &vals, &pre, Some(&cap)) else {
                        return false;
                    };
                    let Ok(op) = ph.block(&ctx, cyc) else {
                        return false;
                    };
                    step_md(&op.mat, &op.debit, &st.0, Some(&cap))
                        .1
                        .iter()
                        .all(Nat::is_zero)
                });
            let cnt = if has_z { z.unwrap() } else { rem };
            let mut nv = ap_sh(&ctx, ph, &rt, &vals, &cnt)?;
            let outcome = if has_z {
                Some(true)
            } else if proven_never {
                None
            } else {
                Some(false)
            };
            return finish(&mut nv, &mode, elapsed.add_ref(&cnt), outcome);
        };
        let safe = ev.sub_u64_checked(1).unwrap();
        if !safe.is_zero() {
            vals = ap_sh(&ctx, ph, &rt, &vals, &safe)?;
            elapsed = elapsed.add_ref(&safe);
            rem = rem.sub_checked(&safe).unwrap();
        }
        pair_replay(ops, &plan, &mut mode, &mut vals, bgt)?;
        elapsed = elapsed.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();
        iters += 1;
    }
    let hit = sv
        .and_then(|s| plan.visible(&mode, s))
        .is_some_and(|o| vals[o].is_zero());
    finish(&mut vals, &mode, elapsed, Some(hit))
}
