use blind_bigint::Nat;
use blind_codec::{encode, CodecError, Limits, Node, Row};
use blind_ir::CompactOp;
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::d0::matrix::NatMatrix;
use crate::types::EvalError;

/// Synthesized D0 program realizing a target matrix or leaf-matrix on `0..n`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MatrixSynthesis {
    pub ops: Vec<CompactOp>,
    pub pid: Nat,
    pub width: usize,
    pub auxiliaries: usize,
    pub indexmap: Vec<u32>,
}

#[inline]
pub(crate) fn make_d0_op(src: u32, guards: &[u32], targets: &[u32]) -> CompactOp {
    debug_assert!(guards.len() <= 2);
    debug_assert!(targets.len() <= 2);
    let mut g = SmallVec::<[u32; 2]>::from_slice(guards);
    let mut t = SmallVec::<[u32; 2]>::from_slice(targets);
    if g.len() == 2 && g[0] > g[1] {
        g.swap(0, 1);
    }
    if t.len() == 2 && t[0] > t[1] {
        t.swap(0, 1);
    }
    CompactOp::from_slices(&[src], &g, &t)
}

#[inline]
fn nat_bit(v: &Nat, bit: u64) -> bool {
    match v {
        Nat::Small(x) => bit < 64 && ((*x >> bit) & 1) != 0,
        Nat::Big(b) => b.bit(bit),
    }
}

/// Inspect matrices to determine whether binary doubling (`s0, s1`) or fanout (`fan`) scratches are needed.
pub(crate) fn matrix_scratch_needs(mats: &[&NatMatrix]) -> (bool, bool) {
    let mut need_doubling = false;
    let mut need_fan = false;
    for mat in mats {
        for c in 0..mat.cols {
            let max_bit = (0..mat.rows)
                .map(|r| mat.get(r, c).bit_len() as usize)
                .max()
                .unwrap_or(0);
            if max_bit >= 2 {
                need_doubling = true;
            }
            for b in 0..max_bit {
                let ones = (0..mat.rows)
                    .filter(|&r| nat_bit(mat.get(r, c), b as u64))
                    .count();
                let extra = if b + 1 < max_bit { 2 } else { 0 };
                if ones + extra >= 3 {
                    need_fan = true;
                }
            }
        }
    }
    (need_doubling, need_fan)
}

/// Destructively add `src` into every register in `dsts`, leaving `src == 0` and `fan == 0`.
pub(crate) fn emit_fanout_move(
    ops: &mut Vec<CompactOp>,
    src: u32,
    dsts: &[u32],
    fan_scratch: Option<u32>,
) {
    match dsts.len() {
        0 => ops.push(make_d0_op(src, &[], &[])),
        1 => ops.push(make_d0_op(src, &[], &[dsts[0]])),
        2 => ops.push(make_d0_op(src, &[], &[dsts[0], dsts[1]])),
        len => {
            let fan = fan_scratch.expect("fan scratch required for >= 3 targets");
            let mut cur = src;
            let mut alt = fan;
            for &d in &dsts[..len - 2] {
                ops.push(make_d0_op(cur, &[], &[d, alt]));
                core::mem::swap(&mut cur, &mut alt);
            }
            ops.push(make_d0_op(cur, &[], &[dsts[len - 2], dsts[len - 1]]));
        }
    }
}

/// Add `mat[:, col] * x[src]` into `dst_offset..dst_offset + mat.rows` via O(log M) binary doubling.
/// Leaves `src == 0`, `s0 == 0`, `s1 == 0`, and `fan == 0`.
#[allow(clippy::too_many_arguments)]
pub(crate) fn emit_col_binary_doubling(
    ops: &mut Vec<CompactOp>,
    src: u32,
    mat: &NatMatrix,
    col: usize,
    dst_offset: u32,
    s0: Option<u32>,
    s1: Option<u32>,
    fan: Option<u32>,
) {
    let max_bit = (0..mat.rows)
        .map(|r| mat.get(r, col).bit_len() as usize)
        .max()
        .unwrap_or(0);
    if max_bit == 0 {
        ops.push(make_d0_op(src, &[], &[]));
        return;
    }

    let mut targets = Vec::with_capacity(mat.rows + 2);
    for b in 0..max_bit {
        targets.clear();
        for r in 0..mat.rows {
            if nat_bit(mat.get(r, col), b as u64) {
                targets.push(dst_offset + r as u32);
            }
        }
        let has_next = b + 1 < max_bit;
        if has_next {
            let r0 = s0.expect("doubling scratch s0 required");
            let r1 = s1.expect("doubling scratch s1 required");
            targets.push(r0);
            targets.push(r1);
            emit_fanout_move(ops, src, &targets, fan);
            ops.push(make_d0_op(r0, &[], &[src]));
            ops.push(make_d0_op(r1, &[], &[src]));
        } else {
            emit_fanout_move(ops, src, &targets, fan);
        }
    }
}

