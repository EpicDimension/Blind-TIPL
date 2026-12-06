use std::array::from_fn;

use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::{region_from_flat_ops, CompactOp, RegionIr, RegionItem};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::hierarchy::step_region_with_pool;
use crate::literal::{check_state_budget, step_ops_nat};
use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

const MAX_OPS: usize = 256;
type Z = SignedInt;
type Q3 = [Z; 3];

fn z(v: i64) -> Z {
    Z::from_i64(v)
}
fn q_off(q: &Q3, d: &Z) -> Q3 {
    [q[0].add_ref(d), q[1].clone(), q[2].clone()]
}
fn q_add(a: &Q3, b: &Q3) -> Q3 {
    from_fn(|i| a[i].add_ref(&b[i]))
}
fn q_sub(a: &Q3, b: &Q3) -> Q3 {
    from_fn(|i| a[i].sub_ref(&b[i]))
}
fn q_scale(q: &Q3, s: &Z) -> Q3 {
    from_fn(|i| q[i].mul_ref(s))
}
fn cop(s: &[u32], g: &[u32], t: &[u32]) -> CompactOp {
    CompactOp::from_slices(s, g, t)
}

fn q_nonneg(q: &Q3) -> bool {
    if q[0].is_negative() || q[2].is_negative() || (q[2].is_zero() && q[1].is_negative()) {
        return false;
    }
    if !q[1].is_negative() {
        return true;
    }
    let (d2, q1) = (z(2).mul_ref(&q[2]), z(2).mul_ref(&q[1]));
    let kv = q[2]
        .sub_ref(&q1)
        .div_floor(&d2)
        .to_nat()
        .unwrap_or(Nat::ZERO);
    !Z::eval_newton(q, &kv).is_negative() && !Z::eval_newton(q, &kv.add_u64(1)).is_negative()
}

fn q_lt0(q: &Q3, max_k: &Nat) -> Option<Nat> {
    if max_k.is_zero() {
        return None;
    }
    let [c0, c1, c2] = q;
    if c2.is_zero() {
        if !c1.is_negative() {
            return None;
        }
        let d = c1.neg_ref();
        let k = c0.div_floor(&d).to_nat().unwrap_or(Nat::ZERO).add_u64(1);
        return (&k <= max_k).then_some(k);
    }
    let (b, d2) = (z(2).mul_ref(c1).sub_ref(c2), z(2).mul_ref(c2));
    if c2.is_positive() {
        let kv = b.neg_ref().div_floor(&d2).to_nat().unwrap_or(Nat::ZERO);
        let (e0, e1) = (Z::eval_newton(q, &kv), Z::eval_newton(q, &kv.add_u64(1)));
        if !c1.is_negative() || (!e0.is_negative() && !e1.is_negative()) {
            return None;
        }
    }
    let disc = b.mul_ref(&b).sub_ref(&z(8).mul_ref(c2).mul_ref(c0));
    let root = b.neg_ref().sub_ref(&isqrt_s(&disc)).div_floor(&d2);
    let st = root.to_nat().map_or(Nat::ONE, |r| {
        r.sub_u64_checked(1).unwrap_or(Nat::ONE).max(Nat::ONE)
    });
    (0u64..=3)
        .map(|o| st.add_u64(o))
        .take_while(|k| k <= max_k)
        .find(|k| Z::eval_newton(q, k).is_negative())
}

fn q_zero_at(q: &Q3, max_k: &Nat) -> Option<Nat> {
    if q[0].is_zero() {
        return Some(Nat::ZERO);
    }
    (!q[0].is_negative())
        .then(|| q_lt0(&q_off(q, &z(-1)), max_k))
        .flatten()
        .filter(|k| Z::eval_newton(q, k).is_zero())
}

fn isqrt_s(v: &Z) -> Z {
    let Some(n) = v.to_nat().filter(|n| !n.is_zero()) else {
        return Z::ZERO;
    };
    let sh = n.bit_len().div_ceil(2) as usize;
    let mut bs = vec![0u8; sh / 8 + 1];
    bs[sh / 8] = 1u8 << (sh % 8);
    let mut x = Nat::from_le_bytes(&bs);
    loop {
        let nx = x.add_ref(&n.div_rem(&x).0).div_rem_u64(2).0;
        if nx >= x {
            return Z::from_nat(&x);
        }
        x = nx;
    }
}

fn div_ex(v: &Z, d: &Z) -> Option<Z> {
    (!d.is_zero())
        .then(|| v.div_floor(d))
        .filter(|q| q.mul_ref(d) == *v)
}

fn fit_q(a: &[Nat], b: &[Nat], c: Option<&[Nat]>) -> Vec<Q3> {
    (0..a.len())
        .map(|i| {
            let (sa, sb) = (Z::from_nat(&a[i]), Z::from_nat(&b[i]));
            let d = sb.sub_ref(&sa);
            let q2 = c.map_or(Z::ZERO, |cc| Z::from_nat(&cc[i]).sub_ref(&sb).sub_ref(&d));
            [sa, d, q2]
        })
        .collect()
}

