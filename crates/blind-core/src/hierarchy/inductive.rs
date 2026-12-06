#[path = "feedback.rs"]
pub mod feedback;
#[path = "lower.rs"]
pub mod lower;

use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::{CompactOp, RegionIr, RegionItem};
use rustc_hash::FxHashMap;

use crate::d0::{MaskKey, NatMatrix};
use crate::hierarchy::summary::{
    apply_nat_matrix_to_polys, eval_pure_d0_child_poly_timer, eval_pure_d0_child_power,
    shrink_horizon,
};
use crate::l0::dynamic::{fit_newton_if_exact, NewtonPoly};
use crate::literal::check_state_budget;
use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

/// Multi-level finite-difference inductive & periodic-cycle accelerator for any `RegionIr`.
///
/// Supports:
/// - Stride-1 (deg 1..=4) and Period-2 (deg 1..=2) symbolic polynomial induction.
/// - Sound `valid_forever` tracking for `StopResult::Never` proofs.
/// - Guarded & unguarded `PureD0` children via `SupportGraph` + `M^B` / unipotent-order-2.
/// - Bounded-core Brent cycle detection with linear scaling for `write_only` observer vars.
pub fn eval_region_inductive(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<EvalResult, EvalError> {
    eval_region_inductive_inner(pool, region, initial, steps, stop_variable, budget)
}

pub(crate) fn eval_region_inductive_inner(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<EvalResult, EvalError> {
    let (width, mut state, mut done, mut rem) =
        (region.width, initial.to_vec(), Nat::ZERO, steps.clone());
    let (mut stall_count, mut in_stall_burst, mut proven_never_zero) = (0usize, false, false);
    let write_only: Vec<_> = region
        .ports
        .write_only
        .iter()
        .map(|&v| v as usize)
        .collect();
    let mut is_write_only = vec![false; width];
    write_only.iter().for_each(|&wo| is_write_only[wo] = true);

    while !rem.is_zero() {
        if in_stall_burst {
            let probe_limit = match stall_count {
                1 => 1,
                2 => 4,
                _ => (16usize << (stall_count - 3).min(4)).min(256),
            } as u64;
            if let Some(res) = run_brent_core_probe(
                pool,
                region,
                &mut state,
                &mut done,
                &mut rem,
                stop_variable,
                budget,
                probe_limit,
                &write_only,
                &is_write_only,
            )? {
                return Ok(res);
            }
            in_stall_burst = false;
            continue;
        }
        if rem.to_u64().is_some_and(|t| t < 8) {
            while !rem.is_zero() {
                if let Some(res) = step_one_checked(
                    pool,
                    region,
                    &mut state,
                    &mut done,
                    &mut rem,
                    stop_variable,
                    budget,
                )? {
                    return Ok(res);
                }
            }
            break;
        }

        let mut samples = vec![state.clone()];
        let mut jumped = false;

        // Stride-1 polynomial induction (degrees 1..=4).
        for deg in 1usize..=4 {
            if let Some(res) = extend_samples(
                pool,
                region,
                &mut samples,
                deg + 2,
                &mut done,
                &mut rem,
                stop_variable,
                budget,
            )? {
                return Ok(res);
            }
            if samples.len() < deg + 2 {
                break;
            }
            if let Some(polys) = fit_newton_if_exact(&samples, width, deg) {
                let m = (samples.len() - 1) as u64;
                let total_cap = rem.add_u64(m);
                if let Some(opt_k_safe) =
                    verify_symbolic_region_pass(pool, region, &polys, &total_cap)
                {
                    match try_apply_poly_jump(
                        &polys,
                        m,
                        1,
                        opt_k_safe,
                        true,
                        &mut state,
                        &mut done,
                        &mut rem,
                        stop_variable,
                        budget,
                        &mut proven_never_zero,
                    )? {
                        JumpOutcome::Terminated(term) => return Ok(term),
                        JumpOutcome::Jumped => {
                            jumped = true;
                            break;
                        }
                        JumpOutcome::NoJump => {}
                    }
                }
            }
        }

        // Stride-2 (period-2) polynomial induction (degrees 1..=2).
        if !jumped && !rem.is_zero() {
            if let Some(res) = try_period2_induction(
                pool,
                region,
                &mut samples,
                &mut state,
                &mut done,
                &mut rem,
                stop_variable,
                budget,
                &mut jumped,
                &mut proven_never_zero,
            )? {
                return Ok(res);
            }
        }

        if jumped {
            stall_count = 0;
        } else {
            state = samples.pop().unwrap();
            if !rem.is_zero() {
                let sv = stop_variable;
                if stall_count == 0 {
                    if let Some(mut res) =
                        lower::try_eval_lowered(pool, region, &state, &rem, sv, budget)?
                    {
                        res.steps = done.add_ref(&res.steps);
                        if let StopResult::Found(t) | StopResult::UpTo(t) = &mut res.first_zero {
                            *t = done.add_ref(t);
                        }
                        return Ok(res);
                    }
                }
                if let Some((res, done_all)) =
                    feedback::step(pool, region, &mut state, &mut done, &mut rem, sv, budget)?
                {
                    if done_all {
                        return Ok(res);
                    }
                    stall_count = 0;
                    continue;
                }
                stall_count += 1;
                in_stall_burst = true;
            }
        }
    }

    Ok(EvalResult {
        values: state,
        steps: done.clone(),
        first_zero: if stop_variable.is_some() && !proven_never_zero {
            StopResult::UpTo(done)
        } else {
            StopResult::Never
        },
        terminated: false,
    })
}

enum JumpOutcome {
    NoJump,
    Jumped,
    Terminated(EvalResult),
}

#[allow(clippy::too_many_arguments)]
fn step_one_checked(
    pool: &mut Pool,
    region: &RegionIr,
    state: &mut [Nat],
    done: &mut Nat,
    rem: &mut Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    crate::hierarchy::step_region_with_pool(pool, region, state)?;
    check_state_budget(state, budget)?;
    *done = done.add_u64(1);
    *rem = rem.sub_u64_checked(1).unwrap();
    if stop_variable.is_some_and(|sv| state[sv].is_zero()) {
        return Ok(Some(EvalResult {
            values: state.to_vec(),
            steps: done.clone(),
            first_zero: StopResult::Found(done.clone()),
            terminated: true,
        }));
    }
    Ok(None)
}

#[allow(clippy::too_many_arguments)]
fn extend_samples(
    pool: &mut Pool,
    region: &RegionIr,
    samples: &mut Vec<Vec<Nat>>,
    target_len: usize,
    done: &mut Nat,
    rem: &mut Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    while samples.len() < target_len && !rem.is_zero() {
        let mut next = samples.last().unwrap().clone();
        if let Some(res) =
            step_one_checked(pool, region, &mut next, done, rem, stop_variable, budget)?
        {
            return Ok(Some(res));
        }
        samples.push(next);
    }
    Ok(None)
}

#[allow(clippy::too_many_arguments)]
fn try_apply_poly_jump(
    polys: &[NewtonPoly],
    m: u64,
    stride: u64,
    opt_k_safe: Option<Nat>,
    all_phases_unbounded_stop: bool,
    state: &mut Vec<Nat>,
    done: &mut Nat,
    rem: &mut Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    proven_never_zero: &mut bool,
) -> Result<JumpOutcome, EvalError> {
    let max_laps_rem = if stride == 1 {
        rem.clone()
    } else {
        rem.div_rem_u64(stride).0
    };
    if max_laps_rem.is_zero() {
        return Ok(JumpOutcome::NoJump);
    }

    let valid_up_to = opt_k_safe.as_ref().map(|k| k.add_u64(1));
    let max_jump = match &valid_up_to {
        None => max_laps_rem.clone(),
        Some(vut) => {
            if vut <= &Nat::from_u64(m) {
                return Ok(JumpOutcome::NoJump);
            }
            vut.sub_u64_checked(m)
                .unwrap()
                .min_ref(&max_laps_rem)
                .clone()
        }
    };

    let horizon_cap = valid_up_to
        .clone()
        .unwrap_or_else(|| max_laps_rem.add_u64(m));
    let actual_jump = if let Some(sv) = stop_variable {
        match polys[sv].same_sign_horizon(&horizon_cap) {
            None => {
                if valid_up_to.is_none() && all_phases_unbounded_stop {
                    *proven_never_zero = true;
                }
                max_jump
            }
            Some(hp) => hp
                .add_u64(1)
                .sub_u64_checked(m)
                .map_or(Nat::ZERO, |d| d.min_ref(&max_jump).clone()),
        }
    } else {
        max_jump
    };

    if actual_jump.is_zero() {
        return Ok(JumpOutcome::NoJump);
    }

    let target_k = actual_jump.add_u64(m);
    let mut next_state = Vec::with_capacity(polys.len());
    for p in polys {
        let nat = p.eval(&target_k).to_nat().expect("nonneg poly");
        budget.check_value_bits(nat.bit_len())?;
        next_state.push(nat);
    }
    let step_delta = if stride == 1 {
        actual_jump
    } else {
        actual_jump.mul_ref(&Nat::from_u64(stride))
    };
    *state = next_state;
    *done = done.add_ref(&step_delta);
    *rem = rem.sub_checked(&step_delta).unwrap();
    if stop_variable.is_some_and(|sv| state[sv].is_zero()) {
        return Ok(JumpOutcome::Terminated(EvalResult {
            values: state.clone(),
            steps: done.clone(),
            first_zero: StopResult::Found(done.clone()),
            terminated: true,
        }));
    }
    Ok(JumpOutcome::Jumped)
}

#[allow(clippy::too_many_arguments)]
fn try_period2_induction(
    pool: &mut Pool,
    region: &RegionIr,
    samples: &mut Vec<Vec<Nat>>,
    state: &mut Vec<Nat>,
    done: &mut Nat,
    rem: &mut Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    jumped: &mut bool,
    proven_never_zero: &mut bool,
) -> Result<Option<EvalResult>, EvalError> {
    let width = region.width;
    // Try deg=1 on [1, 3, 5], then deg=2 on [0, 2, 4, 6] and [1, 3, 5, 7].
    for (deg, start_idx, needed_len) in [(1usize, 1usize, 6usize), (2, 0, 7), (2, 1, 8)] {
        if let Some(res) = extend_samples(
            pool,
            region,
            samples,
            needed_len,
            done,
            rem,
            stop_variable,
            budget,
        )? {
            return Ok(Some(res));
        }
        if samples.len() < needed_len {
            break;
        }
        let sub_samples: Vec<Vec<Nat>> = (0..(deg + 2))
            .map(|k| samples[start_idx + 2 * k].clone())
            .collect();
        if let Some(polys) = fit_newton_if_exact(&sub_samples, width, deg) {
            let m_laps = (deg + 1) as u64;
            let cap_laps = rem.div_rem_u64(2).0.add_u64(m_laps);
            if let Some((opt_k_safe, odd_unbounded)) =
                verify_symbolic_region_stride2(pool, region, &polys, &cap_laps, stop_variable)
            {
                match try_apply_poly_jump(
                    &polys,
                    m_laps,
                    2,
                    opt_k_safe,
                    odd_unbounded,
                    state,
                    done,
                    rem,
                    stop_variable,
                    budget,
                    proven_never_zero,
                )? {
                    JumpOutcome::Terminated(term) => return Ok(Some(term)),
                    JumpOutcome::Jumped => {
                        *jumped = true;
                        return Ok(None);
                    }
                    JumpOutcome::NoJump => {}
                }
            }
        }
    }
    Ok(None)
}

#[allow(clippy::too_many_arguments)]
fn run_brent_core_probe(
    pool: &mut Pool,
    region: &RegionIr,
    state: &mut [Nat],
    done: &mut Nat,
    rem: &mut Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    probe_limit: u64,
    write_only: &[usize],
    is_write_only: &[bool],
) -> Result<Option<EvalResult>, EvalError> {
    let mut power = 1u64;
    let mut lam = 0u64;
    let mut tortoise = state.to_vec();
    let mut taken = 0u64;

    while taken < probe_limit && !rem.is_zero() {
        if let Some(res) = step_one_checked(pool, region, state, done, rem, stop_variable, budget)?
        {
            return Ok(Some(res));
        }
        taken += 1;
        lam += 1;

        if cores_equal(state, &tortoise, is_write_only) {
            if !rem.is_zero() {
                let (laps, tail) = rem.div_rem_u64(lam);
                if !laps.is_zero() {
                    for &wo in write_only {
                        let delta = state[wo]
                            .sub_checked(&tortoise[wo])
                            .expect("write_only observer must be nondecreasing");
                        if !delta.is_zero() {
                            let add = delta.checked_mul_budget(&laps, budget)?;
                            state[wo].add_assign_owned(&add);
                            budget.check_value_bits(state[wo].bit_len())?;
                        }
                    }
                    let jumped = laps.mul_ref(&Nat::from_u64(lam));
                    *done = done.add_ref(&jumped);
                    *rem = Nat::from_u64(tail);
                }
                while !rem.is_zero() {
                    crate::hierarchy::step_region_with_pool(pool, region, state)?;
                    check_state_budget(state, budget)?;
                    *done = done.add_u64(1);
                    *rem = rem.sub_u64_checked(1).unwrap();
                }
            }
            return Ok(Some(EvalResult {
                values: state.to_vec(),
                steps: done.clone(),
                first_zero: StopResult::Never,
                terminated: false,
            }));
        }

        if lam == power {
            tortoise = state.to_vec();
            power = power.saturating_mul(2);
            lam = 0;
        }
    }
    Ok(None)
}

#[inline]
fn cores_equal(a: &[Nat], b: &[Nat], is_write_only: &[bool]) -> bool {
    for ((va, vb), &wo) in a.iter().zip(b.iter()).zip(is_write_only.iter()) {
        if !wo && va != vb {
            return false;
        }
    }
    true
}

/// Returns `None` if verification fails, `Some(None)` if valid for ALL `k >= 0`,
/// or `Some(Some(k_safe))` if valid for `k in 0..=k_safe`.
fn verify_symbolic_region_pass(
    pool: &mut Pool,
    region: &RegionIr,
    polys: &[NewtonPoly],
    cap: &Nat,
) -> Option<Option<Nat>> {
    let mut cur = polys.to_vec();
    let mut k_safe: Option<Nat> = None;
    if !step_symbolic_region_body(pool, region, &mut cur, &mut k_safe, cap, 0) {
        return None;
    }
    for (before, after) in polys.iter().zip(cur.iter()) {
        if &before.shift_one() != after {
            return None;
        }
    }
    Some(k_safe)
}

/// Verify 2 composed symbolic passes (`polys(k) -> odd(k) -> polys(k+1)`).
/// Returns `Some((opt_k_safe, odd_stop_unbounded))`.
fn verify_symbolic_region_stride2(
    pool: &mut Pool,
    region: &RegionIr,
    polys: &[NewtonPoly],
    cap_laps: &Nat,
    stop_variable: Option<usize>,
) -> Option<(Option<Nat>, bool)> {
    let mut cur = polys.to_vec();
    let mut k_safe: Option<Nat> = None;
    if !step_symbolic_region_body(pool, region, &mut cur, &mut k_safe, cap_laps, 0) {
        return None;
    }
    let mut odd_unbounded = true;
    if let Some(sv) = stop_variable {
        let odd_sv = cur[sv].clone();
        if !odd_sv.c[0].is_positive() {
            return None;
        }
        let eff_cap = k_safe.as_ref().unwrap_or(cap_laps);
        if let Some(h) = odd_sv.same_sign_horizon(eff_cap) {
            odd_unbounded = false;
            k_safe = Some(match k_safe.take() {
                Some(c) => c.min_ref(&h).clone(),
                None => h,
            });
        }
    }
    if !step_symbolic_region_body(pool, region, &mut cur, &mut k_safe, cap_laps, 0) {
        return None;
    }
    for (before, after) in polys.iter().zip(cur.iter()) {
        if &before.shift_one() != after {
            return None;
        }
    }
    Some((k_safe, odd_unbounded))
}

fn step_symbolic_region_body(
    pool: &mut Pool,
    region: &RegionIr,
    cur: &mut [NewtonPoly],
    k_safe: &mut Option<Nat>,
    cap: &Nat,
    depth: usize,
) -> bool {
    if depth > 6 {
        return false;
    }
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                if !step_symbolic_ops(ops, cur, k_safe, cap) {
                    return false;
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                let deg = cur[0].c.len() - 1;
                // Check guard before call:
                if let Some(gv) = *guard {
                    let gpoly = cur[gv as usize].clone();
                    if gpoly.c[0].is_negative() {
                        return false;
                    }
                    shrink_horizon(k_safe, &gpoly, cap);
                    if gpoly.c[0].is_zero() {
                        continue; // Call never enters on 0..=k_safe!
                    }
                }

                // Check timer on 0..=k_safe:
                let tpoly = cur[*timer as usize].clone();
                if tpoly.c[0].is_negative() {
                    return false;
                }
                shrink_horizon(k_safe, &tpoly, cap);
                if tpoly.c[0].is_zero() {
                    continue;
                }

                let guard_local =
                    guard.and_then(|gv| local_to_parent.iter().position(|&pv| pv == gv));
                let apply_child_result =
                    |cur: &mut [NewtonPoly], sub_out: &[NewtonPoly], done_poly: &NewtonPoly| {
                        for (li, &pv) in local_to_parent.iter().enumerate() {
                            cur[pv as usize] = sub_out[li].clone();
                        }
                        cur[*timer as usize] = cur[*timer as usize].sub_ref(done_poly);
                        if let Some(cv) = *counter {
                            cur[cv as usize] = cur[cv as usize].add_ref(done_poly);
                        }
                    };
                let const_poly = |v: &Nat| NewtonPoly {
                    c: {
                        let mut c = vec![SignedInt::ZERO; deg + 1];
                        c[0] = SignedInt::from_nat(v);
                        c
                    },
                };

                let sub_in: Vec<NewtonPoly> = local_to_parent
                    .iter()
                    .map(|&pv| cur[pv as usize].clone())
                    .collect();

                // Case 1: Constant timer B (c_1.. == 0)
                if tpoly.c.iter().skip(1).all(SignedInt::is_zero) {
                    let b_nat = tpoly.c[0].to_nat().unwrap();
                    if !child.has_deltas {
                        let res = match (child.has_calls, child.has_guards) {
                            (false, false) => eval_pure_d0_child_power(
                                pool,
                                child,
                                &sub_in,
                                &b_nat,
                                guard_local,
                                k_safe,
                                cap,
                                deg,
                            ),
                            (false, true) => eval_guarded_d0_const_timer(
                                pool,
                                child,
                                &sub_in,
                                &b_nat,
                                guard_local,
                                k_safe,
                                cap,
                                deg,
                            ),
                            (true, false) => crate::hierarchy::eval_pure_d0_tree_const_timer(
                                pool,
                                child,
                                &sub_in,
                                &b_nat,
                                guard_local,
                                k_safe,
                                cap,
                                deg,
                            ),
                            (true, true) => None,
                        };
                        if let Some((sub_out, executed)) = res {
                            apply_child_result(cur, &sub_out, &const_poly(&executed));
                            continue;
                        }
                    }

                    let max_lit = if !child.has_calls && !child.has_deltas && child.has_guards {
                        16
                    } else {
                        8
                    };
                    if let Some(b_u64) = b_nat.to_u64().filter(|&v| v <= max_lit) {
                        let mut sub_polys = sub_in;
                        let mut completed = b_u64;
                        for pass_idx in 0..b_u64 {
                            if let Some(gl) = guard_local {
                                let gp = sub_polys[gl].clone();
                                if gp.c[0].is_negative() {
                                    return false;
                                }
                                shrink_horizon(k_safe, &gp, cap);
                                if gp.c[0].is_zero() {
                                    completed = pass_idx;
                                    break;
                                }
                            }
                            if !step_symbolic_region_body(
                                pool,
                                child,
                                &mut sub_polys,
                                k_safe,
                                cap,
                                depth + 1,
                            ) {
                                return false;
                            }
                        }
                        apply_child_result(cur, &sub_polys, &const_poly(&Nat::from_u64(completed)));
                        continue;
                    }
                }

                // Case 2: Polynomial timer B(k) with unipotent (order <= 3) PureD0 child.
                if !child.has_calls && !child.has_deltas && !child.has_guards {
                    if let Some(sub_out) = eval_pure_d0_child_poly_timer(
                        pool,
                        child,
                        &sub_in,
                        &tpoly,
                        guard_local,
                        k_safe,
                        cap,
                        deg,
                    ) {
                        apply_child_result(cur, &sub_out, &tpoly);
                        continue;
                    }
                }

                // Case 3: Flat delta child (e.g. guarded Nonrenewable PID 526/528/570).
                if let Some(ops) = child.flat_ops().filter(|_| child.has_deltas) {
                    if let Some((sub_out, done_poly)) = step_flat_delta_call_symbolic(
                        ops,
                        &sub_in,
                        guard_local,
                        &tpoly,
                        k_safe,
                        cap,
                    ) {
                        apply_child_result(cur, &sub_out, &done_poly);
                        continue;
                    }
                }

                return false;
            }
        }
    }
    true
}

