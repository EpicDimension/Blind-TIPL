use std::sync::Arc;

use blind_bigint::{BitBudget, Nat};
use blind_codec::{Node, Row};
use blind_ir::{lower_tree, region_from_flat_ops, CompactOp, RegionIr, RegionItem};
use smallvec::{smallvec, SmallVec};

use crate::d0::NatMatrix;
use crate::hierarchy::clocks::{resolve_autonomous_child_stop, ClockQuery};
use crate::hierarchy::lift::{collect_item_vars, compute_written_vars, has_no_duplicates};
use crate::hierarchy::macro_lower::certify_flat_callee_bound;
use crate::hierarchy::{eval_call_fast, eval_region_with_pool, step_region_with_pool};
use crate::literal::check_state_budget;
use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

const MAX_IDEM_K: usize = 6;
const MAX_IDEM_D0_WIDTH: usize = 24;
const MAX_PREFIX_STEPS: u64 = 16;

/// Certified Simon idempotent (`f^{k+1} = f^k`) summary for a callee region.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct IdempotentCert {
    /// Number of effective passes `k` after which `f^{k+1}(x) == f^k(x)` for all `x`.
    pub k: usize,
    /// `true` iff `guard_local` (if any) is never consumed by the callee.
    pub full: bool,
}

/// Certify statically whether `child` is Simon-idempotent (`e^2 = e` or eventually idempotent
/// `f^{k+1} = f^k` for `k <= 6`) across all inputs in `N^W`.
#[must_use]
pub fn certify_idempotent_call(
    child: &RegionIr,
    guard_local: Option<usize>,
) -> Option<IdempotentCert> {
    if let Some(ops) = child.flat_ops() {
        if let Some((_, mb)) =
            certify_flat_callee_bound(ops, child.width, guard_local.map(|g| g as u32))
        {
            return Some(IdempotentCert {
                k: mb.passes,
                full: mb.full,
            });
        }
        // Exact PureD0 matrix power idempotency: M^{k+1} == M^k (k = 0..=6).
        if !child.has_deltas
            && !child.has_guards
            && child.width > 0
            && child.width <= MAX_IDEM_D0_WIDTH
        {
            let budget = BitBudget {
                max_value_bits: Some(256),
                ..BitBudget::default()
            };
            let m = NatMatrix::from_d0_ops(ops, child.width);
            if m.is_identity() {
                return Some(IdempotentCert { k: 0, full: true });
            }
            let mut prev = m.clone();
            for k in 1..=MAX_IDEM_K {
                let Ok(next) = prev.mul_mat(&m, &budget) else {
                    break;
                };
                if next == prev {
                    let full = guard_local.is_none_or(|gl| {
                        !ops.iter().any(|op| op.src_slice().contains(&(gl as u32)))
                    });
                    return Some(IdempotentCert { k, full });
                }
                prev = next;
            }
        }
    }
    None
}

