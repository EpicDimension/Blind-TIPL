use std::sync::Arc;

use blind_bigint::{BitBudget, Nat};
use blind_codec::{Node, Row};
use blind_ir::{
    lower_tree, prune_dead_at_cut, region_from_flat_ops, CompactOp, RegionIr, RegionItem,
};
use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::{smallvec, SmallVec};

use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

const MAX_MACRO_PASSES: usize = 6;
const MAX_EVENTS: usize = 256;
const MAX_EMITTED: usize = 512;
const MAX_PRIVATE: usize = 48;
const MAX_CLAUSES: usize = 32;

/// Certified exact upper bound on effective body passes of a `CallNode`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MacroBound {
    pub passes: usize,
    pub full: bool,
}

#[derive(Clone, Copy, Debug)]
enum Event {
    Flat(CompactOp),
    CallBegin {
        id: usize,
        timer: u32,
        guard: Option<u32>,
        counter: Option<u32>,
    },
    CallEnd,
}

struct Frame {
    call: Option<(usize, u32, Option<u32>, Option<u32>)>,
    events: Vec<Event>,
    flat: bool,
    touched: u128,
}

impl Frame {
    fn new(call: Option<(usize, u32, Option<u32>, Option<u32>)>) -> Self {
        Self {
            call,
            events: Vec::new(),
            flat: true,
            touched: 0,
        }
    }
}

#[inline]
fn mask_of(sl: &[u32]) -> u128 {
    sl.iter().fold(0u128, |m, &v| m | (1u128 << v))
}

#[inline]
fn mask_opt(v: Option<u32>) -> u128 {
    v.map_or(0, |x| 1u128 << x)
}

#[inline]
fn pair_or_one(a: u32, b: Option<u32>) -> SmallVec<[u32; 2]> {
    let mut v = smallvec![a];
    if let Some(x) = b.filter(|&x| x != a) {
        v.push(x);
        v.sort_unstable();
    }
    v
}

struct BitsIter(u128);
impl Iterator for BitsIter {
    type Item = usize;
    fn next(&mut self) -> Option<usize> {
        if self.0 == 0 {
            return None;
        }
        let tz = self.0.trailing_zeros() as usize;
        self.0 &= self.0 - 1;
        Some(tz)
    }
}

fn flatten_region(
    region: &RegionIr,
    map: &[u32],
    out: &mut Vec<Event>,
    next_id: &mut usize,
) -> bool {
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                if out.len() + ops.len() > MAX_EVENTS {
                    return false;
                }
                out.extend(ops.iter().map(|op| Event::Flat(op.remap(map))));
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                if out.len() + 2 > MAX_EVENTS {
                    return false;
                }
                let id = *next_id;
                *next_id += 1;
                out.push(Event::CallBegin {
                    id,
                    timer: map[*timer as usize],
                    guard: guard.map(|g| map[g as usize]),
                    counter: counter.map(|c| map[c as usize]),
                });
                let child_map: Vec<u32> =
                    local_to_parent.iter().map(|&pv| map[pv as usize]).collect();
                if !flatten_region(child, &child_map, out, next_id) || out.len() >= MAX_EVENTS {
                    return false;
                }
                out.push(Event::CallEnd);
            }
        }
    }
    true
}

/// Insert clause `c` ("at least one bit in `c` is currently 0") keeping minimal non-subsumed set.
fn insert_clause(clauses: &mut SmallVec<[u128; 32]>, c: u128) {
    if c == 0 || clauses.iter().any(|&old| (old & c) == old) {
        return;
    }
    clauses.retain(|old| (c & *old) != c);
    if clauses.len() < MAX_CLAUSES {
        clauses.push(c);
    } else if let Some((idx, _)) = clauses
        .iter()
        .enumerate()
        .max_by_key(|&(_, &old)| old.count_ones())
    {
        if c.count_ones() < clauses[idx].count_ones() {
            clauses[idx] = c;
        }
    }
}

