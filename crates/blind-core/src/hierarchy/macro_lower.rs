use std::sync::Arc;

use blind_bigint::{BitBudget, Nat};
use blind_codec::{Node, Row};
use blind_ir::{
    lower_tree, prune_dead_at_cut, region_from_flat_ops, CompactOp, RegionIr, RegionItem,
};
use smallvec::{smallvec, SmallVec};

use crate::hierarchy::call_split::{
    certify_wcc_or_state_idempotent, is_macro_lowerable_depth1, try_partial_wcc_split,
};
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
        timer: u32,
        guard: Option<u32>,
        counter: Option<u32>,
    },
    CallEnd,
}

struct Frame {
    call: Option<(u32, Option<u32>, Option<u32>)>,
    events: Vec<Event>,
    flat: bool,
    touched: u128,
}

impl Frame {
    fn new(call: Option<(u32, Option<u32>, Option<u32>)>) -> Self {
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
fn op_mask(op: &CompactOp) -> u128 {
    mask_of(op.src_slice()) | mask_of(op.guard_slice()) | mask_of(op.target_slice())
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

fn flatten_region(region: &RegionIr, map: &[u32], out: &mut Vec<Event>) -> bool {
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
                out.push(Event::CallBegin {
                    timer: map[*timer as usize],
                    guard: guard.map(|g| map[g as usize]),
                    counter: counter.map(|c| map[c as usize]),
                });
                let cmap: Vec<u32> = local_to_parent.iter().map(|&p| map[p as usize]).collect();
                if !flatten_region(child, &cmap, out) || out.len() >= MAX_EVENTS {
                    return false;
                }
                out.push(Event::CallEnd);
            }
        }
    }
    true
}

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

/// Project `rows` onto `active` variables (sources, guards, and `call_guard`), dropping
/// pure write-only sink targets while preserving exact firing & values on `active`.
fn project_active(
    rows: &[CompactOp],
    call_guard: Option<u32>,
) -> (Vec<u32>, Vec<CompactOp>, Vec<bool>) {
    let mut amask = mask_opt(call_guard);
    rows.iter()
        .for_each(|op| amask |= mask_of(op.src_slice()) | mask_of(op.guard_slice()));
    let active: Vec<u32> = BitsIter(amask).map(|v| v as u32).collect();
    let max_v = active.last().copied().unwrap_or(0) as usize + 1;
    let mut p2a_s = [u32::MAX; 64];
    let mut p2a_v;
    let p2a: &mut [u32] = if max_v <= 64 {
        &mut p2a_s[..max_v]
    } else {
        p2a_v = vec![u32::MAX; max_v];
        &mut p2a_v
    };
    active
        .iter()
        .enumerate()
        .for_each(|(i, &pv)| p2a[pv as usize] = i as u32);
    let (mut ws, mut proj) = (
        Vec::with_capacity(rows.len()),
        Vec::with_capacity(rows.len()),
    );
    for op in rows {
        let s: SmallVec<[u32; 2]> = op.src_slice().iter().map(|&v| p2a[v as usize]).collect();
        let g: SmallVec<[u32; 2]> = op.guard_slice().iter().map(|&v| p2a[v as usize]).collect();
        let (mut t, mut sink) = (SmallVec::<[u32; 2]>::new(), false);
        for &tv in op.target_slice() {
            if (tv as usize) < max_v && p2a[tv as usize] != u32::MAX {
                t.push(p2a[tv as usize]);
            } else {
                sink = true;
            }
        }
        ws.push(sink);
        proj.push(CompactOp::from_slices(&s, &g, &t));
    }
    (active, proj, ws)
}