/// Evaluate a `CallNode` child in `O(1)` passes whenever it is statically Simon-idempotent
/// (`f^{k+1} = f^k`), or (for nested call regions at large `passes >= 16`) hits an exact
/// concrete fixed point `f(s) == s` within a small bounded prefix.
pub fn try_eval_idempotent_call(
    pool: &mut Pool,
    child: &RegionIr,
    sub_in: &[Nat],
    passes: &Nat,
    guard_local: Option<usize>,
) -> Result<Option<EvalResult>, EvalError> {
    if passes.to_u64().is_some_and(|t| t <= 2) {
        return Ok(None);
    }
    let budget = pool.config().bit_budget;
    if let Some(cert) = certify_idempotent_call(child, guard_local) {
        if guard_local.is_some_and(|gl| sub_in[gl].is_zero()) {
            return Ok(Some(EvalResult {
                values: sub_in.to_vec(),
                steps: Nat::ZERO,
                first_zero: StopResult::Found(Nat::ZERO),
                terminated: true,
            }));
        }
        let mut state = sub_in.to_vec();
        let cap = (cert.k as u64).min(passes.to_u64().unwrap_or(cert.k as u64));
        for step_idx in 1..=cap {
            step_region_with_pool(pool, child, &mut state)?;
            check_state_budget(&state, &budget)?;
            if guard_local.is_some_and(|gl| state[gl].is_zero()) {
                let s = Nat::from_u64(step_idx);
                return Ok(Some(EvalResult {
                    values: state,
                    steps: s.clone(),
                    first_zero: StopResult::Found(s),
                    terminated: true,
                }));
            }
        }
        // For all remaining passes > k, f^{k+1} == f^k identically, so state is constant
        // and guard_local (currently nonzero) stays nonzero forever!
        return Ok(Some(EvalResult {
            values: state,
            steps: passes.clone(),
            first_zero: StopResult::Never,
            terminated: false,
        }));
    }
    // Runtime exact fixed-point shortcut for nested hierarchical callees at large pass counts.
    if child.has_calls && passes.to_u64().is_none_or(|t| t >= 16) {
        let mut state = sub_in.to_vec();
        let probe = (MAX_IDEM_K as u64 + 1).min(passes.to_u64().unwrap_or(MAX_IDEM_K as u64 + 1));
        for step_idx in 1..=probe {
            let prev = state.clone();
            step_region_with_pool(pool, child, &mut state)?;
            check_state_budget(&state, &budget)?;
            if guard_local.is_some_and(|gl| state[gl].is_zero()) {
                let s = Nat::from_u64(step_idx);
                return Ok(Some(EvalResult {
                    values: state,
                    steps: s.clone(),
                    first_zero: StopResult::Found(s),
                    terminated: true,
                }));
            }
            if state == prev {
                return Ok(Some(EvalResult {
                    values: state,
                    steps: passes.clone(),
                    first_zero: StopResult::Never,
                    terminated: false,
                }));
            }
        }
    }
    Ok(None)
}

/// Static predicate: returns `true` iff every `CallNode` in `region` has a certified
/// Simon-idempotent (`f^{k+1} = f^k`) callee.
#[must_use]
pub fn is_idempotent_call_region(region: &RegionIr) -> bool {
    if !region.has_calls {
        return false;
    }
    let mut found = false;
    for item in &region.items {
        if let RegionItem::CallNode {
            guard,
            child,
            local_to_parent,
            ..
        } = item
        {
            found = true;
            let gl = guard.and_then(|g| local_to_parent.iter().position(|&p| p == g));
            if certify_idempotent_call(child, gl).is_none() {
                return false;
            }
        }
    }
    found
}

fn mark_producers_and_consumers(
    region: &RegionIr,
    map: &dyn Fn(u32) -> u32,
    prod: &mut [bool],
    cons: &mut [bool],
) {
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    for &s in op.src_slice() {
                        cons[map(s) as usize] = true;
                    }
                    for &t in op.target_slice() {
                        prod[map(t) as usize] = true;
                    }
                }
            }
            RegionItem::CallNode {
                timer,
                counter,
                child,
                local_to_parent,
                ..
            } => {
                cons[map(*timer) as usize] = true;
                if let Some(cv) = *counter {
                    prod[map(cv) as usize] = true;
                }
                mark_producers_and_consumers(
                    child,
                    &|lv| map(local_to_parent[lv as usize]),
                    prod,
                    cons,
                );
            }
        }
    }
}

struct PartialDriver {
    p2l: Vec<Option<u32>>,
    slot_to_parent: Vec<Option<u32>>,
    reused_counter_slots: Vec<bool>,
    init: Vec<Nat>,
}

impl PartialDriver {
    fn new(width: usize) -> Self {
        Self {
            p2l: vec![None; width],
            slot_to_parent: Vec::new(),
            reused_counter_slots: Vec::new(),
            init: Vec::new(),
        }
    }
    fn push_slot(&mut self, parent: Option<u32>, zero_init: bool, val: Nat) -> u32 {
        let lv = self.slot_to_parent.len() as u32;
        self.slot_to_parent.push(parent);
        self.reused_counter_slots.push(zero_init);
        self.init.push(val);
        lv
    }
    fn intern(&mut self, pv: u32, initial: &[Nat], zero_init: bool) -> u32 {
        if let Some(lv) = self.p2l[pv as usize] {
            return lv;
        }
        let val = if zero_init {
            Nat::ZERO
        } else {
            initial[pv as usize].clone()
        };
        let lv = self.push_slot(Some(pv), zero_init, val);
        self.p2l[pv as usize] = Some(lv);
        lv
    }
    fn alloc_shadow(&mut self) -> u32 {
        self.push_slot(None, false, Nat::ZERO)
    }
}

