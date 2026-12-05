pub mod inductive;
pub mod summary;

use blind_bigint::Nat;
use blind_ir::{decompose_region, RegionIr, RegionItem};

use crate::l0::eval_l0_component;
use crate::literal::{check_state_budget, step_ops_nat};
use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

/// Evaluate any `RegionIr` (L0 or arbitrary multi-level hierarchy) using component
/// decomposition, write-only sink isolation, L0 solvers, child summaries, and multi-level induction.
pub fn eval_region_with_pool(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
) -> Result<EvalResult, EvalError> {
    let budget = pool.config().bit_budget;
    if initial.len() != region.width {
        return Err(EvalError::InvalidInput(format!(
            "expected {} inputs, got {}",
            region.width,
            initial.len()
        )));
    }
    if let Some(sv) = stop_variable {
        if sv >= region.width {
            return Err(EvalError::InvalidInput(format!(
                "stop_variable {sv} out of range {}",
                region.width
            )));
        }
    }
    check_state_budget(initial, &budget)?;

    if let Some(sv) = stop_variable {
        if initial[sv].is_zero() {
            return Ok(EvalResult {
                values: initial.to_vec(),
                steps: Nat::ZERO,
                first_zero: StopResult::Found(Nat::ZERO),
                terminated: true,
            });
        }
    }
    if steps.is_zero() {
        return Ok(EvalResult {
            values: initial.to_vec(),
            steps: Nat::ZERO,
            first_zero: if stop_variable.is_some() {
                StopResult::UpTo(Nat::ZERO)
            } else {
                StopResult::Never
            },
            terminated: false,
        });
    }

    // Fast path for flat single-component L0 without decomposition overhead when width <= 4.
    if let Some(ops) = region.flat_ops() {
        if region.width <= 4 {
            return eval_flat_cached(pool, region, ops, initial, steps, stop_variable);
        }
    }

    let decomp = decompose_region(region);
    if decomp.parts.len() <= 1 && decomp.write_only_sinks.is_empty() {
        return eval_single_component(pool, region, initial, steps, stop_variable);
    }

    // Determine effective horizon if `stop_variable` is present.
    let mut actual_steps = steps.clone();
    let mut stop_result = if stop_variable.is_some() {
        StopResult::UpTo(steps.clone())
    } else {
        StopResult::Never
    };
    let mut terminated = false;

    let mut part_results: Vec<Option<EvalResult>> = vec![None; decomp.parts.len()];
    let mut stop_owner: Option<usize> = None;

    if let Some(sv) = stop_variable {
        let sv_u32 = sv as u32;
        if decomp.untouched_vars.contains(&sv_u32) || decomp.write_only_sinks.contains(&sv_u32) {
            // Never consumed or strictly nondecreasing from initial[sv] > 0!
            stop_result = StopResult::Never;
        } else {
            // Find unique owner component of `sv`.
            for (pi, part) in decomp.parts.iter().enumerate() {
                if let Some(local_sv) = part.local_to_parent.iter().position(|&p| p == sv_u32) {
                    stop_owner = Some(pi);
                    let mut sub_in: Vec<Nat> = part
                        .local_to_parent
                        .iter()
                        .map(|&pv| initial[pv as usize].clone())
                        .collect();
                    for &lsink in &part.additive_local_sinks {
                        sub_in[lsink as usize] = Nat::ZERO;
                    }
                    let res =
                        eval_single_component(pool, &part.region, &sub_in, steps, Some(local_sv))?;
                    actual_steps = res.steps.clone();
                    stop_result = res.first_zero.clone();
                    terminated = res.terminated;
                    part_results[pi] = Some(res);
                    break;
                }
            }
        }
    }

    // Evaluate all remaining independent components up to `actual_steps`.
    for (pi, part) in decomp.parts.iter().enumerate() {
        if stop_owner == Some(pi) {
            continue;
        }
        let mut sub_in: Vec<Nat> = part
            .local_to_parent
            .iter()
            .map(|&pv| initial[pv as usize].clone())
            .collect();
        for &lsink in &part.additive_local_sinks {
            sub_in[lsink as usize] = Nat::ZERO;
        }
        let res = eval_single_component(pool, &part.region, &sub_in, &actual_steps, None)?;
        part_results[pi] = Some(res);
    }

    // Merge outputs: start with initial (for untouched vars & write-only sink base balances).
    let mut out = initial.to_vec();
    for (pi, part) in decomp.parts.iter().enumerate() {
        let res = part_results[pi].as_ref().unwrap();
        for (lv, &pv) in part.local_to_parent.iter().enumerate() {
            if part.additive_local_sinks.contains(&(lv as u32)) {
                out[pv as usize].add_assign_owned(&res.values[lv]);
                budget.check_value_bits(out[pv as usize].bit_len())?;
            } else if !decomp.untouched_vars.contains(&pv) {
                out[pv as usize] = res.values[lv].clone();
            }
        }
    }

    Ok(EvalResult {
        values: out,
        steps: actual_steps,
        first_zero: stop_result,
        terminated,
    })
}

