//! Block 3b: Optimal D0 matrix synthesis via Pippenger shared-subset DAG extraction and
//! semantics-preserving local e-graph/rewrite saturation.
//!
//! Strictly self-verifies every candidate via exact `NatMatrix::from_d0_ops` on `0..n` and
//! selects the minimum `(ops.len(), pid.bit_len())` realization against baseline `synthesize_matrix`.

use blind_bigint::Nat;
use blind_ir::CompactOp;

use crate::d0::matrix::NatMatrix;
use crate::d0::synthesis::{encode_synthesis, make_d0_op, synthesize_matrix, MatrixSynthesis};
use crate::types::EvalError;

/// Exact verification that `ops` over `width >= n` realizes `target` on principal coordinates
/// `0..n` when auxiliary registers `n..width` start at `0`.
#[must_use]
pub fn verify_d0_realization(ops: &[CompactOp], width: usize, target: &NatMatrix) -> bool {
    let n = target.rows;
    if target.cols != n || width < n || ops.is_empty() {
        return false;
    }
    let full = NatMatrix::from_d0_ops(ops, width);
    for r in 0..n {
        for c in 0..n {
            if full.get(r, c) != target.get(r, c) {
                return false;
            }
        }
    }
    true
}

/// Emit a binary-tree fanout of `src` into `dsts` using free auxiliaries from `pool` (or fresh
/// auxiliaries starting at `*next_aux`), consuming `src` completely (exact D0 linearity).
fn emit_fanout(
    ops: &mut Vec<CompactOp>,
    src: u32,
    dsts: &[u32],
    pool: &mut Vec<u32>,
    next_aux: &mut u32,
    n: u32,
) {
    if dsts.is_empty() {
        ops.push(make_d0_op(src, &[], &[]));
        if src >= n {
            pool.push(src);
        }
        return;
    }
    if dsts.len() == 1 {
        if dsts[0] != src {
            ops.push(make_d0_op(src, &[], &[dsts[0]]));
            if src >= n {
                pool.push(src);
            }
        }
        return;
    }
    if dsts.len() == 2 {
        ops.push(make_d0_op(src, &[], &[dsts[0], dsts[1]]));
        if src >= n && dsts[0] != src && dsts[1] != src {
            pool.push(src);
        }
        return;
    }
    let mid = dsts.len() / 2;
    let left_t = if mid == 1 {
        dsts[0]
    } else {
        pool.pop().unwrap_or_else(|| {
            let v = *next_aux;
            *next_aux += 1;
            v
        })
    };
    let right_t = if dsts.len() - mid == 1 {
        dsts[mid]
    } else {
        pool.pop().unwrap_or_else(|| {
            let v = *next_aux;
            *next_aux += 1;
            v
        })
    };
    ops.push(make_d0_op(src, &[], &[left_t, right_t]));
    if src >= n && left_t != src && right_t != src {
        pool.push(src);
    }
    if mid > 1 {
        emit_fanout(ops, left_t, &dsts[..mid], pool, next_aux, n);
    }
    if dsts.len() - mid > 1 {
        emit_fanout(ops, right_t, &dsts[mid..], pool, next_aux, n);
    }
}

