use blind_bigint::Nat;
use blind_codec::{Node, Row};
use blind_ir::{lower_tree, RegionIr, RegionItem};
use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::{smallvec, SmallVec};
use std::collections::BTreeSet;
use std::sync::Arc;

use crate::hierarchy::eval_region_with_pool;
use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

const MAX_DAG_ATOMS: usize = 64;
const MAX_DAG_BOUND: u64 = 4096;
const MAX_SLICE_EVENTS: usize = 512;
const MAX_SUPPORT_OPS: usize = 128;
const MAX_SUPPORT_BOUND: u64 = 128;
const MAX_SUPPORT_WORK: i32 = 8192;
const MAX_CACHED_SUPPORT_EDGES: usize = 16;
pub(crate) const MAX_CACHED_DATE_SLICES: usize = 8;

/// Backward call-tree slice projected onto transitive dependencies of `stop_variable`.
#[derive(Clone, Debug)]
pub enum DateSlice {
    /// No operation in the tree writes to `stop_variable` or its dependencies.
    ConstantNever,
    /// Reduced `RegionIr` whose outputs outside `mapping` are omitted.
    Projected {
        sliced_ir: Arc<RegionIr>,
        mapping: Vec<u32>,
        sliced_stop: usize,
    },
}

impl DateSlice {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        match self {
            Self::ConstantNever => core::mem::size_of::<Self>(),
            Self::Projected {
                sliced_ir, mapping, ..
            } => core::mem::size_of::<Self>() + mapping.capacity() * 4 + sliced_ir.approx_bytes(),
        }
    }
}

/// Per-`IrHash` cached STOP acceleration data stored inside `Pool::hier_cache`.
#[derive(Clone, Debug, Default)]
pub struct StopCacheEntry {
    pub dag_bound: Option<Option<(u64, bool)>>,
    pub support_edges: FxHashMap<u64, (u64, i32)>,
    pub date_slices: FxHashMap<usize, Option<DateSlice>>,
}

impl StopCacheEntry {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        let mut total = core::mem::size_of::<Self>()
            + self.support_edges.capacity() * (8 + 16)
            + self.date_slices.capacity() * (8 + core::mem::size_of::<Option<DateSlice>>());
        for slice in self.date_slices.values().flatten() {
            total += slice.approx_bytes();
        }
        total
    }
}

#[derive(Clone, Copy)]
struct Atom {
    gates: u128,
    resets: u128,
    outputs: u128,
}

#[inline]
fn mask_u128(vars: &[u32]) -> Option<u128> {
    let mut m = 0u128;
    for &v in vars {
        if v >= 128 {
            return None;
        }
        m |= 1u128 << v;
    }
    Some(m)
}

fn add_mapped_mask(vars: &[u32], map: &[u32], dst: &mut u128) -> Option<()> {
    for &v in vars {
        let pv = map[v as usize];
        if pv >= 128 {
            return None;
        }
        *dst |= 1u128 << pv;
    }
    Some(())
}

fn collect_child_io(region: &RegionIr, map: &[u32]) -> Option<(u128, u128)> {
    let (mut consumed, mut produced) = (0u128, 0u128);
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    add_mapped_mask(op.src_slice(), map, &mut consumed)?;
                    add_mapped_mask(op.target_slice(), map, &mut produced)?;
                }
            }
            RegionItem::CallNode {
                timer,
                counter,
                child,
                local_to_parent,
                ..
            } => {
                add_mapped_mask(&[*timer], map, &mut consumed)?;
                if let Some(c) = *counter {
                    add_mapped_mask(&[c], map, &mut produced)?;
                }
                let sub_map: Vec<u32> =
                    local_to_parent.iter().map(|&lv| map[lv as usize]).collect();
                let (cc, cp) = collect_child_io(child, &sub_map)?;
                consumed |= cc;
                produced |= cp;
            }
        }
    }
    Some((consumed, produced))
}