enum BodyOp {
    Flat(CompactOp),
    Call(CallInfo),
}
struct CallInfo {
    timer: usize,
    guard: Option<usize>,
    counter: Option<usize>,
    body: Vec<BodyOp>,
    flat: Option<Vec<CompactOp>>,
}

fn build_body(r: &RegionIr, map: &[u32], depth: usize, cnt: &mut usize) -> Option<Vec<BodyOp>> {
    if depth > 8 {
        return None;
    }
    let mut out = Vec::new();
    for item in &r.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                *cnt += ops.len();
                if *cnt > MAX_OPS {
                    return None;
                }
                out.extend(ops.iter().map(|op| BodyOp::Flat(op.remap(map))));
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                *cnt += 2;
                if *cnt > MAX_OPS {
                    return None;
                }
                let cm: Vec<_> = local_to_parent.iter().map(|&p| map[p as usize]).collect();
                let body = build_body(child, &cm, depth + 1, cnt)?;
                let flat = body
                    .iter()
                    .map(|op| match op {
                        BodyOp::Flat(c) => Some(*c),
                        _ => None,
                    })
                    .collect();
                let (t, g, k) = (
                    map[*timer as usize] as usize,
                    guard.map(|x| map[x as usize] as usize),
                    counter.map(|x| map[x as usize] as usize),
                );
                out.push(BodyOp::Call(CallInfo {
                    timer: t,
                    guard: g,
                    counter: k,
                    body,
                    flat,
                }));
            }
        }
    }
    Some(out)
}

fn adj<T>(arr: &mut [T], op: &CompactOp, amt: &T, sub: fn(&T, &T) -> T, add: fn(&T, &T) -> T) {
    for &s in op.src_slice() {
        arr[s as usize] = sub(&arr[s as usize], amt);
    }
    for &t in op.target_slice() {
        arr[t as usize] = add(&arr[t as usize], amt);
    }
}

type Tr<'a> = (&'a mut Vec<Z>, &'a mut Vec<(Q3, Z)>);

struct SymReplay {
    vals: Vec<Q3>,
    last: Nat,
    fenced: bool,
    work: usize,
}

