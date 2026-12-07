use std::cell::RefCell;
use std::sync::Arc;

use blind_bigint::{BitBudget, Nat};
use blind_ir::{
    classify_l0_topology, find_synchronized_pair, has_finite_prefix_to_covered,
    prune_coexistence_prefix, prune_dead_at_cut, prune_post_pass1, CompactOp, L0Topology,
};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::l0::cone_algebra::MAX_CORE_VARS;
use crate::l0::cone_unroll::{compile_cone_branch_plan, ConeBranchPlan, ConeLeafKind};
use crate::l0::grading::{compile_grading_plan, KerFaceKind};
use crate::l0::periodic_block::{analyze_core_outer_quotient, is_outer_d0_quotient_covered};
use crate::l0::resources::eval_nat_matrix;
use crate::literal::{check_state_budget, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

const MAX_RO_GUARDS: usize = 5;
const PLAN_CACHE_CAP: usize = 32;
const MAX_GEO_LIT_STEPS: usize = 256;

fn find_readonly_guards(ops: &[CompactOp], width: usize) -> SmallVec<[usize; 8]> {
    let mut mutable = vec![false; width];
    let mut guarded = vec![false; width];
    for op in ops {
        for &v in op.src_slice().iter().chain(op.target_slice()) {
            mutable[v as usize] = true;
        }
        for &g in op.guard_slice() {
            guarded[g as usize] = true;
        }
    }
    let mut out = SmallVec::new();
    for v in 0..width {
        if guarded[v] && !mutable[v] {
            out.push(v);
        }
    }
    out
}

fn apply_ro_guard_mask(ops: &[CompactOp], ro_guards: &[usize], mask: u32) -> Vec<CompactOp> {
    let mut out = Vec::with_capacity(ops.len());
    'op_loop: for &op in ops {
        let mut kept: SmallVec<[u32; 4]> = SmallVec::new();
        for &g in op.guard_slice() {
            if let Some(idx) = ro_guards.iter().position(|&r| r == g as usize) {
                if (mask >> idx) & 1 == 0 {
                    continue 'op_loop;
                }
            } else {
                kept.push(g);
            }
        }
        out.push(CompactOp::from_slices(
            op.src_slice(),
            &kept,
            op.target_slice(),
        ));
    }
    out
}

fn is_already_covered_l0(ops: &[CompactOp], width: usize) -> bool {
    if ops.is_empty() || !ops.iter().any(CompactOp::is_delta) {
        return true;
    }
    if !matches!(classify_l0_topology(ops, width), L0Topology::GeneralL0) {
        return true;
    }
    if find_synchronized_pair(ops, width).is_some() || has_finite_prefix_to_covered(ops, width) {
        return true;
    }
    if let Some(tail) = prune_post_pass1(ops, width) {
        if !matches!(classify_l0_topology(&tail, width), L0Topology::GeneralL0)
            || find_synchronized_pair(&tail, width).is_some()
        {
            return true;
        }
    }
    if let Some((_, tail)) = prune_coexistence_prefix(ops, width) {
        if !matches!(classify_l0_topology(&tail, width), L0Topology::GeneralL0)
            || find_synchronized_pair(&tail, width).is_some()
            || has_finite_prefix_to_covered(&tail, width)
        {
            return true;
        }
    }
    if let Some(gp) = compile_grading_plan(ops, width) {
        if !matches!(gp.final_kind, KerFaceKind::ReducedDelta) {
            return true;
        }
    }
    is_outer_d0_quotient_covered(ops, width)
}