fn schedule_dag(deps: &[u64], count_actions: bool) -> Option<u64> {
    let n = deps.len();
    let (mut last, mut placed, mut result) = (vec![1u64; n], 0u64, 0u64);
    let mut ready: Vec<usize> = (0..n).collect();
    while !ready.is_empty() {
        let (mut waiting, before) = (Vec::new(), placed);
        for &i in &ready {
            let mut sources = deps[i];
            if sources & !placed != 0 {
                waiting.push(i);
                continue;
            }
            let mut bound = 1u64;
            while sources != 0 {
                let j = sources.trailing_zeros() as usize;
                sources &= sources - 1;
                bound = if count_actions {
                    bound.saturating_add(last[j])
                } else {
                    bound.max(last[j] + u64::from(j > i))
                };
            }
            result = if count_actions {
                result.saturating_add(bound)
            } else {
                result.max(bound)
            };
            if result > MAX_DAG_BOUND {
                return None;
            }
            last[i] = bound;
            placed |= 1u64 << i;
        }
        if placed == before {
            return None;
        }
        ready = waiting;
    }
    Some(result)
}

fn opt_bit_u128(v: Option<u32>) -> Option<u128> {
    match v {
        Some(x) if x < 128 => Some(1u128 << x),
        Some(_) => None,
        None => Some(0),
    }
}

/// Compute a certified pass horizon `bound` via arrival + recharge DAG (`<= 64` root atoms).
#[must_use]
pub fn activation_bound(region: &RegionIr) -> Option<(u64, bool)> {
    if region.width > 128 {
        return None;
    }
    let (mut atoms, mut simple) = (Vec::new(), true);
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    if atoms.len() >= MAX_DAG_ATOMS {
                        return None;
                    }
                    let (s, g, o) = (
                        mask_u128(op.src_slice())?,
                        mask_u128(op.guard_slice())?,
                        mask_u128(op.target_slice())?,
                    );
                    if (s | g) & o != 0 {
                        return None;
                    }
                    atoms.push(Atom {
                        gates: s | g,
                        resets: s,
                        outputs: o,
                    });
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                if atoms.len() >= MAX_DAG_ATOMS || *timer >= 128 {
                    return None;
                }
                simple &= child.flat_ops().is_some_and(|ops| ops.len() == 1);
                let (consumed, produced) = collect_child_io(child, local_to_parent)?;
                let (tb, gb, cb) = (
                    1u128 << *timer,
                    opt_bit_u128(*guard)?,
                    opt_bit_u128(*counter)?,
                );
                let (gates, resets, outputs) = (tb | gb, tb | (gb & consumed), cb | produced);
                if gates & outputs != 0 {
                    return None;
                }
                atoms.push(Atom {
                    gates,
                    resets,
                    outputs,
                });
            }
        }
    }
    let n = atoms.len();
    if n == 0 {
        return Some((0, simple));
    }
    let mut writers = [0u64; 128];
    for (idx, a) in atoms.iter().enumerate() {
        let mut out = a.outputs;
        while out != 0 {
            let v = out.trailing_zeros() as usize;
            out &= out - 1;
            writers[v] |= 1u64 << idx;
        }
    }
    let (mut arrival, mut recharge) = (vec![0u64; n], vec![0u64; n]);
    for (idx, a) in atoms.iter().enumerate() {
        let (own, mut g) = (!(1u64 << idx), a.gates);
        while g != 0 {
            let v = g.trailing_zeros() as usize;
            g &= g - 1;
            let srcs = writers[v] & own;
            arrival[idx] |= srcs;
            if (a.resets >> v) & 1 != 0 {
                recharge[idx] |= srcs;
            }
        }
    }
    for i in 0..n {
        let mut srcs = recharge[i] & ((1u64 << i) - 1);
        while srcs != 0 {
            let j = srcs.trailing_zeros() as usize;
            srcs &= srcs - 1;
            if (recharge[j] >> i) & 1 != 0 {
                return None;
            }
        }
    }
    let bound = schedule_dag(&arrival, false).or_else(|| {
        (arrival != recharge)
            .then(|| schedule_dag(&recharge, true))
            .flatten()
    })?;
    Some((bound, simple))
}

#[derive(Clone)]
enum FlatEvent {
    Op(
        SmallVec<[u32; 2]>,
        SmallVec<[u32; 2]>,
        SmallVec<[u32; 2]>,
        Option<usize>,
    ),
    CallStart(u32, Option<u32>, Option<u32>, Option<usize>),
    CallEnd,
}

