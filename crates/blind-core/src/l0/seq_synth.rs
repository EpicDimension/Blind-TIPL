//! Multi-step inverse program synthesis from integer sequences (`Program-from-Sequence`).
//!
//! Given an observed integer sequence `(a_0, a_1, ..., a_m)`:
//! 1. Infers the minimal exact C-finite recurrence (order `d <= 5`, zero floats) via fraction-free
//!    Hankel Gaussian elimination.
//! 2. Compiles non-negative companion matrices (Fibonacci, Lucas, Tribonacci, Pell, geometric,
//!    periodic) and non-negative finite-difference Pascal/unipotent matrices (`n`, `n^2`, `n^3`,
//!    triangular numbers, ...) directly into compact canonical D0 PIDs using `synthesize_matrix_dag`.
//! 3. Strictly verifies bit-for-bit that the synthesized PID reproduces EVERY term `a_0..=a_m`
//!    under exact literal evaluation before returning.

use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_codec::{decode, Limits};
use blind_ir::{lower_tree, RegionIr};
use serde::Serialize;
use std::sync::{Arc, OnceLock};

use crate::d0::{synthesize_matrix_dag, NatMatrix};
use crate::literal::{eval_region_literal, step_ops_nat};

/// Synthesis strategy that produced a verified program for a target integer sequence.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub enum SeqSynthMethod {
    /// Non-negative C-finite companion matrix compiled via `synthesize_matrix_dag`.
    CompanionDag { order: usize },
    /// Non-negative forward finite-difference Pascal/unipotent matrix compiled via `synthesize_matrix_dag`.
    PolynomialPascalDag { degree: usize },
    /// Pure periodic rotation matrix compiled via `synthesize_matrix_dag`.
    PeriodicCycleDag { period: usize },
}

/// Verified synthesized Blind program reproducing a target integer sequence.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct SynthesizedSequenceProgram {
    pub pid: String,
    pub width: usize,
    pub ops_count: usize,
    pub output_var: usize,
    pub initial_state: Vec<String>,
    pub recurrence_coeffs: Option<Vec<String>>,
    pub method: SeqSynthMethod,
    pub verified_prefix_len: usize,
}

fn gcd_nat(mut a: Nat, mut b: Nat) -> Nat {
    while !b.is_zero() {
        let r = a.div_rem(&b).1;
        a = b;
        b = r;
    }
    a
}

#[inline]
fn abs_nat(x: &SignedInt) -> Nat {
    if x.is_negative() {
        x.neg_ref().to_nat().unwrap_or(Nat::ZERO)
    } else {
        x.to_nat().unwrap_or(Nat::ZERO)
    }
}

#[inline]
fn signed_from_parts(neg: bool, mag: Nat) -> SignedInt {
    let s = SignedInt::from_nat(&mag);
    if neg {
        s.neg_ref()
    } else {
        s
    }
}

fn normalize_row(row: &mut [SignedInt]) {
    let mut g = Nat::ZERO;
    for x in row.iter() {
        if !x.is_zero() {
            let ax = abs_nat(x);
            g = if g.is_zero() { ax } else { gcd_nat(g, ax) };
            if g.is_one() {
                break;
            }
        }
    }
    if g > Nat::ONE {
        for x in row.iter_mut() {
            if !x.is_zero() {
                let q = abs_nat(x).div_rem(&g).0;
                *x = signed_from_parts(x.is_negative(), q);
            }
        }
    }
    if let Some(first) = row.iter().find(|x| !x.is_zero()) {
        if first.is_negative() {
            for x in row.iter_mut() {
                *x = x.neg_ref();
            }
        }
    }
}

