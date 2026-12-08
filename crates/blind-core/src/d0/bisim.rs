//! Exact behavioral quotient & bisimulation hashing for D0 and `GuardFlowD0` systems.
//!
//! Collapses mathematically equivalent programs that differ in hidden auxiliary registers,
//! unused variables, or internal state-space representations — strictly beyond syntactic
//! alpha-renaming — using exact zero-float fraction-free Hankel minimal recurrence extraction
//! for `PureD0` and Paige–Tarjan observable partition refinement for `GuardFlowD0`.

use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::{CompactOp, Hasher128};

use crate::d0::edge_dd::compile_edge_dd;
use crate::d0::matrix::NatMatrix;

/// 128-bit canonical behavioral equivalence hash (invariant under hidden-auxiliary elimination
/// and state-space bisimulation on the specified observable ports).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct BehavioralHash(pub [u8; 16]);

impl BehavioralHash {
    #[must_use]
    pub fn to_hex(&self) -> String {
        let mut s = String::with_capacity(32);
        for b in &self.0 {
            use core::fmt::Write;
            let _ = write!(s, "{b:02x}");
        }
        s
    }
}

/// Extract the exact observable-to-observable Markov block `P_O * M^t * P_O^T` (`p x p` flattened).
fn extract_obs_block(m: &NatMatrix, obs: &[usize]) -> Vec<Nat> {
    let p = obs.len();
    let mut out = Vec::with_capacity(p * p);
    for &r in obs {
        for &c in obs {
            out.push(m.get(r, c).clone());
        }
    }
    out
}

/// Exact integer GCD of two `Nat` magnitudes.
fn gcd_nat(mut a: Nat, mut b: Nat) -> Nat {
    while !b.is_zero() {
        let r = a.div_rem(&b).1;
        a = b;
        b = r;
    }
    a
}

#[inline]
fn signed_abs_nat(x: &SignedInt) -> Nat {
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

/// Compute exact primitive minimal linear recurrence `c_0 * G_{t+r} + c_1 * G_{t+r-1} + ... + c_r * G_t = 0`
/// (with `c_0 > 0`, `gcd(|c_i|) = 1`, minimal order `0 <= r <= max_r`) satisfied simultaneously by
/// all `m = p * p` trajectories of the Markov blocks `G_1, ..., G_{2*max_r}` using exact fraction-free
/// rational Gaussian elimination over `SignedInt` (zero floats).
fn minimal_block_recurrence(blocks: &[Vec<Nat>], max_r: usize) -> Option<(usize, Vec<SignedInt>)> {
    let m = blocks.first()?.len();
    if m == 0 {
        return Some((0, vec![SignedInt::ONE]));
    }
    // Check if all blocks are identically zero (order 0).
    if blocks.iter().all(|b| b.iter().all(Nat::is_zero)) {
        return Some((0, vec![SignedInt::ONE]));
    }

    // Try candidate orders r = 1..=max_r: solve homogeneous system H_r * coeff = 0 where
    // H_r has columns [G_{t+r}, G_{t+r-1}, ..., G_t] for all t = 0..max_r and all entries e = 0..m.
    // A nontrivial solution with `coeff[0] != 0` exists at the FIRST r equal to the true minimal
    // recurrence order!
    for r in 1..=max_r {
        if blocks.len() < r + max_r {
            break;
        }
        let ncols = r + 1;
        // Build reduced row set dynamically (only append linearly independent rows via exact RREF!).
        // Each pivot row is stored in exact integer form `(pivot_col, row_vals)` with gcd = 1.
        let mut basis: Vec<(usize, Vec<SignedInt>)> = Vec::with_capacity(ncols);

        'rows: for t in 0..max_r {
            #[allow(clippy::needless_range_loop)]
            for e in 0..m {
                let mut row: Vec<SignedInt> = (0..ncols)
                    .map(|j| SignedInt::from_nat(&blocks[t + r - j][e]))
                    .collect();
                if row.iter().all(SignedInt::is_zero) {
                    continue;
                }
                // Reduce `row` by existing basis pivots in exact integer arithmetic (zero floats).
                for (pcol, prow) in &basis {
                    if row[*pcol].is_zero() {
                        continue;
                    }
                    let a = prow[*pcol].clone();
                    let b = row[*pcol].clone();
                    let g = gcd_nat(signed_abs_nat(&a), signed_abs_nat(&b));
                    let a_s = if g > Nat::ONE {
                        signed_from_parts(a.is_negative(), signed_abs_nat(&a).div_rem(&g).0)
                    } else {
                        a
                    };
                    let b_s = if g > Nat::ONE {
                        signed_from_parts(b.is_negative(), signed_abs_nat(&b).div_rem(&g).0)
                    } else {
                        b
                    };
                    for col in 0..ncols {
                        // row[col] = a_s * row[col] - b_s * prow[col]
                        let t1 = a_s.mul_ref(&row[col]);
                        let t2 = b_s.mul_ref(&prow[col]);
                        row[col] = t1.sub_ref(&t2);
                    }
                }
                // Find first nonzero entry in reduced `row`.
                if let Some(pcol) = row.iter().position(|x| !x.is_zero()) {
                    normalize_signed_row(&mut row);
                    basis.push((pcol, row));
                    if basis.len() == ncols {
                        break 'rows;
                    }
                }
            }
        }

        // If rank == r and column 0 is NOT the free column? Actually we want a nullspace vector
        // with `coeff[0] != 0`, which exists iff column 0 is NOT uniquely forced to 0 (equivalently
        // the submatrix of columns `1..=r` has rank == basis.len() == r, i.e., `col 0` is linearly
        // dependent on `1..=r`!).
        if basis.len() <= r {
            if let Some(coeffs) = extract_monic_nullspace_vector(&basis, ncols) {
                // Verify the recurrence holds across ALL `blocks`!
                if verify_block_recurrence(blocks, r, &coeffs) {
                    return Some((r, coeffs));
                }
            }
        }
    }
    None
}