/// Exact clause-based multi-pass zero-flow certifier (deltas, guards, dead-sink projection).
fn clause_zero_flow_bound(
    ops: &[CompactOp],
    width: usize,
    guard_local: Option<usize>,
    mut full: bool,
) -> Option<MacroBound> {
    if width > 128 {
        return None;
    }
    let g_bit = guard_local.map(|g| 1u128 << g);
    let mut clauses: SmallVec<[u128; 32]> = SmallVec::new();
    for pass in 1..=(MAX_MACRO_PASSES + 1) {
        let mut live = 0usize;
        for op in ops {
            let req = mask_of(op.src_slice()) | mask_of(op.guard_slice());
            if clauses.iter().any(|&c| (c & req) == c) {
                continue;
            }
            live += 1;
            insert_clause(&mut clauses, req);
            let tgt = mask_of(op.target_slice());
            if tgt != 0 {
                clauses.retain(|c| (*c & tgt) == 0);
            }
        }
        if live == 0 {
            return Some(MacroBound {
                passes: pass - 1,
                full,
            });
        }
        if let Some(gb) = g_bit {
            if pass <= MAX_MACRO_PASSES && clauses.contains(&gb) {
                return Some(MacroBound {
                    passes: pass,
                    full: false,
                });
            }
            // Any execution continuing to pass+1 has `call_guard > 0`, resolving `gb` out of clauses.
            let mut refined: SmallVec<[u128; 32]> = SmallVec::new();
            let mut stripped_any = false;
            for &c in &clauses {
                if (c & gb) != 0 {
                    stripped_any = true;
                    insert_clause(&mut refined, c & !gb);
                } else {
                    insert_clause(&mut refined, c);
                }
            }
            if stripped_any {
                full = false;
                clauses = refined;
            }
        }
    }
    None
}

