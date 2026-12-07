use blind_bigint::{BitBudget, Nat};
use blind_ir::CompactOp;
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::d0::scc::tarjan_scc;
use crate::d0::{MaskKey, NatMatrix, SupportGraph, SupportMatrix};
use crate::l0::bounds::try_prove_never_after_horizon;
use crate::l0::dynamic::{fit_newton_if_exact, step_symbolic_pass};
use crate::l0::periodic_block::{analyze_core_outer_quotient, CoreOuterQuotient};
use crate::l0::phase::eval_l0_collaborative;
use crate::l0::resources::{
    eval_pure_d0, mk_res, offset_tail, op_can_fire, reachable_from_state, stopped_res,
};
use crate::literal::{check_state_budget, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

const MAX_PREFIX: usize = 64;
const MAX_CORE_PERIOD: usize = 32;
const MAX_DAG_PHASES: usize = 16;

/// Tarjan directed SCC condensation DAG of a flat L0 program.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DirectedSccDag {
    pub width: usize,
    pub sccs: Vec<Vec<usize>>,
    pub var_scc: Vec<usize>,
    pub dag_edges: Vec<Vec<usize>>,
}

#[derive(Clone, Copy)]
struct Ctx<'a> {
    ops: &'a [CompactOp],
    w: usize,
    sv: Option<usize>,
    b: &'a BitBudget,
    dyn_en: bool,
}

impl<'a> Ctx<'a> {
    fn fin(&self, st: Vec<Nat>, d: Nat) -> EvalResult {
        let nev = self
            .sv
            .is_none_or(|s| try_prove_never_after_horizon(self.ops, self.w, &st, s, self.b));
        mk_res(
            st,
            d.clone(),
            if nev {
                StopResult::Never
            } else {
                StopResult::UpTo(d)
            },
            false,
        )
    }

    fn step1(
        &self,
        st: &mut [Nat],
        d: &mut Nat,
        r: &mut Nat,
    ) -> Result<Option<EvalResult>, EvalError> {
        step_ops_nat(self.ops, st);
        check_state_budget(st, self.b)?;
        (*d, *r) = (d.add_u64(1), r.sub_u64_checked(1).unwrap());
        if self.sv.is_some_and(|s| st[s].is_zero()) {
            return Ok(Some(stopped_res(st.to_vec(), d.clone())));
        }
        Ok(r.is_zero().then(|| self.fin(st.to_vec(), d.clone())))
    }

    fn sub(
        &self,
        ops: &[CompactOp],
        w: usize,
        x: &[Nat],
        t: &Nat,
        sv: Option<usize>,
    ) -> Result<EvalResult, EvalError> {
        eval_l0_collaborative(ops, w, x, t, sv, self.b, self.dyn_en)
    }
}

/// Build the directed dependency SCC condensation DAG (`upstream -> downstream`).
#[must_use]
pub fn build_directed_scc_dag(ops: &[CompactOp], w: usize) -> DirectedSccDag {
    let (mut wr, mut adj) = (vec![false; w], vec![Vec::<usize>::new(); w]);
    for op in ops {
        for &v in op.src_slice().iter().chain(op.target_slice()) {
            if (v as usize) < w {
                wr[v as usize] = true;
            }
        }
    }
    let mut add = |u: usize, v: usize| {
        if u < w && v < w && wr[u] && wr[v] && !adj[u].contains(&v) {
            adj[u].push(v);
        }
    };
    for op in ops {
        if op.is_delta() {
            add(op.sources[0] as usize, op.sources[1] as usize);
            add(op.sources[1] as usize, op.sources[0] as usize);
        }
        for &s in op.src_slice() {
            for &t in op.target_slice() {
                add(s as usize, t as usize);
            }
        }
        for &g in op.guard_slice() {
            for &v in op.src_slice().iter().chain(op.target_slice()) {
                add(g as usize, v as usize);
            }
        }
    }
    let mut sccs: Vec<Vec<usize>> = tarjan_scc(&adj)
        .into_iter()
        .rev()
        .filter_map(|mut c| {
            c.retain(|&v| wr[v]);
            c.sort_unstable();
            (!c.is_empty()).then_some(c)
        })
        .collect();
    let mut var_scc = vec![usize::MAX; w];
    for (sid, scc) in sccs.iter_mut().enumerate() {
        for &v in scc.iter() {
            var_scc[v] = sid;
        }
    }
    let mut dag_edges: Vec<Vec<usize>> = vec![Vec::new(); sccs.len()];
    for (u, nbrs) in adj.iter().enumerate() {
        let su = var_scc[u];
        for &v in nbrs {
            let sv = var_scc[v];
            if su != usize::MAX && sv != usize::MAX && sv != su && !dag_edges[su].contains(&sv) {
                dag_edges[su].push(sv);
            }
        }
    }
    dag_edges.iter_mut().for_each(|e| e.sort_unstable());
    DirectedSccDag {
        width: w,
        sccs,
        var_scc,
        dag_edges,
    }
}