fn flatten_events(
    region: &RegionIr,
    map: &[u32],
    parent: Option<usize>,
    out: &mut Vec<FlatEvent>,
) -> bool {
    for item in &region.items {
        if out.len() >= MAX_SLICE_EVENTS {
            return false;
        }
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    if out.len() >= MAX_SLICE_EVENTS {
                        return false;
                    }
                    out.push(FlatEvent::Op(
                        op.src_slice().iter().map(|&v| map[v as usize]).collect(),
                        op.guard_slice().iter().map(|&v| map[v as usize]).collect(),
                        op.target_slice().iter().map(|&v| map[v as usize]).collect(),
                        parent,
                    ));
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                let start_pc = out.len();
                out.push(FlatEvent::CallStart(
                    map[*timer as usize],
                    guard.map(|g| map[g as usize]),
                    counter.map(|c| map[c as usize]),
                    parent,
                ));
                let sub_map: Vec<u32> =
                    local_to_parent.iter().map(|&lv| map[lv as usize]).collect();
                if !flatten_events(child, &sub_map, Some(start_pc), out)
                    || out.len() >= MAX_SLICE_EVENTS
                {
                    return false;
                }
                out.push(FlatEvent::CallEnd);
            }
        }
    }
    true
}

fn push_unique_vars(
    vars: impl Iterator<Item = u32>,
    blocked: &BTreeSet<u32>,
    seen: &mut FxHashSet<u32>,
    order: &mut Vec<u32>,
) {
    for v in vars {
        if !blocked.contains(&v) && seen.insert(v) {
            order.push(v);
        }
    }
}

pub(crate) fn collect_node_order(
    nodes: &[Node],
    blocked: &BTreeSet<u32>,
    seen: &mut FxHashSet<u32>,
    order: &mut Vec<u32>,
) {
    for node in nodes {
        match node {
            Node::Ordinary(r) => push_unique_vars(
                r.sources.iter().chain(&r.guards).chain(&r.targets).copied(),
                blocked,
                seen,
                order,
            ),
            Node::Call { header: h, body } => {
                push_unique_vars(
                    h.sources.iter().chain(&h.guards).chain(&h.targets).copied(),
                    blocked,
                    seen,
                    order,
                );
                let mut cb = blocked.clone();
                cb.extend(h.sources.iter().chain(&h.targets).copied());
                collect_node_order(body, &cb, seen, order);
            }
        }
    }
}