/// Encode D0 ops into `MatrixSynthesis`, enforcing `max_ops` and building `indexmap` for `0..principal_dim`.
pub(crate) fn encode_synthesis(
    ops: Vec<CompactOp>,
    principal_dim: usize,
    width: usize,
    max_ops: Option<usize>,
) -> Result<MatrixSynthesis, EvalError> {
    if let Some(limit) = max_ops {
        if ops.len() > limit {
            return Err(EvalError::Codec(CodecError::InstructionLimitExceeded));
        }
    }
    if ops.is_empty() {
        return Err(EvalError::InvalidInput(
            "synthesized D0 program must be nonempty".to_string(),
        ));
    }

    let nodes: Vec<Node> = ops
        .iter()
        .map(|op| {
            Node::Ordinary(Row::new(
                SmallVec::from_slice(op.src_slice()),
                SmallVec::from_slice(op.guard_slice()),
                SmallVec::from_slice(op.target_slice()),
            ))
        })
        .collect();
    let (pid, label_order) = encode(&nodes, &Limits::d0())?;
    let mut indexmap = Vec::with_capacity(principal_dim);
    for k in 0..principal_dim {
        let pos = label_order
            .iter()
            .position(|&orig| orig == k as u32)
            .ok_or_else(|| {
                EvalError::InvalidInput(format!("principal coordinate {k} missing from PID"))
            })?;
        indexmap.push(pos as u32);
    }

    Ok(MatrixSynthesis {
        ops,
        pid,
        width,
        auxiliaries: width - principal_dim,
        indexmap,
    })
}

/// Synthesize an exact D0 program realizing `diag(mat, 0_aux)` on `0..n` using O(log M) binary doubling.
pub fn synthesize_matrix(
    mat: &NatMatrix,
    max_ops: Option<usize>,
) -> Result<MatrixSynthesis, EvalError> {
    if mat.rows != mat.cols || mat.rows == 0 {
        return Err(EvalError::InvalidInput(format!(
            "synthesize_matrix requires nonempty square matrix, got {}x{}",
            mat.rows, mat.cols
        )));
    }
    let n = mat.rows;

    if mat.is_zero() {
        let ops: Vec<CompactOp> = (0..n).map(|k| make_d0_op(k as u32, &[], &[])).collect();
        return encode_synthesis(ops, n, n, max_ops);
    }

    if mat.is_identity() {
        let aux = n as u32;
        let mut ops = Vec::with_capacity(1 + 2 * n);
        ops.push(make_d0_op(aux, &[], &[]));
        for k in 0..n {
            let ku = k as u32;
            ops.push(make_d0_op(ku, &[], &[aux]));
            ops.push(make_d0_op(aux, &[], &[ku]));
        }
        return encode_synthesis(ops, n, n + 1, max_ops);
    }

    let (need_doubling, need_fan) = matrix_scratch_needs(&[mat]);
    let mut next_aux = n as u32;
    let mut col_banks = vec![None; n];
    for (c, slot) in col_banks.iter_mut().enumerate() {
        if (0..n).any(|r| !mat.get(r, c).is_zero()) {
            *slot = Some(next_aux);
            next_aux += 1;
        }
    }
    let s0 = need_doubling.then(|| {
        let v = next_aux;
        next_aux += 1;
        v
    });
    let s1 = need_doubling.then(|| {
        let v = next_aux;
        next_aux += 1;
        v
    });
    let fan = need_fan.then(|| {
        let v = next_aux;
        next_aux += 1;
        v
    });
    let total_width = next_aux as usize;

    let mut ops = Vec::new();
    // Clear all auxiliaries so arbitrary initial values in n..total_width are erased.
    for a in (n as u32)..next_aux {
        ops.push(make_d0_op(a, &[], &[]));
    }
    // Move inputs out of 0..n into banks (or erase zero columns).
    for (c, bank_opt) in col_banks.iter().enumerate() {
        match bank_opt {
            Some(bank) => ops.push(make_d0_op(c as u32, &[], &[*bank])),
            None => ops.push(make_d0_op(c as u32, &[], &[])),
        }
    }
    // Accumulate each nonzero column into 0..n via binary doubling.
    for (c, bank_opt) in col_banks.iter().enumerate() {
        if let Some(bank) = *bank_opt {
            emit_col_binary_doubling(&mut ops, bank, mat, c, 0, s0, s1, fan);
        }
    }

    encode_synthesis(ops, n, total_width, max_ops)
}

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
struct FlatMat4([u128; 16]);