#[inline]
fn touches(op: &CompactOp, w: usize, m: &[bool]) -> bool {
    op.src_slice()
        .iter()
        .chain(op.target_slice())
        .any(|&v| (v as usize) < w && m[v as usize])
}
#[inline]
fn pick(st: &[Nat], vs: &[usize]) -> Vec<Nat> {
    vs.iter().map(|&v| st[v].clone()).collect()
}

fn sim_op(op: &CompactOp, sim: &mut [Nat], u_m: &[bool], base: &[Nat]) -> Nat {
    if !op.guard_slice().iter().all(|&g| {
        !(if u_m[g as usize] {
            &sim[g as usize]
        } else {
            &base[g as usize]
        })
        .is_zero()
    }) {
        return Nat::ZERO;
    }
    let amt = if !op.is_delta() {
        core::mem::take(&mut sim[op.sources[0] as usize])
    } else {
        let (s0, s1) = (op.sources[0] as usize, op.sources[1] as usize);
        let a = sim[s0].min_ref(&sim[s1]).clone();
        if !a.is_zero() {
            sim[s0].sub_assign_ref(&a);
            sim[s1].sub_assign_ref(&a);
        }
        a
    };
    if !amt.is_zero() {
        for &t in op.target_slice() {
            if u_m[t as usize] {
                sim[t as usize].add_assign_owned(&amt);
            }
        }
    }
    amt
}

fn sv_orbit(m: &NatMatrix, prefs: &[NatMatrix], aug: &[Nat], lsv: usize) -> Option<(Nat, usize)> {
    let (dim, cm) = (m.rows, MaskKey::from_state(aug));
    let mut sg = SupportGraph::new(SupportMatrix::from_nat_matrix(m));
    sg.ensure_orbit(&cm);
    let node = sg.nodes[&cm].clone();
    let mut mk = cm;
    for k in 0..(node.dist_to_cycle + sg.cycles[node.cycle_id].len()) {
        for (j, pm) in prefs.iter().enumerate() {
            if (0..dim).all(|c| !mk.test(c) || pm.get(lsv, c).is_zero()) {
                return Some((Nat::from_u64(k as u64), j + 1));
            }
        }
        mk = sg.nodes[&mk].next.clone();
        if !mk.test(lsv) {
            return Some((Nat::from_u64((k + 1) as u64), 0));
        }
    }
    None
}

fn build_affine_phase(
    ctx: Ctx<'_>,
    q: &CoreOuterQuotient,
    opos: &[usize],
    d_out: usize,
    core_st: &[Nat],
    st: &[Nat],
) -> (NatMatrix, bool, bool) {
    let (dim, mut sim, mut rows) = (
        d_out + 1,
        vec![Nat::ZERO; ctx.w],
        vec![Nat::ZERO; (d_out + 1) * (d_out + 1)],
    );
    q.core_vars
        .iter()
        .zip(core_st)
        .for_each(|(&g, v)| sim[g] = v.clone());
    (0..dim).for_each(|i| rows[i * dim + i] = Nat::ONE);
    let (mut out_g, mut core_g) = (false, false);
    for op in ctx.ops {
        if touches(op, ctx.w, &q.delta_core_mask) {
            let amt = sim_op(op, &mut sim, &q.delta_core_mask, st);
            for &t in op.target_slice().iter().filter(|_| !amt.is_zero()) {
                if opos[t as usize] != usize::MAX {
                    rows[opos[t as usize] * dim + d_out].add_assign_owned(&amt);
                }
            }
        } else {
            let mut act = true;
            for &g in op.guard_slice() {
                let gi = g as usize;
                if opos[gi] != usize::MAX {
                    out_g = true;
                } else if q.delta_core_mask[gi] {
                    core_g = true;
                    act &= !sim[gi].is_zero();
                } else {
                    act &= !st[gi].is_zero();
                }
            }
            if act && !out_g {
                let ls = opos[op.sources[0] as usize];
                let src = rows[ls * dim..(ls + 1) * dim].to_vec();
                rows[ls * dim..(ls + 1) * dim].fill(Nat::ZERO);
                for &t in op.target_slice() {
                    let off = opos[t as usize] * dim;
                    for (c, v) in src.iter().enumerate() {
                        if !v.is_zero() {
                            rows[off + c].add_assign_owned(v);
                        }
                    }
                }
            }
        }
    }
    (NatMatrix::from_dense(dim, dim, rows), out_g, core_g)
}