/// Backward call-tree `stop` slicing: collapse child calls whose body cannot affect
/// live transitive dependencies of `stop_var`, preserving timer drain & counter updates.
#[must_use]
pub fn compute_date_slice(region: &RegionIr, stop_var: usize) -> Option<DateSlice> {
    let id_map: Vec<u32> = (0..region.width as u32).collect();
    let mut events = Vec::new();
    if !flatten_events(region, &id_map, None, &mut events) {
        return None;
    }

    let mut writers = vec![Vec::new(); region.width];
    for (pc, ev) in events.iter().enumerate() {
        match ev {
            FlatEvent::Op(src, _, tgt, _) => src
                .iter()
                .chain(tgt.iter())
                .for_each(|&v| writers[v as usize].push(pc)),
            FlatEvent::CallStart(t, _, c, _) => {
                writers[*t as usize].push(pc);
                if let Some(cv) = *c {
                    writers[cv as usize].push(pc);
                }
            }
            FlatEvent::CallEnd => {}
        }
    }

    let (mut live, mut pending, mut keep) = (
        vec![false; region.width],
        vec![stop_var],
        vec![false; events.len()],
    );
    live[stop_var] = true;
    let mark = |u: u32, live: &mut [bool], pending: &mut Vec<usize>| {
        if !live[u as usize] {
            live[u as usize] = true;
            pending.push(u as usize);
        }
    };
    while let Some(v) = pending.pop() {
        for &start_pc in &writers[v] {
            let mut cur = Some(start_pc);
            while let Some(pc) = cur {
                if keep[pc] {
                    break;
                }
                keep[pc] = true;
                match &events[pc] {
                    FlatEvent::Op(src, grd, _, parent) => {
                        src.iter()
                            .chain(grd.iter())
                            .for_each(|&u| mark(u, &mut live, &mut pending));
                        cur = *parent;
                    }
                    FlatEvent::CallStart(t, g, _, parent) => {
                        core::iter::once(*t)
                            .chain(*g)
                            .for_each(|u| mark(u, &mut live, &mut pending));
                        cur = *parent;
                    }
                    FlatEvent::CallEnd => unreachable!(),
                }
            }
        }
    }
    if live.iter().filter(|&&b| b).count() >= region.width
        && events
            .iter()
            .enumerate()
            .all(|(i, ev)| matches!(ev, FlatEvent::CallEnd) || keep[i])
    {
        return None;
    }

    type Frame = (Row, Vec<Node>);
    let (mut root_nodes, mut stack): (Vec<Node>, Vec<Option<Frame>>) = (Vec::new(), Vec::new());
    let push_node = |stack: &mut [Option<Frame>], roots: &mut Vec<Node>, node: Node| {
        if let Some(p) = stack.iter_mut().rev().find_map(|s| s.as_mut()) {
            p.1.push(node);
        } else {
            roots.push(node);
        }
    };
    for (pc, ev) in events.iter().enumerate() {
        match ev {
            FlatEvent::CallEnd => {
                if let Some((h, b)) = stack.pop().flatten() {
                    let n = if b.is_empty() {
                        Node::Ordinary(h)
                    } else {
                        Node::Call { header: h, body: b }
                    };
                    push_node(&mut stack, &mut root_nodes, n);
                }
            }
            FlatEvent::CallStart(t, g, c, _) if keep[pc] => {
                let tgts: SmallVec<[u32; 2]> =
                    c.filter(|&cv| live[cv as usize]).into_iter().collect();
                let grds: SmallVec<[u32; 2]> = (*g).into_iter().collect();
                stack.push(Some((Row::new(smallvec![*t], grds, tgts), Vec::new())));
            }
            FlatEvent::CallStart(..) => stack.push(None),
            FlatEvent::Op(src, grd, tgt, _) if keep[pc] => {
                let tgts: SmallVec<[u32; 2]> =
                    tgt.iter().copied().filter(|&v| live[v as usize]).collect();
                push_node(
                    &mut stack,
                    &mut root_nodes,
                    Node::Ordinary(Row::new(src.clone(), grd.clone(), tgts)),
                );
            }
            FlatEvent::Op(..) => {}
        }
    }
    if root_nodes.is_empty() {
        return Some(DateSlice::ConstantNever);
    }
    let (mut seen_vars, mut mapping) = (FxHashSet::default(), Vec::new());
    collect_node_order(&root_nodes, &BTreeSet::new(), &mut seen_vars, &mut mapping);
    let sliced_stop = mapping.iter().position(|&v| v == stop_var as u32)?;
    let sliced_ir = lower_tree(&root_nodes).ok()?;
    (sliced_ir.width == mapping.len()).then_some(DateSlice::Projected {
        sliced_ir,
        mapping,
        sliced_stop,
    })
}

enum SupportStep {
    Op(u64, u64, u64),
    Call {
        timer: u32,
        guard: u64,
        counter: u64,
        child: Vec<SupportStep>,
        l2p: Vec<u32>,
    },
}

fn compile_support_code(region: &RegionIr, count: &mut usize) -> Option<Vec<SupportStep>> {
    let mut out = Vec::new();
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    *count += 1;
                    if *count > MAX_SUPPORT_OPS {
                        return None;
                    }
                    let sm = slice_mask(op.src_slice());
                    out.push(SupportStep::Op(
                        sm,
                        sm | slice_mask(op.guard_slice()),
                        slice_mask(op.target_slice()),
                    ));
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                *count += 1;
                if *count > MAX_SUPPORT_OPS {
                    return None;
                }
                out.push(SupportStep::Call {
                    timer: *timer,
                    guard: guard.map_or(0, |g| 1u64 << g),
                    counter: counter.map_or(0, |c| 1u64 << c),
                    child: compile_support_code(child, count)?,
                    l2p: local_to_parent.clone(),
                });
            }
        }
    }
    Some(out)
}

#[inline]
fn slice_mask(vars: &[u32]) -> u64 {
    vars.iter().fold(0u64, |m, &v| m | (1u64 << v))
}

fn step_support_code(steps: &[SupportStep], mut mask: u64, work: &mut i32) -> Option<u64> {
    for step in steps {
        *work -= 1;
        if *work < 0 {
            return None;
        }
        match step {
            SupportStep::Op(src, need, tgt) => {
                if (mask & *need) == *need {
                    mask = (mask & !*src) | *tgt;
                }
            }
            SupportStep::Call {
                timer,
                guard,
                counter,
                child,
                l2p,
            } => {
                let tbit = 1u64 << *timer;
                let need = tbit | *guard;
                if (mask & need) != need {
                    continue;
                }
                let cmask = l2p
                    .iter()
                    .enumerate()
                    .fold(0u64, |m, (li, &pv)| m | (((mask >> pv) & 1) << li));
                let reached = step_support_code(child, cmask, work)?;
                let mut pr = mask;
                for (li, &pv) in l2p.iter().enumerate() {
                    if (reached >> li) & 1 != 0 {
                        pr |= 1u64 << pv;
                    } else {
                        pr &= !(1u64 << pv);
                    }
                }
                if (pr & *guard) != *guard
                    || (reached != cmask && step_support_code(child, reached, work)? != reached)
                {
                    return None;
                }
                mask = (pr & !tbit) | *counter;
            }
        }
    }
    Some(mask)
}