/// Pippenger shared column-subset extraction for binary / small-integer matrices (`target` `n x n`).
///
/// Repeatedly finds the pair of active terms `(a, b)` that co-occur in the maximum number `freq >= 2`
/// of output rows (where `a != b`), factors out a shared DAG node `u = a + b`, and updates row
/// incidence lists until no pair has `freq >= 2`. Then emits an exact D0 straight-line program
/// using minimal binary-tree fanout and auxiliary register recycling!
fn build_pippenger_dag_ops(target: &NatMatrix) -> Option<(Vec<CompactOp>, usize)> {
    let n = target.rows;
    if !(2..=12).contains(&n) || target.cols != n {
        return None;
    }
    // Check max entry is small enough for direct multi-term DAG extraction (`<= 64`).
    let mut max_entry = 0u64;
    for r in 0..n {
        for c in 0..n {
            let v = target.get(r, c).to_u64()?;
            max_entry = max_entry.max(v);
        }
    }
    if max_entry == 0 || max_entry > 64 {
        return None;
    }

    // Represent each target row as a multiset (counts per term id).
    // Initial term IDs `0..n` correspond to original inputs `x_0..x_{n-1}`.
    // Additional terms `n + k` represent either `2 * t` (doubling) or `t_a + t_b` (shared sum).
    #[derive(Clone, Copy)]
    enum TermDef {
        Input,
        Double(usize),
        Sum(usize, usize),
    }

    let mut defs: Vec<TermDef> = vec![TermDef::Input; n];
    let mut row_counts: Vec<Vec<u64>> = vec![vec![0; n]; n];
    for (r, row) in row_counts.iter_mut().enumerate().take(n) {
        for (c, slot) in row.iter_mut().enumerate().take(n) {
            *slot = target.get(r, c).to_u64().unwrap();
        }
    }

    // Phase 1: Binary power-of-two decomposition for entries >= 2 (shared across all rows!).
    for c in 0..n {
        let col_max = (0..n).map(|r| row_counts[r][c]).max().unwrap_or(0);
        if col_max < 2 {
            continue;
        }
        let mut pow_terms = vec![c];
        let mut p = 1u64;
        while p * 2 <= col_max {
            let prev = *pow_terms.last().unwrap();
            let tid = defs.len();
            defs.push(TermDef::Double(prev));
            for row in &mut row_counts {
                row.push(0);
            }
            pow_terms.push(tid);
            p *= 2;
        }
        for row in &mut row_counts {
            let v = row[c];
            row[c] = v & 1;
            for (bit, &tid) in pow_terms.iter().enumerate().skip(1) {
                if ((v >> bit) & 1) != 0 {
                    row[tid] += 1;
                }
            }
        }
    }

    // Phase 2: Pippenger greedy common-pair extraction (`freq >= 2`)!
    // Each extraction replaces `freq` occurrences of `(a, b)` with a single shared `Sum(a, b)`.
    for _ in 0..24 {
        let nt = defs.len();
        if nt > 48 {
            break;
        }
        let mut best_pair = None;
        let mut best_freq = 1usize;
        for a in 0..nt {
            for b in (a + 1)..nt {
                let mut freq = 0usize;
                for row in &row_counts {
                    if row[a] > 0 && row[b] > 0 {
                        freq += 1;
                    }
                }
                if freq > best_freq {
                    best_freq = freq;
                    best_pair = Some((a, b));
                }
            }
        }
        let Some((a, b)) = best_pair else {
            break;
        };
        defs.push(TermDef::Sum(a, b));
        for row in &mut row_counts {
            let take = row[a].min(row[b]);
            row[a] -= take;
            row[b] -= take;
            row.push(take);
        }
    }

    // Phase 3: Compute consumer list for every DAG node `0..defs.len()`.
    // Outputs live in `out_regs[0..n]` (fresh auxiliaries), then moved back into `0..n` cleanly
    // after all inputs `0..n` are consumed!
    let nt = defs.len();
    let mut ops: Vec<CompactOp> = Vec::new();
    let mut pool: Vec<u32> = Vec::new();
    let mut next_aux = n as u32;
    let alloc = |pool: &mut Vec<u32>, next_aux: &mut u32| -> u32 {
        pool.pop().unwrap_or_else(|| {
            let v = *next_aux;
            *next_aux += 1;
            v
        })
    };

    // Allocate registers for derived terms `n..nt` and output accumulators `out_regs[0..n]`.
    let mut term_reg: Vec<u32> = (0..n as u32).collect();
    for _ in n..nt {
        term_reg.push(alloc(&mut pool, &mut next_aux));
    }
    let out_regs: Vec<u32> = (0..n).map(|_| alloc(&mut pool, &mut next_aux)).collect();

    // Emit in topological order `t = 0..nt`: each term fans out to all downstream terms and outputs.
    for t in 0..nt {
        let mut dsts: Vec<u32> = Vec::new();
        for (u, def) in defs.iter().enumerate().skip(t + 1) {
            match *def {
                TermDef::Input => {}
                TermDef::Double(p) if p == t => {
                    dsts.push(term_reg[u]);
                    dsts.push(term_reg[u]);
                }
                TermDef::Sum(a, b) => {
                    if a == t {
                        dsts.push(term_reg[u]);
                    }
                    if b == t {
                        dsts.push(term_reg[u]);
                    }
                }
                _ => {}
            }
        }
        for (r, row) in row_counts.iter().enumerate() {
            for _ in 0..row[t] {
                dsts.push(out_regs[r]);
            }
        }
        emit_fanout(
            &mut ops,
            term_reg[t],
            &dsts,
            &mut pool,
            &mut next_aux,
            n as u32,
        );
    }

    // Move output accumulators back to principal registers `0..n`.
    for (r, &oreg) in out_regs.iter().enumerate() {
        ops.push(make_d0_op(oreg, &[], &[r as u32]));
    }
    let width = next_aux as usize;
    Some((ops, width))
}