#[allow(clippy::too_many_arguments)]
fn eval_frozen_tail(
    ctx: Ctx<'_>,
    in_u: &[bool],
    dpos: &[usize],
    dst_vars: &[usize],
    st: &[Nat],
    done: &Nat,
    rem: &Nat,
    pure_d0: bool,
) -> Result<Option<EvalResult>, EvalError> {
    let (mut sim, mut aux, mut rops) = (st.to_vec(), Vec::new(), Vec::new());
    for op in ctx.ops {
        if touches(op, ctx.w, in_u) {
            let amt = sim_op(op, &mut sim, in_u, st);
            let mut dt: SmallVec<[u32; 4]> = SmallVec::new();
            for &t in op.target_slice().iter().filter(|_| !amt.is_zero()) {
                if dpos[t as usize] != usize::MAX {
                    dt.push(dpos[t as usize] as u32);
                }
            }
            if !dt.is_empty() {
                let ai = dst_vars.len() + 1 + aux.len();
                if ai >= 64 {
                    return Ok(None);
                }
                let tmp = dst_vars.len() as u32;
                aux.push(amt);
                rops.push(CompactOp::from_slices(&[ai as u32], &[], &[tmp, dt[0]]));
                if dt.len() >= 2 {
                    rops.push(CompactOp::from_slices(&[tmp], &[], &[ai as u32, dt[1]]));
                } else {
                    rops.push(CompactOp::from_slices(&[tmp], &[], &[ai as u32]));
                }
            }
        } else {
            let (mut gn, mut act) = (SmallVec::<[u32; 4]>::new(), true);
            for &g in op.guard_slice() {
                let gi = g as usize;
                if dpos[gi] != usize::MAX {
                    gn.push(dpos[gi] as u32);
                } else if (in_u[gi] && sim[gi].is_zero()) || (!in_u[gi] && st[gi].is_zero()) {
                    act = false;
                    break;
                }
            }
            if act {
                let ss: SmallVec<[u32; 2]> = op
                    .src_slice()
                    .iter()
                    .map(|&v| dpos[v as usize] as u32)
                    .collect();
                let ts: SmallVec<[u32; 4]> = op
                    .target_slice()
                    .iter()
                    .map(|&v| dpos[v as usize] as u32)
                    .collect();
                rops.push(CompactOp::from_slices(&ss, &gn, &ts));
            }
        }
    }
    if !pure_d0 && rops.len() >= ctx.ops.len() {
        return Ok(None);
    }
    let mut si = pick(st, dst_vars);
    if !aux.is_empty() {
        si.push(Nat::ZERO);
        si.extend(aux);
    }
    let sv_l = ctx
        .sv
        .and_then(|s| (dpos[s] != usize::MAX).then_some(dpos[s]));
    let tail = if rops.is_empty() {
        mk_res(si, rem.clone(), StopResult::Never, false)
    } else if pure_d0 {
        eval_pure_d0(&rops, si.len(), &si, rem, sv_l, ctx.b)?
    } else {
        ctx.sub(&rops, si.len(), &si, rem, sv_l)?
    };
    let mut out = st.to_vec();
    dst_vars
        .iter()
        .enumerate()
        .for_each(|(i, &g)| out[g] = tail.values[i].clone());
    check_state_budget(&out, ctx.b)?;
    let fz = if sv_l.is_none() {
        StopResult::Never
    } else {
        tail.first_zero
    };
    Ok(Some(offset_tail(
        done,
        mk_res(out, tail.steps, fz, tail.terminated),
    )))
}