fn check_polys_nonneg(polys: &[NewtonPoly], k_safe: &mut Option<Nat>, cap: &Nat) -> bool {
    for p in polys {
        if p.c[0].is_negative() {
            return false;
        }
        if !p.c[1..].iter().all(SignedInt::is_zero) {
            shrink_horizon(k_safe, p, cap);
        }
    }
    true
}

fn step_flat_delta_call_symbolic(
    ops: &[CompactOp],
    sub_in: &[NewtonPoly],
    guard_local: Option<usize>,
    tpoly: &NewtonPoly,
    k_safe: &mut Option<Nat>,
    cap: &Nat,
) -> Option<(Vec<NewtonPoly>, NewtonPoly)> {
    let deg = sub_in[0].c.len() - 1;
    let mut sub_1 = sub_in.to_vec();
    if !check_polys_nonneg(&sub_1, k_safe, cap) || !step_symbolic_ops(ops, &mut sub_1, k_safe, cap)
    {
        return None;
    }
    if let Some(gl) = guard_local {
        if sub_1[gl].c[0].is_negative() {
            return None;
        }
        shrink_horizon(k_safe, &sub_1[gl], cap);
        if sub_1[gl].c[0].is_zero() {
            let mut one = NewtonPoly::zero(deg);
            one.c[0] = SignedInt::ONE;
            return Some((sub_1, one));
        }
    }
    if tpoly.c[0] == SignedInt::ONE && tpoly.c[1..].iter().all(SignedInt::is_zero) {
        return Some((sub_1, tpoly.clone()));
    }
    let mut sub_2 = sub_1.clone();
    if check_polys_nonneg(&sub_1, k_safe, cap)
        && step_symbolic_ops(ops, &mut sub_2, k_safe, cap)
        && sub_2 == sub_1
    {
        return Some((sub_1, tpoly.clone()));
    }
    None
}