/// Project `rows` onto `active` variables (variables read as source/guard or equal to `call_guard`),
/// dropping pure write-only sink targets while preserving exact firing & values on `active`.
fn project_active(
    rows: &[CompactOp],
    call_guard: Option<u32>,
) -> (Vec<u32>, Vec<CompactOp>, Vec<bool>) {
    let mut active_mask = mask_opt(call_guard);
    for op in rows {
        active_mask |= mask_of(op.src_slice()) | mask_of(op.guard_slice());
    }
    let active_vars: Vec<u32> = BitsIter(active_mask).map(|v| v as u32).collect();
    let max_v = active_vars.last().copied().unwrap_or(0) as usize + 1;
    let mut p2a = vec![u32::MAX; max_v];
    for (ai, &pv) in active_vars.iter().enumerate() {
        p2a[pv as usize] = ai as u32;
    }
    let mut writes_sink = Vec::with_capacity(rows.len());
    let mut proj = Vec::with_capacity(rows.len());
    for op in rows {
        let s: SmallVec<[u32; 2]> = op.src_slice().iter().map(|&v| p2a[v as usize]).collect();
        let g: SmallVec<[u32; 2]> = op.guard_slice().iter().map(|&v| p2a[v as usize]).collect();
        let mut t: SmallVec<[u32; 2]> = SmallVec::new();
        let mut has_sink = false;
        for &tv in op.target_slice() {
            if (tv as usize) < max_v && p2a[tv as usize] != u32::MAX {
                t.push(p2a[tv as usize]);
            } else {
                has_sink = true;
            }
        }
        writes_sink.push(has_sink);
        proj.push(CompactOp::from_slices(&s, &g, &t));
    }
    (active_vars, proj, writes_sink)
}

/// Exact clause-based multi-pass zero-flow certifier (supports deltas, guards, dead-sink projection).
fn clause_zero_flow_bound(
    active_ops: &[CompactOp],
    active_width: usize,
    guard_local: Option<usize>,
    full: bool,
) -> Option<MacroBound> {
    if active_width > 128 {
        return None;
    }
    let g_bit = guard_local.map(|g| 1u128 << g);
    let mut clauses: SmallVec<[u128; 32]> = SmallVec::new();
    for pass in 1..=(MAX_MACRO_PASSES + 1) {
        let mut live_ops = 0usize;
        for op in active_ops {
            let req = mask_of(op.src_slice()) | mask_of(op.guard_slice());
            if clauses.iter().any(|&c| (c & req) == c) {
                continue;
            }
            live_ops += 1;
            insert_clause(&mut clauses, req);
            let tgt = mask_of(op.target_slice());
            if tgt != 0 {
                clauses.retain(|c| (*c & tgt) == 0);
            }
        }
        if live_ops == 0 {
            return Some(MacroBound {
                passes: pass - 1,
                full,
            });
        }
        if pass <= MAX_MACRO_PASSES {
            if let Some(gb) = g_bit {
                if clauses.contains(&gb) {
                    return Some(MacroBound {
                        passes: pass,
                        full: false,
                    });
                }
            }
        }
    }
    None
}