fn is_cone_closed_rec(
    ops: &[CompactOp],
    width: usize,
    ro_budget: usize,
    allow_grading: bool,
    depth: usize,
) -> bool {
    if depth > 4 {
        return false;
    }
    let pruned = prune_dead_at_cut(ops, width);
    if is_already_covered_l0(&pruned, width) {
        return true;
    }
    let ro_guards = find_readonly_guards(&pruned, width);
    if !ro_guards.is_empty() {
        if ro_guards.len() > ro_budget {
            return false;
        }
        let next_budget = ro_budget - ro_guards.len();
        for mask in 0..(1u32 << ro_guards.len()) {
            let branch = apply_ro_guard_mask(&pruned, &ro_guards, mask);
            if !is_cone_closed_rec(&branch, width, next_budget, allow_grading, depth + 1) {
                return false;
            }
        }
        return true;
    }
    if let Some(tail) = prune_post_pass1(&pruned, width) {
        if tail.len() < pruned.len()
            && is_cone_closed_rec(&tail, width, ro_budget, allow_grading, depth + 1)
        {
            return true;
        }
    }
    if let Some((_, tail)) = prune_coexistence_prefix(&pruned, width) {
        if tail.len() < pruned.len()
            && is_cone_closed_rec(&tail, width, ro_budget, allow_grading, depth + 1)
        {
            return true;
        }
    }
    let quot = analyze_core_outer_quotient(&pruned, width);
    if quot.disjoint_components.len() >= 2
        && quot.disjoint_components.iter().all(|c| {
            is_cone_closed_rec(
                &c.ops,
                c.orig_vars.len(),
                ro_budget,
                allow_grading,
                depth + 1,
            )
        })
    {
        return true;
    }
    if compile_cone_branch_plan(&pruned, width).is_some() {
        return true;
    }
    if allow_grading {
        if let Some(gp) = compile_grading_plan(&pruned, width) {
            if gp.final_ker_ops.len() < pruned.len()
                && is_cone_closed_rec(&gp.final_ker_ops, width, ro_budget, false, depth + 1)
            {
                return true;
            }
        }
    }
    false
}

/// Static exact certifier: returns `true` iff `ops` is closed under read-only guard cofactoring
/// (`<= 5` guards), post-pass1/grading peel, and `1..=3`-pass piecewise-affine cone unrolling.
#[must_use]
pub fn is_cone_closed_l0(ops: &[CompactOp], width: usize) -> bool {
    if ops.is_empty() || width == 0 {
        return true;
    }
    is_cone_closed_rec(ops, width, MAX_RO_GUARDS, true, 0)
}

type PlanCacheMap = FxHashMap<(usize, Vec<CompactOp>), Option<Arc<ConeBranchPlan>>>;

thread_local! {
    static CONE_PLAN_CACHE: RefCell<PlanCacheMap> = RefCell::new(FxHashMap::default());
}

fn get_or_compile_plan(ops: &[CompactOp], width: usize) -> Option<Arc<ConeBranchPlan>> {
    CONE_PLAN_CACHE.with(|cell| {
        let mut map = cell.borrow_mut();
        let key = (width, ops.to_vec());
        if let Some(cached) = map.get(&key) {
            return cached.clone();
        }
        let plan = compile_cone_branch_plan(ops, width).map(Arc::new);
        if map.len() >= PLAN_CACHE_CAP {
            map.clear();
        }
        map.insert(key, plan.clone());
        plan
    })
}

fn step_literal_n(
    ops: &[CompactOp],
    state: &mut [Nat],
    done: &mut Nat,
    rem: &mut Nat,
    n: usize,
    sv: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    for _ in 0..n {
        if rem.is_zero() {
            break;
        }
        step_ops_nat(ops, state);
        check_state_budget(state, budget)?;
        *done = done.add_u64(1);
        *rem = rem.sub_u64_checked(1).unwrap();
        if sv.is_some_and(|s| state[s].is_zero()) {
            return Ok(Some(EvalResult {
                values: state.to_vec(),
                steps: done.clone(),
                first_zero: StopResult::Found(done.clone()),
                terminated: true,
            }));
        }
    }
    Ok(None)
}