fn region_to_nodes_map(region: &RegionIr, map_var: &mut dyn FnMut(u32) -> u32) -> Vec<Node> {
    let mut out = Vec::new();
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                let mut m = |sl: &[u32]| {
                    sl.iter()
                        .map(|&v| map_var(v))
                        .collect::<SmallVec<[u32; 2]>>()
                };
                for op in ops {
                    out.push(Node::Ordinary(Row::new(
                        m(op.src_slice()),
                        m(op.guard_slice()),
                        m(op.target_slice()),
                    )));
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                let tv = map_var(*timer);
                let mut ov = |o: Option<u32>| {
                    o.map(&mut *map_var)
                        .into_iter()
                        .collect::<SmallVec<[u32; 2]>>()
                };
                let header = Row::new(smallvec![tv], ov(*guard), ov(*counter));
                let body =
                    region_to_nodes_map(child, &mut |lv| map_var(local_to_parent[lv as usize]));
                out.push(Node::Call { header, body });
            }
        }
    }
    out
}

fn remap_sorted_op(op: &CompactOp, b: &mut PartialDriver, init: &[Nat]) -> CompactOp {
    let mut ms = |sl: &[u32]| {
        let mut v: SmallVec<[u32; 2]> = sl.iter().map(|&x| b.intern(x, init, false)).collect();
        if v.len() == 2 && v[0] > v[1] {
            v.swap(0, 1);
        }
        v
    };
    CompactOp::from_slices(
        &ms(op.src_slice()),
        &ms(op.guard_slice()),
        &ms(op.target_slice()),
    )
}

/// Static predicate: returns `true` iff `region` has at least one `CallNode` extractable
/// by partial autonomous peeling (allowing shared `write_only` sinks and non-consumed guards).
#[must_use]
pub fn is_partial_auto_extractable(region: &RegionIr) -> bool {
    if !region.has_calls {
        return false;
    }
    let w = region.width;
    let written = compute_written_vars(region);
    let mut is_wo = vec![false; w];
    for &v in &region.ports.write_only {
        is_wo[v as usize] = true;
    }
    let (mut prod, mut cons) = (vec![false; w], vec![false; w]);
    mark_producers_and_consumers(region, &|v| v, &mut prod, &mut cons);
    let item_vars: Vec<Vec<bool>> = region
        .items
        .iter()
        .map(|it| collect_item_vars(it, w))
        .collect();
    let n = region.items.len();
    for (idx, item) in region.items.iter().enumerate() {
        let RegionItem::CallNode {
            timer,
            guard,
            counter,
            local_to_parent: l2p,
            ..
        } = item
        else {
            continue;
        };
        let guard_ok = guard.is_none_or(|g| !cons[g as usize]);
        let wiring_ok = !l2p.contains(timer)
            && counter.is_none_or(|c| !l2p.contains(&c) && c != *timer)
            && has_no_duplicates(l2p);
        let body_ok = l2p.iter().all(|&pv| {
            !written[pv as usize]
                || is_wo[pv as usize]
                || (0..n).all(|j| j == idx || !item_vars[j][pv as usize])
        });
        if guard_ok && wiring_ok && body_ok {
            return true;
        }
    }
    false
}

struct PeeledCall<'a> {
    child: &'a RegionIr,
    l2p: &'a [u32],
    acc_slot: usize,
    additive_locals: SmallVec<[usize; 4]>,
}