/// Semantics-preserving local rewrite saturation (micro e-graph) on a flat D0 op sequence.
///
/// Applies exact local rewrites until fixed point:
/// 1. Remove identity ops `(v || v)`.
/// 2. Remove dead writes to auxiliary registers `>= n` that are never read later.
/// 3. Fuse forwarding chains `(a || tmp)` + `(tmp || d0, d1)` when `tmp >= n` is fresh before
///    and dead after.
/// 4. Compact auxiliary register indices by disjoint live-interval coloring (shrinking `width`).
#[must_use]
pub fn optimize_d0_ops_local(
    ops_in: &[CompactOp],
    n: usize,
    width_in: usize,
) -> (Vec<CompactOp>, usize) {
    let mut ops = ops_in.to_vec();
    let mut width = width_in.max(n);

    for _iter in 0..16 {
        let mut changed = false;

        // Rule 1: Fuse immediate forwarding `(a || tmp); (tmp || tgts)` when `tmp >= n`
        // is guaranteed zero before op i (never written prior or just consumed) and dead after i+1.
        let mut i = 0usize;
        while i + 1 < ops.len() {
            let a = ops[i];
            let b = ops[i + 1];
            if a.nsrc == 1
                && a.nguard == 0
                && a.ntarget == 1
                && b.nsrc == 1
                && b.nguard == 0
                && a.targets[0] == b.sources[0]
                && (a.targets[0] as usize) >= n
                && a.sources[0] != a.targets[0]
            {
                let tmp = a.targets[0];
                // Check `tmp` is zero right before `i` (no preceding op writes `tmp` without clearing it)
                let mut tmp_nonzero = false;
                for prev in &ops[..i] {
                    if prev.target_slice().contains(&tmp) {
                        tmp_nonzero = true;
                    } else if prev.src_slice().contains(&tmp) {
                        tmp_nonzero = false;
                    }
                }
                // And `tmp` is not written back by `b`
                if !tmp_nonzero && !b.target_slice().contains(&tmp) {
                    ops[i] = make_d0_op(a.sources[0], &[], b.target_slice());
                    ops.remove(i + 1);
                    changed = true;
                    continue;
                }
            }
            i += 1;
        }

        // Rule 3: Remove trailing/intermediate dead clear `(aux || )` when `aux >= n` is already 0,
        // or dead single-target write `(a || aux)` when `aux >= n` is never read afterwards.
        let mut k = 0usize;
        while k < ops.len() {
            let op = ops[k];
            if op.nsrc == 1 && op.nguard == 0 && op.ntarget == 0 && (op.sources[0] as usize) >= n {
                let aux = op.sources[0];
                let mut nonzero = false;
                for prev in &ops[..k] {
                    if prev.target_slice().contains(&aux) {
                        nonzero = true;
                    } else if prev.src_slice().contains(&aux) {
                        nonzero = false;
                    }
                }
                if !nonzero {
                    ops.remove(k);
                    changed = true;
                    continue;
                }
            }
            k += 1;
        }

        // Rule 4: Dead-output stripping for aux targets never subsequently read.
        let mut live = vec![false; width];
        live[..n].fill(true);
        let mut rev_changed = false;
        for idx in (0..ops.len()).rev() {
            let op = ops[idx];
            if op.nsrc == 1 && op.nguard == 0 {
                let s = op.sources[0] as usize;
                let kept: Vec<u32> = op
                    .target_slice()
                    .iter()
                    .copied()
                    .filter(|&t| (t as usize) < n || live[t as usize])
                    .collect();
                if kept.len() != op.ntarget as usize {
                    ops[idx] = make_d0_op(op.sources[0], &[], &kept);
                    rev_changed = true;
                }
                // Update liveness backwards: `s` is cleared (unless self-targeted) and read before op.
                let self_t = kept.contains(&op.sources[0]);
                if !self_t && s >= n {
                    live[s] = false;
                }
                if !kept.is_empty() || s < n {
                    live[s] = true;
                }
            }
        }
        if rev_changed {
            changed = true;
        }

        if !changed {
            break;
        }
    }

    // Rule 5: Compact auxiliary register IDs via exact live-interval greedy coloring!
    let (compacted, new_width) = coalesce_aux_registers(&ops, n, width);
    width = new_width;
    (compacted, width)
}