fn finish_at_zero_rem(state: Vec<Nat>, done: Nat, sv: Option<usize>, never: bool) -> EvalResult {
    let fz = if sv.is_none() || never {
        StopResult::Never
    } else {
        StopResult::UpTo(done.clone())
    };
    EvalResult {
        values: state,
        steps: done,
        first_zero: fz,
        terminated: false,
    }
}

fn combine_done(done: &Nat, mut tail: EvalResult) -> EvalResult {
    tail.steps = done.add_ref(&tail.steps);
    tail.first_zero = match tail.first_zero {
        StopResult::Found(t) => StopResult::Found(done.add_ref(&t)),
        StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(&t)),
        StopResult::Never => StopResult::Never,
    };
    tail
}

fn core_matches_masked(core_vars: &[usize], a: &[Nat], b: &[Nat], latched_mask: u8) -> bool {
    core_vars.iter().enumerate().all(|(ci, &v)| {
        if (latched_mask >> ci) & 1 != 0 {
            !b[v].is_zero() && a[v] >= b[v]
        } else {
            a[v] == b[v]
        }
    })
}

fn add_linear_accumulators(
    core_vars: &[usize],
    sink_vars: &[usize],
    latched_mask: u8,
    state: &mut [Nat],
    snap: &[Nat],
    mult: &Nat,
    budget: &BitBudget,
) -> Result<(), EvalError> {
    for &s in sink_vars {
        let delta = state[s].sub_checked(&snap[s]).unwrap();
        if !delta.is_zero() {
            state[s] = state[s].add_ref(&mult.mul_ref(&delta));
            budget.check_value_bits(state[s].bit_len())?;
        }
    }
    for (ci, &v) in core_vars.iter().enumerate() {
        if (latched_mask >> ci) & 1 != 0 {
            let delta = state[v].sub_checked(&snap[v]).unwrap();
            if !delta.is_zero() {
                state[v] = state[v].add_ref(&mult.mul_ref(&delta));
                budget.check_value_bits(state[v].bit_len())?;
            }
        }
    }
    Ok(())
}

/// Evaluate a flat L0 component using symbolic piecewise-affine cone unrolling if certified.
/// Assumes `initial[sv] > 0` (when `sv.is_some()`) and `steps > 0`.
pub fn try_eval_cone_unroll(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    if ops.is_empty() || width == 0 || steps.is_zero() {
        return Ok(None);
    }
    let mut eff_ops = ops.to_vec();
    loop {
        let ro = find_readonly_guards(&eff_ops, width);
        if ro.is_empty() || ro.len() > 32 {
            break;
        }
        let mut mask = 0u32;
        for (i, &g) in ro.iter().enumerate() {
            if !initial[g].is_zero() {
                mask |= 1 << i;
            }
        }
        eff_ops = prune_dead_at_cut(&apply_ro_guard_mask(&eff_ops, &ro, mask), width);
    }
    if eff_ops.is_empty() {
        return Ok(Some(EvalResult {
            values: initial.to_vec(),
            steps: steps.clone(),
            first_zero: StopResult::Never,
            terminated: false,
        }));
    }
    let Some(plan) = get_or_compile_plan(&eff_ops, width) else {
        return Ok(None);
    };
    let core_x: SmallVec<[Nat; MAX_CORE_VARS]> =
        plan.core_vars.iter().map(|&v| initial[v].clone()).collect();
    let Some(leaf) = plan.leaves.iter().find(|l| l.cone.matches_nat(&core_x)) else {
        return Ok(None);
    };

    eval_leaf_kind(
        &eff_ops,
        &plan,
        &leaf.kind,
        initial,
        steps,
        stop_variable,
        budget,
    )
}