/// Multi-level `u64` support-mask stepping (`depth <= 8, width <= 64`), aborting cleanly to
/// full evaluation on ambiguous partial payments or periodic child supports.
pub fn first_support_zero(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_var: usize,
) -> Option<StopResult> {
    if region.has_deltas || region.width > 64 || region.depth > 8 || steps < &Nat::from_u64(2) {
        return None;
    }
    let code = compile_support_code(region, &mut 0)?;
    let mut mask =
        initial.iter().enumerate().fold(
            0u64,
            |m, (i, v)| if v.is_zero() { m } else { m | (1u64 << i) },
        );
    let stop_bit = 1u64 << stop_var;
    let mut seen = FxHashSet::default();
    seen.insert(mask);
    let mut work = MAX_SUPPORT_WORK;
    let bound = steps
        .to_u64()
        .map_or(MAX_SUPPORT_BOUND, |s| s.min(MAX_SUPPORT_BOUND));

    for elapsed in 1..=bound {
        if let Some((next_mask, cost)) = pool.lookup_hier_support_edge(region.ir_hash, mask) {
            work -= cost;
            if work < 0 {
                return None;
            }
            mask = next_mask;
        } else {
            let before = work;
            let next_mask = step_support_code(&code, mask, &mut work)?;
            pool.insert_hier_support_edge(
                region.ir_hash,
                mask,
                next_mask,
                before - work,
                MAX_CACHED_SUPPORT_EDGES,
            );
            mask = next_mask;
        }
        if (mask & stop_bit) == 0 {
            return Some(StopResult::Found(Nat::from_u64(elapsed)));
        }
        if !seen.insert(mask) {
            return Some(StopResult::Never);
        }
    }
    None
}

/// Evaluate only the backward dependency slice of `stop_var`, avoiding `BitBudget` overflows
/// on unrelated child variables (`8, 9, 10, 11` in `stop_dag_10279_T2p96`).
pub fn try_date_slice_eval(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_var: usize,
) -> Result<Option<EvalResult>, EvalError> {
    let Some(slice) =
        pool.get_or_build_date_slice(region, stop_var, MAX_CACHED_DATE_SLICES, || {
            compute_date_slice(region, stop_var)
        })
    else {
        return Ok(None);
    };
    match slice {
        DateSlice::ConstantNever => Ok(Some(EvalResult {
            values: initial.to_vec(),
            steps: steps.clone(),
            first_zero: StopResult::Never,
            terminated: false,
        })),
        DateSlice::Projected {
            sliced_ir,
            mapping,
            sliced_stop,
        } => {
            let sub_in: Vec<Nat> = mapping
                .iter()
                .map(|&pv| initial[pv as usize].clone())
                .collect();
            let sub_res =
                eval_region_with_pool(pool, &sliced_ir, &sub_in, steps, Some(sliced_stop))?;
            let mut out = initial.to_vec();
            for (val, &pv) in sub_res.values.into_iter().zip(mapping.iter()) {
                out[pv as usize] = val;
            }
            Ok(Some(EvalResult {
                values: out,
                steps: sub_res.steps,
                first_zero: sub_res.first_zero,
                terminated: sub_res.terminated,
            }))
        }
    }
}

/// Certified `activation_bound` lookup cached in `Pool::hier_cache`.
pub fn cached_activation_bound(pool: &mut Pool, region: &RegionIr) -> Option<(u64, bool)> {
    pool.get_or_build_dag_bound(region.ir_hash, || activation_bound(region))
}