impl SymReplay {
    fn new(vals: Vec<Q3>, last: Nat) -> Self {
        Self {
            vals,
            last,
            fenced: false,
            work: 4096,
        }
    }
    fn fence(&mut self, p: &Q3) -> Result<(), ()> {
        if p[0].is_negative() {
            return Err(());
        }
        if !q_nonneg(p) {
            self.fenced = true;
            if let Some(cut) = q_lt0(p, &self.last) {
                self.last = cut.sub_u64_checked(1).unwrap();
            }
        }
        Ok(())
    }
    fn pos(&mut self, p: &Q3) -> Result<bool, ()> {
        if !p[0].is_zero() {
            self.fence(&q_off(p, &z(-1)))?;
            return Ok(true);
        }
        if !p[1].is_zero() {
            (self.last, self.fenced) = (Nat::ZERO, true);
        } else if !p[2].is_zero() {
            (self.last, self.fenced) = (self.last.min_ref(&Nat::ONE).clone(), true);
        }
        Ok(false)
    }
    fn off(&mut self, g: Option<usize>) -> bool {
        g.is_some_and(|v| !matches!(self.pos(&self.vals[v].clone()), Ok(true)))
    }
    fn row(&mut self, op: &CompactOp, mut tr: Option<Tr<'_>>) -> Result<(), ()> {
        for &g in op.guard_slice() {
            let p = self.vals[g as usize].clone();
            if let Some((i, cs)) = &mut tr {
                let s = i[g as usize].clone();
                if p[0].is_zero() {
                    cs.extend([(p.clone(), s.clone()), (q_scale(&p, &z(-1)), s.neg_ref())]);
                    return Ok(());
                }
                cs.push((q_off(&p, &z(-1)), s));
            } else if !self.pos(&p)? {
                return Ok(());
            }
        }
        let mut a = op.sources[0] as usize;
        if op.is_delta() {
            let b = op.sources[1] as usize;
            let (vb, va) = (&self.vals[b], &self.vals[a]);
            let sw = tr.as_ref().map_or_else(
                || vb < va,
                |(i, _)| (&vb[0], &i[b], &vb[1], &vb[2]) < (&va[0], &i[a], &va[1], &va[2]),
            );
            let (lo, hi) = if sw { (b, a) } else { (a, b) };
            a = lo;
            let diff = q_sub(&self.vals[hi], &self.vals[lo]);
            if let Some((i, cs)) = &mut tr {
                cs.push((diff, i[hi].sub_ref(&i[lo])));
            } else {
                self.fence(&diff)?;
            }
        }
        let amt = self.vals[a].clone();
        adj(&mut self.vals, op, &amt, q_sub, q_add);
        if let Some((i, _)) = tr {
            let r = i[a].clone();
            adj(i, op, &r, Z::sub_ref, Z::add_ref);
        }
        Ok(())
    }
    fn translate(&mut self, call: &CallInfo, quota: &Q3, split: bool) -> Result<Option<Q3>, ()> {
        let rows = call.flat.as_deref().ok_or(())?;
        self.work = self.work.checked_sub(2 * rows.len() + 1).ok_or(())?;
        let saved = self.vals.clone();
        let mut lit: Vec<_> = saved
            .iter()
            .map(|q| q[0].to_nat().ok_or(()))
            .collect::<Result<_, _>>()?;
        step_ops_nat(rows, &mut lit);
        let mot: Vec<_> = lit
            .iter()
            .zip(&saved)
            .map(|(b, a)| Z::from_nat(b).sub_ref(&a[0]))
            .collect();
        let (mut inn, mut cons) = (mot.clone(), Vec::new());
        if let Some(g) = call.guard {
            cons.push((q_off(&saved[g], &z(-1)), inn[g].clone()));
        }
        for op in rows {
            self.row(op, Some((&mut inn, &mut cons)))?;
        }
        let chg = core::mem::replace(&mut self.vals, saved);
        let bad = chg
            .iter()
            .zip(&self.vals)
            .zip(&mot)
            .any(|((c, p), dx)| c != &q_off(p, dx));
        if inn != mot || bad {
            return Ok(None);
        }
        let mut cands = vec![quota.clone()];
        for (idx, (cv, sl)) in cons.iter().enumerate() {
            if sl.is_negative() && (split || (idx == 0 && call.guard.is_some())) {
                let d = sl.neg_ref();
                let k0 = if split {
                    Some(cv[0].div_floor(&d).add_ref(&Z::ONE))
                } else {
                    div_ex(&cv[0].add_ref(&Z::ONE), &d)
                };
                if let (Some(k0), Some(k1), Some(k2)) = (k0, div_ex(&cv[1], &d), div_ex(&cv[2], &d))
                {
                    cands.push([k0, k1, k2]);
                }
            }
        }
        let paid = cands.iter().min().unwrap().clone();
        let (ol, of, ft) = (self.last.clone(), self.fenced, q_off(&paid, &z(-1)));
        let ok = self.fence(&ft).is_ok()
            && cands
                .iter()
                .all(|o| o == &paid || self.fence(&q_sub(o, &paid)).is_ok())
            && cons.iter().all(|(c, s)| {
                self.fence(c).is_ok()
                    && (s.is_zero() || self.fence(&q_add(c, &q_scale(&ft, s))).is_ok())
            });
        if !ok {
            (self.last, self.fenced) = (ol, of);
            return Ok(None);
        }
        for (v, dx) in mot.iter().enumerate() {
            if !dx.is_zero() {
                self.vals[v] = q_add(&self.vals[v], &q_scale(&paid, dx));
            }
        }
        Ok(Some(paid))
    }
    fn call(&mut self, call: &CallInfo) -> Result<Q3, ()> {
        let quota = self.vals[call.timer].clone();
        let (mut paid, mut seen, mut lit) = ([Z::ZERO, Z::ZERO, Z::ZERO], Vec::new(), 0usize);
        'lp: while paid != quota && !self.off(call.guard) {
            let rem = q_sub(&quota, &paid);
            if !self.pos(&rem)? {
                break;
            }
            if call.body.is_empty() {
                paid = quota.clone();
                break;
            }
            let nz = !rem[1].is_zero() || !rem[2].is_zero();
            if paid.iter().all(Z::is_zero) && call.flat.is_some() && (rem[0] > z(16) || nz) {
                if let Some(seg) = self.translate(call, &quota, false)? {
                    paid = seg;
                    break;
                }
                let (sv, sl, sf) = (self.vals.clone(), self.last.clone(), self.fenced);
                let mut p2 = [Z::ZERO, Z::ZERO, Z::ZERO];
                for _ in 0..3 {
                    let r2 = q_sub(&quota, &p2);
                    if self.off(call.guard) || !matches!(self.pos(&r2), Ok(true)) {
                        paid = p2;
                        break 'lp;
                    }
                    let Ok(Some(seg)) = self.translate(call, &r2, true) else {
                        break;
                    };
                    p2 = q_add(&p2, &seg);
                    if p2 == quota
                        || self.off(call.guard)
                        || !matches!(self.pos(&q_sub(&quota, &p2)), Ok(true))
                    {
                        paid = p2;
                        break 'lp;
                    }
                    if self.run(&call.body).is_err() {
                        break;
                    }
                    p2 = q_off(&p2, &Z::ONE);
                    if p2 == quota {
                        paid = p2;
                        break 'lp;
                    }
                }
                (self.vals, self.last, self.fenced) = (sv, sl, sf);
            }
            if rem[0] > z(4) || nz {
                if let Some(&(_, prev)) = seen.iter().find(|(k, _)| k == &self.vals) {
                    let ps = z((lit - prev) as i64);
                    if div_ex(&rem[1], &ps).is_none() || div_ex(&rem[2], &ps).is_none() {
                        return Err(());
                    }
                    let tail = rem[0].sub_ref(&rem[0].div_floor(&ps).mul_ref(&ps));
                    for _ in 0..tail.to_nat().and_then(|n| n.to_u64()).unwrap_or(0) {
                        self.run(&call.body)?;
                    }
                    paid = quota.clone();
                    break;
                }
                seen.push((self.vals.clone(), lit));
            }
            if lit == 16 {
                return Err(());
            }
            self.run(&call.body)?;
            paid = q_off(&paid, &Z::ONE);
            lit += 1;
        }
        self.vals[call.timer] = q_sub(&self.vals[call.timer], &paid);
        if let Some(c) = call.counter {
            self.vals[c] = q_add(&self.vals[c], &paid);
        }
        Ok(paid)
    }
    fn run(&mut self, ops: &[BodyOp]) -> Result<(), ()> {
        self.work = self.work.checked_sub(ops.len().max(1)).ok_or(())?;
        for op in ops {
            match op {
                BodyOp::Flat(c) => self.row(c, None)?,
                BodyOp::Call(c) => {
                    self.call(c)?;
                }
            }
        }
        Ok(())
    }
}