fn step_symbolic_ops(
    ops: &[CompactOp],
    cur: &mut [NewtonPoly],
    k_safe: &mut Option<Nat>,
    cap: &Nat,
) -> bool {
    let deg = cur[0].c.len() - 1;
    for op in ops {
        let mut guard_zero = false;
        for &g in op.guard_slice() {
            let gpoly = cur[g as usize].clone();
            if gpoly.c[0].is_negative() {
                return false;
            }
            shrink_horizon(k_safe, &gpoly, cap);
            if gpoly.c[0].is_zero() {
                guard_zero = true;
            }
        }
        if guard_zero {
            continue;
        }
        if !op.is_delta() {
            let s = op.sources[0] as usize;
            let amt = cur[s].clone();
            cur[s] = NewtonPoly::zero(deg);
            for &d in op.target_slice() {
                cur[d as usize] = cur[d as usize].add_ref(&amt);
            }
        } else {
            let s0 = op.sources[0] as usize;
            let s1 = op.sources[1] as usize;
            let diff = cur[s0].sub_ref(&cur[s1]);
            shrink_horizon(k_safe, &diff, cap);
            let min_poly = if !diff.c[0].is_positive() {
                cur[s0].clone()
            } else {
                cur[s1].clone()
            };
            cur[s0] = cur[s0].sub_ref(&min_poly);
            cur[s1] = cur[s1].sub_ref(&min_poly);
            for &d in op.target_slice() {
                cur[d as usize] = cur[d as usize].add_ref(&min_poly);
            }
        }
    }
    true
}

