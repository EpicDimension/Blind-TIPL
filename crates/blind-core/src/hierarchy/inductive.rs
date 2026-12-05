use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::{CompactOp, RegionIr, RegionItem};

use crate::d0::NatMatrix;
use crate::l0::dynamic::{fit_newton_if_exact, NewtonPoly};
use crate::l0::resources::eval_pure_d0;
use crate::literal::check_state_budget;
use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

/// Multi-level finite-difference inductive accelerator for any `RegionIr` (L1, L2, L3...).
///
/// Treats inner `CALL`s compositionally:
/// - Bounded constant timers (`B <= 8`) are symbolically stepped through the child's IR.
/// - Constant-timer unguarded `PureD0` children apply `M^B` linearly to polynomial states.
/// - Unipotent-order-2 (`M = I + N, N^2 = 0`) unguarded `PureD0` children support polynomial
///   variable timers `B(k)` cleanly (`M^B x = x + B(k) * N * x`).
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
    let mut stalled = 0usize;

    while !rem.is_zero() {
        if stalled > 0 {
            let burst = 16u64.min(rem.to_u64().unwrap_or(16));
            for _ in 0..burst {
                crate::hierarchy::step_region_with_pool(pool, region, &mut state)?;
                check_state_budget(&state, budget)?;
                done = done.add_u64(1);
                rem = rem.sub_u64_checked(1).unwrap();
                if let Some(sv) = stop_variable {
                    if state[sv].is_zero() {
                        return Ok(EvalResult {
                            values: state,
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        });
                    }
                }
            }
            stalled = 0;
            continue;
        }

        if rem.to_u64().is_some_and(|t| t < 8) {
            while !rem.is_zero() {
                crate::hierarchy::step_region_with_pool(pool, region, &mut state)?;
                check_state_budget(&state, budget)?;
                done = done.add_u64(1);
                rem = rem.sub_u64_checked(1).unwrap();
                if let Some(sv) = stop_variable {
                    if state[sv].is_zero() {
                        return Ok(EvalResult {
                            values: state,
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        });
                    }
                }
            }
            break;
        }

        let mut samples = vec![state.clone()];
        let mut jumped = false;

        for deg in 1usize..=4 {
            while samples.len() < deg + 2 && !rem.is_zero() {
                let mut next = samples.last().unwrap().clone();
                crate::hierarchy::step_region_with_pool(pool, region, &mut next)?;
                check_state_budget(&next, budget)?;
                done = done.add_u64(1);
                rem = rem.sub_u64_checked(1).unwrap();
                samples.push(next);
                if let Some(sv) = stop_variable {
                    if samples.last().unwrap()[sv].is_zero() {
                        return Ok(EvalResult {
                            values: samples.pop().unwrap(),
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        });
                    }
                }
            }
            if samples.len() < deg + 2 {
                state = samples.pop().unwrap();
                break;
            }

            if let Some(polys) = fit_newton_if_exact(&samples, width, deg) {
                let m = (samples.len() - 1) as u64;
                let total_cap = rem.add_u64(m);
                if let Some(k_safe) =
                    verify_symbolic_region_pass(pool, region, &polys, &total_cap, 0)
                {
                    let valid_up_to = k_safe.add_u64(1);
                    if valid_up_to > Nat::from_u64(m) {
                        let max_jump = valid_up_to
                            .sub_u64_checked(m)
                            .unwrap()
                            .min_ref(&rem)
                            .clone();
                        let actual_jump = if let Some(sv) = stop_variable {
                            if let Some(hp) = polys[sv].same_sign_horizon(&valid_up_to) {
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
                            } else {
                                max_jump
                            }
                        } else {
                            max_jump
                        };

                        if !actual_jump.is_zero() {
                            let target_k = actual_jump.add_u64(m);
                            let mut next_state = Vec::with_capacity(width);
                            for p in &polys {
                                let nat = p
                                    .eval(&target_k)
                                    .to_nat()
                                    .expect("verified multi-level polynomial state nonnegative");
                                budget.check_value_bits(nat.bit_len())?;
                                next_state.push(nat);
                            }
                            state = next_state;
                            done = done.add_ref(&actual_jump);
                            rem = rem.sub_checked(&actual_jump).unwrap();
                            jumped = true;

                            if let Some(sv) = stop_variable {
                                if state[sv].is_zero() {
                                    return Ok(EvalResult {
                                        values: state,
                                        steps: done.clone(),
                                        first_zero: StopResult::Found(done),
                                        terminated: true,
                                    });
                                }
                            }
                            break;
                        }
                    }
                }
            }
        }

        if !jumped {
            state = samples.pop().unwrap();
            stalled += 1;
        }
    }

    Ok(EvalResult {
        values: state,
        steps: done.clone(),
        first_zero: if stop_variable.is_some() {
            StopResult::UpTo(done)
        } else {
            StopResult::Never
        },
        terminated: false,
    })
}

fn verify_symbolic_region_pass(
    pool: &mut Pool,
    region: &RegionIr,
    polys: &[NewtonPoly],
    cap: &Nat,
    depth: usize,
) -> Option<Nat> {
    if depth > 6 {
        return None;
    }
    let mut cur = polys.to_vec();
    let mut k_safe = cap.clone();
    if !step_symbolic_region_body(pool, region, &mut cur, &mut k_safe, depth) {
        return None;
    }
    for (before, after) in polys.iter().zip(cur.iter()) {
        if &before.shift_one() != after {
            return None;
        }
    }
    Some(k_safe)
}