struct Ctx<'a> {
    pool: &'a mut Pool,
    region: &'a RegionIr,
    sv: Option<usize>,
    budget: &'a BitBudget,
}

fn exact_pass(body: &[BodyOp], vals: &[Nat]) -> Option<Vec<Nat>> {
    let qs: Vec<_> = vals
        .iter()
        .map(|v| [Z::from_nat(v), Z::ZERO, Z::ZERO])
        .collect();
    let mut rep = SymReplay::new(qs, Nat::ZERO);
    rep.run(body).ok()?;
    rep.vals.into_iter().map(|q| q[0].to_nat()).collect()
}

fn finish(values: Vec<Nat>, steps: Nat, sv: Option<usize>, term: bool, never: bool) -> EvalResult {
    let first_zero = match (term, sv.is_none() || never) {
        (true, _) => StopResult::Found(steps.clone()),
        (false, true) => StopResult::Never,
        (false, false) => StopResult::UpTo(steps.clone()),
    };
    EvalResult {
        values,
        steps,
        first_zero,
        terminated: term,
    }
}

fn check_curves(
    ctx: &Ctx<'_>,
    body: &[BodyOp],
    phs: &[Vec<Q3>],
    state: &mut [Nat],
    done: &mut Nat,
    rem: &mut Nat,
    min_len: Nat,
) -> Result<Option<(EvalResult, bool)>, EvalError> {
    let shf: Vec<_> = phs[0]
        .iter()
        .map(|q| [q[0].add_ref(&q[1]), q[1].add_ref(&q[2]), q[2].clone()])
        .collect();
    let (per, mut len, mut unb, pu) = (
        phs.len(),
        rem.clone(),
        true,
        Nat::from_u64(phs.len() as u64),
    );
    for (j, ph) in phs.iter().enumerate() {
        let qr = len
            .sub_u64_checked(1 + j as u64)
            .unwrap_or(Nat::ZERO)
            .div_rem_u64(per as u64)
            .0;
        if !qr.is_zero() {
            let mut rep = SymReplay::new(ph.clone(), qr);
            let nx = if j + 1 < per { &phs[j + 1] } else { &shf };
            if rep.run(body).is_err() || &rep.vals != nx {
                return Ok(None);
            }
            unb &= !rep.fenced;
            let bnd = rep.last.add_u64(1).mul_ref(&pu).add_u64(j as u64);
            len = len.min_ref(&bnd).clone();
        } else {
            (unb, len) = (false, Nat::ONE);
        }
        if len < min_len || (per == 1 && len <= Nat::ONE && *rem > Nat::ONE) {
            return Ok(None);
        }
    }
    let (mut found, mut never) = (false, false);
    if let Some(sv) = ctx.sv {
        let (mut best, mut lim, mut nall) = (None, len.clone(), unb);
        for (j, ph) in phs[1..].iter().chain(core::iter::once(&shf)).enumerate() {
            let (j, c) = (j + 1, &ph[sv]);
            nall &= q_nonneg(c);
            if let Some(k) = q_zero_at(c, &lim) {
                let st = k.mul_ref(&pu).add_u64(j as u64);
                if st <= lim {
                    (lim, best) = (st.sub_u64_checked(1).unwrap(), Some(st));
                }
            }
        }
        if let Some(hit) = best {
            (len, found) = (hit, true);
        } else if nall {
            never = true;
        }
    }
    let (laps, ph) = len.div_rem_u64(per as u64);
    let src = if ph == 0 { &phs[0] } else { &phs[ph as usize] };
    for (v, q) in state.iter_mut().zip(src) {
        *v = Z::eval_newton(q, &laps).to_nat().expect("nonneg");
    }
    check_state_budget(state, ctx.budget)?;
    (*done, *rem) = (done.add_ref(&len), rem.sub_checked(&len).unwrap());
    let res = finish(state.to_vec(), done.clone(), ctx.sv, found, never);
    Ok(Some((res, found || rem.is_zero())))
}