/// Exact face-symbolic fixed-point certifier on projected active vars (non-delta ops),
/// verifying every write-only sink target also receives zero flow after `bound` passes.
fn symbolic_active_bound(
    ops: &[CompactOp],
    w: usize,
    writes_sink: &[bool],
    guard_local: Option<usize>,
) -> Option<MacroBound> {
    if ops.len() > 32 || ops.iter().any(CompactOp::is_delta) {
        return None;
    }
    let cond = ops.iter().any(|op| op.nguard > 0);
    if w > if cond { 6 } else { 12 } {
        return None;
    }
    if w == 0 {
        return Some(MacroBound {
            passes: 0,
            full: true,
        });
    }
    let all = (1usize << w) - 1;
    let (mut bound, mut full) = (0usize, true);
    // Test all-positive mask first so unbounded guarded callees abort on iteration #1.
    for mask in (if cond { 0..=all } else { all..=all }).rev() {
        if guard_local.is_some_and(|obs| (mask >> obs) & 1 == 0) {
            continue;
        }
        let mut st = [[0u128; 12]; 12];
        for (i, row) in st.iter_mut().enumerate().take(w) {
            row[i] = u128::from((mask >> i) & 1 != 0);
        }
        let mut ok = false;
        for elapsed in 1..=(MAX_MACRO_PASSES + 1) {
            let before = st;
            let mut sink_fired = false;
            for (op, &ws) in ops.iter().zip(writes_sink) {
                let s = op.sources[0] as usize;
                let zero = |v: usize| st[v][..w].iter().all(|&x| x == 0);
                if zero(s) || op.guard_slice().iter().any(|&g| zero(g as usize)) {
                    continue;
                }
                sink_fired |= ws;
                let amt = core::mem::take(&mut st[s]);
                for &t in op.target_slice() {
                    for (dst, &src) in st[t as usize][..w].iter_mut().zip(&amt[..w]) {
                        *dst = dst.checked_add(src)?;
                    }
                }
            }
            if guard_local.is_some_and(|o| st[o][..w].iter().all(|&x| x == 0)) {
                if elapsed > MAX_MACRO_PASSES {
                    return None;
                }
                (bound, full, ok) = (bound.max(elapsed), false, true);
                break;
            }
            if !sink_fired && before[..w] == st[..w] {
                bound = bound.max(elapsed - 1);
                if !cond && guard_local.is_some_and(|o| st[o][o] == 0) {
                    full = false;
                }
                ok = true;
                break;
            }
        }
        if !ok {
            return None;
        }
    }
    if !cond && full {
        if let Some(obs) = guard_local {
            let mut st = [0u128; 12];
            st[obs] = 1;
            for _ in 0..bound {
                for op in ops {
                    let amt = core::mem::take(&mut st[op.sources[0] as usize]);
                    for &t in op.target_slice() {
                        st[t as usize] = st[t as usize].checked_add(amt)?;
                    }
                }
                if st[obs] == 0 {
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

fn certify_single_pruned(
    pruned: &[CompactOp],
    call_guard: Option<u32>,
    priv_base: usize,
) -> Option<MacroBound> {
    if pruned.is_empty() {
        return Some(MacroBound {
            passes: 0,
            full: true,
        });
    }
    let full = call_guard.is_none_or(|g| !pruned.iter().any(|op| op.src_slice().contains(&g)));
    if pruned.len() == 1 {
        return Some(MacroBound { passes: 1, full });
    }
    if let Some(g) = call_guard {
        if !pruned.iter().any(|op| op.target_slice().contains(&g))
            && pruned
                .iter()
                .any(|op| !op.is_delta() && op.sources[0] == g && op.nguard == 0)
        {
            return Some(MacroBound {
                passes: 1,
                full: false,
            });
        }
    }
    let (active_vars, active_ops, writes_sink) = project_active(pruned, call_guard);
    let gl = call_guard.and_then(|g| active_vars.binary_search(&g).ok());
    if let Some(b) = clause_zero_flow_bound(&active_ops, active_vars.len(), gl, full) {
        return Some(b);
    }
    if let Some(b) = symbolic_active_bound(
        &active_ops,
        active_vars.len(),
        &writes_sink,
        if full { None } else { gl },
    ) {
        return Some(b);
    }
    crate::hierarchy::call_split::certify_state_idempotent_bound(
        &active_ops,
        &active_vars,
        &writes_sink,
        gl,
        priv_base,
    )
}

fn certify_flat_callee_bound_priv(
    ops: &[CompactOp],
    width: usize,
    call_guard: Option<u32>,
    priv_base: usize,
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
        if !pruned.iter().any(|op| op.target_slice().contains(&g))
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
    let gl = call_guard.and_then(|g| active_vars.binary_search(&g).ok());
    if let Some(b) = clause_zero_flow_bound(&active_ops, active_vars.len(), gl, full) {
        return Some((pruned, b));
    }
    if let Some(b) = symbolic_active_bound(
        &active_ops,
        active_vars.len(),
        &writes_sink,
        if full { None } else { gl },
    ) {
        return Some((pruned, b));
    }
    certify_wcc_or_state_idempotent(
        &pruned,
        width,
        call_guard,
        priv_base,
        &active_vars,
        &active_ops,
        &writes_sink,
        gl,
        |wcc, wg| certify_single_pruned(wcc, wg, priv_base),
    )
    .map(|b| (pruned, b))
}

pub(crate) fn certify_flat_callee_bound_priv_pub(
    ops: &[CompactOp],
    width: usize,
    call_guard: Option<u32>,
    priv_base: usize,
) -> Option<(Vec<CompactOp>, MacroBound)> {
    certify_flat_callee_bound_priv(ops, width, call_guard, priv_base)
}

/// Pre-prune dead ops and certify an exact `MacroBound` (`passes <= 6`) for a flat callee body.
#[must_use]
pub fn certify_flat_callee_bound(
    ops: &[CompactOp],
    width: usize,
    call_guard: Option<u32>,
) -> Option<(Vec<CompactOp>, MacroBound)> {
    certify_flat_callee_bound_priv(ops, width, call_guard, usize::MAX)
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

pub(crate) fn ops_use_ge(ops: &[CompactOp], base: u32) -> bool {
    ops.iter().any(|op| {
        op.src_slice()
            .iter()
            .chain(op.guard_slice())
            .chain(op.target_slice())
            .any(|&v| v >= base)
    })
}

pub(crate) fn emit_k1_unguarded_prefix(
    timer: u32,
    guard: Option<u32>,
    rows: &[CompactOp],
    base: u32,
) -> Vec<CompactOp> {
    let gates = (1u128 << timer) | mask_opt(guard);
    let direct = rows.iter().all(|op| {
        (gates & (mask_of(op.src_slice()) | mask_of(op.target_slice()))) == 0
            && (gates | mask_of(op.guard_slice())).count_ones() <= 2
    });
    if direct {
        return rows
            .iter()
            .map(|op| {
                let gs: SmallVec<[u32; 2]> = BitsIter(gates | mask_of(op.guard_slice()))
                    .map(|v| v as u32)
                    .collect();
                CompactOp::from_slices(op.src_slice(), &gs, op.target_slice())
            })
            .collect();
    }
    let mut out = Vec::with_capacity(rows.len() * 3 + 2);
    out.push(CompactOp::from_slices(
        &[base],
        &pair_or_one(timer, guard),
        &[base + 2],
    ));
    emit_gated(rows, base + 2, base + 3, &mut out);
    out.push(CompactOp::from_slices(&[base + 2], &[], &[base]));
    out
}

pub(crate) fn emit_macro_pub(
    timer: u32,
    guard: Option<u32>,
    counter: Option<u32>,
    rows: &[CompactOp],
    bound: MacroBound,
    base: u32,
) -> Vec<CompactOp> {
    emit_macro(timer, guard, counter, rows, bound, base)
}

fn emit_macro(
    timer: u32,
    guard: Option<u32>,
    counter: Option<u32>,
    rows: &[CompactOp],
    bound: MacroBound,
    base: u32,
) -> Vec<CompactOp> {
    let (g_sl, c_sl): (SmallVec<[u32; 1]>, SmallVec<[u32; 1]>) =
        (guard.into_iter().collect(), counter.into_iter().collect());
    let header = CompactOp::from_slices(&[timer], &g_sl, &c_sl);
    if bound.passes == 0 {
        return vec![header];
    }
    if bound.passes == 1 && bound.full {
        let gates = (1u128 << timer) | mask_opt(guard);
        let direct = rows.iter().all(|op| {
            (gates & (mask_of(op.src_slice()) | mask_of(op.target_slice()))) == 0
                && (gates | mask_of(op.guard_slice())).count_ones() <= 2
        });
        if direct {
            let mut out: Vec<_> = rows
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
        let mut out = Vec::with_capacity(rows.len() * 3 + 3);
        out.push(CompactOp::from_slices(
            &[base],
            &pair_or_one(timer, guard),
            &[base + 2],
        ));
        emit_gated(rows, base + 2, base + 3, &mut out);
        out.push(CompactOp::from_slices(&[base + 2], &[], &[base]));
        out.push(header);
        return out;
    }
    let mut micro = Vec::with_capacity(rows.len() * 3 + 3);
    let mut debit = [timer, base];
    debit.sort_unstable();
    micro.push(CompactOp::from_slices(&debit, &g_sl, &[base + 1, base + 2]));
    micro.push(CompactOp::from_slices(&[base + 1], &[], &[base]));
    emit_gated(rows, base + 2, base + 3, &mut micro);
    micro.push(CompactOp::from_slices(&[base + 2], &[], &c_sl));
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

fn lower_events(width: usize, events: &[Event], require_flat: bool) -> Option<Frame> {
    let (mut stack, mut changed, mut next_priv) = (vec![Frame::new(None)], false, width as u32);
    for &ev in events {
        match ev {
            Event::Flat(op) => {
                let f = stack.last_mut().unwrap();
                f.events.push(Event::Flat(op));
                f.touched |= op_mask(&op);
            }
            Event::CallBegin {
                timer,
                guard,
                counter,
            } => stack.push(Frame::new(Some((timer, guard, counter)))),
            Event::CallEnd => {
                let child = stack.pop().unwrap();
                let (timer, guard, counter) = child.call.unwrap();
                let parent = stack.last_mut().unwrap();
                let wire_ok = ((child.touched >> timer) & 1) == 0
                    && counter.is_none_or(|c| c != timer && ((child.touched >> c) & 1) == 0)
                    && guard.is_none_or(|g| g != timer && counter != Some(g));
                if child.flat && wire_ok && (next_priv as usize) <= 128 {
                    let rows: Vec<CompactOp> = child
                        .events
                        .iter()
                        .filter_map(|e| match e {
                            Event::Flat(op) => Some(*op),
                            _ => None,
                        })
                        .collect();
                    if let Some((pruned, mb)) =
                        certify_flat_callee_bound_priv(&rows, next_priv as usize, guard, width)
                    {
                        let base = next_priv;
                        let mops = emit_macro(timer, guard, counter, &pruned, mb, base);
                        let new_priv = if ops_use_ge(&mops, base) {
                            base + 4
                        } else {
                            base
                        };
                        if parent.events.len() + mops.len() <= MAX_EMITTED
                            && (new_priv as usize) <= width + MAX_PRIVATE
                            && (new_priv as usize) <= 128
                        {
                            next_priv = new_priv;
                            mops.iter().for_each(|op| parent.touched |= op_mask(op));
                            parent.events.extend(mops.into_iter().map(Event::Flat));
                            changed = true;
                            continue;
                        }
                    } else if !require_flat {
                        let pruned = prune_dead_at_cut(&rows, next_priv as usize);
                        let wlim = (width + MAX_PRIVATE).min(128);
                        if let Some(sp) = try_partial_wcc_split(
                            timer,
                            guard,
                            counter,
                            &pruned,
                            next_priv,
                            wlim,
                            |wcc, wg| certify_single_pruned(wcc, wg, width),
                        ) {
                            let added = sp.prefix_flat.len()
                                + sp.suffix_flat.len()
                                + sp.calls.iter().map(|c| c.3.len() + 2).sum::<usize>();
                            if parent.events.len() + added <= MAX_EMITTED {
                                next_priv = sp.next_priv;
                                for op in sp.prefix_flat {
                                    parent.touched |= op_mask(&op);
                                    parent.events.push(Event::Flat(op));
                                }
                                for (ct, cg, cc, body) in sp.calls {
                                    parent.touched |= (1u128 << ct) | mask_opt(cg) | mask_opt(cc);
                                    parent.events.push(Event::CallBegin {
                                        timer: ct,
                                        guard: cg,
                                        counter: cc,
                                    });
                                    for op in body {
                                        parent.touched |= op_mask(&op);
                                        parent.events.push(Event::Flat(op));
                                    }
                                    parent.events.push(Event::CallEnd);
                                    parent.flat = false;
                                }
                                for op in sp.suffix_flat {
                                    parent.touched |= op_mask(&op);
                                    parent.events.push(Event::Flat(op));
                                }
                                changed = true;
                                continue;
                            }
                        }
                    }
                }
                if require_flat {
                    return None;
                }
                parent.touched |=
                    child.touched | (1u128 << timer) | mask_opt(guard) | mask_opt(counter);
                parent.events.push(Event::CallBegin {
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
    let root = stack.into_iter().next().unwrap();
    (changed && root.events.len() <= MAX_EMITTED && (!require_flat || root.flat)).then_some(root)
}

fn compile_macro_lowered(
    width: usize,
    events: &[Event],
) -> Option<(Arc<RegionIr>, Vec<u32>, bool)> {
    let root = lower_events(width, events, false)?;
    let mut used = Vec::new();
    for &ev in &root.events {
        match ev {
            Event::Flat(op) => used.extend(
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
            } => {
                used.push(timer);
                used.extend(guard);
                used.extend(counter);
            }
            Event::CallEnd => {}
        }
    }
    used.sort_unstable();
    used.dedup();
    if used.iter().filter(|&&v| v as usize >= width).count() > MAX_PRIVATE {
        return None;
    }
    let mut lmap = vec![0u32; used.last().copied().unwrap_or(0) as usize + 1];
    used.iter()
        .enumerate()
        .for_each(|(ni, &ov)| lmap[ov as usize] = ni as u32);
    let remapped: Vec<Event> = root
        .events
        .iter()
        .map(|&ev| match ev {
            Event::Flat(op) => Event::Flat(op.remap(&lmap)),
            Event::CallBegin {
                timer,
                guard,
                counter,
            } => Event::CallBegin {
                timer: lmap[timer as usize],
                guard: guard.map(|g| lmap[g as usize]),
                counter: counter.map(|c| lmap[c as usize]),
            },
            Event::CallEnd => Event::CallEnd,
        })
        .collect();
    if root.flat {
        let flat: Vec<CompactOp> = remapped
            .into_iter()
            .filter_map(|e| match e {
                Event::Flat(op) => Some(op),
                _ => None,
            })
            .collect();
        let final_ops = prune_dead_at_cut(&flat, used.len());
        return Some((region_from_flat_ops(final_ops, used.len()), used, true));
    }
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
    (ir.width == used.len() && ord.len() == ir.width).then(|| {
        (
            ir,
            ord.into_iter().map(|s| used[s as usize]).collect(),
            false,
        )
    })
}

#[inline]
fn priv_mask(width: usize) -> u128 {
    if width >= 128 {
        0
    } else {
        !((1u128 << width) - 1)
    }
}

/// Static structural predicate (used by census): returns `true` iff every `CallNode` in `region`
/// lowers bottom-up into flat L0 via dead-op/dead-sink pre-pruning and exact pass bounding.
#[must_use]
pub fn is_macro_lowerable(region: &RegionIr) -> bool {
    if !region.has_calls || region.width == 0 || region.width > 128 {
        return false;
    }
    if region.depth == 1 {
        return is_macro_lowerable_depth1(region, MAX_EMITTED, MAX_PRIVATE);
    }
    let id_map: SmallVec<[u32; 32]> = (0..region.width as u32).collect();
    let mut events = Vec::new();
    flatten_region(region, &id_map, &mut events)
        && lower_events(region.width, &events, true).is_some_and(|r| {
            (r.touched & priv_mask(region.width)).count_ones() as usize <= MAX_PRIVATE
        })
}

/// Try to macro-lower an `L2+` `child` region into flat ops over its own `0..child.width`
/// coordinates (requiring zero private variables so it drops cleanly into `clocks`,
/// `feedback_split`, `siblings`, and `lift`).
#[must_use]
pub fn try_macro_lower_child_flat_direct(child: &RegionIr) -> Option<Vec<CompactOp>> {
    if let Some(ops) = child.flat_ops() {
        return Some(ops.to_vec());
    }
    if !child.has_calls || child.width == 0 || child.width > 128 {
        return None;
    }
    let id_map: SmallVec<[u32; 32]> = (0..child.width as u32).collect();
    let mut events = Vec::new();
    if !flatten_region(child, &id_map, &mut events) {
        return None;
    }
    let root = lower_events(child.width, &events, true)?;
    if (root.touched & priv_mask(child.width)) != 0 {
        return None;
    }
    let flat: Vec<CompactOp> = root
        .events
        .into_iter()
        .filter_map(|e| match e {
            Event::Flat(op) => Some(op),
            _ => None,
        })
        .collect();
    Some(prune_dead_at_cut(&flat, child.width))
}

/// Lower bounded multi-op & nested `CallNode`s in `region` into flat L0 (or a strictly simpler
/// `RegionIr`) using dead-op/dead-sink pre-pruning, WCC splitting, and symbolic `k`-idempotence,
/// then evaluate directly through `pool.evaluate` with warm RAM caching and zero SQLite pollution.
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
    let Some((ir, mapping, is_flat)) =
        pool.get_or_build_lower_plan(region.ir_hash, u64::MAX, || {
            let id_map: Vec<u32> = (0..region.width as u32).collect();
            let mut events = Vec::new();
            flatten_region(region, &id_map, &mut events)
                .then(|| compile_macro_lowered(region.width, &events))
                .flatten()
        })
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
    } else if !sub_res.terminated && matches!(sub_res.first_zero, StopResult::Found(_)) {
        StopResult::UpTo(sub_res.steps.clone())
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