/// Pure STOP query (`first_zero_until`) combining DAG bound, `u64` support-mask stepping,
/// backward `date_slice`, and full evaluation fallback.
pub fn first_zero_until(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_var: usize,
) -> Result<StopResult, EvalError> {
    if initial.len() != region.width {
        return Err(EvalError::InvalidInput(format!(
            "expected {} initial values, got {}",
            region.width,
            initial.len()
        )));
    }
    if stop_var >= region.width {
        return Err(EvalError::InvalidInput(format!(
            "stop_variable {stop_var} out of range {}",
            region.width
        )));
    }
    if initial[stop_var].is_zero() {
        return Ok(StopResult::Found(Nat::ZERO));
    }
    if steps.is_zero() {
        return Ok(StopResult::UpTo(Nat::ZERO));
    }
    if !region.ports.consumes.contains(&(stop_var as u32)) {
        return Ok(StopResult::Never);
    }

    let (mut eff_steps, mut dag_proven, mut simple_dag) = (steps.clone(), false, false);
    if steps.to_u64().is_none_or(|t| t >= 8) {
        if let Some((bound, simple)) = cached_activation_bound(pool, region) {
            let bound_nat = Nat::from_u64(bound);
            if steps >= &bound_nat {
                (eff_steps, dag_proven, simple_dag) = (bound_nat, true, simple);
            }
        }
    }
    if !simple_dag {
        if let Some(sr) = first_support_zero(pool, region, initial, &eff_steps, stop_var) {
            return Ok(sr);
        }
    }
    let budget_upto = match crate::pool::stop_fast::try_first_zero_fast(
        pool, region, initial, &eff_steps, stop_var,
    )? {
        crate::pool::stop_fast::FastStopOutcome::Resolved(sr) => {
            return Ok(if dag_proven && matches!(sr, StopResult::UpTo(_)) {
                StopResult::Never
            } else {
                sr
            });
        }
        crate::pool::stop_fast::FastStopOutcome::Fallback { budget_upto } => budget_upto,
    };
    let eval_res = match try_date_slice_eval(pool, region, initial, &eff_steps, stop_var) {
        Ok(Some(r)) => Ok(r),
        Ok(None) => eval_region_with_pool(pool, region, initial, &eff_steps, Some(stop_var)),
        Err(e) => Err(e),
    };
    let res = match eval_res {
        Ok(r) => r,
        Err(EvalError::Budget(_)) if budget_upto.is_some() => {
            return Ok(if dag_proven {
                StopResult::Never
            } else {
                StopResult::UpTo(budget_upto.unwrap())
            });
        }
        Err(e) => return Err(e),
    };
    Ok(if dag_proven && !res.terminated {
        StopResult::Never
    } else {
        res.first_zero
    })
}

#[inline]
pub(crate) fn finish_with_stop_guards(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    res: Result<EvalResult, EvalError>,
) -> Result<EvalResult, EvalError> {
    let Some(sv) = stop_variable else {
        return res;
    };
    match res {
        Err(EvalError::Budget(_)) => {
            if let Some(sliced) = try_date_slice_eval(pool, region, initial, steps, sv)? {
                return Ok(sliced);
            }
            res
        }
        Ok(mut er) => {
            if matches!(er.first_zero, StopResult::UpTo(_))
                && (!region.ports.consumes.contains(&(sv as u32))
                    || cached_dag_allows_never(pool, region, steps))
            {
                er.first_zero = StopResult::Never;
            }
            Ok(er)
        }
        err => err,
    }
}

#[inline]
pub(crate) fn cached_dag_allows_never(pool: &mut Pool, region: &RegionIr, steps: &Nat) -> bool {
    steps.to_u64().is_none_or(|t| t >= 8)
        && cached_activation_bound(pool, region).is_some_and(|(b, _)| steps >= &Nat::from_u64(b))
}

#[cfg(test)]
mod tests {
    use super::*;
    use blind_bigint::BitBudget;
    use blind_codec::{decode, Limits, Node, Row};
    use blind_ir::lower_tree;
    use smallvec::SmallVec;

    fn nats(vs: &[u64]) -> Vec<Nat> {
        vs.iter().map(|&v| Nat::from_u64(v)).collect()
    }
    fn r(s: &[u32], g: &[u32], t: &[u32]) -> Row {
        Row::new(
            SmallVec::from_slice(s),
            SmallVec::from_slice(g),
            SmallVec::from_slice(t),
        )
    }