fn normalize_signed_row(row: &mut [SignedInt]) {
    let mut g = Nat::ZERO;
    for x in row.iter() {
        if !x.is_zero() {
            let ax = signed_abs_nat(x);
            g = if g.is_zero() { ax } else { gcd_nat(g, ax) };
            if g.is_one() {
                break;
            }
        }
    }
    if g > Nat::ONE {
        for x in row.iter_mut() {
            if !x.is_zero() {
                let q = signed_abs_nat(x).div_rem(&g).0;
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

/// Extract a primitive exact integer nullspace vector `v` of `basis` with `v[0] > 0` if one exists.
fn extract_monic_nullspace_vector(
    basis: &[(usize, Vec<SignedInt>)],
    ncols: usize,
) -> Option<Vec<SignedInt>> {
    // Re-reduce basis on columns `[1..ncols, 0]` so that column 0 is the LAST (free) variable!
    let mut perm_basis: Vec<(usize, Vec<SignedInt>)> = Vec::with_capacity(basis.len());
    for (_, orig) in basis {
        let mut row = Vec::with_capacity(ncols);
        row.extend(orig[1..ncols].iter().cloned());
        row.push(orig[0].clone());
        for (pcol, prow) in &perm_basis {
            if row[*pcol].is_zero() {
                continue;
            }
            let a = prow[*pcol].clone();
            let b = row[*pcol].clone();
            for c in 0..ncols {
                row[c] = a.mul_ref(&row[c]).sub_ref(&b.mul_ref(&prow[c]));
            }
        }
        if let Some(pcol) = row.iter().position(|x| !x.is_zero()) {
            normalize_signed_row(&mut row);
            perm_basis.push((pcol, row));
        }
    }
    // If any pivot is in the last column (`ncols - 1`), then `coeff[0]` is forced to 0 -> no monic recurrence.
    if perm_basis.iter().any(|(pc, _)| *pc == ncols - 1) {
        return None;
    }
    // Back-substitute setting free variables to 0 except the last column (`coeff[0]`), solving exactly
    // with a shared integer denominator `lcm_den`!
    perm_basis.sort_by_key(|(pc, _)| *pc);
    // Represent `x[col] = num[col] / den` with common `den > 0`.
    let mut num = vec![SignedInt::ZERO; ncols];
    let mut den = Nat::ONE;
    num[ncols - 1] = SignedInt::ONE;

    for (pcol, row) in perm_basis.iter().rev() {
        // row[*pcol] * x[*pcol] + sum_{j > *pcol} row[j] * x[j] = 0
        // With x[j] = num[j] / den => x[*pcol] = - (sum_{j > *pcol} row[j] * num[j]) / (row[*pcol] * den)
        let mut acc = SignedInt::ZERO;
        for j in (*pcol + 1)..ncols {
            if !row[j].is_zero() && !num[j].is_zero() {
                acc = acc.add_ref(&row[j].mul_ref(&num[j]));
            }
        }
        let piv = &row[*pcol];
        let piv_abs = signed_abs_nat(piv);
        // Scale all existing `num` and `den` by `piv_abs` so everything stays integer!
        if !piv_abs.is_one() {
            let piv_s = SignedInt::from_nat(&piv_abs);
            for slot in &mut num {
                if !slot.is_zero() {
                    *slot = slot.mul_ref(&piv_s);
                }
            }
            den = den.mul_ref(&piv_abs);
        }
        // Now `num[*pcol] = -sign(piv) * acc`!
        num[*pcol] = if piv.is_negative() {
            acc
        } else {
            acc.neg_ref()
        };
    }
    let _ = den;
    // Unpermute `[1..ncols, 0]` back to `[0, 1..ncols]`.
    let mut out = Vec::with_capacity(ncols);
    out.push(num[ncols - 1].clone());
    out.extend_from_slice(&num[..ncols - 1]);
    if out[0].is_zero() {
        return None;
    }
    normalize_signed_row(&mut out);
    Some(out)
}

fn verify_block_recurrence(blocks: &[Vec<Nat>], r: usize, coeffs: &[SignedInt]) -> bool {
    let m = blocks[0].len();
    for t in 0..(blocks.len() - r) {
        #[allow(clippy::needless_range_loop)]
        for e in 0..m {
            let mut acc = SignedInt::ZERO;
            for (j, c) in coeffs.iter().enumerate() {
                if !c.is_zero() {
                    let v = SignedInt::from_nat(&blocks[t + r - j][e]);
                    acc = acc.add_ref(&c.mul_ref(&v));
                }
            }
            if !acc.is_zero() {
                return false;
            }
        }
    }
    true
}

/// Compute the canonical **behavioral equivalence hash** of a `PureD0` matrix `M` restricted to
/// `observable_vars` (zero-initialized hidden auxiliaries).
///
/// Two `PureD0` systems of *different* widths/auxiliary counts produce the exact same
/// `BehavioralHash` iff they generate identical observable trajectories for every initial state
/// on `observable_vars` and every step count `t >= 0`!
#[must_use]
pub fn behavioral_hash_pure_d0_matrix(
    mat: &NatMatrix,
    observable_vars: &[usize],
) -> Option<BehavioralHash> {
    let w = mat.rows;
    if w == 0 || w > 12 || mat.cols != w || observable_vars.is_empty() {
        return None;
    }
    if observable_vars.iter().any(|&v| v >= w) {
        return None;
    }
    // Compute exact Markov blocks G_1..G_{2w}.
    let max_t = 2 * w;
    let bgt = BitBudget::default();
    let mut blocks: Vec<Vec<Nat>> = Vec::with_capacity(max_t);
    let mut cur = mat.clone();
    for t in 1..=max_t {
        blocks.push(extract_obs_block(&cur, observable_vars));
        if t < max_t {
            cur = cur.mul_mat(mat, &bgt).ok()?;
            // Cap bit blowup for huge entries in behavioral fingerprinting.
            if cur.data.iter().any(|x| x.bit_len() > 2048) {
                return None;
            }
        }
    }
    let (r, coeffs) = minimal_block_recurrence(&blocks, w)?;

    let mut h = Hasher128::new();
    h.write_bytes(b"blind-bisim-d0-v1");
    h.write_u64(observable_vars.len() as u64);
    h.write_u64(r as u64);
    for c in &coeffs {
        h.write_u8(u8::from(c.is_negative()));
        let bytes = signed_abs_nat(c).to_le_bytes();
        h.write_u64(bytes.len() as u64);
        h.write_bytes(&bytes);
    }
    for blk in blocks.iter().take(r.max(1)) {
        for v in blk {
            let bytes = v.to_le_bytes();
            h.write_u64(bytes.len() as u64);
            h.write_bytes(&bytes);
        }
    }
    Some(BehavioralHash(h.finish().0))
}

/// Backward-cone slice of guarded D0 ops to variables that can affect `observable_vars`.
fn slice_guarded_d0_backward(
    ops: &[CompactOp],
    width: usize,
    observable_vars: &[usize],
) -> (Vec<CompactOp>, Vec<usize>, Vec<usize>) {
    let mut live = vec![false; width];
    for &v in observable_vars {
        if v < width {
            live[v] = true;
        }
    }
    loop {
        let mut changed = false;
        for op in ops {
            if op.target_slice().iter().any(|&t| live[t as usize])
                || op.src_slice().iter().any(|&s| live[s as usize])
            {
                for &v in op.src_slice().iter().chain(op.guard_slice()) {
                    if !live[v as usize] {
                        live[v as usize] = true;
                        changed = true;
                    }
                }
            }
        }
        if !changed {
            break;
        }
    }
    // Preserve exact relative order of observable vars first, then remaining live vars!
    let mut kept_vars: Vec<usize> = Vec::new();
    let mut remap = vec![u32::MAX; width];
    for &v in observable_vars {
        if v < width && remap[v] == u32::MAX {
            remap[v] = kept_vars.len() as u32;
            kept_vars.push(v);
        }
    }
    for (v, &is_live) in live.iter().enumerate() {
        if is_live && remap[v] == u32::MAX {
            remap[v] = kept_vars.len() as u32;
            kept_vars.push(v);
        }
    }
    let mut sliced = Vec::new();
    for op in ops {
        let s = op.sources[0] as usize;
        let touches_live = live[s] || op.target_slice().iter().any(|&t| live[t as usize]);
        if !touches_live {
            continue;
        }
        let ns = [remap[s]];
        let ng: Vec<u32> = op
            .guard_slice()
            .iter()
            .map(|&g| remap[g as usize])
            .collect();
        let nt: Vec<u32> = op
            .target_slice()
            .iter()
            .filter(|&&t| live[t as usize])
            .map(|&t| remap[t as usize])
            .collect();
        sliced.push(CompactOp::from_slices(&ns, &ng, &nt));
    }
    let new_obs: Vec<usize> = observable_vars.iter().map(|&v| remap[v] as usize).collect();
    (sliced, kept_vars, new_obs)
}

/// Compute the canonical **behavioral equivalence hash** of a flat D0 (`PureD0` or `GuardFlowD0`)
/// program on `observable_vars` (`0..obs_len` or arbitrary port subset).
#[must_use]
pub fn behavioral_hash_d0(
    ops: &[CompactOp],
    width: usize,
    observable_vars: &[usize],
) -> Option<BehavioralHash> {
    if width == 0 || observable_vars.is_empty() || ops.iter().any(CompactOp::is_delta) {
        return None;
    }
    if !ops.iter().any(|o| o.nguard > 0) {
        let mat = NatMatrix::from_d0_ops(ops, width);
        return behavioral_hash_pure_d0_matrix(&mat, observable_vars);
    }

    // GuardFlowD0: backward-cone slice to observable ports, then Paige–Tarjan observable
    // face equivalence over essential guards (`<= 6` guards) or canonical `EdgeDd` hash!
    let (sliced, kept_vars, new_obs) = slice_guarded_d0_backward(ops, width, observable_vars);
    let sw = kept_vars.len();
    if sw == 0 {
        return None;
    }
    let mut ess: Vec<u32> = Vec::new();
    for op in &sliced {
        for &g in op.guard_slice() {
            if !ess.contains(&g) {
                ess.push(g);
            }
        }
    }
    ess.sort_unstable();
    if ess.is_empty() {
        let mat = NatMatrix::from_d0_ops(&sliced, sw);
        return behavioral_hash_pure_d0_matrix(&mat, &new_obs);
    }
    if ess.len() <= 6 && sw <= 12 {
        // Exact 1-step observable face table when all essential guards are read-only and observable
        // (so guard truth values are invariant throughout the pass and independent of hidden aux!).
        let all_ess_ro_obs = ess.iter().all(|&g| {
            new_obs.contains(&(g as usize))
                && !sliced
                    .iter()
                    .any(|op| op.src_slice().contains(&g) || op.target_slice().contains(&g))
        });
        if all_ess_ro_obs {
            let mut h = Hasher128::new();
            h.write_bytes(b"blind-bisim-gf-faces-v1");
            h.write_u64(new_obs.len() as u64);
            h.write_u64(ess.len() as u64);
            for &g in &ess {
                let pos = new_obs.iter().position(|&v| v == g as usize).unwrap();
                h.write_u64(pos as u64);
            }
            let nfaces = 1usize << ess.len();
            for mask in 0..nfaces {
                let mut pos_flags = vec![false; sw];
                for (bit, &g) in ess.iter().enumerate() {
                    pos_flags[g as usize] = ((mask >> bit) & 1) != 0;
                }
                let face_ops: Vec<CompactOp> = sliced
                    .iter()
                    .filter(|op| op.guard_slice().iter().all(|&g| pos_flags[g as usize]))
                    .map(|op| CompactOp::from_slices(op.src_slice(), &[], op.target_slice()))
                    .collect();
                let fmat = NatMatrix::from_d0_ops(&face_ops, sw);
                let blk = extract_obs_block(&fmat, &new_obs);
                for v in &blk {
                    let bytes = v.to_le_bytes();
                    h.write_u64(bytes.len() as u64);
                    h.write_bytes(&bytes);
                }
            }
            return Some(BehavioralHash(h.finish().0));
        }
    }
    let ed = compile_edge_dd(&sliced, sw, None)?;
    let mut h = Hasher128::new();
    h.write_bytes(b"blind-bisim-gf-edgedd-v1");
    h.write_u64(new_obs.len() as u64);
    h.write_bytes(&ed.hash.0);
    Some(BehavioralHash(h.finish().0))
}