/// Infer the minimal exact C-finite linear recurrence of order `1 <= d <= max_order`:
/// `c[0] * a_{t+d} + c[1] * a_{t+d-1} + ... + c[d] * a_t = 0` with `c[0] > 0` and `gcd = 1`.
///
/// Requires `seq.len() >= 2 * d + 1` so the recurrence is genuinely overdetermined and verified
/// on at least `d + 1` consecutive equations (zero floats).
#[must_use]
pub fn infer_minimal_cfinite_recurrence(
    seq: &[Nat],
    max_order: usize,
) -> Option<(usize, Vec<SignedInt>)> {
    let cap = max_order.min(5);
    if seq.len() < 3 || cap == 0 {
        return None;
    }
    for d in 1..=cap {
        if seq.len() < 2 * d + 1 {
            break;
        }
        let ncols = d + 1;
        // Build reduced row basis on columns `[1..ncols, 0]` so `c[0]` is the last (free) column!
        let mut basis: Vec<(usize, Vec<SignedInt>)> = Vec::with_capacity(ncols);
        for t in 0..(seq.len() - d) {
            let mut row = Vec::with_capacity(ncols);
            for j in 1..=d {
                row.push(SignedInt::from_nat(&seq[t + d - j]));
            }
            row.push(SignedInt::from_nat(&seq[t + d]));
            if row.iter().all(SignedInt::is_zero) {
                continue;
            }
            for (pcol, prow) in &basis {
                if row[*pcol].is_zero() {
                    continue;
                }
                let a = prow[*pcol].clone();
                let b = row[*pcol].clone();
                let g = gcd_nat(abs_nat(&a), abs_nat(&b));
                let a_s = if g > Nat::ONE {
                    signed_from_parts(a.is_negative(), abs_nat(&a).div_rem(&g).0)
                } else {
                    a
                };
                let b_s = if g > Nat::ONE {
                    signed_from_parts(b.is_negative(), abs_nat(&b).div_rem(&g).0)
                } else {
                    b
                };
                for c in 0..ncols {
                    row[c] = a_s.mul_ref(&row[c]).sub_ref(&b_s.mul_ref(&prow[c]));
                }
            }
            if let Some(pcol) = row.iter().position(|x| !x.is_zero()) {
                normalize_row(&mut row);
                basis.push((pcol, row));
                if basis.len() == ncols {
                    break;
                }
            }
        }
        // If column `ncols - 1` (`c[0]`) is NOT a pivot, a monic recurrence of order `d` exists!
        if basis.iter().any(|(pc, _)| *pc == ncols - 1) {
            continue;
        }
        basis.sort_by_key(|(pc, _)| *pc);
        let mut num = vec![SignedInt::ZERO; ncols];
        num[ncols - 1] = SignedInt::ONE;
        for (pcol, row) in basis.iter().rev() {
            let mut acc = SignedInt::ZERO;
            for j in (*pcol + 1)..ncols {
                if !row[j].is_zero() && !num[j].is_zero() {
                    acc = acc.add_ref(&row[j].mul_ref(&num[j]));
                }
            }
            let piv = &row[*pcol];
            let piv_abs = abs_nat(piv);
            if !piv_abs.is_one() {
                let ps = SignedInt::from_nat(&piv_abs);
                for slot in &mut num {
                    if !slot.is_zero() {
                        *slot = slot.mul_ref(&ps);
                    }
                }
            }
            num[*pcol] = if piv.is_negative() {
                acc
            } else {
                acc.neg_ref()
            };
        }
        // Unpermute `[1..=d, 0]` -> `[0, 1..=d]`.
        let mut coeffs = Vec::with_capacity(ncols);
        coeffs.push(num[ncols - 1].clone());
        coeffs.extend_from_slice(&num[..d]);
        normalize_row(&mut coeffs);
        if coeffs[0].is_zero() {
            continue;
        }
        // Verify exact satisfaction on EVERY equation `t = 0..seq.len() - d`.
        let mut ok = true;
        for t in 0..(seq.len() - d) {
            let mut acc = SignedInt::ZERO;
            for (j, cj) in coeffs.iter().enumerate() {
                if !cj.is_zero() {
                    acc = acc.add_ref(&cj.mul_ref(&SignedInt::from_nat(&seq[t + d - j])));
                }
            }
            if !acc.is_zero() {
                ok = false;
                break;
            }
        }
        if ok {
            return Some((d, coeffs));
        }
    }
    None
}