/// Partial autonomous call extraction: peels autonomous `CallNode`s off mixed feedback components
/// even when they share pure `write_only` sink targets with other items or carry non-consumed
/// (`initial[g] > 0 && !consumed[g]`) monotonic guards.
pub fn try_eval_partial_autonomous(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
) -> Result<Option<EvalResult>, EvalError> {
    if !region.has_calls {
        return Ok(None);
    }
    let w = region.width;
    let written = compute_written_vars(region);
    let mut is_wo = vec![false; w];
    for &v in &region.ports.write_only {
        is_wo[v as usize] = true;
    }
    let (mut has_prod, mut has_cons) = (vec![false; w], vec![false; w]);
    mark_producers_and_consumers(region, &|v| v, &mut has_prod, &mut has_cons);
    let item_vars: Vec<Vec<bool>> = region
        .items
        .iter()
        .map(|it| collect_item_vars(it, w))
        .collect();
    let n_items = region.items.len();

    let (mut is_dead, mut guard_true, mut is_peeled) = (
        vec![false; n_items],
        vec![false; n_items],
        vec![false; n_items],
    );
    for (idx, item) in region.items.iter().enumerate() {
        if let RegionItem::CallNode {
            guard: Some(gv), ..
        } = item
        {
            if !has_prod[*gv as usize] && initial[*gv as usize].is_zero() {
                is_dead[idx] = true;
            } else if !has_cons[*gv as usize] && !initial[*gv as usize].is_zero() {
                guard_true[idx] = true;
            }
        }
    }
    let exclusive =
        |idx: usize, v: u32| (0..n_items).all(|j| j == idx || is_dead[j] || !item_vars[j][v as usize]);

    let (mut any_peeled, mut any_dead, mut remaining_has_calls) = (false, false, false);
    let mut stop_in_peeled: Option<(usize, usize)> = None;
    for (idx, item) in region.items.iter().enumerate() {
        let RegionItem::CallNode {
            timer,
            guard,
            counter,
            local_to_parent: l2p,
            ..
        } = item
        else {
            continue;
        };
        if is_dead[idx] {
            any_dead = true;
            continue;
        }
        let sv_pos = stop_variable
            .filter(|&sv| !is_wo[sv])
            .and_then(|sv| l2p.iter().position(|&p| p == sv as u32));
        let ok = (guard.is_none() || guard_true[idx])
            && !l2p.contains(timer)
            && counter.is_none_or(|c| !l2p.contains(&c) && c != *timer)
            && has_no_duplicates(l2p)
            && l2p
                .iter()
                .all(|&pv| !written[pv as usize] || is_wo[pv as usize] || exclusive(idx, pv));
        if ok && (sv_pos.is_none() || stop_in_peeled.is_none()) {
            if let Some(csv) = sv_pos {
                stop_in_peeled = Some((idx, csv));
            }
            is_peeled[idx] = true;
            any_peeled = true;
        } else {
            remaining_has_calls = true;
        }
    }
    if !any_peeled && !any_dead {
        return Ok(None);
    }

    let mut builder = PartialDriver::new(w);
    let mut peeled: Vec<PeeledCall<'_>> = Vec::new();
    let (mut any_shadow, mut flat_ops, mut tree_nodes) = (false, Vec::new(), Vec::new());

    let push_ord = |tn: &mut Vec<Node>,
                    fo: &mut Vec<CompactOp>,
                    s: &[u32],
                    g: &[u32],
                    mut t: SmallVec<[u32; 2]>| {
        if remaining_has_calls {
            tn.push(Node::Ordinary(Row::new(s, g, t)));
        } else {
            if t.len() == 2 && t[0] > t[1] {
                t.swap(0, 1);
            }
            fo.push(CompactOp::from_slices(s, g, &t));
        }
    };

    for (idx, item) in region.items.iter().enumerate() {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    let m = remap_sorted_op(op, &mut builder, initial);
                    push_ord(
                        &mut tree_nodes,
                        &mut flat_ops,
                        m.src_slice(),
                        m.guard_slice(),
                        m.target_slice().into(),
                    );
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent: l2p,
            } if !is_dead[idx] => {
                if is_peeled[idx] {
                    let t_slot = builder.intern(*timer, initial, false);
                    let mut targets: SmallVec<[u32; 2]> = SmallVec::new();
                    let acc = if let Some(cv) = *counter {
                        if exclusive(idx, cv) && stop_variable != Some(cv as usize) {
                            let c_slot = builder.intern(cv, initial, true);
                            targets.push(c_slot);
                            c_slot as usize
                        } else {
                            let (c_slot, sh) =
                                (builder.intern(cv, initial, false), builder.alloc_shadow());
                            targets.extend([c_slot, sh]);
                            sh as usize
                        }
                    } else {
                        any_shadow = true;
                        let sh = builder.alloc_shadow();
                        targets.push(sh);
                        sh as usize
                    };
                    push_ord(&mut tree_nodes, &mut flat_ops, &[t_slot], &[], targets);
                    if let Some((si, csv)) = stop_in_peeled {
                        if si == idx {
                            stop_in_peeled = Some((peeled.len(), csv));
                        }
                    }
                    let additive_locals: SmallVec<[usize; 4]> = l2p
                        .iter()
                        .enumerate()
                        .filter_map(|(li, &pv)| {
                            (is_wo[pv as usize] && !exclusive(idx, pv)).then_some(li)
                        })
                        .collect();
                    peeled.push(PeeledCall {
                        child,
                        l2p,
                        acc_slot: acc,
                        additive_locals,
                    });
                } else {
                    let tv = builder.intern(*timer, initial, false);
                    let mut oi = |o: Option<u32>| -> SmallVec<[u32; 2]> {
                        o.map(|x| builder.intern(x, initial, false))
                            .into_iter()
                            .collect()
                    };
                    let (gv, cv) = (oi(guard.filter(|_| !guard_true[idx])), oi(*counter));
                    let body = region_to_nodes_map(child, &mut |lv| {
                        builder.intern(l2p[lv as usize], initial, false)
                    });
                    tree_nodes.push(Node::Call {
                        header: Row::new(smallvec![tv], gv, cv),
                        body,
                    });
                }
            }
            RegionItem::CallNode { .. } => {}
        }
    }

    if !remaining_has_calls && flat_ops.is_empty() && peeled.is_empty() {
        return Ok(Some(EvalResult {
            values: initial.to_vec(),
            steps: steps.clone(),
            first_zero: StopResult::Never,
            terminated: false,
        }));
    }

    let (driver_region, local_sv, driver_order) = if remaining_has_calls {
        let Ok(ir) = lower_tree(&tree_nodes) else {
            return Ok(None);
        };
        if ir.width != builder.slot_to_parent.len() {
            return Ok(None);
        }
        let mut ord = Vec::with_capacity(ir.width);
        crate::hierarchy::stop::collect_node_order(
            &tree_nodes,
            &Default::default(),
            &mut Default::default(),
            &mut ord,
        );
        if ord.len() != ir.width {
            return Ok(None);
        }
        let lsv = if stop_in_peeled.is_none() {
            stop_variable
                .filter(|&sv| !is_wo[sv])
                .and_then(|sv| builder.p2l[sv])
                .and_then(|bs| ord.iter().position(|&x| x == bs))
        } else {
            None
        };
        (ir, lsv, Some(ord))
    } else {
        let lsv = stop_in_peeled
            .is_none()
            .then(|| {
                stop_variable
                    .filter(|&sv| !is_wo[sv])
                    .map(|sv| builder.intern(sv as u32, initial, false) as usize)
            })
            .flatten();
        (
            region_from_flat_ops(flat_ops, builder.slot_to_parent.len()),
            lsv,
            None,
        )
    };
    let driver_init: Vec<Nat> = driver_order.as_ref().map_or_else(
        || builder.init.clone(),
        |ord| {
            ord.iter()
                .map(|&s| builder.init[s as usize].clone())
                .collect()
        },
    );
    let slot_to_driver = |bs: usize| {
        driver_order.as_ref().map_or(bs, |ord| {
            ord.iter().position(|&x| x as usize == bs).unwrap()
        })
    };
    let build_sub_in = |pc: &PeeledCall<'_>| -> Vec<Nat> {
        let mut v: Vec<Nat> = pc.l2p.iter().map(|&pv| initial[pv as usize].clone()).collect();
        for &li in &pc.additive_locals {
            v[li] = Nat::ZERO;
        }
        v
    };

    let (eff_steps, child_stop_override) = if let Some((pi, csv)) = stop_in_peeled {
        let pc = &peeled[pi];
        let clock = ClockQuery {
            driver_region: &driver_region,
            driver_init: &driver_init,
            paid_slot: slot_to_driver(pc.acc_slot),
        };
        match resolve_autonomous_child_stop(
            pool,
            &clock,
            pc.child,
            &build_sub_in(pc),
            csv,
            steps,
        )? {
            Some(StopResult::Found(t)) => (t.clone(), Some((StopResult::Found(t), true))),
            Some(StopResult::Never) => (steps.clone(), Some((StopResult::Never, false))),
            Some(StopResult::UpTo(_)) | None => return Ok(None),
        }
    } else {
        (steps.clone(), None)
    };

    let driver_res =
        match eval_region_with_pool(pool, &driver_region, &driver_init, &eff_steps, local_sv) {
            Ok(res) => res,
            Err(EvalError::Budget(_)) if any_shadow => return Ok(None),
            Err(e) => return Err(e),
        };

    let budget = pool.config().bit_budget;
    let mut out = initial.to_vec();
    for (di, val) in driver_res.values.iter().enumerate() {
        let slot = driver_order.as_ref().map_or(di, |ord| ord[di] as usize);
        if let Some(pv) = builder.slot_to_parent[slot] {
            if builder.reused_counter_slots[slot] {
                out[pv as usize].add_assign_owned(val);
                budget.check_value_bits(out[pv as usize].bit_len())?;
            } else {
                out[pv as usize] = val.clone();
            }
        }
    }
    for pc in &peeled {
        let total_pay = &driver_res.values[slot_to_driver(pc.acc_slot)];
        if total_pay.is_zero() {
            continue;
        }
        let child_res = eval_call_fast(pool, pc.child, &build_sub_in(pc), total_pay, None)?;
        for (li, &pv) in pc.l2p.iter().enumerate() {
            if pc.additive_locals.contains(&li) {
                out[pv as usize].add_assign_owned(&child_res.values[li]);
                budget.check_value_bits(out[pv as usize].bit_len())?;
            } else {
                out[pv as usize] = child_res.values[li].clone();
            }
        }
        check_state_budget(&out, &budget)?;
    }

    let (first_zero, terminated) = if let Some(ov) = child_stop_override {
        ov
    } else if stop_variable.is_some() && local_sv.is_none() {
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

fn propagate_region_reach(region: &RegionIr, map: &[u32], reach: &mut [bool]) -> bool {
    let mut changed = false;
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    let ok = op
                        .src_slice()
                        .iter()
                        .chain(op.guard_slice())
                        .all(|&v| reach[map[v as usize] as usize]);
                    if ok {
                        for &t in op.target_slice() {
                            let pt = map[t as usize] as usize;
                            if !reach[pt] {
                                reach[pt] = true;
                                changed = true;
                            }
                        }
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
                let live = reach[map[*timer as usize] as usize]
                    && guard.is_none_or(|g| reach[map[g as usize] as usize]);
                if live {
                    if let Some(c) = *counter {
                        let pc = map[c as usize] as usize;
                        if !reach[pc] {
                            reach[pc] = true;
                            changed = true;
                        }
                    }
                    let sub_map: Vec<u32> =
                        local_to_parent.iter().map(|&pv| map[pv as usize]).collect();
                    changed |= propagate_region_reach(child, &sub_map, reach);
                }
            }
        }
    }
    changed
}

