use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::{CompactOp, RegionIr, RegionItem};

use crate::d0::{MaskKey, NatMatrix, SupportGraph, SupportMatrix};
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
    let width = region.width;
    let mut state = initial.to_vec();
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();
    let mut stall_count = 0usize;
    let mut in_stall_burst = false;
    let mut proven_never_zero = false;

    let write_only: Vec<usize> = region
        .ports
        .write_only
        .iter()
        .map(|&v| v as usize)
        .collect();
    let mut is_write_only = vec![false; width];
    for &wo in &write_only {
        is_write_only[wo] = true;
    }

    while !rem.is_zero() {
        if in_stall_burst {
            let probe_limit = (16usize << stall_count.saturating_sub(1).min(4)).min(256) as u64;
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
            if let Some(res) = step_literal_until(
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
fn step_literal_until(
    pool: &mut Pool,
    region: &RegionIr,
    state: &mut [Nat],
    done: &mut Nat,
    rem: &mut Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    while !rem.is_zero() {
        crate::hierarchy::step_region_with_pool(pool, region, state)?;
        check_state_budget(state, budget)?;
        *done = done.add_u64(1);
        *rem = rem.sub_u64_checked(1).unwrap();
        if let Some(sv) = stop_variable {
            if state[sv].is_zero() {
                return Ok(Some(EvalResult {
                    values: state.to_vec(),
                    steps: done.clone(),
                    first_zero: StopResult::Found(done.clone()),
                    terminated: true,
                }));
            }
        }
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
        crate::hierarchy::step_region_with_pool(pool, region, &mut next)?;
        check_state_budget(&next, budget)?;
        *done = done.add_u64(1);
        *rem = rem.sub_u64_checked(1).unwrap();
        samples.push(next);
        if let Some(sv) = stop_variable {
            if samples.last().unwrap()[sv].is_zero() {
                return Ok(Some(EvalResult {
                    values: samples.pop().unwrap(),
                    steps: done.clone(),
                    first_zero: StopResult::Found(done.clone()),
                    terminated: true,
                }));
            }
        }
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

    let actual_jump = if let Some(sv) = stop_variable {
        let horizon_cap = valid_up_to
            .clone()
            .unwrap_or_else(|| max_laps_rem.add_u64(m));
        match polys[sv].same_sign_horizon(&horizon_cap) {
            None => {
                if valid_up_to.is_none() && all_phases_unbounded_stop {
                    *proven_never_zero = true;
                }
                max_jump
            }
            Some(hp) => {
                let safe_stop_k = hp.add_u64(1);
                if safe_stop_k > Nat::from_u64(m) {
                    safe_stop_k
                        .sub_u64_checked(m)
                        .unwrap()
                        .min_ref(&max_jump)
                        .clone()
                } else {
                    Nat::ZERO
                }
            }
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
        let nat = p
            .eval(&target_k)
            .to_nat()
            .expect("verified multi-level polynomial state nonnegative");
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

    if let Some(sv) = stop_variable {
        if state[sv].is_zero() {
            return Ok(JumpOutcome::Terminated(EvalResult {
                values: state.clone(),
                steps: done.clone(),
                first_zero: StopResult::Found(done.clone()),
                terminated: true,
            }));
        }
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
    let configs: [(usize, usize, usize); 3] = [(1, 1, 6), (2, 0, 7), (2, 1, 8)];
    for (deg, start_idx, needed_len) in configs {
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
        crate::hierarchy::step_region_with_pool(pool, region, state)?;
        check_state_budget(state, budget)?;
        *done = done.add_u64(1);
        *rem = rem.sub_u64_checked(1).unwrap();
        taken += 1;
        lam += 1;

        if let Some(sv) = stop_variable {
            if state[sv].is_zero() {
                return Ok(Some(EvalResult {
                    values: state.to_vec(),
                    steps: done.clone(),
                    first_zero: StopResult::Found(done.clone()),
                    terminated: true,
                }));
            }
        }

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

#[inline]
fn shrink_horizon(k_safe: &mut Option<Nat>, poly: &NewtonPoly, cap: &Nat) {
    let eff_cap = k_safe.as_ref().unwrap_or(cap);
    if let Some(h) = poly.same_sign_horizon(eff_cap) {
        *k_safe = Some(match k_safe.take() {
            Some(cur) => cur.min_ref(&h).clone(),
            None => h,
        });
    }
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

                // Case 1: Constant timer B (c_1.. == 0)
                if tpoly.c.iter().skip(1).all(SignedInt::is_zero) {
                    let b_nat = tpoly.c[0].to_nat().unwrap();
                    if let Some(b_u64) = b_nat.to_u64() {
                        if b_u64 <= 8 {
                            let mut sub_polys: Vec<NewtonPoly> = local_to_parent
                                .iter()
                                .map(|&pv| cur[pv as usize].clone())
                                .collect();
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
                            let done_poly = NewtonPoly {
                                c: {
                                    let mut c = vec![SignedInt::ZERO; deg + 1];
                                    c[0] = SignedInt::from_nat(&Nat::from_u64(completed));
                                    c
                                },
                            };
                            for (li, &pv) in local_to_parent.iter().enumerate() {
                                cur[pv as usize] = sub_polys[li].clone();
                            }
                            cur[*timer as usize] = cur[*timer as usize].sub_ref(&done_poly);
                            if let Some(cv) = *counter {
                                cur[cv as usize] = cur[cv as usize].add_ref(&done_poly);
                            }
                            continue;
                        }
                    }

                    // Unguarded or SupportGraph-verified guarded PureD0 child with constant timer B:
                    if !child.has_calls && !child.has_deltas && !child.has_guards {
                        let mat = NatMatrix::from_d0_ops(child.flat_ops().unwrap(), child.width);
                        let sub_in: Vec<NewtonPoly> = local_to_parent
                            .iter()
                            .map(|&pv| cur[pv as usize].clone())
                            .collect();
                        let executed = if let Some(gl) = guard_local {
                            if sub_in.iter().any(|p| p.c[0].is_negative()) {
                                return false;
                            }
                            let mut start_mask = MaskKey::zeros(child.width);
                            for (li, p) in sub_in.iter().enumerate() {
                                if p.c[0].is_positive() {
                                    start_mask.set(li);
                                }
                            }
                            let mut sgraph =
                                SupportGraph::new(SupportMatrix::from_nat_matrix(&mat));
                            let exec = match sgraph.first_zero(&start_mask, gl) {
                                StopResult::Found(z) if z < b_nat => z,
                                _ => b_nat.clone(),
                            };
                            let full_b = exec == b_nat;
                            for p in &sub_in {
                                if !full_b || p.c[0].is_positive() {
                                    shrink_horizon(k_safe, p, cap);
                                }
                            }
                            exec
                        } else {
                            b_nat.clone()
                        };

                        if let Ok(mpow) = mat.pow(&executed, &pool.config().bit_budget) {
                            let sub_out = apply_nat_matrix_to_polys(&mpow, &sub_in, deg);
                            for (li, &pv) in local_to_parent.iter().enumerate() {
                                cur[pv as usize] = sub_out[li].clone();
                            }
                            let exec_poly = NewtonPoly {
                                c: {
                                    let mut c = vec![SignedInt::ZERO; deg + 1];
                                    c[0] = SignedInt::from_nat(&executed);
                                    c
                                },
                            };
                            cur[*timer as usize] = cur[*timer as usize].sub_ref(&exec_poly);
                            if let Some(cv) = *counter {
                                cur[cv as usize] = cur[cv as usize].add_ref(&exec_poly);
                            }
                            continue;
                        }
                    }
                }

                // Case 2: Polynomial timer B(k) with PureD0 child satisfying (M - I)^2 == 0!
                if !child.has_calls && !child.has_deltas && !child.has_guards {
                    let mat = NatMatrix::from_d0_ops(child.flat_ops().unwrap(), child.width);
                    if crate::hierarchy::summary::is_unipotent_order_two(&mat) {
                        let sub_in: Vec<NewtonPoly> = local_to_parent
                            .iter()
                            .map(|&pv| cur[pv as usize].clone())
                            .collect();
                        let guard_ok = if let Some(gl) = guard_local {
                            if sub_in.iter().any(|p| p.c[0].is_negative()) {
                                false
                            } else {
                                let mut start_mask = MaskKey::zeros(child.width);
                                for (li, p) in sub_in.iter().enumerate() {
                                    if p.c[0].is_positive() {
                                        start_mask.set(li);
                                    }
                                }
                                let mut sgraph =
                                    SupportGraph::new(SupportMatrix::from_nat_matrix(&mat));
                                if matches!(sgraph.first_zero(&start_mask, gl), StopResult::Never) {
                                    for p in &sub_in {
                                        if p.c[0].is_positive() {
                                            shrink_horizon(k_safe, p, cap);
                                        }
                                    }
                                    true
                                } else {
                                    false
                                }
                            }
                        } else {
                            true
                        };
                        if guard_ok {
                            let sub_once = apply_nat_matrix_to_polys(&mat, &sub_in, deg);
                            let mut ok = true;
                            let mut sub_out = Vec::with_capacity(sub_in.len());
                            for (xi, yi) in sub_in.iter().zip(sub_once.iter()) {
                                let delta = yi.sub_ref(xi);
                                if let Some(scaled) = mul_newton_bounded(&tpoly, &delta, deg) {
                                    sub_out.push(xi.add_ref(&scaled));
                                } else {
                                    ok = false;
                                    break;
                                }
                            }
                            if ok {
                                for (li, &pv) in local_to_parent.iter().enumerate() {
                                    cur[pv as usize] = sub_out[li].clone();
                                }
                                cur[*timer as usize] = cur[*timer as usize].sub_ref(&tpoly);
                                if let Some(cv) = *counter {
                                    cur[cv as usize] = cur[cv as usize].add_ref(&tpoly);
                                }
                                continue;
                            }
                        }
                    }
                }

                return false;
            }
        }
    }
    true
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

fn apply_nat_matrix_to_polys(m: &NatMatrix, x: &[NewtonPoly], deg: usize) -> Vec<NewtonPoly> {
    let mut out = vec![NewtonPoly::zero(deg); m.rows];
    for (r, slot) in out.iter_mut().enumerate() {
        for (c, xc) in x.iter().enumerate() {
            let coeff = m.get(r, c);
            if coeff.is_zero() {
                continue;
            }
            let s = SignedInt::from_nat(coeff);
            for i in 0..=deg {
                if !xc.c[i].is_zero() {
                    slot.c[i] = slot.c[i].add_ref(&xc.c[i].mul_ref(&s));
                }
            }
        }
    }
    out
}

/// Multiply two Newton polynomials if their resulting degree fits inside `max_deg`.
fn mul_newton_bounded(a: &NewtonPoly, b: &NewtonPoly, max_deg: usize) -> Option<NewtonPoly> {
    let da = a.c.iter().rposition(|x| !x.is_zero()).unwrap_or(0);
    let db = b.c.iter().rposition(|x| !x.is_zero()).unwrap_or(0);
    if da + db > max_deg {
        return None;
    }
    let mut samples = Vec::with_capacity(max_deg + 1);
    for k in 0..=max_deg as u64 {
        let kn = Nat::from_u64(k);
        samples.push(a.eval(&kn).mul_ref(&b.eval(&kn)));
    }
    let mut c = vec![SignedInt::ZERO; max_deg + 1];
    let mut row = samples;
    c[0] = row[0].clone();
    for slot in c.iter_mut().skip(1) {
        let mut next = Vec::with_capacity(row.len() - 1);
        for i in 0..row.len() - 1 {
            next.push(row[i + 1].sub_ref(&row[i]));
        }
        *slot = next[0].clone();
        row = next;
    }
    Some(NewtonPoly { c })
}