/// Compile a target square `NatMatrix` + principal initial state `init_p` + principal output coord
/// `out_p` into a verified `SynthesizedSequenceProgram` using `synthesize_matrix_dag` and checking
/// exact literal reproduction of `seq[0..seq.len()]`!
fn compile_and_verify_matrix(
    mat: &NatMatrix,
    init_p: &[Nat],
    out_p: usize,
    seq: &[Nat],
    method: SeqSynthMethod,
    recurrence_coeffs: Option<Vec<String>>,
    max_ops: Option<usize>,
) -> Option<SynthesizedSequenceProgram> {
    let syn = synthesize_matrix_dag(mat, max_ops).ok()?;
    let lim = Limits::d0();
    let nodes = decode(&syn.pid, &lim, None).ok()?;
    let ir = lower_tree(&nodes).ok()?;
    let mut init_encoded = vec![Nat::ZERO; ir.width];
    for (p_idx, val) in init_p.iter().enumerate() {
        let enc_idx = *syn.indexmap.get(p_idx)? as usize;
        if enc_idx >= ir.width {
            return None;
        }
        init_encoded[enc_idx] = val.clone();
    }
    let out_enc = *syn.indexmap.get(out_p)? as usize;
    if init_encoded[out_enc] != seq[0] {
        return None;
    }

    // Strictly verify every single step `t = 1..seq.len()` via exact literal evaluation!
    let bgt = BitBudget::default();
    let mut cur = init_encoded.clone();
    for expected in seq.iter().skip(1) {
        let step_res = eval_region_literal(&ir, &cur, &Nat::ONE, None, &bgt).ok()?;
        cur = step_res.values;
        if &cur[out_enc] != expected {
            return None;
        }
    }

    Some(SynthesizedSequenceProgram {
        pid: syn.pid.to_decimal_string(),
        width: ir.width,
        ops_count: syn.ops.len(),
        output_var: out_enc,
        initial_state: init_encoded.iter().map(Nat::to_decimal_string).collect(),
        recurrence_coeffs,
        method,
        verified_prefix_len: seq.len(),
    })
}

/// Try exact periodic cycle synthesis (`a_{t+p} = a_t`, `1 <= p <= 6`).
fn try_synthesize_periodic(
    seq: &[Nat],
    max_ops: Option<usize>,
) -> Option<SynthesizedSequenceProgram> {
    for p in 1..=6usize {
        if seq.len() < 2 * p {
            continue;
        }
        if (p..seq.len()).all(|i| seq[i] == seq[i - p]) {
            // Rotation matrix `P`: `x_0' = x_1, ..., x_{p-1}' = x_0`!
            let mut data = vec![Nat::ZERO; p * p];
            for i in 0..p {
                data[i * p + ((i + 1) % p)] = Nat::ONE;
            }
            let mat = NatMatrix::from_dense(p, p, data);
            let init_p: Vec<Nat> = seq[..p].to_vec();
            if let Some(res) = compile_and_verify_matrix(
                &mat,
                &init_p,
                0,
                seq,
                SeqSynthMethod::PeriodicCycleDag { period: p },
                None,
                max_ops,
            ) {
                return Some(res);
            }
        }
    }
    None
}

struct CachedPascalTemplate {
    pid: String,
    ir: Arc<RegionIr>,
    ops_count: usize,
    indexmap: Vec<u32>,
    out_enc: usize,
}

static PASCAL_TEMPLATES: [OnceLock<Option<CachedPascalTemplate>>; 4] = [
    OnceLock::new(),
    OnceLock::new(),
    OnceLock::new(),
    OnceLock::new(),
];