fn eval_flat_cached(
    pool: &mut Pool,
    region: &RegionIr,
    ops: &[blind_ir::CompactOp],
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
) -> Result<EvalResult, EvalError> {
    let budget = pool.config().bit_budget;
    if !region.has_deltas && region.has_guards {
        return pool.eval_guard_flow(
            region.ir_hash,
            ops,
            region.width,
            initial,
            steps,
            stop_variable,
        );
    }
    if !region.has_deltas && !region.has_guards {
        return pool.eval_pure_d0_cached(
            region.ir_hash,
            ops,
            region.width,
            initial,
            steps,
            stop_variable,
        );
    }
    eval_l0_component(
        ops,
        region.width,
        initial,
        steps,
        stop_variable,
        &budget,
        pool.config().enable_dynamic_induction,
    )
}

fn eval_single_component(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
) -> Result<EvalResult, EvalError> {
    let budget = pool.config().bit_budget;
    if let Some(ops) = region.flat_ops() {
        return eval_flat_cached(pool, region, ops, initial, steps, stop_variable);
    }
    if pool.config().enable_hierarchy_induction && steps.to_u64().is_none_or(|t| t >= 12) {
        return inductive::eval_region_inductive(
            pool,
            region,
            initial,
            steps,
            stop_variable,
            &budget,
        );
    }

    // For short root horizons (especially T = 1 used by .xd and REPL), execute each root pass
    // via `step_region_with_pool` so inner CALLs still use full D0/L0/inductive acceleration!
    let mut state = initial.to_vec();
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();
    while !rem.is_zero() {
        step_region_with_pool(pool, region, &mut state)?;
        check_state_budget(&state, &budget)?;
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

/// Execute ONE pass of `region` using `Pool` caches & child summaries for nested `CALL`s.
pub fn step_region_with_pool(
    pool: &mut Pool,
    region: &RegionIr,
    state: &mut [Nat],
) -> Result<(), EvalError> {
    let budget = pool.config().bit_budget;
    if let Some(ops) = region.flat_ops() {
        step_ops_nat(ops, state);
        return check_state_budget(state, &budget);
    }

    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                step_ops_nat(ops, state);
                check_state_budget(state, &budget)?;
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                let b = state[*timer as usize].clone();
                if b.is_zero() {
                    continue;
                }
                if let Some(gv) = *guard {
                    if state[gv as usize].is_zero() {
                        continue;
                    }
                }
                let guard_local =
                    guard.and_then(|gv| local_to_parent.iter().position(|&pv| pv == gv));
                let mut sub_in: Vec<Nat> = local_to_parent
                    .iter()
                    .map(|&pv| state[pv as usize].clone())
                    .collect();

                let child_res = eval_region_with_pool(pool, child, &sub_in, &b, guard_local)?;
                let completed = child_res.steps;
                for (li, &pv) in local_to_parent.iter().enumerate() {
                    state[pv as usize] = child_res.values[li].clone();
                }
                state[*timer as usize].sub_assign_ref(&completed);
                if let Some(cv) = *counter {
                    state[cv as usize].add_assign_owned(&completed);
                }
                check_state_budget(state, &budget)?;
                let _ = &mut sub_in;
            }
        }
    }
    Ok(())
}