struct BfsNode {
    state: FlatMat4,
    parent: usize,
    op: CompactOp,
    depth: usize,
}

fn generate_unguarded_ops(n: usize) -> Vec<CompactOp> {
    let mut ops = Vec::new();
    for s in 0..n {
        let su = s as u32;
        ops.push(make_d0_op(su, &[], &[]));
        for d in 0..n {
            if d != s {
                ops.push(make_d0_op(su, &[], &[d as u32]));
            }
        }
        for d1 in 0..n {
            if d1 == s {
                continue;
            }
            for d2 in (d1 + 1)..n {
                if d2 != s {
                    ops.push(make_d0_op(su, &[], &[d1 as u32, d2 as u32]));
                }
            }
        }
    }
    ops
}

fn apply_op_flat4(cur: &FlatMat4, op: &CompactOp, n: usize) -> Option<FlatMat4> {
    let s = op.sources[0] as usize;
    let s_off = s * n;
    if (0..n).all(|c| cur.0[s_off + c] == 0) {
        return None;
    }
    let mut next = *cur;
    for &d in op.target_slice() {
        let d_off = (d as usize) * n;
        for c in 0..n {
            next.0[d_off + c] = next.0[d_off + c].checked_add(cur.0[s_off + c])?;
        }
    }
    for c in 0..n {
        next.0[s_off + c] = 0;
    }
    Some(next)
}

fn ensure_all_principal_touched(ops: &mut Vec<CompactOp>, mat: &NatMatrix, n: usize) {
    let mut touched = [false; 4];
    for op in ops.iter() {
        for &v in op
            .src_slice()
            .iter()
            .chain(op.guard_slice())
            .chain(op.target_slice())
        {
            touched[v as usize] = true;
        }
    }
    if (0..n).all(|k| touched[k]) {
        return;
    }
    // At least one row of `mat` is zero because `ops` is nonempty; use it as scratch.
    let zero_row = (0..n)
        .find(|&r| (0..n).all(|c| mat.get(r, c).is_zero()))
        .expect("nonempty 0-aux D0 matrix must have a zero row");
    let z = zero_row as u32;
    for (k, &is_touched) in touched.iter().enumerate().take(n) {
        if !is_touched {
            let ku = k as u32;
            ops.push(make_d0_op(ku, &[], &[z]));
            ops.push(make_d0_op(z, &[], &[ku]));
        }
    }
}