    #[test]
    fn stop_dag_10279_and_1633_t2p96_found_one_and_budget_survival() {
        let huge = Nat::from_decimal_str("79228162514264337593543950336").unwrap();
        let mut pool = Pool::default();

        let p10279 = Nat::from_decimal_str("10279734969952476039292748565").unwrap();
        let ir1 =
            Arc::new(lower_tree(&decode(&p10279, &Limits::default(), None).unwrap()).unwrap());
        let in1 = nats(&[1, 0, 64, 0, 1, 0, 0, 0, 1, 0, 0, 0]);
        let ev1 = pool.evaluate(&ir1, &in1, &huge, Some(4)).unwrap();
        assert_eq!(
            (ev1.first_zero, ev1.steps),
            (StopResult::Found(Nat::ONE), Nat::ONE)
        );
        assert_eq!(
            pool.first_zero_until(&ir1, &in1, &huge, 4).unwrap(),
            StopResult::Found(Nat::ONE)
        );

        let p1633 = Nat::from_decimal_str("1633003711143709914739201").unwrap();
        let ir2 = Arc::new(lower_tree(&decode(&p1633, &Limits::default(), None).unwrap()).unwrap());
        let in2 = nats(&[64, 0, 1, 0, 0, 0, 1, 0, 0, 0]);
        assert_eq!(
            pool.evaluate(&ir2, &in2, &huge, Some(2))
                .unwrap()
                .first_zero,
            StopResult::Found(Nat::ONE)
        );
        assert_eq!(
            pool.first_zero_until(&ir2, &in2, &huge, 2).unwrap(),
            StopResult::Found(Nat::ONE)
        );

        // Tight BitBudget (80 bits): var 4 (2^64 = 65 bits) fits, while var 8 inside Call(4->7) overflows!
        // date_slice drops unreachable var 8 and succeeds with Found(1)!
        let mut tight = Pool::new(crate::types::PoolConfig {
            bit_budget: BitBudget {
                max_value_bits: Some(80),
                ..BitBudget::default()
            },
            ..Default::default()
        });
        assert!(matches!(
            tight.evaluate(&ir1, &in1, &huge, None),
            Err(EvalError::Budget(_))
        ));
        assert_eq!(
            tight
                .evaluate(&ir1, &in1, &huge, Some(4))
                .unwrap()
                .first_zero,
            StopResult::Found(Nat::ONE)
        );

        // Live dependency overflow MUST still return Err(Budget)
        let live_ir = lower_tree(&[Node::Call {
            header: r(&[0], &[], &[1]),
            body: vec![
                Node::Ordinary(r(&[2], &[], &[3, 4])),
                Node::Ordinary(r(&[3], &[], &[2])),
                Node::Ordinary(r(&[4], &[], &[2])),
            ],
        }])
        .unwrap();
        assert!(matches!(
            tight.evaluate(&live_ir, &nats(&[100, 0, 1, 0, 0]), &huge, Some(2)),
            Err(EvalError::Budget(_))
        ));
    }

    #[test]
    fn dag_bound_never_and_multilevel_support_mask_stepping() {
        let huge = Nat::from_decimal_str("79228162514264337593543950336").unwrap();
        let mut pool = Pool::default();
        // Call runs on pass 2 after 0->1 arms Call's timer, so var 3 drains at step 2.
        let ir = lower_tree(&[
            Node::Call {
                header: r(&[1], &[], &[2]),
                body: vec![Node::Ordinary(r(&[3], &[], &[4]))],
            },
            Node::Ordinary(r(&[0], &[], &[1])),
            Node::Ordinary(r(&[4], &[], &[5])),
        ])
        .unwrap();
        assert!(activation_bound(&ir).is_some());
        let init = nats(&[0, 0, 1, 0, 5, 1]);
        assert_eq!(
            pool.first_zero_until(&ir, &init, &huge, 2).unwrap(),
            StopResult::Found(Nat::from_u64(2))
        );
        assert_eq!(
            pool.first_zero_until(&ir, &init, &huge, 5).unwrap(),
            StopResult::Never
        );

        let partial = lower_tree(&[
            Node::Call {
                header: r(&[0], &[2], &[1]),
                body: vec![Node::Ordinary(r(&[2], &[], &[3]))],
            },
            Node::Ordinary(r(&[4], &[], &[0])),
        ])
        .unwrap();
        let pin = nats(&[5, 1, 0, 0, 1]);
        assert!(first_support_zero(&mut pool, &partial, &pin, &huge, 0).is_none());
        assert_eq!(
            pool.evaluate(&partial, &pin, &huge, Some(0))
                .unwrap()
                .first_zero,
            StopResult::Never
        );
    }
}