/// Exact face-symbolic fixed-point certifier on projected active vars (non-delta ops),
/// verifying that every write-only sink target also receives zero flow after `bound` passes.
fn symbolic_active_bound(
    active_ops: &[CompactOp],
    active_width: usize,
    writes_sink: &[bool],
    guard_local: Option<usize>,
) -> Option<MacroBound> {
    if active_ops.len() > 32 || active_ops.iter().any(CompactOp::is_delta) {
        return None;
    }
    let conditional = active_ops.iter().any(|op| op.nguard > 0);
    if active_width > if conditional { 6 } else { 12 } {
        return None;
    }
    if active_width == 0 {
        return Some(MacroBound {
            passes: 0,
            full: true,
        });
    }
    type FaceRow = (usize, SmallVec<[usize; 2]>, SmallVec<[usize; 2]>, bool);
    let code: Vec<FaceRow> = active_ops
        .iter()
        .zip(writes_sink)
        .map(|(op, &ws)| {
            (
                op.sources[0] as usize,
                op.guard_slice().iter().map(|&g| g as usize).collect(),
                op.target_slice().iter().map(|&t| t as usize).collect(),
                ws,
            )
        })
        .collect();
    let all_mask = (1usize << active_width) - 1;
    let face_range = if conditional {
        0..=all_mask
    } else {
        all_mask..=all_mask
    };
    let (mut bound, mut full) = (0usize, true);
    for mask in face_range {
        if guard_local.is_some_and(|obs| (mask >> obs) & 1 == 0) {
            continue;
        }
        let mut state = [[0u128; 12]; 12];
        for (i, row) in state.iter_mut().enumerate().take(active_width) {
            if (mask >> i) & 1 != 0 {
                row[i] = 1;
            }
        }
        let mut converged = false;
        for elapsed in 1..=(MAX_MACRO_PASSES + 1) {
            let before = state;
            let mut sink_fired = false;
            for (s, gs, ts, ws) in &code {
                if state[*s][..active_width].iter().all(|&x| x == 0)
                    || gs
                        .iter()
                        .any(|&g| state[g][..active_width].iter().all(|&x| x == 0))
                {
                    continue;
                }
                if *ws {
                    sink_fired = true;
                }
                let amt = state[*s];
                state[*s] = [0u128; 12];
                for &t in ts {
                    for (dst, &src) in state[t][..active_width]
                        .iter_mut()
                        .zip(&amt[..active_width])
                    {
                        *dst = dst.checked_add(src)?;
                    }
                }
            }
            if let Some(obs) = guard_local {
                if state[obs][..active_width].iter().all(|&x| x == 0) {
                    if elapsed > MAX_MACRO_PASSES {
                        return None;
                    }
                    bound = bound.max(elapsed);
                    full = false;
                    converged = true;
                    break;
                }
            }
            if !sink_fired && before[..active_width] == state[..active_width] {
                bound = bound.max(elapsed - 1);
                if !conditional && guard_local.is_some_and(|obs| state[obs][obs] == 0) {
                    full = false;
                }
                converged = true;
                break;
            }
        }
        if !converged {
            return None;
        }
    }
    if !conditional && full {
        if let Some(obs) = guard_local {
            let mut state = [0u128; 12];
            state[obs] = 1;
            for _ in 0..bound {
                for (s, _, ts, _) in &code {
                    let amt = core::mem::take(&mut state[*s]);
                    for &t in ts {
                        state[t] = state[t].checked_add(amt)?;
                    }
                }
                if state[obs] == 0 {
                    full = false;
                    break;
                }
            }
        }
    }
    Some(MacroBound {
        passes: bound,
        full,
    })
}

/// DAG firing-bound fallback on projected active ops (handles acyclic delta + D0 chains).
fn dag_firing_bound(active_ops: &[CompactOp], full: bool) -> Option<MacroBound> {
    let n = active_ops.len();
    if n == 0 {
        return Some(MacroBound { passes: 0, full });
    }
    if n == 1 {
        return Some(MacroBound { passes: 1, full });
    }
    let (mut written, mut read) = (0u128, 0u128);
    let mut producers: FxHashMap<usize, Vec<usize>> = FxHashMap::default();
    let atoms: Vec<(u128, u128, u128)> = active_ops
        .iter()
        .enumerate()
        .map(|(i, op)| {
            let s = mask_of(op.src_slice());
            let g = mask_of(op.guard_slice());
            let t = mask_of(op.target_slice());
            written |= s | t;
            read |= s | g;
            for v in BitsIter(t) {
                producers.entry(v).or_default().push(i);
            }
            (s, g, t)
        })
        .collect();
    let mutable = written & read;
    let mut parent: Vec<usize> = (0..n).collect();
    fn find(p: &mut [usize], mut i: usize) -> usize {
        while p[i] != i {
            p[i] = p[p[i]];
            i = p[i];
        }
        i
    }
    let mut first: FxHashMap<usize, usize> = FxHashMap::default();
    let mut links = vec![Vec::new(); n];
    let mut remaining = Vec::with_capacity(n);
    let mut seen = Vec::new();
    for (i, &(s, g, t)) in atoms.iter().enumerate() {
        for v in BitsIter(mutable & (s | g | t)) {
            let fst = *first.entry(v).or_insert(i);
            let (ri, rf) = (find(&mut parent, i), find(&mut parent, fst));
            if ri != rf {
                parent[ri] = rf;
            }
        }
        seen.clear();
        for v in BitsIter(s) {
            if let Some(ps) = producers.get(&v) {
                for &p in ps {
                    if p != i && !seen.contains(&p) {
                        seen.push(p);
                    }
                }
            }
        }
        remaining.push(seen.len());
        seen.iter().for_each(|&p| links[p].push(i));
    }
    let mut counts = vec![1usize; n];
    let mut queue: Vec<usize> = (0..n).filter(|&i| remaining[i] == 0).collect();
    let mut totals: FxHashMap<usize, usize> = FxHashMap::default();
    let mut idx = 0;
    while idx < queue.len() {
        let i = queue[idx];
        idx += 1;
        let grp = find(&mut parent, i);
        let total = totals.get(&grp).copied().unwrap_or(0) + counts[i];
        if total > MAX_MACRO_PASSES {
            return None;
        }
        totals.insert(grp, total);
        for &j in &links[i] {
            counts[j] += counts[i];
            remaining[j] -= 1;
            if remaining[j] == 0 {
                queue.push(j);
            }
        }
    }
    (queue.len() == n).then(|| MacroBound {
        passes: totals.values().copied().max().unwrap_or(0),
        full,
    })
}