fn guard_relevant_mask(ops: &[CompactOp], width: usize, guard_local: Option<usize>) -> MaskKey {
    let mut rel = vec![false; width];
    if let Some(gl) = guard_local {
        rel[gl] = true;
    }
    for op in ops {
        for &g in op.guard_slice() {
            rel[g as usize] = true;
        }
    }
    while ops.iter().rev().fold(false, |mut ch, op| {
        if op.target_slice().iter().any(|&t| rel[t as usize]) {
            for &s in op.src_slice().iter().chain(op.guard_slice()) {
                if !core::mem::replace(&mut rel[s as usize], true) {
                    ch = true;
                }
            }
        }
        ch
    }) {}
    let mut mask = MaskKey::zeros(width);
    for (i, &r) in rel.iter().enumerate() {
        if r {
            mask.set(i);
        }
    }
    mask
}

fn compile_guard_face_and_next(
    ops: &[CompactOp],
    width: usize,
    mask: &MaskKey,
    relevant_mask: &MaskKey,
) -> (MaskKey, NatMatrix) {
    let mut pos: Vec<bool> = (0..width).map(|i| mask.test(i)).collect();
    let mut active_ops = Vec::with_capacity(ops.len());
    for op in ops {
        if op.guard_slice().iter().all(|&g| pos[g as usize]) {
            let s = op.sources[0] as usize;
            if core::mem::replace(&mut pos[s], false) {
                for &d in op.target_slice() {
                    pos[d as usize] = true;
                }
            }
            active_ops.push(*op);
        }
    }
    let mat = NatMatrix::from_d0_ops(&active_ops, width);
    let mut next = MaskKey::zeros(width);
    for r in 0..width {
        if relevant_mask.test(r) && (0..width).any(|c| mask.test(c) && !mat.get(r, c).is_zero()) {
            next.set(r);
        }
    }
    (next, mat)
}