fn get_pascal_template(deg: usize) -> Option<&'static CachedPascalTemplate> {
    let slot = PASCAL_TEMPLATES.get(deg.checked_sub(1)?)?;
    slot.get_or_init(|| {
        let dim = deg + 1;
        let mut data = vec![Nat::ZERO; dim * dim];
        for i in 0..dim {
            data[i * dim + i] = Nat::ONE;
            if i + 1 < dim {
                data[i * dim + (i + 1)] = Nat::ONE;
            }
        }
        let mat = NatMatrix::from_dense(dim, dim, data);
        let syn = synthesize_matrix_dag(&mat, None).ok()?;
        let lim = Limits::d0();
        let nodes = decode(&syn.pid, &lim, None).ok()?;
        let ir = lower_tree(&nodes).ok()?;
        let out_enc = *syn.indexmap.first()? as usize;
        if out_enc >= ir.width {
            return None;
        }
        Some(CachedPascalTemplate {
            pid: syn.pid.to_decimal_string(),
            ir,
            ops_count: syn.ops.len(),
            indexmap: syn.indexmap,
            out_enc,
        })
    })
    .as_ref()
}

fn verify_cached_pascal(
    tpl: &CachedPascalTemplate,
    init_p: &[Nat],
    seq: &[Nat],
    deg: usize,
) -> Option<SynthesizedSequenceProgram> {
    let mut init_encoded = vec![Nat::ZERO; tpl.ir.width];
    for (p_idx, val) in init_p.iter().enumerate() {
        let enc_idx = *tpl.indexmap.get(p_idx)? as usize;
        if enc_idx >= tpl.ir.width {
            return None;
        }
        init_encoded[enc_idx] = val.clone();
    }
    if init_encoded[tpl.out_enc] != seq[0] {
        return None;
    }
    let mut cur = init_encoded.clone();
    if let Some(ops) = tpl.ir.flat_ops() {
        for expected in seq.iter().skip(1) {
            step_ops_nat(ops, &mut cur);
            if &cur[tpl.out_enc] != expected {
                return None;
            }
        }
    } else {
        let bgt = BitBudget::default();
        for expected in seq.iter().skip(1) {
            let step_res = eval_region_literal(&tpl.ir, &cur, &Nat::ONE, None, &bgt).ok()?;
            cur = step_res.values;
            if &cur[tpl.out_enc] != expected {
                return None;
            }
        }
    }
    Some(SynthesizedSequenceProgram {
        pid: tpl.pid.clone(),
        width: tpl.ir.width,
        ops_count: tpl.ops_count,
        output_var: tpl.out_enc,
        initial_state: init_encoded.iter().map(Nat::to_decimal_string).collect(),
        recurrence_coeffs: None,
        method: SeqSynthMethod::PolynomialPascalDag { degree: deg },
        verified_prefix_len: seq.len(),
    })
}