fn eval_leaf_kind(
    eff_ops: &[CompactOp],
    plan: &ConeBranchPlan,
    kind: &ConeLeafKind,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    let mut state = initial.to_vec();
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();

    match kind {
        ConeLeafKind::Idempotent {
            transient,
            latched_mask,
        } => {
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                *transient,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            if rem.is_zero() {
                return Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)));
            }
            let snap = state.clone();
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                1,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            if !core_matches_masked(&plan.core_vars, &state, &snap, *latched_mask) {
                return Ok(None);
            }
            if !rem.is_zero() {
                add_linear_accumulators(
                    &plan.core_vars,
                    &plan.sink_vars,
                    *latched_mask,
                    &mut state,
                    &snap,
                    &rem,
                    budget,
                )?;
                done = done.add_ref(&rem);
            }
            Ok(Some(finish_at_zero_rem(state, done, stop_variable, true)))
        }

        ConeLeafKind::Periodic {
            transient,
            period,
            latched_mask,
        } => {
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                *transient,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            if rem.is_zero() {
                return Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)));
            }
            let snap = state.clone();
            let p = *period;
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                p,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            let full = core_matches_masked(&plan.core_vars, &state, &snap, *latched_mask);
            if rem.is_zero() {
                return Ok(Some(finish_at_zero_rem(state, done, stop_variable, full)));
            }
            if !full {
                return Ok(None);
            }
            let (q, r) = rem.div_rem_u64(p as u64);
            if !q.is_zero() {
                add_linear_accumulators(
                    &plan.core_vars,
                    &plan.sink_vars,
                    *latched_mask,
                    &mut state,
                    &snap,
                    &q,
                    budget,
                )?;
                done = done.add_ref(&q.mul_ref(&Nat::from_u64(p as u64)));
                rem = Nat::from_u64(r);
            }
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                r as usize,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            Ok(Some(finish_at_zero_rem(state, done, stop_variable, true)))
        }

        ConeLeafKind::LinearMatrix {
            transient,
            stride,
            matrix,
        } => {
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                *transient,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            if rem.is_zero() {
                return Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)));
            }
            if *stride == 1 {
                let tail = eval_nat_matrix(matrix, &state, &rem, stop_variable, budget)?;
                return Ok(Some(combine_done(&done, tail)));
            }
            let (q, r) = rem.div_rem_u64(2);
            if let Some(sv) = stop_variable {
                let even_res = eval_nat_matrix(matrix, &state, &q, Some(sv), budget)?;
                let mut odd_start = state.clone();
                step_ops_nat(eff_ops, &mut odd_start);
                check_state_budget(&odd_start, budget)?;
                if odd_start[sv].is_zero() {
                    let s = done.add_u64(1);
                    return Ok(Some(EvalResult {
                        values: odd_start,
                        steps: s.clone(),
                        first_zero: StopResult::Found(s),
                        terminated: true,
                    }));
                }
                let odd_q = if r == 1 {
                    q.clone()
                } else {
                    q.sub_u64_checked(1).unwrap_or(Nat::ZERO)
                };
                let odd_res = eval_nat_matrix(matrix, &odd_start, &odd_q, Some(sv), budget)?;
                let best_stop: Option<Nat> = match (&even_res.first_zero, &odd_res.first_zero) {
                    (StopResult::Found(te), StopResult::Found(to)) => {
                        let se = te.mul_ref(&Nat::from_u64(2));
                        let so = to.mul_ref(&Nat::from_u64(2)).add_u64(1);
                        Some(se.min_ref(&so).clone())
                    }
                    (StopResult::Found(te), _) => Some(te.mul_ref(&Nat::from_u64(2))),
                    (_, StopResult::Found(to)) => Some(to.mul_ref(&Nat::from_u64(2)).add_u64(1)),
                    _ => None,
                };
                if let Some(hit) = best_stop {
                    if hit <= rem {
                        let (hq, hr) = hit.div_rem_u64(2);
                        let mut st = eval_nat_matrix(matrix, &state, &hq, None, budget)?.values;
                        if hr == 1 {
                            step_ops_nat(eff_ops, &mut st);
                            check_state_budget(&st, budget)?;
                        }
                        let total = done.add_ref(&hit);
                        return Ok(Some(EvalResult {
                            values: st,
                            steps: total.clone(),
                            first_zero: StopResult::Found(total),
                            terminated: true,
                        }));
                    }
                }
                let both_never = matches!(even_res.first_zero, StopResult::Never)
                    && matches!(odd_res.first_zero, StopResult::Never);
                state = even_res.values;
                done = done.add_ref(&q.mul_ref(&Nat::from_u64(2)));
                rem = Nat::from_u64(r);
                if let Some(res) = step_literal_n(
                    eff_ops,
                    &mut state,
                    &mut done,
                    &mut rem,
                    r as usize,
                    Some(sv),
                    budget,
                )? {
                    return Ok(Some(res));
                }
                return Ok(Some(finish_at_zero_rem(state, done, Some(sv), both_never)));
            }
            let even_res = eval_nat_matrix(matrix, &state, &q, None, budget)?;
            state = even_res.values;
            done = done.add_ref(&q.mul_ref(&Nat::from_u64(2)));
            if r == 1 {
                step_ops_nat(eff_ops, &mut state);
                check_state_budget(&state, budget)?;
                done = done.add_u64(1);
            }
            Ok(Some(finish_at_zero_rem(state, done, None, true)))
        }

        ConeLeafKind::EuclideanReflect {
            transient,
            c_local,
            latched_mask,
            modulus,
            alpha,
            acc_vars,
            acc_high_u,
            acc_high_v,
        } => {
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                *transient,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            if rem.is_zero() {
                return Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)));
            }
            let cur_core: SmallVec<[Nat; MAX_CORE_VARS]> =
                plan.core_vars.iter().map(|&v| state[v].clone()).collect();
            let Some(a_val) = modulus.eval_nat_nonneg(&cur_core) else {
                return Ok(None);
            };
            let step_size = a_val.mul_ref(&Nat::from_u64(*alpha));
            let c_global = plan.core_vars[*c_local];

            if !step_size.is_zero() && state[c_global] >= step_size {
                let c_val = state[c_global].clone();
                let (q_full, r_val) = c_val.div_rem(&step_size);
                let q = q_full.min_ref(&rem).clone();
                if !q.is_zero() {
                    let tri = if acc_high_v.iter().any(|&v| v > 0) {
                        let qm1 = q.sub_u64_checked(1).unwrap();
                        let (half, _) = q.mul_ref(&qm1).div_rem_u64(2);
                        Some(half.mul_ref(&step_size))
                    } else {
                        None
                    };
                    for (ai, &av) in acc_vars.iter().enumerate() {
                        let Some(u_val) = acc_high_u[ai].eval_nat_nonneg(&cur_core) else {
                            return Ok(None);
                        };
                        let mut add = q.mul_ref(&u_val);
                        if acc_high_v[ai] > 0 {
                            let lin = q
                                .mul_ref(&c_val)
                                .sub_checked(tri.as_ref().unwrap())
                                .unwrap();
                            add = add.add_ref(&lin.mul_ref(&Nat::from_u128(acc_high_v[ai])));
                        }
                        if !add.is_zero() {
                            state[av] = state[av].add_ref(&add);
                            budget.check_value_bits(state[av].bit_len())?;
                        }
                    }
                    state[c_global] = if q == q_full {
                        r_val
                    } else {
                        c_val.sub_checked(&q.mul_ref(&step_size)).unwrap()
                    };
                    done = done.add_ref(&q);
                    rem = rem.sub_checked(&q).unwrap();
                    if stop_variable == Some(c_global) && state[c_global].is_zero() {
                        return Ok(Some(EvalResult {
                            values: state,
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        }));
                    }
                }
            }
            if rem.is_zero() {
                return Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)));
            }
            let snap0 = state.clone();
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                1,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            let p_found = if core_matches_masked(&plan.core_vars, &state, &snap0, *latched_mask) {
                Some(1usize)
            } else if !rem.is_zero() {
                if let Some(res) = step_literal_n(
                    eff_ops,
                    &mut state,
                    &mut done,
                    &mut rem,
                    1,
                    stop_variable,
                    budget,
                )? {
                    return Ok(Some(res));
                }
                core_matches_masked(&plan.core_vars, &state, &snap0, *latched_mask).then_some(2)
            } else {
                None
            };
            let Some(p) = p_found else {
                return if rem.is_zero() {
                    Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)))
                } else {
                    Ok(None)
                };
            };
            if !rem.is_zero() {
                let (q, r) = rem.div_rem_u64(p as u64);
                if !q.is_zero() {
                    add_linear_accumulators(
                        &plan.core_vars,
                        &plan.sink_vars,
                        *latched_mask,
                        &mut state,
                        &snap0,
                        &q,
                        budget,
                    )?;
                    done = done.add_ref(&q.mul_ref(&Nat::from_u64(p as u64)));
                    rem = Nat::from_u64(r);
                }
                if let Some(res) = step_literal_n(
                    eff_ops,
                    &mut state,
                    &mut done,
                    &mut rem,
                    r as usize,
                    stop_variable,
                    budget,
                )? {
                    return Ok(Some(res));
                }
            }
            Ok(Some(finish_at_zero_rem(state, done, stop_variable, true)))
        }

        ConeLeafKind::TransientMatrix(tp) => {
            let (
                transient,
                trans_cone,
                exit_ineq,
                exit_strict,
                dec_expr,
                lin_core_delta,
                lin_sink_u,
                lin_sink_du,
                geometric,
                exits,
            ) = (
                &tp.transient,
                &tp.trans_cone,
                &tp.exit_ineq,
                &tp.exit_strict,
                &tp.dec_expr,
                &tp.lin_core_delta,
                &tp.lin_sink_u,
                &tp.lin_sink_du,
                &tp.geometric,
                &tp.exits,
            );
            if let Some(res) = step_literal_n(
                eff_ops,
                &mut state,
                &mut done,
                &mut rem,
                *transient,
                stop_variable,
                budget,
            )? {
                return Ok(Some(res));
            }
            if rem.is_zero() {
                return Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)));
            }
            let cur_core: SmallVec<[Nat; MAX_CORE_VARS]> =
                plan.core_vars.iter().map(|&v| state[v].clone()).collect();
            let in_cone = (trans_cone.zero_mask & trans_cone.pos_mask) == 0
                && trans_cone.matches_nat(&cur_core);
            if in_cone {
                let (_, g_val) = exit_ineq.eval_nat_sign(&cur_core);
                let Some(h_val) = dec_expr.eval_nat_nonneg(&cur_core) else {
                    return Ok(None);
                };
                if h_val.is_zero() {
                    let snap = state.clone();
                    if let Some(res) = step_literal_n(
                        eff_ops,
                        &mut state,
                        &mut done,
                        &mut rem,
                        1,
                        stop_variable,
                        budget,
                    )? {
                        return Ok(Some(res));
                    }
                    if plan.core_vars.iter().all(|&v| state[v] == snap[v]) {
                        if !rem.is_zero() {
                            add_linear_accumulators(
                                &plan.core_vars,
                                &plan.sink_vars,
                                0,
                                &mut state,
                                &snap,
                                &rem,
                                budget,
                            )?;
                            done = done.add_ref(&rem);
                        }
                        return Ok(Some(finish_at_zero_rem(state, done, stop_variable, true)));
                    }
                    return Ok(None);
                }
                if !*geometric {
                    let q_exit = if *exit_strict {
                        let (q0, _) = g_val.sub_u64_checked(1).unwrap().div_rem(&h_val);
                        q0.add_u64(1)
                    } else {
                        let (q0, _) = g_val.div_rem(&h_val);
                        q0.add_u64(1)
                    };
                    let mut q = q_exit.min_ref(&rem).clone();
                    let mut stopped = false;
                    if let Some(sv) = stop_variable {
                        if let Some(ci) = plan.core_vars.iter().position(|&v| v == sv) {
                            let (sd, mag) = lin_core_delta[ci].eval_nat_sign(&cur_core);
                            if sd < 0 && !mag.is_zero() {
                                let (zq, zr) = cur_core[ci].div_rem(&mag);
                                if zr.is_zero() && !zq.is_zero() && zq <= q {
                                    q = zq;
                                    stopped = true;
                                }
                            }
                        }
                    }
                    for (ci, &gv) in plan.core_vars.iter().enumerate() {
                        let (sd, mag) = lin_core_delta[ci].eval_nat_sign(&cur_core);
                        if sd > 0 {
                            state[gv] = cur_core[ci].add_ref(&q.mul_ref(&mag));
                        } else if sd < 0 {
                            let Some(v) = cur_core[ci].sub_checked(&q.mul_ref(&mag)) else {
                                return Ok(None);
                            };
                            state[gv] = v;
                        }
                        budget.check_value_bits(state[gv].bit_len())?;
                    }
                    let q_tri = {
                        let qm1 = q.sub_u64_checked(1).unwrap();
                        q.mul_ref(&qm1).div_rem_u64(2).0
                    };
                    for (si, &sv) in plan.sink_vars.iter().enumerate() {
                        let Some(u0) = lin_sink_u[si].eval_nat_nonneg(&cur_core) else {
                            return Ok(None);
                        };
                        let (sdu, du_mag) = lin_sink_du[si].eval_nat_sign(&cur_core);
                        let base = q.mul_ref(&u0);
                        let total_add = if sdu > 0 {
                            base.add_ref(&q_tri.mul_ref(&du_mag))
                        } else if sdu < 0 {
                            let Some(v) = base.sub_checked(&q_tri.mul_ref(&du_mag)) else {
                                return Ok(None);
                            };
                            v
                        } else {
                            base
                        };
                        if !total_add.is_zero() {
                            state[sv] = state[sv].add_ref(&total_add);
                            budget.check_value_bits(state[sv].bit_len())?;
                        }
                    }
                    done = done.add_ref(&q);
                    rem = rem.sub_checked(&q).unwrap();
                    if stopped {
                        return Ok(Some(EvalResult {
                            values: state,
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        }));
                    }
                } else {
                    let mut stepped = 0usize;
                    while !rem.is_zero() && stepped < MAX_GEO_LIT_STEPS {
                        let c: SmallVec<[Nat; MAX_CORE_VARS]> =
                            plan.core_vars.iter().map(|&v| state[v].clone()).collect();
                        if !trans_cone.matches_nat(&c) {
                            break;
                        }
                        if let Some(res) = step_literal_n(
                            eff_ops,
                            &mut state,
                            &mut done,
                            &mut rem,
                            1,
                            stop_variable,
                            budget,
                        )? {
                            return Ok(Some(res));
                        }
                        stepped += 1;
                    }
                    if rem.is_zero() {
                        return Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)));
                    }
                    let c: SmallVec<[Nat; MAX_CORE_VARS]> =
                        plan.core_vars.iter().map(|&v| state[v].clone()).collect();
                    if trans_cone.matches_nat(&c) {
                        return Ok(None);
                    }
                }
            }
            if rem.is_zero() {
                return Ok(Some(finish_at_zero_rem(state, done, stop_variable, false)));
            }
            let exit_core: SmallVec<[Nat; MAX_CORE_VARS]> =
                plan.core_vars.iter().map(|&v| state[v].clone()).collect();
            let Some(exit_leaf) = exits.iter().find(|e| e.cone.matches_nat(&exit_core)) else {
                return Ok(None);
            };
            if let Some(tail) = eval_leaf_kind(
                eff_ops,
                plan,
                &exit_leaf.kind,
                &state,
                &rem,
                stop_variable,
                budget,
            )? {
                return Ok(Some(combine_done(&done, tail)));
            }
            Ok(None)
        }
    }
}