#[allow(clippy::too_many_arguments)]
fn eval_guarded_d0_const_timer(
    pool: &Pool,
    child: &RegionIr,
    sub_in: &[NewtonPoly],
    b_nat: &Nat,
    guard_local: Option<usize>,
    k_safe: &mut Option<Nat>,
    cap: &Nat,
    deg: usize,
) -> Option<(Vec<NewtonPoly>, Nat)> {
    let ops = child.flat_ops()?;
    let width = child.width;
    if sub_in.iter().any(|p| p.c[0].is_negative()) {
        return None;
    }
    let relevant_mask = guard_relevant_mask(ops, width, guard_local);
    let mut cur_mask = MaskKey::zeros(width);
    for (li, p) in sub_in.iter().enumerate() {
        if relevant_mask.test(li) {
            shrink_horizon(k_safe, p, cap);
            if p.c[0].is_positive() {
                cur_mask.set(li);
            }
        }
    }

    let budget = &pool.config().bit_budget;
    let mut visited: FxHashMap<MaskKey, usize> = FxHashMap::default();
    let mut history: Vec<NatMatrix> = Vec::new();
    let mut rem = b_nat.clone();
    let mut executed = Nat::ZERO;

    while !rem.is_zero() {
        if guard_local.is_some_and(|gl| !cur_mask.test(gl)) {
            break;
        }
        if let Some(&cyc_start) = visited.get(&cur_mask) {
            let cyc_len = history.len() - cyc_start;
            let mut acc = NatMatrix::identity(width);
            for m in &history[..cyc_start] {
                acc = m.mul_mat(&acc, budget).ok()?;
            }
            let mut cyc_mat = history[cyc_start].clone();
            for m in &history[cyc_start + 1..] {
                cyc_mat = m.mul_mat(&cyc_mat, budget).ok()?;
            }
            let (laps, tail) = rem.div_rem_u64(cyc_len as u64);
            if !laps.is_zero() {
                acc = cyc_mat
                    .pow(&laps, budget)
                    .ok()?
                    .mul_mat(&acc, budget)
                    .ok()?;
            }
            for m in &history[cyc_start..cyc_start + tail as usize] {
                acc = m.mul_mat(&acc, budget).ok()?;
            }
            return Some((apply_nat_matrix_to_polys(&acc, sub_in, deg), b_nat.clone()));
        }
        if visited.len() >= 64 {
            return None;
        }
        visited.insert(cur_mask.clone(), history.len());
        let (next_mask, face_mat) =
            compile_guard_face_and_next(ops, width, &cur_mask, &relevant_mask);
        history.push(face_mat);
        cur_mask = next_mask;
        executed = executed.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();
    }

    let mut acc = NatMatrix::identity(width);
    for m in &history {
        acc = m.mul_mat(&acc, budget).ok()?;
    }
    Some((apply_nat_matrix_to_polys(&acc, sub_in, deg), executed))
}