fn build_live_nodes(
    region: &RegionIr,
    map: &[u32],
    reach: &[bool],
    dropped_calls: &mut usize,
    dropped_ops: &mut usize,
) -> Vec<Node> {
    let mut nodes = Vec::new();
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    let ok = op
                        .src_slice()
                        .iter()
                        .chain(op.guard_slice())
                        .all(|&v| reach[map[v as usize] as usize]);
                    if ok {
                        let m = |sl: &[u32]| {
                            sl.iter()
                                .map(|&v| map[v as usize])
                                .collect::<SmallVec<[u32; 2]>>()
                        };
                        nodes.push(Node::Ordinary(Row::new(
                            m(op.src_slice()),
                            m(op.guard_slice()),
                            m(op.target_slice()),
                        )));
                    } else {
                        *dropped_ops += 1;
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
                let live = reach[map[*timer as usize] as usize]
                    && guard.is_none_or(|g| reach[map[g as usize] as usize]);
                if !live {
                    *dropped_calls += 1;
                    continue;
                }
                let sub_map: Vec<u32> =
                    local_to_parent.iter().map(|&pv| map[pv as usize]).collect();
                let body = build_live_nodes(child, &sub_map, reach, dropped_calls, dropped_ops);
                let ov = |o: Option<u32>| -> SmallVec<[u32; 2]> {
                    o.map(|v| map[v as usize]).into_iter().collect()
                };
                if body.is_empty() {
                    *dropped_calls += 1;
                    nodes.push(Node::Ordinary(Row::new(
                        smallvec![map[*timer as usize]],
                        ov(*guard),
                        ov(*counter),
                    )));
                } else {
                    nodes.push(Node::Call {
                        header: Row::new(smallvec![map[*timer as usize]], ov(*guard), ov(*counter)),
                        body,
                    });
                }
            }
        }
    }
    nodes
}

