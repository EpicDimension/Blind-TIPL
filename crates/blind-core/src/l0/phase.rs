use blind_bigint::{BitBudget, Nat};
use blind_ir::{classify_l0_topology, CompactOp, L0Topology};
use smallvec::SmallVec;

use crate::d0::{GuardFlowPlan, MaskKey};
use crate::l0::dynamic::{fit_newton_if_exact, NewtonPoly};
use crate::l0::resources::{eval_l0_component, eval_pure_d0};
use crate::literal::{check_state_budget, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

const ACTIVE_PROBE_BURST: u64 = 8;
const POLY_COOLDOWN_ITERS: usize = 2;

/// Evaluate a flat L0 component using a collaborative phase-handoff loop:
///
/// 1. Dead-op pruning via monotone positivity reachability from the current state.
/// 2. Pure-D0 delegation whenever zero live deltas remain.
/// 3. Dormant-delta D0 handoff via [`GuardFlowPlan::evaluate_until_predicate`],
///    jumping across arbitrary D0 dormancy until a pass where a delta can fire.
/// 4. Active-delta dispatch: topology-specialized solvers (`ResourceLoop`,
///    `FiniteSupply`, `Nonrenewable`) or bounded active probes with polynomial
///    induction leaps for `GeneralL0`, returning control to D0 whenever deltas
///    become dormant again.
pub fn eval_l0_collaborative(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
) -> Result<EvalResult, EvalError> {
    if initial.len() != width {
        return Err(EvalError::InvalidInput(format!(
            "expected {width} inputs, got {}",
            initial.len()
        )));
    }
    if let Some(sv) = stop_variable {
        if sv >= width {
            return Err(EvalError::InvalidInput(format!(
                "stop_variable {sv} out of range {width}"
            )));
        }
    }
    check_state_budget(initial, budget)?;

    let mut state = initial.to_vec();
    if let Some(sv) = stop_variable {
        if state[sv].is_zero() {
            return Ok(EvalResult {
                values: state,
                steps: Nat::ZERO,
                first_zero: StopResult::Found(Nat::ZERO),
                terminated: true,
            });
        }
    }
    if steps.is_zero() {
        return Ok(EvalResult {
            values: state,
            steps: Nat::ZERO,
            first_zero: if stop_variable.is_some() {
                StopResult::UpTo(Nat::ZERO)
            } else {
                StopResult::Never
            },
            terminated: false,
        });
    }

    let mut done = Nat::ZERO;
    let mut rem = steps.clone();
    let mut current_ops: Vec<CompactOp> = ops.to_vec();
    let mut cached_gf: Option<GuardFlowPlan> = None;
    let mut poly_cooldown: usize = 0;

    while !rem.is_zero() {
        // (a) Dead-op pruning at current `state`.
        if prune_dead_ops(&mut current_ops, &state, width) {
            cached_gf = None;
            poly_cooldown = 0;
        }
        if current_ops.is_empty() {
            // Remaining passes are complete no-ops, and stop_variable (if any) is nonzero.
            return Ok(EvalResult {
                values: state,
                steps: done.add_ref(&rem),
                first_zero: StopResult::Never,
                terminated: false,
            });
        }

        // (b) Pure D0 tail whenever zero deltas remain.
        if !current_ops.iter().any(CompactOp::is_delta) {
            let tail = eval_pure_d0(&current_ops, width, &state, &rem, stop_variable, budget)?;
            return Ok(combine_tail(&done, tail));
        }

        // (c) Dormant-delta D0 handoff: check if ANY delta can fire during the next pass.
        let entry_mask = MaskKey::from_state(&state);
        if !any_delta_can_fire_in_pass(&current_ops, width, &entry_mask) {
            let gf = cached_gf.get_or_insert_with(|| {
                let d0_sub: Vec<CompactOp> = current_ops
                    .iter()
                    .copied()
                    .filter(|op| !op.is_delta())
                    .collect();
                GuardFlowPlan::new(d0_sub, width)
            });

            let pred_res =
                gf.evaluate_until_predicate(&state, &rem, stop_variable, budget, |mask| {
                    any_delta_can_fire_in_pass(&current_ops, width, mask)
                })?;

            if pred_res.eval.terminated || !pred_res.triggered || pred_res.eval.steps == rem {
                return Ok(combine_tail(&done, pred_res.eval));
            }

            done = done.add_ref(&pred_res.eval.steps);
            rem = rem.sub_checked(&pred_res.eval.steps).unwrap();
            state = pred_res.eval.values;
            continue;
        }

        // (d) Active delta phase.
        match classify_l0_topology(&current_ops, width) {
            L0Topology::PureD0 => {
                let tail = eval_pure_d0(&current_ops, width, &state, &rem, stop_variable, budget)?;
                return Ok(combine_tail(&done, tail));
            }
            L0Topology::Nonrenewable
            | L0Topology::FiniteSupply { .. }
            | L0Topology::ResourceLoop { .. } => {
                let tail = eval_l0_component(
                    &current_ops,
                    width,
                    &state,
                    &rem,
                    stop_variable,
                    budget,
                    enable_dynamic,
                )?;
                return Ok(combine_tail(&done, tail));
            }
            L0Topology::GeneralL0 => {
                // Step a bounded active burst, returning immediately to (a)-(c) if deltas go dormant.
                let burst_limit =
                    ACTIVE_PROBE_BURST.min(rem.to_u64().unwrap_or(ACTIVE_PROBE_BURST));
                let mut went_dormant = false;
                for _ in 0..burst_limit {
                    step_ops_nat(&current_ops, &mut state);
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
                    if rem.is_zero() {
                        break;
                    }
                    let m = MaskKey::from_state(&state);
                    if !any_delta_can_fire_in_pass(&current_ops, width, &m) {
                        went_dormant = true;
                        break;
                    }
                }

                if rem.is_zero() || went_dormant {
                    continue;
                }

                if enable_dynamic {
                    if poly_cooldown == 0 {
                        match try_polynomial_leap(
                            &current_ops,
                            width,
                            &mut state,
                            &mut done,
                            &mut rem,
                            stop_variable,
                            budget,
                        )? {
                            LeapOutcome::Terminated(res) => return Ok(res),
                            LeapOutcome::Jumped => {
                                poly_cooldown = 0;
                            }
                            LeapOutcome::NoFit => {
                                poly_cooldown = POLY_COOLDOWN_ITERS;
                            }
                        }
                    } else {
                        poly_cooldown -= 1;
                    }
                }
            }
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

/// Prune permanently dead ops using monotone positivity closure from `state`.
/// Returns `true` if at least one op was removed.
fn prune_dead_ops(ops: &mut Vec<CompactOp>, state: &[Nat], width: usize) -> bool {
    let mut reachable: SmallVec<[bool; 64]> = state.iter().map(|v| !v.is_zero()).collect();
    debug_assert_eq!(reachable.len(), width);

    let mut changed = true;
    while changed {
        changed = false;
        for op in ops.iter() {
            if op_is_reachable(op, &reachable) {
                for &t in op.target_slice() {
                    let ti = t as usize;
                    if !reachable[ti] {
                        reachable[ti] = true;
                        changed = true;
                    }
                }
            }
        }
    }

    let before = ops.len();
    ops.retain(|op| op_is_reachable(op, &reachable));
    ops.len() != before
}

#[inline]
fn op_is_reachable(op: &CompactOp, reachable: &[bool]) -> bool {
    op.guard_slice().iter().all(|&g| reachable[g as usize])
        && op.src_slice().iter().all(|&s| reachable[s as usize])
}

/// Exact intra-pass predicate: returns `true` iff executing `ops` sequentially from any state
/// with positivity `entry_mask` will fire at least one delta instruction during that pass.
///
/// Up to the first delta that fires, every executed op is pure D0, so intermediate positivity
/// at every cut is uniquely determined by `entry_mask`.
fn any_delta_can_fire_in_pass(ops: &[CompactOp], width: usize, entry_mask: &MaskKey) -> bool {
    let mut pos: SmallVec<[bool; 64]> = (0..width).map(|i| entry_mask.test(i)).collect();
    for op in ops {
        let guard_ok = op.guard_slice().iter().all(|&g| pos[g as usize]);
        if op.is_delta() {
            if guard_ok && pos[op.sources[0] as usize] && pos[op.sources[1] as usize] {
                return true;
            }
        } else if guard_ok {
            let s = op.sources[0] as usize;
            let s_pos = pos[s];
            pos[s] = false;
            if s_pos {
                for &t in op.target_slice() {
                    pos[t as usize] = true;
                }
            }
        }
    }
    false
}

#[inline]
fn combine_tail(done: &Nat, mut tail: EvalResult) -> EvalResult {
    tail.steps = done.add_ref(&tail.steps);
    tail.first_zero = match tail.first_zero {
        StopResult::Found(t) => StopResult::Found(done.add_ref(&t)),
        StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(&t)),
        StopResult::Never => StopResult::Never,
    };
    tail
}

enum LeapOutcome {
    Terminated(EvalResult),
    Jumped,
    NoFit,
}

/// Attempt a single exact Newton polynomial leap (degrees 1..=4) for sustained `GeneralL0`.
/// Advances `state`, `done`, and `rem` by any literal samples taken even if no leap fits.
fn try_polynomial_leap(
    ops: &[CompactOp],
    width: usize,
    state: &mut Vec<Nat>,
    done: &mut Nat,
    rem: &mut Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<LeapOutcome, EvalError> {
    let mut samples = vec![state.clone()];

    for deg in 1usize..=4 {
        while samples.len() < deg + 2 && !rem.is_zero() {
            let mut next = samples.last().unwrap().clone();
            step_ops_nat(ops, &mut next);
            check_state_budget(&next, budget)?;
            *done = done.add_u64(1);
            *rem = rem.sub_u64_checked(1).unwrap();
            let is_dormant = !any_delta_can_fire_in_pass(ops, width, &MaskKey::from_state(&next));
            samples.push(next);

            if let Some(sv) = stop_variable {
                if samples.last().unwrap()[sv].is_zero() {
                    return Ok(LeapOutcome::Terminated(EvalResult {
                        values: samples.pop().unwrap(),
                        steps: done.clone(),
                        first_zero: StopResult::Found(done.clone()),
                        terminated: true,
                    }));
                }
            }
            if is_dormant {
                *state = samples.pop().unwrap();
                return Ok(LeapOutcome::NoFit);
            }
        }
        if samples.len() < deg + 2 {
            *state = samples.pop().unwrap();
            return Ok(LeapOutcome::NoFit);
        }

        if let Some(polys) = fit_newton_if_exact(&samples, width, deg) {
            let m = (samples.len() - 1) as u64;
            let total_cap = rem.add_u64(m);
            if let Some(k_safe) = verify_symbolic_l0_pass(ops, &polys, &total_cap) {
                let valid_up_to = k_safe.add_u64(1);
                if valid_up_to > Nat::from_u64(m) {
                    let max_jump = valid_up_to.sub_u64_checked(m).unwrap().min_ref(rem).clone();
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
                        let mut all_valid = true;
                        for p in &polys {
                            let Some(nat) = p.eval(&target_k).to_nat() else {
                                all_valid = false;
                                break;
                            };
                            budget.check_value_bits(nat.bit_len())?;
                            next_state.push(nat);
                        }
                        if all_valid {
                            *state = next_state;
                            *done = done.add_ref(&actual_jump);
                            *rem = rem.sub_checked(&actual_jump).unwrap();
                            if let Some(sv) = stop_variable {
                                if state[sv].is_zero() {
                                    return Ok(LeapOutcome::Terminated(EvalResult {
                                        values: state.clone(),
                                        steps: done.clone(),
                                        first_zero: StopResult::Found(done.clone()),
                                        terminated: true,
                                    }));
                                }
                            }
                            return Ok(LeapOutcome::Jumped);
                        }
                    }
                }
            }
        }
    }

    *state = samples.pop().unwrap();
    Ok(LeapOutcome::NoFit)
}

fn verify_symbolic_l0_pass(ops: &[CompactOp], polys: &[NewtonPoly], cap: &Nat) -> Option<Nat> {
    let mut cur: Vec<NewtonPoly> = polys.to_vec();
    let mut k_safe = cap.clone();

    for op in ops {
        let mut any_guard_always_zero = false;
        for &g in op.guard_slice() {
            let v0 = &cur[g as usize].c[0];
            if v0.is_negative() {
                return None;
            }
            if let Some(h) = cur[g as usize].same_sign_horizon(&k_safe) {
                k_safe = k_safe.min_ref(&h).clone();
            }
            if v0.is_zero() {
                any_guard_always_zero = true;
            }
        }
        if any_guard_always_zero {
            continue;
        }

        if !op.is_delta() {
            let s = op.sources[0] as usize;
            let amt = cur[s].clone();
            cur[s] = NewtonPoly::zero(amt.c.len() - 1);
            for &d in op.target_slice() {
                cur[d as usize] = cur[d as usize].add_ref(&amt);
            }
        } else {
            let s0 = op.sources[0] as usize;
            let s1 = op.sources[1] as usize;
            let diff = cur[s0].sub_ref(&cur[s1]);
            if let Some(h) = diff.same_sign_horizon(&k_safe) {
                k_safe = k_safe.min_ref(&h).clone();
            }
            let min_poly = if diff.c[0].is_negative() || diff.c[0].is_zero() {
                cur[s0].clone()
            } else {
                cur[s1].clone()
            };
            if min_poly.c[0].is_negative() {
                return None;
            }
            if min_poly.c[0].is_positive() {
                if let Some(h) = min_poly.same_sign_horizon(&k_safe) {
                    k_safe = k_safe.min_ref(&h).clone();
                }
            } else if !min_poly.c.iter().skip(1).all(|ci| !ci.is_negative()) {
                return None;
            }
            cur[s0] = cur[s0].sub_ref(&min_poly);
            cur[s1] = cur[s1].sub_ref(&min_poly);
            for &d in op.target_slice() {
                cur[d as usize] = cur[d as usize].add_ref(&min_poly);
            }
        }
    }

    for (before, after) in polys.iter().zip(cur.iter()) {
        if &before.shift_one() != after {
            return None;
        }
    }
    Some(k_safe)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::literal::eval_region_literal;
    use blind_ir::region_from_flat_ops;

    fn check_parity(
        ops: &[CompactOp],
        width: usize,
        initial: &[u64],
        steps: u64,
        stop_var: Option<usize>,
    ) {
        let budget = BitBudget::default();
        let init: Vec<Nat> = initial.iter().map(|&v| Nat::from_u64(v)).collect();
        let region = region_from_flat_ops(ops.to_vec(), width);
        let lit =
            eval_region_literal(&region, &init, &Nat::from_u64(steps), stop_var, &budget).unwrap();
        for enable_dyn in [false, true] {
            let fast = eval_l0_collaborative(
                ops,
                width,
                &init,
                &Nat::from_u64(steps),
                stop_var,
                &budget,
                enable_dyn,
            )
            .unwrap();
            assert_eq!(fast.values, lit.values, "values mismatch dyn={enable_dyn}");
            assert_eq!(fast.steps, lit.steps, "steps mismatch dyn={enable_dyn}");
            assert_eq!(
                fast.terminated, lit.terminated,
                "terminated mismatch dyn={enable_dyn}"
            );
            if lit.terminated {
                assert_eq!(fast.first_zero, lit.first_zero);
            }
        }
    }

    #[test]
    fn dormant_d0_wakes_delta_then_returns_to_d0_cycle() {
        // Phase 1 (D0): x0 <-> x1 swaps until x2 (guard? Let's make a D0 counter x0 -> x1... wait):
        // Use a guarded D0 phase + delta + pure D0 tail:
        //   op0: (0, 1 -> 4) [delta: dormant while x0 == 0 or x1 == 0]
        //   op1: (2 -> 3) [guard 2]
        //   op2: (3 -> 2) [guard 3]
        //   Wait: let's have D0 countdown fill x0 after N steps? Even simpler:
        //   In pass: (3 -> 0) [guard 2] only fires after x2 becomes > 0?
        //   Let's build a 3-state D0 shift chain that wakes up x2 after 3 passes, firing delta (2, 4 -> 5),
        //   which drains x4=10 once (Wait: 2, 4 -> 5 moves min(x2, x4) = 1 into x5!), then x2=0,
        //   leaving a pure D0 cycle (6 -> 7), (7 -> 6)!
        // Shift chain of length 3:
        //   (2 -> 3), (1 -> 2), (0 -> 1) with initial [5, 0, 0, 0, 10, 0, 1, 0]:
        //   Pass 1: x0->x1 => [0, 5, 0, 0, ...]
        //   Pass 2: x1->x2 => [0, 0, 5, 0, ...]
        //   Pass 3: delta (2, 4 -> 5) fires!! x2=5, x4=10 => x2=0, x4=5, x5=5!
        //   Then x0, x1, x2, x3 are all 0 => dead ops pruned => pure D0 cycle (6<->7)!
        let ops = vec![
            CompactOp::from_slices(&[2, 4], &[], &[5]),
            CompactOp::from_slices(&[2], &[], &[3]),
            CompactOp::from_slices(&[1], &[], &[2]),
            CompactOp::from_slices(&[0], &[], &[1]),
            CompactOp::from_slices(&[6], &[], &[8]),
            CompactOp::from_slices(&[7], &[], &[6]),
            CompactOp::from_slices(&[8], &[], &[7]),
        ];
        check_parity(&ops, 9, &[5, 0, 0, 0, 10, 0, 1, 0, 0], 40, None);
        check_parity(&ops, 9, &[5, 0, 0, 0, 10, 0, 1, 0, 0], 40, Some(6));
        check_parity(&ops, 9, &[5, 0, 0, 0, 10, 0, 1, 0, 0], 40, Some(2));

        // Also check huge horizon T = 10_000_000 proves Never on x5 after it becomes positive,
        // or Never on x4 (which stays 5 forever after pass 3)!
        let budget = BitBudget::default();
        let init: Vec<Nat> = [5, 0, 0, 0, 10, 0, 1, 0, 0]
            .iter()
            .map(|&v| Nat::from_u64(v))
            .collect();
        let res = eval_l0_collaborative(
            &ops,
            9,
            &init,
            &Nat::from_u64(10_000_000),
            Some(4),
            &budget,
            true,
        )
        .unwrap();
        assert!(!res.terminated);
        assert_eq!(res.first_zero, StopResult::Never);
        assert_eq!(res.values[4], Nat::from_u64(5));
        assert_eq!(res.values[5], Nat::from_u64(5));
    }

    #[test]
    fn intrapass_d0_wakes_delta_immediately() {
        // (0 -> 1) feeds (1, 2 -> 3) in the SAME pass!
        // At entry x1 == 0, so naive entry-mask delta check would miss pass 1.
        let ops = vec![
            CompactOp::from_slices(&[0], &[], &[1]),
            CompactOp::from_slices(&[1, 2], &[], &[3]),
        ];
        check_parity(&ops, 4, &[5, 0, 12, 0], 5, None);
        check_parity(&ops, 4, &[5, 0, 12, 0], 5, Some(2));
        check_parity(&ops, 4, &[5, 0, 12, 0], 5, Some(0));
    }

    #[test]
    fn general_l0_quadratic_induction_t1e6_and_handoff_to_d0() {
        // GeneralL0: delta (0, 1 -> 5), (5 -> 1) subtracts x1 from x0 while preserving x1;
        // (2 -> 1, 4), (4 -> 2) increments x1 by x2=1;
        // plus an independent D0 cycle (6 -> 7), (7 -> 6) and a delta (0, 6 -> 8)?
        // Keep it clean: GeneralL0 where TWO deltas or a delta with cyclic target appears:
        // Wait: (0, 1 -> 5), (5 -> 1) has `1` as target of D0 `(5 -> 1)` and `(2 -> 1, 4)` (cyclic)!
        // Let's also add a dummy self-feeding delta (6, 7 -> 6, 7) with x6=0, or test GeneralL0 directly:
        // Actually in (0, 1 -> 5), (5 -> 1), `5` is target of delta, and `1` is target of `5 -> 1` so `1` is in a cycle!
        // Wait: `0` is `is_finite` (`0` has no incoming edge), so `classify_l0_topology` returns `ResourceLoop`!
        // To make it `GeneralL0` (neither source in finite closure): feed `0` from a delta or cycle `(0, 1 -> 5), (5 -> 0)`?
        // Better: `(3 -> 0, 6), (6 -> 3)`? No, `(0 -> 0)`? Use `(0, 1 -> 5), (5 -> 1), (2 -> 1, 4), (4 -> 2), (8, 9 -> 8)`
        // where `8` is both a source and target of delta `(8, 9 -> 8)` and `9` is in a cycle `(9 -> 10), (10 -> 9)`!
        //Wait: let's keep `8=0` so `(8, 9 -> 8)` is pruned, OR keep `8=100, 9=1` so `(8, 9 -> 8)` drains `9`?
        // If `8=1_000_000` and `9=1` and `(9 -> 10), (10 -> 9)`... then `9` oscillates `[1, 0, 1, 0]`:
        // Every 2 steps `8` loses `1`, `9` is cyclic!
        // Actually, for pure quadratic induction as `GeneralL0`:
        // `(0, 1 -> 5), (5 -> 1), (2 -> 1, 4), (4 -> 2)` PLUS `(0 -> 6)`? No, `(5 -> 1)` keeps `0` finite.
        // How to make `0` non-finite while preserving quadratic countdown:
        // Add a dead self-loop `(7 -> 0)` with `x7 = 0`? Pruning removes `(7 -> 0)`!
        // Add a live op `(0, 7 -> 0)` with `x7 = 0`? Pruned!
        // Add `(6, 7 -> 6)` with `x6 = 10, x7 = 1`? Wait: if `(6, 7 -> 6)` has `x6` as delta target and `(7 -> 8), (8 -> 7)`?
        // Actually, if `(0, 1 -> 5), (5 -> 1), (2 -> 1, 4), (4 -> 2)` PLUS `(6, 7 -> 6)` with `x6 = 1_000_000_000, x7 = 1`,
        // AND `(7 -> 7)`? Yes! `(7 -> 7)` is a self-loop on `7` (so `7` is NOT finite), and `(6, 7 -> 6)` has `6` as delta target (so `6` is NOT finite)!
        // At every step `x6` stays `1_000_000_000` (since `6` is both source and target, wait: `x6 -= min(x6, x7); x6 += min(x6, x7)` => `x6` unchanged, `x7 = 0` after 1 step! Then `(6, 7 -> 6)` is dead!).
        // To keep it GeneralL0 and live: `(6, 7 -> 6, 7)` (Wait: `min(x6, x7)` subtracted from both and added to both leaves `x6, x7` constant!).
        let ops = vec![
            CompactOp::from_slices(&[0, 1], &[], &[5]),
            CompactOp::from_slices(&[5], &[], &[1]),
            CompactOp::from_slices(&[2], &[], &[1, 4]),
            CompactOp::from_slices(&[4], &[], &[2]),
            CompactOp::from_slices(&[6, 7], &[], &[6, 7]),
        ];
        assert_eq!(classify_l0_topology(&ops, 8), L0Topology::GeneralL0);

        let budget = BitBudget::default();
        let init = vec![
            Nat::from_u64(500_000_500_000),
            Nat::from_u64(1),
            Nat::from_u64(1),
            Nat::ZERO,
            Nat::ZERO,
            Nat::ZERO,
            Nat::from_u64(1),
            Nat::from_u64(1),
        ];
        let res = eval_l0_collaborative(
            &ops,
            8,
            &init,
            &Nat::from_u64(1_000_000),
            None,
            &budget,
            true,
        )
        .unwrap();
        assert_eq!(res.values[0], Nat::ZERO);
        assert_eq!(res.values[1], Nat::from_u64(1_000_001));
    }

    #[test]
    fn active_burst_returns_to_d0_cycle_when_delta_exhausts() {
        // Active GeneralL0 delta drains x0 = 20 in 20 steps, then enters pure D0 cycles forever!
        // Uses strictly distinct variables per op (matching pid-tree-v1 invariants):
        //   (0, 1 -> 2), (2 -> 1), (0 -> 6), (6 -> 0), (1 -> 7), (7 -> 1),
        //   plus D0 cycle (3 -> 5), (4 -> 3), (5 -> 4).
        let ops = vec![
            CompactOp::from_slices(&[0, 1], &[], &[2]),
            CompactOp::from_slices(&[2], &[], &[1]),
            CompactOp::from_slices(&[0], &[], &[6]),
            CompactOp::from_slices(&[6], &[], &[0]),
            CompactOp::from_slices(&[1], &[], &[7]),
            CompactOp::from_slices(&[7], &[], &[1]),
            CompactOp::from_slices(&[3], &[], &[5]),
            CompactOp::from_slices(&[4], &[], &[3]),
            CompactOp::from_slices(&[5], &[], &[4]),
        ];
        assert_eq!(classify_l0_topology(&ops, 8), L0Topology::GeneralL0);

        check_parity(&ops, 8, &[20, 1, 0, 9, 0, 0, 0, 0], 100, None);
        check_parity(&ops, 8, &[20, 1, 0, 9, 0, 0, 0, 0], 100, Some(3));
        check_parity(&ops, 8, &[20, 1, 0, 9, 0, 0, 0, 0], 100, Some(0));

        // At T = 10_000_000, after x0 drains to 0 in 20 steps, dead ops are pruned
        // and pure D0 proves stop_variable=Some(1) is Never zero!
        let budget = BitBudget::default();
        let init = vec![
            Nat::from_u64(20),
            Nat::from_u64(1),
            Nat::ZERO,
            Nat::from_u64(9),
            Nat::ZERO,
            Nat::ZERO,
            Nat::ZERO,
            Nat::ZERO,
        ];
        let res = eval_l0_collaborative(
            &ops,
            8,
            &init,
            &Nat::from_u64(10_000_000),
            Some(1),
            &budget,
            true,
        )
        .unwrap();
        assert!(!res.terminated);
        assert_eq!(res.first_zero, StopResult::Never);
        assert_eq!(res.values[0], Nat::ZERO);
        assert_eq!(res.values[1], Nat::from_u64(1));
    }

    #[test]
    fn dormant_d0_wakes_resource_loop_and_matches_literal() {
        // ResourceLoop (finite source x0 = 50) preceded by a 4-step D0 warmup chain x5 -> x4 -> x3 -> x2 -> x1
        // before delta (0, 1 -> 6), (6 -> 1) fires!
        let ops = vec![
            CompactOp::from_slices(&[0, 1], &[], &[6]),
            CompactOp::from_slices(&[6], &[], &[1]),
            CompactOp::from_slices(&[2], &[], &[1]),
            CompactOp::from_slices(&[3], &[], &[2]),
            CompactOp::from_slices(&[4], &[], &[3]),
            CompactOp::from_slices(&[5], &[], &[4]),
        ];
        assert!(matches!(
            classify_l0_topology(&ops, 7),
            L0Topology::ResourceLoop { .. }
        ));
        check_parity(&ops, 7, &[50, 0, 0, 0, 0, 3, 0], 40, None);
        check_parity(&ops, 7, &[50, 0, 0, 0, 0, 3, 0], 40, Some(0));
    }

    #[test]
    fn dead_op_pruning_to_empty_proves_never() {
        let ops = vec![
            CompactOp::from_slices(&[0, 1], &[], &[2]),
            CompactOp::from_slices(&[2], &[3], &[0]),
        ];
        // x1 == 0 and x3 == 0: both ops are dead from t=0!
        let budget = BitBudget::default();
        let init = vec![Nat::from_u64(5), Nat::ZERO, Nat::ZERO, Nat::ZERO];
        let res = eval_l0_collaborative(
            &ops,
            4,
            &init,
            &Nat::from_u64(1_000_000_000),
            Some(0),
            &budget,
            true,
        )
        .unwrap();
        assert!(!res.terminated);
        assert_eq!(res.steps, Nat::from_u64(1_000_000_000));
        assert_eq!(res.first_zero, StopResult::Never);
        assert_eq!(res.values, init);
    }

    #[test]
    fn l0_corpus_pids_match_literal_oracle() {
        use blind_codec::{decode, Limits};
        use blind_ir::lower_tree;

        let mut pids: Vec<u64> = (1u64..=120).collect();
        pids.extend([1771u64, 1879, 2402, 2420]);

        for pid in pids {
            let tree = decode(&Nat::from_u64(pid), &Limits::l0(), None).unwrap();
            let ir = lower_tree(&tree).unwrap();
            if let Some(ops) = ir.flat_ops() {
                let init: Vec<u64> = (0..ir.width).map(|i| (i as u64) + 2).collect();
                check_parity(ops, ir.width, &init, 35, None);
                check_parity(ops, ir.width, &init, 35, Some(0));
            }
        }
    }
}