/// Convenience entrypoint computing `CoreOuterQuotient` on the fly (used by `resources.rs`).
pub fn try_eval_scc_dag_raw(
    ops: &[CompactOp],
    w: usize,
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    b: &BitBudget,
    dyn_en: bool,
) -> Result<Option<EvalResult>, EvalError> {
    try_eval_scc_dag(
        ops,
        &analyze_core_outer_quotient(ops, w),
        init,
        steps,
        sv,
        b,
        dyn_en,
    )
}

/// Wave 21 directed SCC condensation & triangular `core -> outer_d0` runtime evaluator.
pub fn try_eval_scc_dag(
    ops: &[CompactOp],
    q: &CoreOuterQuotient,
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    b: &BitBudget,
    dyn_en: bool,
) -> Result<Option<EvalResult>, EvalError> {
    let ctx = Ctx {
        ops,
        w: q.width,
        sv,
        b,
        dyn_en,
    };
    if ctx.w == 0 || ops.is_empty() || steps.is_zero() {
        return Ok(None);
    }
    if q.has_outer_d0 && !q.core_vars.is_empty() && q.core_vars.len() < ctx.w {
        if let Some(r) = try_eval_triangular_core_outer(ops, q, init, steps, sv, b, dyn_en)? {
            return Ok(Some(r));
        }
    }
    let dag = build_directed_scc_dag(ops, ctx.w);
    if dag.sccs.len() >= 2 {
        if let Some(r) = eval_guard_dag(ctx, &dag, init, steps)? {
            return Ok(Some(r));
        }
        return eval_feeder_dag(ctx, &dag, init, steps);
    }
    Ok(None)
}

/// Runtime triangular `delta_core -> outer_d0` evaluator (`OuterD0DownstreamCore`).
#[allow(clippy::too_many_arguments)]
pub fn try_eval_triangular_core_outer(
    ops: &[CompactOp],
    q: &CoreOuterQuotient,
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    b: &BitBudget,
    dyn_en: bool,
) -> Result<Option<EvalResult>, EvalError> {
    let ctx = Ctx {
        ops,
        w: q.width,
        sv,
        b,
        dyn_en,
    };
    let ov: Vec<usize> = (0..ctx.w).filter(|&v| q.outer_d0_mask[v]).collect();
    if ov.is_empty() || q.core_vars.is_empty() {
        return Ok(None);
    }
    let mut opos = vec![usize::MAX; ctx.w];
    ov.iter().enumerate().for_each(|(i, &v)| opos[v] = i);
    let lim = steps.to_usize().map_or(MAX_PREFIX, |t| t.min(MAX_PREFIX));
    let (mut st, mut done, mut rem) = (init.to_vec(), Nat::ZERO, steps.clone());
    let (mut hist, mut seen) = (Vec::with_capacity(lim + 1), FxHashMap::default());
    let c0 = pick(&st, &q.core_vars);
    seen.insert(c0.clone(), 0usize);
    hist.push(c0);

    for si in 1..=lim {
        let prev = st.clone();
        if let Some(r) = ctx.step1(&mut st, &mut done, &mut rem)? {
            return Ok(Some(r));
        }
        if st == prev {
            return Ok(Some(mk_res(
                st,
                done.add_ref(&rem),
                StopResult::Never,
                false,
            )));
        }
        let pos = reachable_from_state(ops, &st);
        if !ops.iter().any(|op| op.is_delta() && op_can_fire(op, &pos)) {
            let live: Vec<_> = ops
                .iter()
                .copied()
                .filter(|op| op_can_fire(op, &pos))
                .collect();
            return Ok(Some(if live.is_empty() {
                mk_res(st, done.add_ref(&rem), StopResult::Never, false)
            } else {
                offset_tail(&done, eval_pure_d0(&live, ctx.w, &st, &rem, sv, b)?)
            }));
        }
        let cn = pick(&st, &q.core_vars);
        if let Some(&t0) = seen.get(&cn).filter(|&&t0| si - t0 <= MAX_CORE_PERIOD) {
            if let Some(r) =
                eval_periodic_core(ctx, q, &ov, &opos, &hist[t0..si], &st, &done, &rem)?
            {
                return Ok(Some(r));
            }
        }
        seen.insert(cn.clone(), si);
        hist.push(cn);
        if matches!(si, 8 | 16 | 32) && rem > Nat::from_u64(8) {
            if let Some(r) = eval_linear_core(ctx, q, &ov, &opos, &hist, &st, &done, &rem)? {
                return Ok(Some(r));
            }
        }
    }
    Ok(None)
}