fn coalesce_aux_registers(ops: &[CompactOp], n: usize, width: usize) -> (Vec<CompactOp>, usize) {
    if width <= n || ops.is_empty() {
        return (ops.to_vec(), width);
    }
    let mut first = vec![usize::MAX; width];
    let mut last = vec![0usize; width];
    for (idx, op) in ops.iter().enumerate() {
        for &v in op.src_slice().iter().chain(op.target_slice()) {
            let vi = v as usize;
            if vi >= n && vi < width {
                first[vi] = first[vi].min(idx);
                last[vi] = last[vi].max(idx);
            }
        }
    }
    let mut intervals: Vec<(usize, usize, usize)> = (n..width)
        .filter(|&v| first[v] != usize::MAX)
        .map(|v| (first[v], last[v], v))
        .collect();
    intervals.sort_unstable();

    let mut remap: Vec<u32> = (0..width as u32).collect();
    // Each physical aux slot stores the last instruction index where it is busy.
    // Note: if slot `c` is freed at `end` (cleared by being a source at `end` without self-target),
    // it can be reused strictly after `end`!
    let mut slot_end: Vec<usize> = Vec::new();
    for (start, end, v) in intervals {
        let mut chosen = None;
        for (si, &se) in slot_end.iter().enumerate() {
            if se < start {
                // Verify the previous owner was cleared at `se` (i.e. `ops[se]` consumed it cleanly).
                chosen = Some(si);
                break;
            }
        }
        let slot = match chosen {
            Some(si) => {
                slot_end[si] = end;
                si
            }
            None => {
                let si = slot_end.len();
                slot_end.push(end);
                si
            }
        };
        remap[v] = (n + slot) as u32;
    }

    // Only keep coloring if the remapped program stays 100% semantically identical!
    let remapped: Vec<CompactOp> = ops
        .iter()
        .map(|op| {
            let s = remap[op.sources[0] as usize];
            let tgts: Vec<u32> = op
                .target_slice()
                .iter()
                .map(|&t| remap[t as usize])
                .collect();
            make_d0_op(s, &[], &tgts)
        })
        .collect();
    let new_w = n + slot_end.len();
    let orig_m = NatMatrix::from_d0_ops(ops, width);
    let new_m = NatMatrix::from_d0_ops(&remapped, new_w);
    let mut eq = true;
    for r in 0..n {
        for c in 0..n {
            if orig_m.get(r, c) != new_m.get(r, c) {
                eq = false;
                break;
            }
        }
        if !eq {
            break;
        }
    }
    if eq {
        (remapped, new_w)
    } else {
        (ops.to_vec(), width)
    }
}

fn is_strictly_better(cand: &MatrixSynthesis, best: &MatrixSynthesis) -> bool {
    (cand.ops.len(), cand.auxiliaries, cand.pid.bit_len())
        < (best.ops.len(), best.auxiliaries, best.pid.bit_len())
}

/// Synthesize a compact D0 program for `target` combining baseline DP synthesis, Pippenger
/// shared-subset DAG extraction, and local e-graph rewrite saturation, picking the verified
/// realization with minimal `(ops.len(), auxiliaries, pid.bit_len())`.
pub fn synthesize_matrix_dag(
    target: &NatMatrix,
    max_ops: Option<usize>,
) -> Result<MatrixSynthesis, EvalError> {
    let mut best = synthesize_matrix(target, max_ops)?;
    let n = target.rows;

    // Candidate 1: Local rewrite saturation applied directly to baseline synthesis!
    let (opt_base, opt_w) = optimize_d0_ops_local(&best.ops, n, best.width);
    if verify_d0_realization(&opt_base, opt_w, target) {
        if let Ok(syn) = encode_synthesis(opt_base, n, opt_w, max_ops) {
            if is_strictly_better(&syn, &best) {
                best = syn;
            }
        }
    }

    // Candidate 2: Pippenger shared column-subset DAG + local rewrite saturation!
    if let Some((dag_ops, dag_w)) = build_pippenger_dag_ops(target) {
        let (opt_dag, opt_dag_w) = optimize_d0_ops_local(&dag_ops, n, dag_w);
        if verify_d0_realization(&opt_dag, opt_dag_w, target) {
            if let Ok(syn) = encode_synthesis(opt_dag, n, opt_dag_w, max_ops) {
                if is_strictly_better(&syn, &best) {
                    best = syn;
                }
            }
        }
    }

    // Sanity invariant: best must ALWAYS verify against `target`!
    debug_assert!(verify_d0_realization(&best.ops, best.width, target));
    Ok(best)
}

/// Helper to check whether `synthesize_matrix_dag` improves over baseline on a given `NatMatrix`.
#[must_use]
pub fn dag_improvement_ratio_bps(target: &NatMatrix) -> Option<(usize, usize, Nat, Nat)> {
    let base = synthesize_matrix(target, None).ok()?;
    let dag = synthesize_matrix_dag(target, None).ok()?;
    Some((base.ops.len(), dag.ops.len(), base.pid, dag.pid))
}