/// Fast-path feedback accelerator starting from `initial`.
pub fn early(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    let (mut st, mut done, mut rem) = (initial.to_vec(), Nat::ZERO, steps.clone());
    let out = step(pool, region, &mut st, &mut done, &mut rem, sv, budget)?;
    Ok(out.and_then(|(r, d)| d.then_some(r)))
}

/// Feedback acceleration: returns `Ok(Some((res, true)))` on completion or `(dummy, false)` if prefix applied.
pub fn step(
    pool: &mut Pool,
    region: &RegionIr,
    state: &mut [Nat],
    done: &mut Nat,
    rem: &mut Nat,
    sv: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<(EvalResult, bool)>, EvalError> {
    if !region.has_calls || region.width > 128 || rem.to_u64().is_some_and(|t| t < 8) {
        return Ok(None);
    }
    let id: Vec<u32> = (0..region.width as u32).collect();
    let Some(body) = build_body(region, &id, 0, &mut 0) else {
        return Ok(None);
    };
    let d0 = done.clone();
    let mut ctx = Ctx {
        pool,
        region,
        sv,
        budget,
    };
    if let Some(mut out) = try_proj_cycle(&mut ctx, &body, state, rem)? {
        out.steps = d0.add_ref(&out.steps);
        if let StopResult::Found(t) | StopResult::UpTo(t) = &mut out.first_zero {
            *t = d0.add_ref(t);
        }
        return Ok(Some((out, true)));
    }
    let mut br = 0usize;
    while rem.to_u64().is_none_or(|t| t >= 8) {
        let Some(one) = exact_pass(&body, state) else {
            if done.is_zero() || br == 2 {
                break;
            }
            step_region_with_pool(ctx.pool, ctx.region, state)?;
            check_state_budget(state, ctx.budget)?;
            (br, *done, *rem) = (br + 1, done.add_u64(1), rem.sub_u64_checked(1).unwrap());
            if ctx.sv.is_some_and(|v| state[v].is_zero()) {
                let res = finish(state.to_vec(), done.clone(), ctx.sv, true, false);
                return Ok(Some((res, true)));
            }
            continue;
        };
        let curves = fit_q(state, &one, None);
        let Some((res, da)) = check_curves(&ctx, &body, &[curves], state, done, rem, Nat::ONE)?
        else {
            break;
        };
        if da {
            return Ok(Some((res, true)));
        }
    }
    if rem.to_u64().is_none_or(|t| t >= 16) {
        let (mut smp, mut cr) = (vec![state.to_vec()], rem.clone());
        for per in 1usize..=8 {
            if per > 1 && (rem.to_u64().is_some_and(|t| t < 64) || region.width > 64) {
                break;
            }
            let need = if per == 1 { 2 } else { 3 * per };
            while smp.len() <= need {
                if cr.is_zero() {
                    break;
                }
                let Some(nx) = exact_pass(&body, smp.last().unwrap()) else {
                    break;
                };
                check_state_budget(&nx, ctx.budget)?;
                smp.push(nx);
                cr = cr.sub_u64_checked(1).unwrap();
            }
            if smp.len() <= need {
                break;
            }
            let anchor = fit_q(&smp[0], &smp[per], Some(&smp[2 * per]));
            let k3 = Nat::from_u64(3);
            let ok = if per == 1 {
                anchor.iter().any(|q| !q[2].is_zero())
            } else {
                anchor
                    .iter()
                    .zip(&smp[3 * per])
                    .all(|(q, s)| Z::eval_newton(q, &k3) == Z::from_nat(s))
            };
            if !ok {
                continue;
            }
            let phs: Vec<_> = (0..per)
                .map(|o| fit_q(&smp[o], &smp[o + per], Some(&smp[o + 2 * per])))
                .collect();
            let min_l = Nat::from_u64(if per == 1 { 3 } else { 4 * per as u64 });
            if let Some(hit) = check_curves(&ctx, &body, &phs, state, done, rem, min_l)? {
                return Ok(Some(hit));
            }
        }
    }
    Ok((*done > d0).then(|| (finish(Vec::new(), Nat::ZERO, None, false, false), false)))
}

fn try_proj_cycle(
    ctx: &mut Ctx<'_>,
    body: &[BodyOp],
    init: &[Nat],
    steps: &Nat,
) -> Result<Option<EvalResult>, EvalError> {
    let w = ctx.region.width;
    if w > 64 || steps.to_u64().is_some_and(|t| t < 64) {
        return Ok(None);
    }
    let (mut live, mut exact, mut links) = (0u64, 0u64, Vec::new());
    fn scan(ops: &[BodyOp], live: &mut u64, exact: &mut u64, links: &mut Vec<(u64, u64, u64)>) {
        let bm = |xs: &[u32]| xs.iter().fold(0u64, |a, &v| a | (1u64 << v));
        for op in ops {
            match op {
                BodyOp::Flat(c) => {
                    let (s, r, t) = (bm(c.src_slice()), bm(c.guard_slice()), bm(c.target_slice()));
                    links.push((s | t, s | r, s));
                }
                BodyOp::Call(c) => {
                    let tm = 1u64 << c.timer;
                    *live |= tm | c.guard.map_or(0, |g| 1u64 << g);
                    *exact |= tm;
                    links.push((tm | c.counter.map_or(0, |x| 1u64 << x), tm, tm));
                    scan(&c.body, live, exact, links);
                }
            }
        }
    }
    scan(body, &mut live, &mut exact, &mut links);
    if live == 0 {
        return Ok(None);
    }
    while let Some(&(_, r, _)) = links
        .iter()
        .find(|&&(u, r, _)| (u & live) != 0 && (r & live) != r)
    {
        live |= r;
    }
    for &(u, _, s) in &links {
        if u & live != 0 {
            exact |= s;
        }
    }
    let coords: Vec<usize> = (0..w).filter(|&v| (live >> v) & 1 != 0).collect();
    if coords.is_empty() || coords.len() > 32 || coords.len() == w {
        return Ok(None);
    }
    let bn = |v: &Nat| Nat::from_u64(u64::from(!v.is_zero()));
    let mut ss: Vec<_> = coords.iter().map(|&v| init[v].clone()).collect();
    for (i, &v) in coords.iter().enumerate() {
        if (exact >> v) & 1 == 0 {
            ss[i] = bn(&ss[i]);
        }
    }
    let mut cidx = [usize::MAX; 64];
    coords.iter().enumerate().for_each(|(i, &v)| cidx[v] = i);
    let (mut seen, mut phs, mut ret, mut start) = (FxHashMap::default(), Vec::new(), 0, None);
    for pass in 0..128 {
        if ss.iter().any(|v| v.bit_len() > 1024) {
            return Ok(None);
        }
        if let Some(&prev) = seen.get(&ss) {
            start = Some(prev);
            break;
        }
        seen.insert(ss.clone(), pass);
        let mut rows = Vec::new();
        if !trace_slice(body, &mut ss, &cidx, &mut rows) || ret + rows.len() > 768 {
            return Ok(None);
        }
        ret += rows.len();
        phs.push(rows);
        for (i, &v) in coords.iter().enumerate() {
            if (exact >> v) & 1 == 0 {
                ss[i] = bn(&ss[i]);
            }
        }
    }
    let Some(prior) = start else { return Ok(None) };
    let (prefix, cycle) = (&phs[..prior], &phs[prior..]);
    let period = cycle.len();
    if period == 0 || (period > 1 && ctx.sv.is_some()) {
        return Ok(None);
    }
    let (mut cur, mut sd) = (init.to_vec(), Nat::ZERO);
    for ph in prefix {
        if &sd == steps {
            return Ok(Some(finish(cur, sd, ctx.sv, false, false)));
        }
        step_ops_nat(ph, &mut cur);
        check_state_budget(&cur, ctx.budget)?;
        sd = sd.add_u64(1);
        if ctx.sv.is_some_and(|sv| cur[sv].is_zero()) {
            return Ok(Some(finish(cur, sd, ctx.sv, true, false)));
        }
    }
    let rem_p = steps.sub_u64_checked(prefix.len() as u64).unwrap();
    let (rounds, tail) = rem_p.div_rem_u64(period as u64);
    let mops: Vec<_> = cycle.iter().flat_map(|ph| ph.iter().copied()).collect();
    if mops.len() > MAX_OPS {
        return Ok(None);
    }
    let mir = region_from_flat_ops(mops, w);
    let res = ctx.pool.evaluate(&mir, &cur, &rounds, ctx.sv)?;
    if res.terminated {
        return Ok(Some(finish(
            res.values,
            sd.add_ref(&res.steps),
            ctx.sv,
            true,
            false,
        )));
    }
    cur = res.values;
    sd = sd.add_ref(&rounds.mul_ref(&Nat::from_u64(period as u64)));
    for ph in &cycle[..tail as usize] {
        step_ops_nat(ph, &mut cur);
        check_state_budget(&cur, ctx.budget)?;
        sd = sd.add_u64(1);
    }
    Ok(Some(finish(
        cur,
        sd,
        ctx.sv,
        false,
        matches!(res.first_zero, StopResult::Never),
    )))
}

fn trace_slice(
    ops: &[BodyOp],
    state: &mut [Nat],
    cidx: &[usize; 64],
    rows: &mut Vec<CompactOp>,
) -> bool {
    let mp = |xs: &[u32]| -> SmallVec<[u32; 2]> {
        xs.iter()
            .filter_map(|&v| (cidx[v as usize] != usize::MAX).then_some(cidx[v as usize] as u32))
            .collect()
    };
    for op in ops {
        match op {
            BodyOp::Flat(c) => {
                rows.push(*c);
                let ms = mp(c.src_slice());
                if ms.len() == c.nsrc as usize {
                    let row = cop(&ms, &mp(c.guard_slice()), &mp(c.target_slice()));
                    step_ops_nat(&[row], state);
                }
            }
            BodyOp::Call(call) => {
                let (ti, mut el, quota) =
                    (cidx[call.timer], Nat::ZERO, state[cidx[call.timer]].clone());
                while el < quota && call.guard.is_none_or(|g| !state[cidx[g]].is_zero()) {
                    let max_r = Nat::from_u64(MAX_OPS as u64);
                    if el >= max_r || !trace_slice(&call.body, state, cidx, rows) {
                        return false;
                    }
                    el = el.add_u64(1);
                }
                if el != quota {
                    return false;
                }
                state[ti] = Nat::ZERO;
                if let Some(ci) = call.counter.map(|c| cidx[c]).filter(|&i| i != usize::MAX) {
                    state[ci].add_assign_owned(&el);
                }
                let tgts: SmallVec<[u32; 1]> = call.counter.map(|c| c as u32).into_iter().collect();
                rows.push(cop(&[call.timer as u32], &[], &tgts));
            }
        }
        if rows.len() > MAX_OPS {
            return false;
        }
    }
    true
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::literal::eval_region_literal;
    use blind_codec::{encode, Limits, Node, Row};
    use smallvec::{smallvec, SmallVec};
    use std::sync::Arc;
    use std::time::{Duration, Instant};

    type Case = (Arc<RegionIr>, Vec<u32>, Vec<Nat>);
    fn sv(x: &[u32]) -> SmallVec<[u32; 2]> {
        SmallVec::from_slice(x)
    }
    fn r(s: &[u32], g: &[u32], t: &[u32]) -> Node {
        Node::Ordinary(Row::new(sv(s), sv(g), sv(t)))
    }
    fn n(s: &[u32], t: &[u32]) -> Node {
        r(s, &[], t)
    }
    fn c(t: u32, g: &[u32], k: &[u32], body: Vec<Node>) -> Node {
        let header = Row::new(smallvec![t], sv(g), sv(k));
        Node::Call { header, body }
    }
    fn pos(o: &[u32], x: u32) -> usize {
        o.iter().position(|&v| v == x).unwrap()
    }
    type Timed = (EvalResult, Duration);
    fn chk(p: &mut Pool, nd: &[Node], sp: &[u64], hs: &[u64]) -> Case {
        let (pid, o) = encode(nd, &Limits::default()).unwrap();
        let ir = p.analyze(&pid, &Limits::default(), None).unwrap();
        let b: Vec<_> = o.iter().map(|&x| Nat::from_u64(sp[x as usize])).collect();
        for &k in hs {
            for sv in [None, Some(0), Some(b.len() - 1)] {
                let tn = Nat::from_u64(k);
                let f = p.evaluate(&ir, &b, &tn, sv).unwrap();
                let l = eval_region_literal(&ir, &b, &tn, sv, &p.config().bit_budget).unwrap();
                assert!(f.values == l.values && f.steps == l.steps && f.terminated == l.terminated);
                let ok = if l.terminated {
                    f.first_zero == l.first_zero
                } else {
                    !matches!(f.first_zero, StopResult::Found(_))
                };
                assert!(ok);
            }
        }
        (ir, o, b)
    }
    fn ev(p: &mut Pool, cs: &Case, ov: &[(u32, Nat)], h: &Nat, sv: Option<u32>) -> Timed {
        let mut init = cs.2.clone();
        for (k, v) in ov {
            init[pos(&cs.1, *k)] = v.clone();
        }
        let (t0, s) = (Instant::now(), sv.map(|v| pos(&cs.1, v)));
        (p.evaluate(&cs.0, &init, h, s).unwrap(), t0.elapsed())
    }

    #[test]
    fn timeout_patterns_2p96_and_periodic_parity() {
        let (nn, mut p) = (Nat::from_u128(1u128 << 96), Pool::default());
        let vb = vec![n(&[2, 3], &[4, 5]), n(&[4], &[2, 6]), n(&[5], &[3])];
        let mut var_n = vec![c(0, &[], &[], vb), n(&[6], &[0]), r(&[7], &[9], &[0, 8])];
        var_n.extend([n(&[8], &[7]), n(&[9, 10], &[11]), n(&[11], &[10])]);
        let b_v = [5, 0, 7, 1, 0, 0, 0, 1, 0, 11, 1, 0];
        let b_c = [11, 0, 2, 1, 0, 0, 0, 0, 0, 7, 11, 1, 0, 3, 1, 0];
        let b_n = [5, 0, 7, 1, 0, 0, 0, 1, 0, 13, 1, 0, 0, 0, 0, 0, 2, 0, 0];
        let cv = chk(&mut p, &var_n, &b_v, &[8, 10, 20]);
        let h1 = nn.add_u64(21);
        let (rv, d1) = ev(&mut p, &cv, &[(9, nn.clone())], &h1, Some(9));
        let cb0 = vec![n(&[2, 3], &[4, 5]), n(&[4], &[3])];
        let cb1 = vec![n(&[10, 11], &[12, 13]), n(&[12], &[11])];
        let mut clip_n = vec![c(0, &[2], &[1], cb0), n(&[1], &[8]), c(8, &[], &[9], cb1)];
        clip_n.extend([n(&[5], &[2, 0]), n(&[14], &[0, 15]), n(&[15], &[14])]);
        let cc = chk(&mut p, &clip_n, &b_c, &[8, 15, 25]);
        let ovc1 = [(0, nn.clone()), (10, nn.clone())];
        let (rc1, d2) = ev(&mut p, &cc, &ovc1, &nn, Some(10));
        let h2 = nn.add_u64(17);
        let ov2 = [(0, nn.add_u64(1)), (2, nn.clone()), (10, nn.mul_ref(&nn))];
        let (rc2, d3) = ev(&mut p, &cc, &ov2, &h2, Some(10));
        let (rc2n, _) = ev(&mut p, &cc, &ov2, &h2, None);
        let nested_n = [c(16, &[], &[17], var_n), n(&[17], &[18]), n(&[18], &[16])];
        let cn = chk(&mut p, &nested_n, &b_n, &[8, 12, 20]);
        let st = nn.mul_ref(&Nat::from_u64(2)).sub_u64_checked(1).unwrap();
        let (rns, d4) = ev(&mut p, &cn, &[(9, st.clone())], &h1, Some(9));
        assert!(rv.terminated && rv.steps == nn && rv.values[pos(&cv.1, 0)] == nn.add_u64(5));
        assert!(rc1.terminated && rc1.steps == nn.add_u64(1).div_rem_u64(2).0);
        assert!(
            rc2.terminated
                && rc2.steps == nn
                && rc2n.values[pos(&cc.1, 0)] == nn.mul_ref(&Nat::from_u64(2)).add_u64(18)
        );
        assert!(rns.terminated && rns.steps == nn && rns.values[pos(&cn.1, 0)] == st.add_u64(5));
        eprintln!("timings var={d1:?} clip1={d2:?} clip2={d3:?} nested={d4:?}");
        let pair = |a, b| vec![n(&[a], &[b]), n(&[b], &[a])];
        let mut alt = vec![c(0, &[1], &[], pair(3, 4)), n(&[0], &[5]), n(&[5], &[0])];
        alt.extend([n(&[1], &[2]), n(&[6], &[7, 1]), n(&[7], &[6])]);
        chk(&mut p, &alt, &[5, 0, 0, 1, 0, 0, 1, 0], &[8, 20, 40]);
        let mut quad = vec![c(0, &[], &[5], pair(1, 2)), n(&[5], &[0])];
        quad.extend([n(&[3], &[4, 0]), n(&[4], &[3])]);
        let cq = chk(&mut p, &quad, &[5, 1, 0, 1, 0, 0], &[16, 40, 80]);
        let (t48, bp) = (Nat::from_u128(1u128 << 48), Nat::from_u128(1u128 << 72));
        let rq = ev(&mut p, &cq, &[], &t48, Some(0)).0;
        let eq = Nat::from_u64(5).add_ref(&t48);
        assert!(rq.values[pos(&cq.1, 0)] == eq && rq.first_zero == StopResult::Never);
        let mut p3 = vec![n(&[0], &[3]), n(&[3], &[4]), n(&[4], &[0])];
        p3.extend([c(0, &[], &[1], pair(5, 6)), n(&[1], &[2]), n(&[2], &[1])]);
        let cp = chk(&mut p, &p3, &[7, 0, 0, 0, 0, 1, 0], &[64, 70, 90]);
        let mut f0 = |sv| ev(&mut p, &cp, &[], &bp, sv).0.first_zero;
        assert!(
            f0(Some(5)) == StopResult::Never && f0(Some(0)) == StopResult::Found(Nat::from_u64(1))
        );
    }
}