#[allow(clippy::too_many_arguments)]
fn eval_periodic_core(
    ctx: Ctx<'_>,
    q: &CoreOuterQuotient,
    ov: &[usize],
    opos: &[usize],
    cyc: &[Vec<Nat>],
    st: &[Nat],
    done: &Nat,
    rem: &Nat,
) -> Result<Option<EvalResult>, EvalError> {
    let (p, d_out) = (cyc.len(), ov.len());
    if ctx.b.check_matrix_dims(d_out + 1, d_out + 1).is_err() {
        return Ok(None);
    }
    let mut mats = Vec::with_capacity(p);
    for cst in cyc {
        let (mat, out_g, _) = build_affine_phase(ctx, q, opos, d_out, cst, st);
        if out_g {
            return if p == 1 {
                eval_frozen_tail(ctx, &q.delta_core_mask, opos, ov, st, done, rem, true)
            } else {
                Ok(None)
            };
        }
        mats.push(mat);
    }
    let (mut m_cyc, mut prefs) = (mats[0].clone(), Vec::with_capacity(p - 1));
    for m in &mats[1..] {
        prefs.push(m_cyc.clone());
        match m.mul_mat(&m_cyc, ctx.b) {
            Ok(nm) => m_cyc = nm,
            Err(EvalError::Budget(_)) => return Ok(None),
            Err(e) => return Err(e),
        }
    }
    let mut aug = pick(st, ov);
    aug.push(Nat::ONE);
    let (pn, (qf, rf)) = (Nat::from_u64(p as u64), rem.div_rem_u64(p as u64));
    let (jc, tl, stop, nev) = match ctx.sv {
        Some(s) if opos[s] != usize::MAX => match sv_orbit(&m_cyc, &prefs, &aug, opos[s]) {
            None => (qf, rf as usize, false, true),
            Some((kh, pj)) if kh.mul_ref(&pn).add_u64(pj as u64) <= *rem => (kh, pj, true, false),
            Some(_) => (qf, rf as usize, false, false),
        },
        _ => (qf, rf as usize, false, true),
    };
    let (mut out, mut tot) = (st.to_vec(), done.clone());
    if !jc.is_zero() {
        let na = m_cyc.apply_power(&aug, &jc, ctx.b)?;
        ov.iter()
            .enumerate()
            .for_each(|(i, &g)| out[g] = na[i].clone());
        tot = tot.add_ref(&jc.mul_ref(&pn));
    }
    check_state_budget(&out, ctx.b)?;
    if stop && tl == 0 {
        return Ok(Some(stopped_res(out, tot)));
    }
    for _ in 0..tl {
        step_ops_nat(ctx.ops, &mut out);
        check_state_budget(&out, ctx.b)?;
        tot = tot.add_u64(1);
        if ctx.sv.is_some_and(|s| out[s].is_zero()) {
            return Ok(Some(stopped_res(out, tot)));
        }
    }
    let fz = if nev || ctx.sv.is_none() {
        StopResult::Never
    } else {
        StopResult::UpTo(tot.clone())
    };
    Ok(Some(mk_res(out, tot, fz, false)))
}

