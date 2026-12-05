pub mod inductive;
pub mod lift;
pub mod summary;

use blind_bigint::{BitBudget, Nat};
use blind_codec::{Node, Row};
use blind_ir::{
    decompose_region, lower_tree, region_from_flat_ops, CompactOp, RegionDecomposition, RegionIr,
    RegionItem,
};
use smallvec::SmallVec;

use crate::hierarchy::lift::{collect_item_vars, compute_written_vars, has_no_duplicates};
use crate::l0::eval_l0_collaborative;
use crate::literal::{check_state_budget, step_ops_nat, try_step_ops_u64};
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

    // Fast path for flat single-component L0 without decomposition overhead when width <= 4
    // or on short horizons (steps <= 8).
    if let Some(ops) = region.flat_ops() {
        if region.width <= 4 || steps.to_u64().is_some_and(|t| t <= 8) {
            return eval_flat_cached(pool, region, ops, initial, steps, stop_variable);
        }
    }
    // Fast path for T = 1 root evaluation without stop_variable (common .xd program call):
    // skip Union-Find decomposition and run one pooled pass directly.
    if region.has_calls && stop_variable.is_none() && steps.is_one() {
        let mut state = initial.to_vec();
        step_region_with_pool(pool, region, &mut state)?;
        return Ok(EvalResult {
            values: state,
            steps: Nat::ONE,
            first_zero: StopResult::Never,
            terminated: false,
        });
    }

    if region.flat_ops().is_some_and(|ops| ops.len() <= 2) {
        let decomp = decompose_region(region);
        if decomp.parts.len() <= 1 && decomp.write_only_sinks.is_empty() {
            return eval_single_component(pool, region, initial, steps, stop_variable);
        }
        return eval_decomposed(pool, &decomp, initial, steps, stop_variable, &budget);
    }

    let Some(decomp) = pool.get_or_decompose(region) else {
        return eval_single_component(pool, region, initial, steps, stop_variable);
    };
    eval_decomposed(pool, &decomp, initial, steps, stop_variable, &budget)
}