/// Exact monotone reachability pruning of permanently dead `CallNode`s and ops at `state`.
/// Returns `Some((residual_ir_opt, var_order))` iff at least one call or op was permanently pruned.
fn prune_dead_region_from_state(
    region: &RegionIr,
    state: &[Nat],
) -> Option<(Option<Arc<RegionIr>>, Vec<u32>)> {
    let mut reach: Vec<bool> = state.iter().map(|v| !v.is_zero()).collect();
    let id_map: Vec<u32> = (0..region.width as u32).collect();
    while propagate_region_reach(region, &id_map, &mut reach) {}
    let (mut dropped_calls, mut dropped_ops) = (0usize, 0usize);
    let nodes = build_live_nodes(
        region,
        &id_map,
        &reach,
        &mut dropped_calls,
        &mut dropped_ops,
    );
    if dropped_calls == 0 && dropped_ops == 0 {
        return None;
    }
    if nodes.is_empty() {
        return Some((None, Vec::new()));
    }
    let ir = lower_tree(&nodes).ok()?;
    let mut ord = Vec::with_capacity(ir.width);
    crate::hierarchy::stop::collect_node_order(
        &nodes,
        &Default::default(),
        &mut Default::default(),
        &mut ord,
    );
    (ord.len() == ir.width).then_some((Some(ir), ord))
}