/// Try exact non-negative forward finite-difference Pascal/unipotent synthesis (`deg 1..=4`).
/// Captures ALL polynomials with non-negative forward differences: `n`, `n^2`, `n^3`, `triangular(n)`,
/// `a*n^2 + b*n + c` (`a, b, c >= 0`), etc.!
fn try_synthesize_polynomial_pascal(
    seq: &[Nat],
    max_ops: Option<usize>,
) -> Option<SynthesizedSequenceProgram> {
    if seq.len() < 4 {
        return None;
    }
    let mut init_diffs: Vec<Nat> = Vec::with_capacity(5);
    init_diffs.push(seq[0].clone());
    let mut prev: Vec<Nat> = Vec::with_capacity(seq.len() - 1);
    for w in seq.windows(2) {
        prev.push(w[1].sub_checked(&w[0])?);
    }
    init_diffs.push(prev[0].clone());

    for deg in 1..=4usize {
        if seq.len() < deg + 3 {
            break;
        }
        let mut next: Vec<Nat> = Vec::with_capacity(prev.len() - 1);
        let mut all_zero = true;
        for w in prev.windows(2) {
            let d = w[1].sub_checked(&w[0])?;
            if !d.is_zero() {
                all_zero = false;
            }
            next.push(d);
        }
        if all_zero {
            let dim = deg + 1;
            if let Some(tpl) = get_pascal_template(deg) {
                if max_ops.is_none_or(|cap| tpl.ops_count <= cap) {
                    if let Some(res) = verify_cached_pascal(tpl, &init_diffs[..dim], seq, deg) {
                        return Some(res);
                    }
                } else {
                    let mut data = vec![Nat::ZERO; dim * dim];
                    for i in 0..dim {
                        data[i * dim + i] = Nat::ONE;
                        if i + 1 < dim {
                            data[i * dim + (i + 1)] = Nat::ONE;
                        }
                    }
                    let mat = NatMatrix::from_dense(dim, dim, data);
                    if let Some(res) = compile_and_verify_matrix(
                        &mat,
                        &init_diffs[..dim],
                        0,
                        seq,
                        SeqSynthMethod::PolynomialPascalDag { degree: deg },
                        None,
                        max_ops,
                    ) {
                        return Some(res);
                    }
                }
            }
        }
        init_diffs.push(next[0].clone());
        prev = next;
    }
    None
}

/// Synthesize a verified compact Blind D0 PID reproducing `seq = [a_0, a_1, ..., a_m]` from step 0.
#[must_use]
pub fn synthesize_program_for_sequence(
    seq: &[Nat],
    max_order: usize,
    max_ops: Option<usize>,
) -> Option<SynthesizedSequenceProgram> {
    if seq.len() < 3 {
        return None;
    }
    // 1. Periodic cycles (constant, period 2..=6).
    if let Some(res) = try_synthesize_periodic(seq, max_ops) {
        return Some(res);
    }
    // 2. Non-negative forward finite-difference Pascal/unipotent synthesis (`n`, `n^2`, `n^3`, ...)
    //    in O(N) before Hankel Gaussian elimination!
    if let Some(res) = try_synthesize_polynomial_pascal(seq, max_ops) {
        return Some(res);
    }
    // 3. Non-negative C-finite companion recurrence (`c[0] == 1` and `c[1..=d] <= 0`, i.e.,
    //    `a_{t+d} = sum_{k=1}^d w_k a_{t+d-k}` with `w_k >= 0`: Fibonacci, Lucas, Tribonacci,
    //    Pell, geometric `r^t`, etc.!).
    if let Some((d, coeffs)) = infer_minimal_cfinite_recurrence(seq, max_order) {
        if coeffs[0] == SignedInt::ONE && coeffs[1..].iter().all(|c| !c.is_positive()) {
            let weights: Vec<Nat> = coeffs[1..]
                .iter()
                .map(|c| c.neg_ref().to_nat().unwrap_or(Nat::ZERO))
                .collect();
            // Companion matrix in ascending lag order `[a_t, a_{t+1}, ..., a_{t+d-1}]`:
            // row i < d-1: e_{i+1}; row d-1: [w_d, w_{d-1}, ..., w_1]!
            let mut data = vec![Nat::ZERO; d * d];
            for i in 0..(d - 1) {
                data[i * d + (i + 1)] = Nat::ONE;
            }
            for k in 0..d {
                data[(d - 1) * d + k] = weights[d - 1 - k].clone();
            }
            let mat = NatMatrix::from_dense(d, d, data);
            let init_p: Vec<Nat> = seq[..d].to_vec();
            let rec_strs: Vec<String> = coeffs.iter().map(ToString::to_string).collect();
            if let Some(res) = compile_and_verify_matrix(
                &mat,
                &init_p,
                0,
                seq,
                SeqSynthMethod::CompanionDag { order: d },
                Some(rec_strs),
                max_ops,
            ) {
                return Some(res);
            }
        }
    }
    None
}