fn eval_decomposed(
    pool: &mut Pool,
    decomp: &RegionDecomposition,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<EvalResult, EvalError> {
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
                    if actual_steps.is_zero() {
                        return Ok(EvalResult {
                            values: initial.to_vec(),
                            steps: Nat::ZERO,
                            first_zero: StopResult::Found(Nat::ZERO),
                            terminated: true,
                        });
                    }
                    part_results[pi] = Some(res);
                    break;
                }
            }
        }
    }

    // Evaluate all remaining independent components up to `actual_steps`.
    let mut sub_in: SmallVec<[Nat; 16]> = SmallVec::new();
    for (pi, part) in decomp.parts.iter().enumerate() {
        if stop_owner == Some(pi) {
            continue;
        }
        sub_in.clear();
        sub_in.extend(
            part.local_to_parent
                .iter()
                .map(|&pv| initial[pv as usize].clone()),
        );
        for &lsink in &part.additive_local_sinks {
            sub_in[lsink as usize] = Nat::ZERO;
        }
        let res = eval_single_component(pool, &part.region, &sub_in, &actual_steps, None)?;
        part_results[pi] = Some(res);
    }

    // Merge outputs: start with initial (for untouched vars & write-only sink base balances).
    let mut out = initial.to_vec();
    for (pi, part) in decomp.parts.iter().enumerate() {
        let res = part_results[pi].take().unwrap();
        for (lv, (val, &pv)) in res
            .values
            .into_iter()
            .zip(part.local_to_parent.iter())
            .enumerate()
        {
            if part.additive_local_sinks.contains(&(lv as u32)) {
                out[pv as usize].add_assign_owned(&val);
                budget.check_value_bits(out[pv as usize].bit_len())?;
            } else if !decomp.untouched_vars.contains(&pv) {
                out[pv as usize] = val;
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

fn eval_flat_short_unstopped(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    t: u64,
    budget: &BitBudget,
) -> Result<EvalResult, EvalError> {
    if width <= 64 && budget.max_value_bits.is_none_or(|b| b >= 64) {
        let mut buf = SmallVec::<[u64; 16]>::with_capacity(width);
        let mut all_u64 = true;
        for v in initial {
            if let Some(u) = v.to_u64() {
                buf.push(u);
            } else {
                all_u64 = false;
                break;
            }
        }
        if all_u64 {
            let mut ok = true;
            for _ in 0..t {
                if !try_step_ops_u64(ops, &mut buf) {
                    ok = false;
                    break;
                }
            }
            if ok {
                let values = buf.into_iter().map(Nat::from_u64).collect();
                return Ok(EvalResult {
                    values,
                    steps: Nat::from_u64(t),
                    first_zero: StopResult::Never,
                    terminated: false,
                });
            }
        }
    }
    let mut state = initial.to_vec();
    for _ in 0..t {
        step_ops_nat(ops, &mut state);
        check_state_budget(&state, budget)?;
    }
    Ok(EvalResult {
        values: state,
        steps: Nat::from_u64(t),
        first_zero: StopResult::Never,
        terminated: false,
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
    if stop_variable.is_none() {
        if let Some(t) = steps.to_u64().filter(|&t| t <= 8) {
            return eval_flat_short_unstopped(ops, region.width, initial, t, &budget);
        }
    }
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
    eval_l0_collaborative(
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
    if region.has_calls && steps.to_u64().is_none_or(|t| t >= 4) {
        if let Some(res) = try_eval_autonomous_calls(pool, region, initial, steps, stop_variable)? {
            return Ok(res);
        }
        if let Some(res) =
            lift::try_eval_l1_resource_loop(pool, region, initial, steps, stop_variable)?
        {
            return Ok(res);
        }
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

#[inline]
fn eval_call_fast(
    pool: &mut Pool,
    child: &RegionIr,
    sub_in: &[Nat],
    passes: &Nat,
    guard_local: Option<usize>,
) -> Result<EvalResult, EvalError> {
    if let Some(ops) = child.flat_ops().filter(|_| !child.has_deltas) {
        if !child.has_guards {
            pool.warm_child_summary(child);
            return pool.eval_pure_d0_cached(
                child.ir_hash,
                ops,
                child.width,
                sub_in,
                passes,
                guard_local,
            );
        }
        return pool.eval_guard_flow(child.ir_hash, ops, child.width, sub_in, passes, guard_local);
    }
    eval_region_with_pool(pool, child, sub_in, passes, guard_local)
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

    let mut sub_in: SmallVec<[Nat; 16]> = SmallVec::new();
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
                sub_in.clear();
                sub_in.extend(local_to_parent.iter().map(|&pv| state[pv as usize].clone()));

                let child_res = eval_call_fast(pool, child, &sub_in, &b, guard_local)?;
                let completed = child_res.steps;
                for (val, &pv) in child_res.values.into_iter().zip(local_to_parent.iter()) {
                    state[pv as usize] = val;
                }
                state[*timer as usize].sub_assign_ref(&completed);
                if let Some(cv) = *counter {
                    state[cv as usize].add_assign_owned(&completed);
                }
                check_state_budget(state, &budget)?;
            }
        }
    }
    Ok(())
}

struct StrippedCall<'a> {
    child: &'a RegionIr,
    local_to_parent: &'a [u32],
    acc_local: usize,
    uses_shadow: bool,
}

struct DriverBuilder {
    p2l: Vec<Option<u32>>,
    slot_to_parent: Vec<Option<u32>>,
    reused_counter_slots: Vec<bool>,
    init: Vec<Nat>,
}

impl DriverBuilder {
    fn new(width: usize) -> Self {
        Self {
            p2l: vec![None; width],
            slot_to_parent: Vec::new(),
            reused_counter_slots: Vec::new(),
            init: Vec::new(),
        }
    }

    fn intern_parent(&mut self, pv: u32, initial: &[Nat], zero_init: bool) -> u32 {
        if let Some(lv) = self.p2l[pv as usize] {
            return lv;
        }
        let lv = self.slot_to_parent.len() as u32;
        self.p2l[pv as usize] = Some(lv);
        self.slot_to_parent.push(Some(pv));
        self.reused_counter_slots.push(zero_init);
        self.init.push(if zero_init {
            Nat::ZERO
        } else {
            initial[pv as usize].clone()
        });
        lv
    }

    fn alloc_shadow(&mut self) -> u32 {
        let lv = self.slot_to_parent.len() as u32;
        self.slot_to_parent.push(None);
        self.reused_counter_slots.push(false);
        self.init.push(Nat::ZERO);
        lv
    }
}

fn region_to_nodes_intern(region: &RegionIr, map_var: &mut dyn FnMut(u32) -> u32) -> Vec<Node> {
    let mut out = Vec::new();
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    let s: SmallVec<[u32; 2]> =
                        op.src_slice().iter().map(|&v| map_var(v)).collect();
                    let g: SmallVec<[u32; 2]> =
                        op.guard_slice().iter().map(|&v| map_var(v)).collect();
                    let t: SmallVec<[u32; 2]> =
                        op.target_slice().iter().map(|&v| map_var(v)).collect();
                    out.push(Node::Ordinary(Row::new(s, g, t)));
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                let mut s = SmallVec::<[u32; 2]>::new();
                s.push(map_var(*timer));
                let mut g = SmallVec::<[u32; 2]>::new();
                if let Some(gv) = *guard {
                    g.push(map_var(gv));
                }
                let mut t = SmallVec::<[u32; 2]>::new();
                if let Some(cv) = *counter {
                    t.push(map_var(cv));
                }
                let body =
                    region_to_nodes_intern(child, &mut |lv| map_var(local_to_parent[lv as usize]));
                out.push(Node::Call {
                    header: Row::new(s, g, t),
                    body,
                });
            }
        }
    }
    out
}

/// Collapse autonomous unguarded `CallNode`s whose body variables are disjoint from the rest
/// of `region` into payment accumulators in a simpler `parent_driver`, then evaluate each
/// stripped child ONCE for its exact `total_payments`.
fn try_eval_autonomous_calls(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
) -> Result<Option<EvalResult>, EvalError> {
    let written = compute_written_vars(region);
    let item_vars: Vec<Vec<bool>> = region
        .items
        .iter()
        .map(|it| collect_item_vars(it, region.width))
        .collect();

    let n_items = region.items.len();
    let mut is_dead_call = vec![false; n_items];
    let mut guard_always_true = vec![false; n_items];
    let mut is_autonomous = vec![false; n_items];
    let mut any_dead_call = false;
    let mut any_live_calls = false;
    let mut any_autonomous = false;
    let mut remaining_has_calls = false;

    for (idx, item) in region.items.iter().enumerate() {
        let RegionItem::CallNode { guard, .. } = item else {
            continue;
        };
        if let Some(gv) = *guard {
            if !written[gv as usize] {
                if initial[gv as usize].is_zero() {
                    is_dead_call[idx] = true;
                    any_dead_call = true;
                } else {
                    guard_always_true[idx] = true;
                }
            }
        }
    }

    for (idx, item) in region.items.iter().enumerate() {
        let RegionItem::CallNode {
            timer,
            guard,
            counter,
            local_to_parent,
            ..
        } = item
        else {
            continue;
        };
        if is_dead_call[idx] {
            continue;
        }
        any_live_calls = true;
        let ok = (guard.is_none() || guard_always_true[idx])
            && !local_to_parent.contains(timer)
            && counter.is_none_or(|c| !local_to_parent.contains(&c) && c != *timer)
            && stop_variable.is_none_or(|sv| !local_to_parent.contains(&(sv as u32)))
            && has_no_duplicates(local_to_parent)
            && local_to_parent.iter().all(|&pv| {
                !written[pv as usize]
                    || item_vars
                        .iter()
                        .enumerate()
                        .all(|(j, vars)| j == idx || is_dead_call[j] || !vars[pv as usize])
            });
        if ok {
            is_autonomous[idx] = true;
            any_autonomous = true;
        } else {
            remaining_has_calls = true;
        }
    }

    if any_dead_call && !any_live_calls {
        let mut flat_ops = Vec::new();
        for item in &region.items {
            if let RegionItem::FlatBlock(ops) = item {
                flat_ops.extend_from_slice(ops);
            }
        }
        if flat_ops.is_empty() {
            return Ok(Some(EvalResult {
                values: initial.to_vec(),
                steps: steps.clone(),
                first_zero: StopResult::Never,
                terminated: false,
            }));
        }
        let flat_ir = region_from_flat_ops(flat_ops, region.width);
        return Ok(Some(eval_region_with_pool(
            pool,
            &flat_ir,
            initial,
            steps,
            stop_variable,
        )?));
    }

    if !any_autonomous && !any_dead_call {
        return Ok(None);
    }

    let mut builder = DriverBuilder::new(region.width);
    let mut stripped_calls: Vec<StrippedCall<'_>> = Vec::new();
    let mut any_counter_none_shadow = false;
    let mut flat_ops: Vec<CompactOp> = Vec::new();
    let mut tree_nodes: Vec<Node> = Vec::new();

    for (idx, item) in region.items.iter().enumerate() {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    let s: Vec<u32> = op
                        .src_slice()
                        .iter()
                        .map(|&v| builder.intern_parent(v, initial, false))
                        .collect();
                    let g: Vec<u32> = op
                        .guard_slice()
                        .iter()
                        .map(|&v| builder.intern_parent(v, initial, false))
                        .collect();
                    let t: Vec<u32> = op
                        .target_slice()
                        .iter()
                        .map(|&v| builder.intern_parent(v, initial, false))
                        .collect();
                    if remaining_has_calls {
                        tree_nodes.push(Node::Ordinary(Row::new(
                            SmallVec::from_slice(&s),
                            SmallVec::from_slice(&g),
                            SmallVec::from_slice(&t),
                        )));
                    } else {
                        let mut mapped = CompactOp::from_slices(&s, &g, &t);
                        if mapped.nsrc == 2 && mapped.sources[0] > mapped.sources[1] {
                            mapped.sources.swap(0, 1);
                        }
                        if mapped.nguard == 2 && mapped.guards[0] > mapped.guards[1] {
                            mapped.guards.swap(0, 1);
                        }
                        if mapped.ntarget == 2 && mapped.targets[0] > mapped.targets[1] {
                            mapped.targets.swap(0, 1);
                        }
                        flat_ops.push(mapped);
                    }
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                if is_dead_call[idx] {
                    continue;
                }
                if is_autonomous[idx] {
                    let t_slot = builder.intern_parent(*timer, initial, false);
                    let mut targets: SmallVec<[u32; 2]> = SmallVec::new();
                    let (acc_local, uses_shadow) = if let Some(cv) = *counter {
                        let cv_untouched_elsewhere = item_vars
                            .iter()
                            .enumerate()
                            .all(|(j, vars)| j == idx || is_dead_call[j] || !vars[cv as usize]);
                        if cv_untouched_elsewhere && stop_variable != Some(cv as usize) {
                            let c_slot = builder.intern_parent(cv, initial, true);
                            targets.push(c_slot);
                            (c_slot as usize, false)
                        } else {
                            let c_slot = builder.intern_parent(cv, initial, false);
                            let sh_slot = builder.alloc_shadow();
                            targets.push(c_slot);
                            targets.push(sh_slot);
                            (sh_slot as usize, true)
                        }
                    } else {
                        any_counter_none_shadow = true;
                        let sh_slot = builder.alloc_shadow();
                        targets.push(sh_slot);
                        (sh_slot as usize, true)
                    };
                    if remaining_has_calls {
                        tree_nodes.push(Node::Ordinary(Row::new(
                            smallvec::smallvec![t_slot],
                            SmallVec::new(),
                            targets,
                        )));
                    } else {
                        let mut sorted_t = targets;
                        if sorted_t.len() == 2 && sorted_t[0] > sorted_t[1] {
                            sorted_t.swap(0, 1);
                        }
                        flat_ops.push(CompactOp::from_slices(&[t_slot], &[], &sorted_t));
                    }
                    stripped_calls.push(StrippedCall {
                        child,
                        local_to_parent,
                        acc_local,
                        uses_shadow,
                    });
                } else {
                    let t_slot = builder.intern_parent(*timer, initial, false);
                    let eff_guard = if guard_always_true[idx] { None } else { *guard };
                    let g_slot = eff_guard.map(|gv| builder.intern_parent(gv, initial, false));
                    let c_slot = counter.map(|cv| builder.intern_parent(cv, initial, false));
                    let mut hdr_s = SmallVec::<[u32; 2]>::new();
                    hdr_s.push(t_slot);
                    let mut hdr_g = SmallVec::<[u32; 2]>::new();
                    if let Some(g) = g_slot {
                        hdr_g.push(g);
                    }
                    let mut hdr_t = SmallVec::<[u32; 2]>::new();
                    if let Some(c) = c_slot {
                        hdr_t.push(c);
                    }
                    let body = region_to_nodes_intern(child, &mut |lv| {
                        builder.intern_parent(local_to_parent[lv as usize], initial, false)
                    });
                    tree_nodes.push(Node::Call {
                        header: Row::new(hdr_s, hdr_g, hdr_t),
                        body,
                    });
                }
            }
        }
    }

    let (driver_region, local_sv) = if remaining_has_calls {
        let lsv = stop_variable.and_then(|sv| builder.p2l[sv].map(|v| v as usize));
        let Ok(ir) = lower_tree(&tree_nodes) else {
            return Ok(None);
        };
        if ir.width != builder.slot_to_parent.len() {
            return Ok(None);
        }
        (ir, lsv)
    } else {
        let lsv = stop_variable.map(|sv| builder.intern_parent(sv as u32, initial, false) as usize);
        (
            region_from_flat_ops(flat_ops, builder.slot_to_parent.len()),
            lsv,
        )
    };

    let driver_res =
        match eval_region_with_pool(pool, &driver_region, &builder.init, steps, local_sv) {
            Ok(res) => res,
            Err(EvalError::Budget(_)) if any_counter_none_shadow => return Ok(None),
            Err(e) => return Err(e),
        };

    let budget = pool.config().bit_budget;
    let mut out = initial.to_vec();
    for (slot, opt_pv) in builder.slot_to_parent.iter().enumerate() {
        if let Some(pv) = *opt_pv {
            if builder.reused_counter_slots[slot] {
                out[pv as usize].add_assign_owned(&driver_res.values[slot]);
                budget.check_value_bits(out[pv as usize].bit_len())?;
            } else {
                out[pv as usize] = driver_res.values[slot].clone();
            }
        }
    }

    for sc in stripped_calls {
        let total_payments = &driver_res.values[sc.acc_local];
        let _ = sc.uses_shadow;
        if total_payments.is_zero() {
            continue;
        }
        let sub_in: Vec<Nat> = sc
            .local_to_parent
            .iter()
            .map(|&pv| initial[pv as usize].clone())
            .collect();
        let child_res = eval_call_fast(pool, sc.child, &sub_in, total_payments, None)?;
        for (li, &pv) in sc.local_to_parent.iter().enumerate() {
            out[pv as usize] = child_res.values[li].clone();
        }
        check_state_budget(&out, &budget)?;
    }

    let (first_zero, terminated) = if stop_variable.is_some() && local_sv.is_none() {
        (StopResult::Never, false)
    } else {
        (driver_res.first_zero, driver_res.terminated)
    };

    Ok(Some(EvalResult {
        values: out,
        steps: driver_res.steps,
        first_zero,
        terminated,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::literal::eval_region_literal;

    #[test]
    fn short_horizon_wide_flat_bypass_and_zero_step_pruning() {
        let mut pool = Pool::default();
        let wide = region_from_flat_ops(
            vec![
                CompactOp::from_slices(&[0, 1], &[2], &[3]),
                CompactOp::from_slices(&[3], &[], &[1, 4]),
                CompactOp::from_slices(&[5], &[], &[6]),
                CompactOp::from_slices(&[6], &[], &[7]),
            ],
            8,
        );
        let init: Vec<Nat> = [2, 3, 1, 0, 0, 5, 0, 0]
            .into_iter()
            .map(Nat::from_u64)
            .collect();
        for t in 0u64..=4 {
            for sv in [None, Some(0)] {
                let tn = Nat::from_u64(t);
                let fast = pool.evaluate(&wide, &init, &tn, sv).unwrap();
                let lit =
                    eval_region_literal(&wide, &init, &tn, sv, &pool.config().bit_budget).unwrap();
                assert_eq!(
                    (fast.values, fast.steps, fast.terminated),
                    (lit.values, lit.steps, lit.terminated)
                );
            }
        }

        let two = region_from_flat_ops(
            vec![
                CompactOp::from_slices(&[0], &[], &[1]),
                CompactOp::from_slices(&[2], &[], &[3]),
            ],
            4,
        );
        let init2: Vec<Nat> = [0, 5, 10, 0].into_iter().map(Nat::from_u64).collect();
        let r0 = pool
            .evaluate(&two, &init2, &Nat::from_u64(10), Some(0))
            .unwrap();
        assert_eq!(r0.steps, Nat::ZERO);
        assert!(r0.terminated);
        assert_eq!(r0.values[2], Nat::from_u64(10));
    }
}