/// Pre-prune dead ops and certify an exact `MacroBound` (`passes <= 6`) for a flat callee body.
#[must_use]
pub fn certify_flat_callee_bound(
    ops: &[CompactOp],
    width: usize,
    call_guard: Option<u32>,
) -> Option<(Vec<CompactOp>, MacroBound)> {
    let pruned = prune_dead_at_cut(ops, width);
    if pruned.is_empty() {
        return Some((
            pruned,
            MacroBound {
                passes: 0,
                full: true,
            },
        ));
    }
    let full = call_guard.is_none_or(|g| !pruned.iter().any(|op| op.src_slice().contains(&g)));
    if pruned.len() == 1 {
        return Some((pruned, MacroBound { passes: 1, full }));
    }
    if let Some(g) = call_guard {
        let g_targeted = pruned.iter().any(|op| op.target_slice().contains(&g));
        if !g_targeted
            && pruned
                .iter()
                .any(|op| !op.is_delta() && op.sources[0] == g && op.nguard == 0)
        {
            return Some((
                pruned,
                MacroBound {
                    passes: 1,
                    full: false,
                },
            ));
        }
    }
    let (active_vars, active_ops, writes_sink) = project_active(&pruned, call_guard);
    let guard_local = call_guard.and_then(|g| active_vars.binary_search(&g).ok());
    if let Some(b) = clause_zero_flow_bound(&active_ops, active_vars.len(), guard_local, full) {
        return Some((pruned, b));
    }
    if let Some(b) = symbolic_active_bound(
        &active_ops,
        active_vars.len(),
        &writes_sink,
        if full { None } else { guard_local },
    ) {
        return Some((pruned, b));
    }
    dag_firing_bound(&active_ops, full).map(|b| (pruned, b))
}

fn emit_gated(rows: &[CompactOp], flag: u32, scratch: u32, out: &mut Vec<CompactOp>) {
    for &op in rows {
        if op.nguard < 2 {
            let gs = pair_or_one(flag, op.guard_slice().first().copied());
            out.push(CompactOp::from_slices(
                op.src_slice(),
                &gs,
                op.target_slice(),
            ));
        } else {
            out.push(CompactOp::from_slices(
                &[flag],
                op.guard_slice(),
                &[scratch],
            ));
            out.push(CompactOp::from_slices(
                op.src_slice(),
                &[scratch],
                op.target_slice(),
            ));
            out.push(CompactOp::from_slices(&[scratch], &[], &[flag]));
        }
    }
}