/// Exact fixed-dimension BFS (`0` auxiliaries, `1 <= n <= 4`) finding a shortest unguarded D0 word.
#[must_use]
pub fn shortest_matrix_word(
    mat: &NatMatrix,
    max_states: usize,
    max_len: Option<usize>,
) -> Option<MatrixSynthesis> {
    if mat.rows != mat.cols || mat.rows == 0 || mat.rows > 4 {
        return None;
    }
    if max_states == 0 || max_len == Some(0) {
        return None;
    }
    let n = mat.rows;
    let all_rows_nonzero = (0..n).all(|r| (0..n).any(|c| !mat.get(r, c).is_zero()));
    if all_rows_nonzero {
        return None;
    }

    let mut target = FlatMat4([0u128; 16]);
    for r in 0..n {
        for c in 0..n {
            target.0[r * n + c] = mat.get(r, c).to_u128()?;
        }
    }

    if n == 1 {
        let ops = vec![make_d0_op(0, &[], &[])];
        return encode_synthesis(ops, 1, 1, max_len).ok();
    }

    let mut init = FlatMat4([0u128; 16]);
    for i in 0..n {
        init.0[i * n + i] = 1;
    }

    let actions = generate_unguarded_ops(n);
    let mut nodes = Vec::with_capacity(max_states.min(1024));
    nodes.push(BfsNode {
        state: init,
        parent: usize::MAX,
        op: make_d0_op(0, &[], &[]),
        depth: 0,
    });
    let mut visited: FxHashMap<FlatMat4, usize> = FxHashMap::default();
    visited.insert(init, 0);

    let mut head = 0usize;
    while head < nodes.len() {
        let cur_depth = nodes[head].depth;
        if max_len.is_some_and(|ml| cur_depth >= ml) {
            head += 1;
            continue;
        }
        let cur_state = nodes[head].state;
        for &op in &actions {
            let Some(next_state) = apply_op_flat4(&cur_state, &op, n) else {
                continue;
            };
            if next_state == target {
                let mut ops = vec![op];
                let mut p = head;
                while p != 0 && p != usize::MAX {
                    ops.push(nodes[p].op);
                    p = nodes[p].parent;
                }
                ops.reverse();
                ensure_all_principal_touched(&mut ops, mat, n);
                return encode_synthesis(ops, n, n, max_len).ok();
            }
            if visited.contains_key(&next_state) {
                continue;
            }
            if nodes.len() >= max_states {
                return None;
            }
            let next_idx = nodes.len();
            visited.insert(next_state, next_idx);
            nodes.push(BfsNode {
                state: next_state,
                parent: head,
                op,
                depth: cur_depth + 1,
            });
        }
        head += 1;
    }

    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use blind_bigint::BitBudget;
    use blind_codec::decode;
    use blind_ir::lower_tree;

    use crate::literal::eval_region_literal;

    fn mat_from_u64(n: usize, entries: &[u64]) -> NatMatrix {
        NatMatrix::from_dense(n, n, entries.iter().copied().map(Nat::from_u64).collect())
    }

    fn verify_synthesis(mat: &NatMatrix, syn: &MatrixSynthesis, inputs: &[&[u64]]) {
        let n = mat.rows;
        assert_eq!(syn.indexmap.len(), n);
        assert_eq!(syn.width, n + syn.auxiliaries);

        // 1. Verify flat matrix compilation equals diag(mat, 0_aux).
        let compiled = NatMatrix::from_d0_ops(&syn.ops, syn.width);
        for r in 0..syn.width {
            for c in 0..syn.width {
                let expected = if r < n && c < n {
                    mat.get(r, c).clone()
                } else {
                    Nat::ZERO
                };
                assert_eq!(
                    compiled.get(r, c),
                    &expected,
                    "compiled mismatch at ({r}, {c})"
                );
            }
        }

        // 2. Verify decoded PID matches literal evaluator even with nonzero garbage in auxiliaries.
        let tree = decode(&syn.pid, &Limits::d0(), None).unwrap();
        let ir = lower_tree(&tree).unwrap();
        assert_eq!(ir.width, syn.width);
        let budget = BitBudget::default();

        for &inp in inputs {
            assert_eq!(inp.len(), n);
            let x_nat: Vec<Nat> = inp.iter().copied().map(Nat::from_u64).collect();
            let expected_out = mat.mul_vec(&x_nat, &budget).unwrap();

            let mut state = vec![Nat::from_u64(77); syn.width];
            for k in 0..n {
                state[syn.indexmap[k] as usize] = x_nat[k].clone();
            }
            let res = eval_region_literal(&ir, &state, &Nat::ONE, None, &budget).unwrap();
            for k in 0..n {
                assert_eq!(
                    res.values[syn.indexmap[k] as usize], expected_out[k],
                    "PID eval output mismatch at coord {k} for input {inp:?}"
                );
            }
            // All auxiliaries must be zeroed at the end.
            for (v_idx, val) in res.values.iter().enumerate() {
                if !syn.indexmap.contains(&(v_idx as u32)) {
                    assert!(val.is_zero(), "auxiliary {v_idx} not zeroed: {val}");
                }
            }
        }
    }

    #[test]
    fn synthesize_zero_identity_perm_fib_and_large_coeff() {
        // Zero 3x3
        let z3 = NatMatrix::zeros(3, 3);
        let syn_z = synthesize_matrix(&z3, None).unwrap();
        assert_eq!(syn_z.auxiliaries, 0);
        verify_synthesis(&z3, &syn_z, &[&[0, 0, 0], &[5, 9, 13]]);

        // Identity 1x1 and 3x3
        for n in [1, 3] {
            let id = NatMatrix::identity(n);
            let syn_id = synthesize_matrix(&id, None).unwrap();
            let sample: Vec<u64> = (1..=n as u64).map(|k| k * 7).collect();
            verify_synthesis(&id, &syn_id, &[&sample]);
        }

        // Permutation 3x3: [x2, x0, x1]
        let perm = mat_from_u64(3, &[0, 0, 1, 1, 0, 0, 0, 1, 0]);
        let syn_perm = synthesize_matrix(&perm, None).unwrap();
        verify_synthesis(&perm, &syn_perm, &[&[11, 22, 33], &[0, 5, 0]]);

        // Fibonacci 2x2: [[0, 1], [1, 1]]
        let fib = mat_from_u64(2, &[0, 1, 1, 1]);
        let syn_fib = synthesize_matrix(&fib, None).unwrap();
        verify_synthesis(&fib, &syn_fib, &[&[0, 1], &[5, 8], &[100, 200]]);

        // Large entry M[0,1] = 1_000_000 in O(log M) ops
        let big = mat_from_u64(2, &[1, 1_000_000, 0, 1]);
        let syn_big = synthesize_matrix(&big, Some(150)).unwrap();
        assert!(
            syn_big.ops.len() < 100,
            "too many ops: {}",
            syn_big.ops.len()
        );
        verify_synthesis(&big, &syn_big, &[&[3, 7], &[0, 1]]);

        // Dense 4x4 with mixed large/small entries (exercises fanout >= 3 targets + doubling)
        let m4 = mat_from_u64(
            4,
            &[
                7, 13, 0, 255, //
                7, 0, 9, 127, //
                7, 5, 3, 63, //
                7, 1, 1, 31, //
            ],
        );
        let syn_m4 = synthesize_matrix(&m4, None).unwrap();
        verify_synthesis(&m4, &syn_m4, &[&[1, 2, 3, 4], &[10, 0, 5, 2]]);
    }

    #[test]
    fn shortest_matrix_word_finds_exact_minimal_words() {
        // Impossible when all rows are nonzero
        let fib2 = mat_from_u64(2, &[0, 1, 1, 1]);
        assert!(shortest_matrix_word(&fib2, 1000, None).is_none());

        // Fibonacci 3x3 with zero row 2: [[0,1,0],[1,1,1],[0,0,0]] in 3 ops
        let fib3 = mat_from_u64(3, &[0, 1, 0, 1, 1, 1, 0, 0, 0]);
        let syn_fib3 = shortest_matrix_word(&fib3, 10_000, Some(5)).unwrap();
        assert_eq!(syn_fib3.auxiliaries, 0);
        assert_eq!(syn_fib3.ops.len(), 3);
        verify_synthesis(&fib3, &syn_fib3, &[&[3, 5, 0], &[1, 1, 2]]);

        // 3x3 swap of coords 0 and 1 using zero row 2: [[0,1,0],[1,0,0],[0,0,0]] in 4 ops
        let swap3 = mat_from_u64(3, &[0, 1, 0, 1, 0, 0, 0, 0, 0]);
        let syn_swap = shortest_matrix_word(&swap3, 10_000, Some(6)).unwrap();
        assert_eq!(syn_swap.auxiliaries, 0);
        assert_eq!(syn_swap.ops.len(), 4);
        verify_synthesis(&swap3, &syn_swap, &[&[10, 20, 99]]);

        // Untouched coordinate gets repaired cleanly when max_len allows
        let partial = mat_from_u64(3, &[0, 0, 0, 1, 1, 0, 0, 0, 1]);
        let syn_partial = shortest_matrix_word(&partial, 5_000, None).unwrap();
        assert_eq!(syn_partial.auxiliaries, 0);
        verify_synthesis(&partial, &syn_partial, &[&[4, 7, 19]]);
    }
}