#[allow(clippy::too_many_arguments)]
fn eval_linear_core(
    ctx: Ctx<'_>,
    q: &CoreOuterQuotient,
    ov: &[usize],
    opos: &[usize],
    hist: &[Vec<Nat>],
    st: &[Nat],
    done: &Nat,
    rem: &Nat,
) -> Result<Option<EvalResult>, EvalError> {
    let (cw, d_out, n) = (q.core_vars.len(), ov.len(), hist.len());
    if n < 3 || *rem < Nat::from_u64(2) || ctx.b.check_matrix_dims(d_out + 1, d_out + 1).is_err() {
        return Ok(None);
    }
    let Some(polys) = fit_newton_if_exact(&hist[n - 3..], cw, 1) else {
        return Ok(None);
    };
    let (mut sym, mut ks, mut vf) = (polys.clone(), rem.add_u64(2), true);
    if !step_symbolic_pass(&q.core_ops, &mut sym, &(), &mut ks, &mut vf)
        || !polys.iter().zip(&sym).all(|(a, b)| &a.shift_one() == b)
    {
        return Ok(None);
    }
    let (m0, og0, cg0) = build_affine_phase(ctx, q, opos, d_out, &hist[n - 3], st);
    let (m1, og1, cg1) = build_affine_phase(ctx, q, opos, d_out, &hist[n - 2], st);
    if og0 || og1 || cg0 || cg1 || m0 != m1 {
        return Ok(None);
    }
    let mut aug = pick(st, ov);
    aug.push(Nat::ONE);
    let (mut sk, mut nev) = (ks.add_u64(1), vf && ctx.sv.is_some());
    if let Some(s) = ctx.sv {
        if let Some(ci) = q.core_vars.iter().position(|&v| v == s) {
            match polys[ci].same_sign_horizon(&sk) {
                Some(hp) => (nev, sk) = (false, sk.min_ref(&hp.add_u64(1)).clone()),
                None if !polys[ci].c[0].is_positive() => return Ok(None),
                None => {}
            }
        } else if opos[s] != usize::MAX {
            if let Some((kh, _)) = sv_orbit(&m0, &[], &aug, opos[s]) {
                (nev, sk) = (false, sk.min_ref(&kh.add_u64(2)).clone());
            }
        }
    }
    let Some(ac) = sk
        .sub_u64_checked(2)
        .map(|x| x.min_ref(rem).clone())
        .filter(|x| *x >= Nat::from_u64(2))
    else {
        return Ok(None);
    };
    let (tk, mut nst) = (ac.add_u64(2), st.to_vec());
    for (&gv, pl) in q.core_vars.iter().zip(&polys) {
        let Some(nat) = pl.eval(&tk).to_nat() else {
            return Ok(None);
        };
        ctx.b.check_value_bits(nat.bit_len())?;
        nst[gv] = nat;
    }
    let na = m0.apply_power(&aug, &ac, ctx.b)?;
    ov.iter()
        .enumerate()
        .for_each(|(i, &g)| nst[g] = na[i].clone());
    check_state_budget(&nst, ctx.b)?;
    let (nd, nr) = (done.add_ref(&ac), rem.sub_checked(&ac).unwrap());
    if ctx.sv.is_some_and(|s| nst[s].is_zero()) {
        return Ok(Some(stopped_res(nst, nd)));
    }
    if nr.is_zero() {
        let fz = if ctx.sv.is_none() || nev {
            StopResult::Never
        } else {
            StopResult::UpTo(nd.clone())
        };
        return Ok(Some(mk_res(nst, nd, fz, false)));
    }
    Ok(Some(offset_tail(
        &nd,
        ctx.sub(ctx.ops, ctx.w, &nst, &nr, ctx.sv)?,
    )))
}

fn remap_sub(
    ops: &[CompactOp],
    vars: &[usize],
    w: usize,
    strip: &[bool],
    drop_g: &[bool],
) -> Vec<CompactOp> {
    let mut map = vec![u32::MAX; w];
    vars.iter()
        .enumerate()
        .for_each(|(i, &v)| map[v] = i as u32);
    let mut out = Vec::new();
    for o in ops {
        if o.guard_slice()
            .iter()
            .any(|&g| (g as usize) < w && drop_g[g as usize])
        {
            continue;
        }
        let s: SmallVec<[u32; 2]> = o.src_slice().iter().map(|&v| map[v as usize]).collect();
        let t: SmallVec<[u32; 2]> = o.target_slice().iter().map(|&v| map[v as usize]).collect();
        let g: SmallVec<[u32; 2]> = o
            .guard_slice()
            .iter()
            .filter(|&&v| (v as usize) >= w || !strip[v as usize])
            .map(|&v| map[v as usize])
            .collect();
        if !s.contains(&u32::MAX) && !t.contains(&u32::MAX) && !g.contains(&u32::MAX) {
            out.push(CompactOp::from_slices(&s, &g, &t));
        }
    }
    out
}