fn emit_macro(
    timer: u32,
    guard: Option<u32>,
    counter: Option<u32>,
    rows: &[CompactOp],
    bound: MacroBound,
    base: u32,
) -> Vec<CompactOp> {
    let g_sl: SmallVec<[u32; 1]> = guard.into_iter().collect();
    let c_sl: SmallVec<[u32; 1]> = counter.into_iter().collect();
    let header = CompactOp::from_slices(&[timer], &g_sl, &c_sl);
    if bound.passes == 0 {
        return vec![header];
    }
    if bound.passes == 1 && bound.full {
        let gates = (1u128 << timer) | mask_opt(guard);
        let can_direct = rows.iter().all(|op| {
            (gates & (mask_of(op.src_slice()) | mask_of(op.target_slice()))) == 0
                && (gates | mask_of(op.guard_slice())).count_ones() <= 2
        });
        if can_direct {
            let mut out: Vec<CompactOp> = rows
                .iter()
                .map(|op| {
                    let gs: SmallVec<[u32; 2]> = BitsIter(gates | mask_of(op.guard_slice()))
                        .map(|v| v as u32)
                        .collect();
                    CompactOp::from_slices(op.src_slice(), &gs, op.target_slice())
                })
                .collect();
            out.push(header);
            return out;
        }
        let (unit, flag, scratch) = (base, base + 2, base + 3);
        let mut out = Vec::with_capacity(rows.len() * 3 + 3);
        out.push(CompactOp::from_slices(
            &[unit],
            &pair_or_one(timer, guard),
            &[flag],
        ));
        emit_gated(rows, flag, scratch, &mut out);
        out.push(CompactOp::from_slices(&[flag], &[], &[unit]));
        out.push(header);
        return out;
    }
    let (unit, back, flag, scratch) = (base, base + 1, base + 2, base + 3);
    let mut micro = Vec::with_capacity(rows.len() * 3 + 3);
    let mut debit_src = [timer, unit];
    debit_src.sort_unstable();
    micro.push(CompactOp::from_slices(&debit_src, &g_sl, &[back, flag]));
    micro.push(CompactOp::from_slices(&[back], &[], &[unit]));
    emit_gated(rows, flag, scratch, &mut micro);
    micro.push(CompactOp::from_slices(&[flag], &[], &c_sl));
    let mut out = Vec::with_capacity(micro.len() * bound.passes + 1);
    for _ in 0..bound.passes {
        out.extend_from_slice(&micro);
    }
    out.push(header);
    out
}

fn events_to_nodes(events: &[Event], idx: &mut usize) -> Vec<Node> {
    let mut nodes = Vec::new();
    let sv = |sl: &[u32]| sl.iter().copied().collect::<SmallVec<[u32; 2]>>();
    let opt = |v: Option<u32>| v.into_iter().collect::<SmallVec<[u32; 2]>>();
    while *idx < events.len() {
        match events[*idx] {
            Event::Flat(op) => {
                *idx += 1;
                nodes.push(Node::Ordinary(Row::new(
                    sv(op.src_slice()),
                    sv(op.guard_slice()),
                    sv(op.target_slice()),
                )));
            }
            Event::CallBegin {
                timer,
                guard,
                counter,
                ..
            } => {
                *idx += 1;
                let body = events_to_nodes(events, idx);
                nodes.push(Node::Call {
                    header: Row::new(smallvec![timer], opt(guard), opt(counter)),
                    body,
                });
            }
            Event::CallEnd => {
                *idx += 1;
                break;
            }
        }
    }
    nodes
}

fn timer_bounds(events: &[Event], width: usize, initial: &[Nat]) -> FxHashSet<usize> {
    let mut targets: Vec<Vec<usize>> = vec![Vec::new(); width];
    for (pc, ev) in events.iter().enumerate() {
        match *ev {
            Event::Flat(op) => op
                .target_slice()
                .iter()
                .for_each(|&t| targets[t as usize].push(pc)),
            Event::CallBegin {
                counter: Some(c), ..
            } => targets[c as usize].push(pc),
            _ => {}
        }
    }
    let mut bounded = FxHashSet::default();
    for (pc, ev) in events.iter().enumerate() {
        let Event::CallBegin {
            id, timer, counter, ..
        } = *ev
        else {
            continue;
        };
        let ok = if targets[timer as usize].is_empty() {
            true
        } else if let Some(c) = counter {
            targets[timer as usize]
                .iter()
                .chain(targets[c as usize].iter())
                .all(|&i| {
                    i == pc
                        || matches!(events[i], Event::Flat(op) if op.nsrc == 1 && op.ntarget == 1
                            && ((op.sources[0] == timer && op.targets[0] == c)
                                || (op.sources[0] == c && op.targets[0] == timer)))
                })
        } else {
            false
        };
        if ok {
            let budget = counter.map_or_else(
                || initial[timer as usize].clone(),
                |c| initial[timer as usize].add_ref(&initial[c as usize]),
            );
            if budget.to_u64().is_some_and(|v| v <= MAX_MACRO_PASSES as u64) {
                bounded.insert(id);
            }
        }
    }
    bounded
}