fn step_symbolic_region_body(
    pool: &mut Pool,
    region: &RegionIr,
    cur: &mut [NewtonPoly],
    k_safe: &mut Nat,
    depth: usize,
) -> bool {
    if depth > 6 {
        return false;
    }
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                if !step_symbolic_ops(ops, cur, k_safe) {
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
                    let gpoly = &cur[gv as usize];
                    if gpoly.c[0].is_negative() {
                        return false;
                    }
                    if let Some(h) = gpoly.same_sign_horizon(k_safe) {
                        *k_safe = k_safe.min_ref(&h).clone();
                    }
                    if gpoly.c[0].is_zero() {
                        continue; // Call never enters on 0..=k_safe!
                    }
                }

                // Check timer on 0..=k_safe:
                let tpoly = cur[*timer as usize].clone();
                if tpoly.c[0].is_negative() {
                    return false;
                }
                if let Some(h) = tpoly.same_sign_horizon(k_safe) {
                    *k_safe = k_safe.min_ref(&h).clone();
                }
                if tpoly.c[0].is_zero() {
                    continue;
                }

                // Case 1: Constant timer B (c_1.. == 0)
                if tpoly.c.iter().skip(1).all(SignedInt::is_zero) {
                    let b_nat = tpoly.c[0].to_nat().unwrap();
                    if let Some(b_u64) = b_nat.to_u64() {
                        if b_u64 <= 8 {
                            // Symbolically execute `b_u64` passes of child!
                            let mut sub_polys: Vec<NewtonPoly> = local_to_parent
                                .iter()
                                .map(|&pv| cur[pv as usize].clone())
                                .collect();
                            for _ in 0..b_u64 {
                                if let Some(gv) = *guard {
                                    let gp = &cur[gv as usize];
                                    // Find local index of guard if present in child:
                                    let guard_poly = local_to_parent
                                        .iter()
                                        .position(|&pv| pv == gv)
                                        .map(|li| &sub_polys[li])
                                        .unwrap_or(gp);
                                    if guard_poly.c[0].is_negative() {
                                        return false;
                                    }
                                    if let Some(h) = guard_poly.same_sign_horizon(k_safe) {
                                        *k_safe = k_safe.min_ref(&h).clone();
                                    }
                                    if guard_poly.c[0].is_zero() {
                                        return false; // Early exit inside bounded loop
                                    }
                                }
                                if !step_symbolic_region_body(
                                    pool,
                                    child,
                                    &mut sub_polys,
                                    k_safe,
                                    depth + 1,
                                ) {
                                    return false;
                                }
                            }
                            for (li, &pv) in local_to_parent.iter().enumerate() {
                                cur[pv as usize] = sub_polys[li].clone();
                            }
                            cur[*timer as usize] = cur[*timer as usize].sub_ref(&tpoly);
                            if let Some(cv) = *counter {
                                cur[cv as usize] = cur[cv as usize].add_ref(&tpoly);
                            }
                            continue;
                        }
                    }

                    // Unguarded PureD0 child with arbitrary constant timer B: apply M^B linearly!
                    if guard.is_none() && !child.has_calls && !child.has_deltas && !child.has_guards
                    {
                        let mat = NatMatrix::from_d0_ops(child.flat_ops().unwrap(), child.width);
                        if let Ok(mpow) = mat.pow(&b_nat, &pool.config().bit_budget) {
                            let sub_in: Vec<NewtonPoly> = local_to_parent
                                .iter()
                                .map(|&pv| cur[pv as usize].clone())
                                .collect();
                            let sub_out = apply_nat_matrix_to_polys(&mpow, &sub_in, deg);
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

                // Case 2: Polynomial timer B(k) with unguarded PureD0 child satisfying (M - I)^2 == 0!
                // Then M^{B(k)} x(k) = x(k) + B(k) * (M - I) * x(k).
                if guard.is_none() && !child.has_calls && !child.has_deltas && !child.has_guards {
                    let mat = NatMatrix::from_d0_ops(child.flat_ops().unwrap(), child.width);
                    if crate::hierarchy::summary::is_unipotent_order_two(&mat) {
                        let sub_in: Vec<NewtonPoly> = local_to_parent
                            .iter()
                            .map(|&pv| cur[pv as usize].clone())
                            .collect();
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

                // If child has a guard or complex dynamic body that depends on outer state,
                // cannot verify symbolically unless we know exact pass count.
                let _ = eval_pure_d0; // keep link visible if needed
                return false;
            }
        }
    }
    true
}

fn step_symbolic_ops(ops: &[CompactOp], cur: &mut [NewtonPoly], k_safe: &mut Nat) -> bool {
    let deg = cur[0].c.len() - 1;
    for op in ops {
        let mut guard_zero = false;
        for &g in op.guard_slice() {
            let v0 = &cur[g as usize].c[0];
            if v0.is_negative() {
                return false;
            }
            if let Some(h) = cur[g as usize].same_sign_horizon(k_safe) {
                *k_safe = k_safe.min_ref(&h).clone();
            }
            if v0.is_zero() {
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
            if let Some(h) = diff.same_sign_horizon(k_safe) {
                *k_safe = k_safe.min_ref(&h).clone();
            }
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