fn eval_guard_dag(
    ctx: Ctx<'_>,
    dag: &DirectedSccDag,
    init: &[Nat],
    steps: &Nat,
) -> Result<Option<EvalResult>, EvalError> {
    let w = ctx.w;
    let mut is_tgt = vec![false; w];
    ctx.ops.iter().for_each(|o| {
        o.target_slice()
            .iter()
            .for_each(|&t| is_tgt[t as usize] = true)
    });
    let Some((in_u, in_d, cg)) = (1..dag.sccs.len()).find_map(|cut| {
        let (mut in_u, mut in_d) = (vec![false; w], vec![false; w]);
        dag.sccs[..cut]
            .iter()
            .flatten()
            .for_each(|&v| in_u[v] = true);
        dag.sccs[cut..]
            .iter()
            .flatten()
            .for_each(|&v| in_d[v] = true);
        let (mut hu, mut hd, mut cg) = (false, false, Vec::new());
        for op in ctx.ops {
            let (tu, td) = (touches(op, w, &in_u), touches(op, w, &in_d));
            if tu && td {
                return None;
            }
            (hu, hd) = (hu | tu, hd | td);
            if td {
                for &g in op.guard_slice() {
                    let gi = g as usize;
                    if gi < w && in_u[gi] && !cg.contains(&gi) {
                        cg.push(gi);
                    }
                }
            }
        }
        let ok = hu
            && hd
            && !cg.is_empty()
            && cg.len() <= 4
            && cg.iter().all(|&g| {
                !is_tgt[g] || {
                    let md = ctx
                        .ops
                        .iter()
                        .enumerate()
                        .filter(|(_, o)| {
                            touches(o, w, &in_d) && o.guard_slice().contains(&(g as u32))
                        })
                        .map(|(p, _)| p)
                        .max()
                        .unwrap_or(0);
                    ctx.ops
                        .iter()
                        .enumerate()
                        .filter(|(_, o)| o.src_slice().contains(&(g as u32)))
                        .all(|(p, _)| p > md)
                }
            });
        ok.then_some((in_u, in_d, cg))
    }) else {
        return Ok(None);
    };

    let u_raw: Vec<_> = ctx
        .ops
        .iter()
        .copied()
        .filter(|o| touches(o, w, &in_u))
        .collect();
    let d_raw: Vec<_> = ctx
        .ops
        .iter()
        .copied()
        .filter(|o| touches(o, w, &in_d))
        .collect();
    let (mut um, mut dm) = (in_u.clone(), in_d.clone());
    u_raw
        .iter()
        .for_each(|o| o.guard_slice().iter().for_each(|&g| um[g as usize] = true));
    d_raw.iter().for_each(|o| {
        o.guard_slice()
            .iter()
            .filter(|&&g| !in_u[g as usize])
            .for_each(|&g| dm[g as usize] = true)
    });
    let (uv, dv): (Vec<_>, Vec<_>) = (
        (0..w).filter(|&v| um[v]).collect(),
        (0..w).filter(|&v| dm[v]).collect(),
    );
    if uv.len() >= w || dv.len() >= w {
        return Ok(None);
    }
    let u_ops = remap_sub(&u_raw, &uv, w, &vec![false; w], &vec![false; w]);
    let (mut st, mut done, mut rem) = (init.to_vec(), Nat::ZERO, steps.clone());

    for _ in 0..MAX_DAG_PHASES {
        if rem.is_zero() {
            break;
        }
        let u_reach = reachable_from_state(&u_raw, &st);
        if cg.iter().any(|&g| st[g].is_zero() && u_reach[g]) {
            return Ok(None);
        }
        let (mut strip, mut drop_g, mut pos_g) = (vec![false; w], vec![false; w], Vec::new());
        for &g in &cg {
            if st[g].is_zero() {
                drop_g[g] = true;
            } else {
                strip[g] = true;
                pos_g.push(g);
            }
        }
        let (d_ops, ui, di) = (
            remap_sub(&d_raw, &dv, w, &strip, &drop_g),
            pick(&st, &uv),
            pick(&st, &dv),
        );
        let (mut plen, mut all_nev) = (rem.clone(), true);
        for &g in &pos_g {
            let r = ctx.sub(
                &u_ops,
                uv.len(),
                &ui,
                &plen,
                uv.iter().position(|&v| v == g),
            )?;
            if r.terminated {
                all_nev = false;
                plen = plen.min(if !is_tgt[g] {
                    r.steps.sub_u64_checked(1).unwrap_or(Nat::ZERO)
                } else {
                    r.steps
                });
            } else if r.first_zero != StopResult::Never {
                all_nev = false;
            }
        }
        if plen.is_zero() {
            if let Some(r) = ctx.step1(&mut st, &mut done, &mut rem)? {
                return Ok(Some(r));
            }
            continue;
        }
        let sv_u = ctx
            .sv
            .filter(|&s| in_u[s])
            .and_then(|s| uv.iter().position(|&v| v == s));
        let sv_d = ctx
            .sv
            .filter(|&s| in_d[s])
            .and_then(|s| dv.iter().position(|&v| v == s));
        let (ur, dr) = if sv_d.is_some() {
            let d = ctx.sub(&d_ops, dv.len(), &di, &plen, sv_d)?;
            (ctx.sub(&u_ops, uv.len(), &ui, &d.steps, None)?, d)
        } else {
            let u = ctx.sub(&u_ops, uv.len(), &ui, &plen, sv_u)?;
            let d = ctx.sub(&d_ops, dv.len(), &di, &u.steps, None)?;
            (u, d)
        };
        uv.iter()
            .enumerate()
            .filter(|&(_, &g)| in_u[g])
            .for_each(|(i, &g)| st[g] = ur.values[i].clone());
        dv.iter()
            .enumerate()
            .filter(|&(_, &g)| in_d[g])
            .for_each(|(i, &g)| st[g] = dr.values[i].clone());
        check_state_budget(&st, ctx.b)?;
        (done, rem) = (done.add_ref(&ur.steps), rem.sub_checked(&ur.steps).unwrap());
        if ur.terminated || dr.terminated {
            return Ok(Some(stopped_res(st, done)));
        }
        if rem.is_zero() {
            let nev = match ctx.sv {
                Some(s) if in_u[s] => ur.first_zero == StopResult::Never,
                Some(s) if in_d[s] => all_nev && dr.first_zero == StopResult::Never,
                _ => true,
            };
            return Ok(Some(if nev {
                mk_res(st, done, StopResult::Never, false)
            } else {
                ctx.fin(st, done)
            }));
        }
        if let Some(r) = ctx.step1(&mut st, &mut done, &mut rem)? {
            return Ok(Some(r));
        }
    }
    Ok(rem.is_zero().then(|| ctx.fin(st, done)))
}