fn compile_macro_lowered(
    width: usize,
    events: &[Event],
    bounded: &FxHashSet<usize>,
) -> Option<(Arc<RegionIr>, Vec<u32>, bool)> {
    let mut stack = vec![Frame::new(None)];
    let mut changed = false;
    let mut next_priv = width as u32;

    for &ev in events {
        match ev {
            Event::Flat(op) => {
                let f = stack.last_mut().unwrap();
                f.events.push(Event::Flat(op));
                f.touched |=
                    mask_of(op.src_slice()) | mask_of(op.guard_slice()) | mask_of(op.target_slice());
            }
            Event::CallBegin {
                id,
                timer,
                guard,
                counter,
            } => {
                stack.push(Frame::new(Some((id, timer, guard, counter))));
            }
            Event::CallEnd => {
                let child = stack.pop().unwrap();
                let (id, timer, guard, counter) = child.call.unwrap();
                let parent = stack.last_mut().unwrap();
                let wiring_ok = ((child.touched >> timer) & 1) == 0
                    && counter.is_none_or(|c| c != timer && ((child.touched >> c) & 1) == 0)
                    && guard.is_none_or(|g| g != timer && counter != Some(g));
                if child.flat && wiring_ok {
                    let rows: Vec<CompactOp> = child
                        .events
                        .iter()
                        .filter_map(|e| match e {
                            Event::Flat(op) => Some(*op),
                            _ => None,
                        })
                        .collect();
                    let cur_w = next_priv as usize;
                    let bound = if cur_w <= 128 {
                        certify_flat_callee_bound(&rows, cur_w, guard).or_else(|| {
                            bounded.contains(&id).then(|| {
                                (
                                    prune_dead_at_cut(&rows, cur_w),
                                    MacroBound {
                                        passes: MAX_MACRO_PASSES,
                                        full: false,
                                    },
                                )
                            })
                        })
                    } else {
                        None
                    };
                    if let Some((pruned_rows, mb)) = bound {
                        let base = next_priv;
                        let macro_ops = emit_macro(timer, guard, counter, &pruned_rows, mb, base);
                        let uses_priv = macro_ops.iter().any(|op| {
                            op.src_slice()
                                .iter()
                                .chain(op.guard_slice())
                                .chain(op.target_slice())
                                .any(|&v| v >= base)
                        });
                        let new_priv = if uses_priv { base + 4 } else { base };
                        if parent.events.len() + macro_ops.len() <= MAX_EMITTED
                            && (new_priv as usize) <= width + MAX_PRIVATE
                            && (new_priv as usize) <= 128
                        {
                            next_priv = new_priv;
                            for op in &macro_ops {
                                parent.touched |= mask_of(op.src_slice())
                                    | mask_of(op.guard_slice())
                                    | mask_of(op.target_slice());
                            }
                            parent.events.extend(macro_ops.into_iter().map(Event::Flat));
                            changed = true;
                            continue;
                        }
                    }
                }
                parent.touched |=
                    child.touched | (1u128 << timer) | mask_opt(guard) | mask_opt(counter);
                parent.events.push(Event::CallBegin {
                    id,
                    timer,
                    guard,
                    counter,
                });
                parent.events.extend(child.events);
                parent.events.push(Event::CallEnd);
                parent.flat = false;
            }
        }
    }

    let root = &stack[0];
    if !changed || root.events.len() > MAX_EMITTED {
        return None;
    }
    let mut used_vars = Vec::new();
    for &ev in &root.events {
        match ev {
            Event::Flat(op) => used_vars.extend(
                op.src_slice()
                    .iter()
                    .chain(op.guard_slice())
                    .chain(op.target_slice())
                    .copied(),
            ),
            Event::CallBegin {
                timer,
                guard,
                counter,
                ..
            } => {
                used_vars.push(timer);
                used_vars.extend(guard);
                used_vars.extend(counter);
            }
            Event::CallEnd => {}
        }
    }
    used_vars.sort_unstable();
    used_vars.dedup();
    if used_vars.iter().filter(|&&v| v as usize >= width).count() > MAX_PRIVATE {
        return None;
    }
    let max_var = used_vars.last().copied().unwrap_or(0) as usize + 1;
    let mut lmap = vec![0u32; max_var];
    for (new_i, &old_v) in used_vars.iter().enumerate() {
        lmap[old_v as usize] = new_i as u32;
    }
    let remapped: Vec<Event> = root
        .events
        .iter()
        .map(|&ev| match ev {
            Event::Flat(op) => Event::Flat(op.remap(&lmap)),
            Event::CallBegin {
                id,
                timer,
                guard,
                counter,
            } => Event::CallBegin {
                id,
                timer: lmap[timer as usize],
                guard: guard.map(|g| lmap[g as usize]),
                counter: counter.map(|c| lmap[c as usize]),
            },
            Event::CallEnd => Event::CallEnd,
        })
        .collect();
    if root.flat {
        let flat_ops: Vec<CompactOp> = remapped
            .into_iter()
            .filter_map(|e| match e {
                Event::Flat(op) => Some(op),
                _ => None,
            })
            .collect();
        let final_ops = prune_dead_at_cut(&flat_ops, used_vars.len());
        Some((
            region_from_flat_ops(final_ops, used_vars.len()),
            used_vars,
            true,
        ))
    } else {
        let mut idx = 0;
        let nodes = events_to_nodes(&remapped, &mut idx);
        let ir = lower_tree(&nodes).ok()?;
        let mut ord = Vec::with_capacity(ir.width);
        crate::hierarchy::stop::collect_node_order(
            &nodes,
            &Default::default(),
            &mut Default::default(),
            &mut ord,
        );
        if ir.width != used_vars.len() || ord.len() != ir.width {
            return None;
        }
        let mapped: Vec<u32> = ord.into_iter().map(|s| used_vars[s as usize]).collect();
        Some((ir, mapped, false))
    }
}