/// Static predicate: returns `true` iff `region` has at least one `CallNode` whose timer (or
/// consumed guard) has no producer in `region`, guaranteeing finite-prefix exhaustion.
#[must_use]
pub fn is_finite_prefix_controller_region(region: &RegionIr) -> bool {
    if !region.has_calls {
        return false;
    }
    let w = region.width;
    let (mut prod, mut cons) = (vec![false; w], vec![false; w]);
    mark_producers_and_consumers(region, &|v| v, &mut prod, &mut cons);
    region.items.iter().any(|it| match it {
        RegionItem::CallNode { timer, guard, .. } => {
            !prod[*timer as usize]
                || guard.is_some_and(|g| cons[g as usize] && !prod[g as usize])
        }
        RegionItem::FlatBlock(_) => false,
    })
}

/// Finite-prefix sibling/controller decoupling: steps up to `t_0 <= 16` outer passes until
/// either a 1-step exact fixed point is reached or a controlling `CallNode`/op becomes
/// permanently unreachable via exact monotone reachability, then evaluates the strictly simpler
/// residual `RegionIr` via `Pool`.
pub fn try_eval_finite_prefix_controller(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
) -> Result<Option<EvalResult>, EvalError> {
    if !region.has_calls || steps.to_u64().is_some_and(|t| t < 4) {
        return Ok(None);
    }
    let budget = pool.config().bit_budget;
    let eval_pruned = |pool: &mut Pool,
                       pruned: Option<Arc<RegionIr>>,
                       ord: &[u32],
                       st: &[Nat],
                       done: &Nat,
                       rem: &Nat|
     -> Result<EvalResult, EvalError> {
        let Some(res_ir) = pruned else {
            return Ok(EvalResult {
                values: st.to_vec(),
                steps: done.add_ref(rem),
                first_zero: StopResult::Never,
                terminated: false,
            });
        };
        let sub_in: Vec<Nat> = ord.iter().map(|&pv| st[pv as usize].clone()).collect();
        let lsv = stop_variable.and_then(|sv| ord.iter().position(|&pv| pv as usize == sv));
        let mut tail = eval_region_with_pool(pool, &res_ir, &sub_in, rem, lsv)?;
        let mut out = st.to_vec();
        for (li, &pv) in ord.iter().enumerate() {
            out[pv as usize] = tail.values[li].clone();
        }
        let total = done.add_ref(&tail.steps);
        let fz = if stop_variable.is_some() && lsv.is_none() {
            StopResult::Never
        } else {
            match &mut tail.first_zero {
                StopResult::Found(t) => StopResult::Found(done.add_ref(t)),
                StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(t)),
                StopResult::Never => StopResult::Never,
            }
        };
        Ok(EvalResult {
            values: out,
            steps: total,
            first_zero: fz,
            terminated: tail.terminated,
        })
    };

    // Pass 0 check: immediate dead-call/dead-op elimination at entry state.
    if let Some((pruned, ord)) = prune_dead_region_from_state(region, initial) {
        return Ok(Some(eval_pruned(
            pool,
            pruned,
            &ord,
            initial,
            &Nat::ZERO,
            steps,
        )?));
    }

    // Only step a finite prefix when a CallNode has an unrefilled timer (exhausts in 1 pass)
    // or a consumed non-produced variable has a small initial budget (<= MAX_PREFIX_STEPS).
    let w = region.width;
    let (mut prod, mut cons) = (vec![false; w], vec![false; w]);
    mark_producers_and_consumers(region, &|v| v, &mut prod, &mut cons);
    let has_fast_exhaust = region.items.iter().any(|it| match it {
        RegionItem::CallNode { timer, .. } => !prod[*timer as usize],
        RegionItem::FlatBlock(_) => false,
    }) || (0..w).any(|v| {
        cons[v]
            && !prod[v]
            && !initial[v].is_zero()
            && initial[v].to_u64().is_some_and(|x| x <= MAX_PREFIX_STEPS)
    });
    if !has_fast_exhaust {
        return Ok(None);
    }

    let mut state = initial.to_vec();
    let max_p = MAX_PREFIX_STEPS.min(steps.to_u64().unwrap_or(MAX_PREFIX_STEPS));
    for t in 1..=max_p {
        let prev = state.clone();
        step_region_with_pool(pool, region, &mut state)?;
        check_state_budget(&state, &budget)?;
        let done = Nat::from_u64(t);
        if stop_variable.is_some_and(|sv| state[sv].is_zero()) {
            return Ok(Some(EvalResult {
                values: state,
                steps: done.clone(),
                first_zero: StopResult::Found(done),
                terminated: true,
            }));
        }
        if &done == steps {
            return Ok(Some(EvalResult {
                values: state,
                steps: done.clone(),
                first_zero: stop_variable.map_or(StopResult::Never, |_| StopResult::UpTo(done)),
                terminated: false,
            }));
        }
        if state == prev {
            return Ok(Some(EvalResult {
                values: state,
                steps: steps.clone(),
                first_zero: StopResult::Never,
                terminated: false,
            }));
        }
        let any_newly_zero = prev
            .iter()
            .zip(&state)
            .any(|(a, b)| !a.is_zero() && b.is_zero());
        if any_newly_zero {
            if let Some((pruned, ord)) = prune_dead_region_from_state(region, &state) {
                let rem = steps.sub_checked(&done).unwrap();
                return Ok(Some(eval_pruned(pool, pruned, &ord, &state, &done, &rem)?));
            }
        }
    }
    Ok(None)
}