fn eval_feeder_dag(
    ctx: Ctx<'_>,
    dag: &DirectedSccDag,
    init: &[Nat],
    steps: &Nat,
) -> Result<Option<EvalResult>, EvalError> {
    let (w, uv) = (ctx.w, &dag.sccs[0]);
    let mut in_u = vec![false; w];
    uv.iter().for_each(|&v| in_u[v] = true);
    let in_d: Vec<bool> = (0..w)
        .map(|v| dag.var_scc[v] != usize::MAX && !in_u[v])
        .collect();
    if !ctx
        .ops
        .iter()
        .any(|op| op.is_delta() && touches(op, w, &in_d))
    {
        return Ok(None);
    }
    let dvars: Vec<usize> = (0..w).filter(|&v| !in_u[v]).collect();
    let mut dpos = vec![usize::MAX; w];
    dvars.iter().enumerate().for_each(|(i, &v)| dpos[v] = i);
    let lim = steps.to_usize().map_or(MAX_PREFIX, |t| t.min(MAX_PREFIX));
    let (mut st, mut done, mut rem) = (init.to_vec(), Nat::ZERO, steps.clone());
    let mut prev_u = pick(&st, uv);

    for _ in 1..=lim {
        let prev = st.clone();
        if let Some(r) = ctx.step1(&mut st, &mut done, &mut rem)? {
            return Ok(Some(r));
        }
        if st == prev {
            return Ok(Some(mk_res(
                st,
                done.add_ref(&rem),
                StopResult::Never,
                false,
            )));
        }
        let cur_u = pick(&st, uv);
        if cur_u != prev_u {
            prev_u = cur_u;
            continue;
        }
        return eval_frozen_tail(ctx, &in_u, &dpos, &dvars, &st, &done, &rem, false);
    }
    Ok(None)
}