/// Static structural predicate (used by census): returns `true` iff every `CallNode` in `region`
/// lowers bottom-up into flat L0 via dead-op/dead-sink pre-pruning and exact pass bounding.
#[must_use]
pub fn is_macro_lowerable(region: &RegionIr) -> bool {
    if !region.has_calls || region.width == 0 || region.width > 128 {
        return false;
    }
    let id_map: Vec<u32> = (0..region.width as u32).collect();
    let (mut events, mut next_id) = (Vec::new(), 0usize);
    if !flatten_region(region, &id_map, &mut events, &mut next_id) {
        return false;
    }
    let empty = FxHashSet::default();
    compile_macro_lowered(region.width, &events, &empty).is_some_and(|(_, _, is_flat)| is_flat)
}

/// Lower bounded multi-op & nested `CallNode`s in `region` into flat L0 (or a strictly simpler
/// `RegionIr`) using dead-op/dead-sink pre-pruning, then evaluate via `Pool`.
pub fn try_eval_macro_lowered(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    _budget: &BitBudget,
    require_flat: bool,
) -> Result<Option<EvalResult>, EvalError> {
    if !region.has_calls
        || region.width == 0
        || region.width > 128
        || steps.to_u64().is_some_and(|t| t < 8)
    {
        return Ok(None);
    }
    if stop_variable.is_some_and(|sv| initial[sv].is_zero()) {
        return Ok(Some(EvalResult {
            values: initial.to_vec(),
            steps: Nat::ZERO,
            first_zero: StopResult::Found(Nat::ZERO),
            terminated: true,
        }));
    }
    let id_map: Vec<u32> = (0..region.width as u32).collect();
    let (mut events, mut next_id) = (Vec::new(), 0usize);
    if !flatten_region(region, &id_map, &mut events, &mut next_id) {
        return Ok(None);
    }
    let bounded = timer_bounds(&events, region.width, initial);
    let Some((ir, mapping, is_flat)) = compile_macro_lowered(region.width, &events, &bounded)
    else {
        return Ok(None);
    };
    if require_flat && !is_flat {
        return Ok(None);
    }
    let local_sv = stop_variable.and_then(|sv| mapping.iter().position(|&v| v as usize == sv));
    let local_init: Vec<Nat> = mapping
        .iter()
        .map(|&v| {
            let vi = v as usize;
            if vi < region.width {
                initial[vi].clone()
            } else if (vi - region.width).is_multiple_of(4) {
                Nat::ONE
            } else {
                Nat::ZERO
            }
        })
        .collect();
    let sub_res = pool.evaluate(&ir, &local_init, steps, local_sv)?;
    let mut out = initial.to_vec();
    for (li, &v) in mapping.iter().enumerate() {
        if (v as usize) < region.width {
            out[v as usize] = sub_res.values[li].clone();
        }
    }
    let fz = if stop_variable.is_some() && local_sv.is_none() {
        StopResult::Never
    } else {
        sub_res.first_zero
    };
    Ok(Some(EvalResult {
        values: out,
        steps: sub_res.steps,
        first_zero: fz,
        terminated: sub_res.terminated,
    }))
}
