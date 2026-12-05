use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::{CompactOp, Hasher128};
use core::fmt;

use crate::types::EvalError;

/// Deterministic 128-bit content hash of a numeric `NatMatrix`.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct MatrixHash(pub [u8; 16]);

impl fmt::Debug for MatrixHash {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        for b in self.0 {
            write!(f, "{b:02x}")?;
        }
        Ok(())
    }
}

/// Compact nonnegative integer matrix (`rows * cols` row-major).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NatMatrix {
    pub rows: usize,
    pub cols: usize,
    pub data: Vec<Nat>,
    pub hash: MatrixHash,
}

impl NatMatrix {
    #[must_use]
    pub fn from_dense(rows: usize, cols: usize, data: Vec<Nat>) -> Self {
        debug_assert_eq!(rows * cols, data.len());
        let mut h = Hasher128::new();
        h.write_u64(rows as u64);
        h.write_u64(cols as u64);
        for (idx, val) in data.iter().enumerate() {
            if !val.is_zero() {
                h.write_u64(idx as u64);
                let le = val.to_le_bytes();
                h.write_u64(le.len() as u64);
                h.write_bytes(&le);
            }
        }
        let hash = MatrixHash(h.finish().0);
        Self {
            rows,
            cols,
            data,
            hash,
        }
    }

    #[must_use]
    pub fn identity(n: usize) -> Self {
        let mut data = vec![Nat::ZERO; n * n];
        for i in 0..n {
            data[i * n + i] = Nat::ONE;
        }
        Self::from_dense(n, n, data)
    }

    #[must_use]
    pub fn zeros(rows: usize, cols: usize) -> Self {
        Self::from_dense(rows, cols, vec![Nat::ZERO; rows * cols])
    }

    #[inline]
    #[must_use]
    pub fn get(&self, r: usize, c: usize) -> &Nat {
        &self.data[r * self.cols + c]
    }

    #[must_use]
    pub fn is_zero(&self) -> bool {
        self.data.iter().all(Nat::is_zero)
    }

    #[must_use]
    pub fn is_identity(&self) -> bool {
        if self.rows != self.cols {
            return false;
        }
        for r in 0..self.rows {
            for c in 0..self.cols {
                let expected_one = r == c;
                let v = self.get(r, c);
                if expected_one {
                    if !v.is_one() {
                        return false;
                    }
                } else if !v.is_zero() {
                    return false;
                }
            }
        }
        true
    }

    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        let heap: usize = self.data.iter().map(Nat::heap_bytes).sum();
        core::mem::size_of::<Self>() + self.data.capacity() * core::mem::size_of::<Nat>() + heap
    }

    /// Compile an unguarded D0 flat op list into its exact single-pass matrix `M`.
    #[must_use]
    pub fn from_d0_ops(ops: &[CompactOp], width: usize) -> Self {
        let mut rows = vec![Nat::ZERO; width * width];
        for i in 0..width {
            rows[i * width + i] = Nat::ONE;
        }
        for op in ops {
            debug_assert!(!op.is_delta());
            let s = op.sources[0] as usize;
            let src_row_start = s * width;
            let src_copy: Vec<Nat> = rows[src_row_start..src_row_start + width].to_vec();
            for &d in op.target_slice() {
                let dst_start = (d as usize) * width;
                for c in 0..width {
                    if !src_copy[c].is_zero() {
                        rows[dst_start + c].add_assign_owned(&src_copy[c]);
                    }
                }
            }
            for c in 0..width {
                rows[src_row_start + c] = Nat::ZERO;
            }
        }
        Self::from_dense(width, width, rows)
    }

    pub fn mul_vec(&self, x: &[Nat], budget: &BitBudget) -> Result<Vec<Nat>, EvalError> {
        debug_assert_eq!(self.cols, x.len());
        let mut out = vec![Nat::ZERO; self.rows];
        for (r, slot) in out.iter_mut().enumerate().take(self.rows) {
            let mut acc = Nat::ZERO;
            let row_start = r * self.cols;
            for c in 0..self.cols {
                let coeff = &self.data[row_start + c];
                if !coeff.is_zero() && !x[c].is_zero() {
                    let term = coeff.checked_mul_budget(&x[c], budget)?;
                    acc.add_assign_owned(&term);
                    budget.check_value_bits(acc.bit_len())?;
                }
            }
            *slot = acc;
        }
        Ok(out)
    }

    pub fn mul_mat(&self, rhs: &Self, budget: &BitBudget) -> Result<Self, EvalError> {
        debug_assert_eq!(self.cols, rhs.rows);
        budget.check_matrix_dims(self.rows, rhs.cols)?;
        let mut out = vec![Nat::ZERO; self.rows * rhs.cols];
        let mut total_bits = 0u64;

        for r in 0..self.rows {
            let a_row = r * self.cols;
            for k in 0..self.cols {
                let aik = &self.data[a_row + k];
                if aik.is_zero() {
                    continue;
                }
                let b_row = k * rhs.cols;
                for c in 0..rhs.cols {
                    let bkj = &rhs.data[b_row + c];
                    if !bkj.is_zero() {
                        let prod = aik.checked_mul_budget(bkj, budget)?;
                        out[r * rhs.cols + c].add_assign_owned(&prod);
                        budget.check_value_bits(out[r * rhs.cols + c].bit_len())?;
                    }
                }
            }
        }
        for v in &out {
            total_bits = total_bits.saturating_add(v.bit_len());
        }
        budget.check_matrix_bits(total_bits)?;
        Ok(Self::from_dense(self.rows, rhs.cols, out))
    }

    /// Detect whether each column has at most 1 nonzero entry (weighted functional graph).
    /// Returns `Some(vec_of_opt_target_and_weight)` indexed by column `j`.
    #[must_use]
    pub fn as_functional_graph(&self) -> Option<Vec<Option<(usize, &Nat)>>> {
        if self.rows != self.cols {
            return None;
        }
        let n = self.cols;
        let mut targets = vec![None; n];
        for (c, slot) in targets.iter_mut().enumerate() {
            let mut found = None;
            for r in 0..n {
                let v = self.get(r, c);
                if !v.is_zero() {
                    if found.is_some() {
                        return None;
                    }
                    found = Some((r, v));
                }
            }
            *slot = found;
        }
        Some(targets)
    }

    /// Apply `M^T * x` using the 4 clean power engines:
    /// 1) Zero/Identity/small-T matvec,
    /// 2) Functional graph cycle decomposition in O(n log T),
    /// 3) Cayley-Hamilton minimal polynomial for small cores (n <= 4),
    /// 4) Binary matrix exponentiation.
    pub fn apply_power(
        &self,
        x: &[Nat],
        steps: &Nat,
        budget: &BitBudget,
    ) -> Result<Vec<Nat>, EvalError> {
        debug_assert_eq!(self.rows, self.cols);
        debug_assert_eq!(self.cols, x.len());
        if steps.is_zero() || self.is_identity() {
            return Ok(x.to_vec());
        }
        if steps.is_one() {
            return self.mul_vec(x, budget);
        }
        if self.is_zero() {
            return Ok(vec![Nat::ZERO; self.rows]);
        }

        // Small T matvec avoids building M^T altogether.
        if let Some(t) = steps.to_u64() {
            if t <= 8 || (t <= 32 && self.rows >= 16) {
                let mut cur = x.to_vec();
                for _ in 0..t {
                    cur = self.mul_vec(&cur, budget)?;
                }
                return Ok(cur);
            }
        }

        // Engine 2: Functional graph / permutation (<= 1 nonzero per column).
        if let Some(edges) = self.as_functional_graph() {
            return apply_functional_power(&edges, x, steps, budget);
        }

        // Engine 3: Cayley-Hamilton for small cores (2 <= n <= 4).
        if (2..=4).contains(&self.rows) {
            return self.apply_cayley_hamilton(x, steps, budget);
        }

        // Engine 4: Binary exponentiation M^T * x via M^{2^k} applied to vector.
        self.apply_binary_power_vec(x, steps, budget)
    }

    /// Compute `M^T` explicitly (capped by `BitBudget`).
    pub fn pow(&self, steps: &Nat, budget: &BitBudget) -> Result<Self, EvalError> {
        debug_assert_eq!(self.rows, self.cols);
        if steps.is_zero() {
            return Ok(Self::identity(self.rows));
        }
        if steps.is_one() || self.is_identity() {
            return Ok(self.clone());
        }
        if self.is_zero() {
            return Ok(Self::zeros(self.rows, self.cols));
        }
        let mut base = self.clone();
        let mut acc = Self::identity(self.rows);
        let bytes = steps.to_le_bytes();
        let total_bits = steps.bit_len();
        for bit_idx in 0..total_bits {
            let byte = bytes[(bit_idx / 8) as usize];
            if ((byte >> (bit_idx % 8)) & 1) == 1 {
                acc = base.mul_mat(&acc, budget)?;
            }
            if bit_idx + 1 < total_bits {
                base = base.mul_mat(&base, budget)?;
            }
        }
        Ok(acc)
    }

    fn apply_binary_power_vec(
        &self,
        x: &[Nat],
        steps: &Nat,
        budget: &BitBudget,
    ) -> Result<Vec<Nat>, EvalError> {
        let mut cur = x.to_vec();
        let mut base = self.clone();
        let bytes = steps.to_le_bytes();
        let total_bits = steps.bit_len();
        for bit_idx in 0..total_bits {
            let byte = bytes[(bit_idx / 8) as usize];
            if ((byte >> (bit_idx % 8)) & 1) == 1 {
                cur = base.mul_vec(&cur, budget)?;
            }
            if bit_idx + 1 < total_bits {
                base = base.mul_mat(&base, budget)?;
            }
        }
        Ok(cur)
    }

    /// Exact Cayley-Hamilton power for 2 <= n <= 4 using Faddeev-LeVerrier characteristic polynomial:
    /// p(t) = t^n + c_{n-1} t^{n-1} + ... + c_0, computing t^T mod p(t) in O(n^2 log T).
    fn apply_cayley_hamilton(
        &self,
        x: &[Nat],
        steps: &Nat,
        budget: &BitBudget,
    ) -> Result<Vec<Nat>, EvalError> {
        let n = self.rows;
        // Convert M to SignedInt once (n <= 4 => <= 16 elements).
        let m: Vec<SignedInt> = self.data.iter().map(SignedInt::from_nat).collect();
        let char_poly = faddeev_leverrier_char_poly(&m, n);
        // char_poly is [c_0, c_1, ..., c_{n-1}, 1] (degree n monic).
        let coeffs = poly_pow_mod_t(steps, &char_poly, n, budget)?;

        // Evaluate sum_{k=0..n} coeffs[k] * (M^k * x) in SignedInt, returning nonnegative Nat.
        let mut basis_vecs: Vec<Vec<Nat>> = Vec::with_capacity(n);
        basis_vecs.push(x.to_vec());
        for k in 1..n {
            basis_vecs.push(self.mul_vec(&basis_vecs[k - 1], budget)?);
        }

        let mut out = vec![Nat::ZERO; n];
        for r in 0..n {
            let mut sum = SignedInt::ZERO;
            for k in 0..n {
                if !coeffs[k].is_zero() && !basis_vecs[k][r].is_zero() {
                    let term = coeffs[k].mul_ref(&SignedInt::from_nat(&basis_vecs[k][r]));
                    sum = sum.add_ref(&term);
                }
            }
            let nat = sum
                .to_nat()
                .expect("Cayley-Hamilton combination of nonnegative M^k x must be nonnegative");
            budget.check_value_bits(nat.bit_len())?;
            out[r] = nat;
        }
        Ok(out)
    }
}

/// Functional graph evaluation `M^T * x` in `O(n log T)` without matrix multiplications.
fn apply_functional_power(
    edges: &[Option<(usize, &Nat)>],
    x: &[Nat],
    steps: &Nat,
    budget: &BitBudget,
) -> Result<Vec<Nat>, EvalError> {
    let n = edges.len();
    let mut out = vec![Nat::ZERO; n];

    // State per node: 0 = unvisited, 1 = on current path, 2 = resolved into cycle/sink.
    let mut state = vec![0u8; n];
    // For nodes on cycles: (cycle_id, pos_in_cycle); for tail nodes: (distance_to_exit, exit_node_or_none)
    let mut cycle_of: Vec<Option<(usize, usize)>> = vec![None; n];
    let mut cycles: Vec<Vec<usize>> = Vec::new();
    let mut cycle_prefix_prods: Vec<Vec<Nat>> = Vec::new(); // product of weights along cycle

    for start in 0..n {
        if state[start] != 0 {
            continue;
        }
        let mut path = Vec::new();
        let mut cur = start;
        while state[cur] == 0 {
            state[cur] = 1;
            path.push(cur);
            if let Some((next, _)) = edges[cur] {
                cur = next;
            } else {
                break;
            }
        }
        if state[cur] == 1 && edges[cur].is_some() {
            if let Some(cyc_start) = path.iter().position(|&v| v == cur) {
                let cid = cycles.len();
                let cyc = path[cyc_start..].to_vec();
                for (pos, &node) in cyc.iter().enumerate() {
                    cycle_of[node] = Some((cid, pos));
                }
                let mut total_prod = Nat::ONE;
                for &node in &cyc {
                    let w = edges[node].unwrap().1;
                    total_prod = total_prod.checked_mul_budget(w, budget)?;
                }
                cycles.push(cyc);
                cycle_prefix_prods.push(vec![total_prod]);
            }
        }
        for v in path {
            state[v] = 2;
        }
    }

    // Route each input coordinate `j` with `x[j] > 0` forward by `steps`.
    for (j, xj) in x.iter().enumerate() {
        if xj.is_zero() {
            continue;
        }
        let mut val = xj.clone();
        let mut cur = j;
        let mut rem = steps.clone();

        // Walk tail until hitting sink or a cycle (at most n steps).
        while !rem.is_zero() && cycle_of[cur].is_none() {
            let Some((next, w)) = edges[cur] else {
                val = Nat::ZERO;
                break;
            };
            val = val.checked_mul_budget(w, budget)?;
            cur = next;
            rem = rem.sub_u64_checked(1).unwrap();
        }
        if val.is_zero() {
            continue;
        }
        if rem.is_zero() {
            out[cur].add_assign_owned(&val);
            budget.check_value_bits(out[cur].bit_len())?;
            continue;
        }

        // Now `cur` is inside cycle `cid` at `pos` with `rem > 0`.
        let (cid, pos) = cycle_of[cur].unwrap();
        let cyc = &cycles[cid];
        let len = cyc.len() as u64;
        let (full_laps, rem_steps) = rem.div_rem_u64(len);
        if !full_laps.is_zero() {
            let lap_weight = &cycle_prefix_prods[cid][0];
            if lap_weight.is_zero() {
                val = Nat::ZERO;
            } else if !lap_weight.is_one() {
                let factor = lap_weight.pow_nat_budget(&full_laps, budget)?;
                val = val.checked_mul_budget(&factor, budget)?;
            }
        }
        if !val.is_zero() {
            let mut idx = pos;
            for _ in 0..rem_steps {
                let node = cyc[idx];
                let (next, w) = edges[node].unwrap();
                val = val.checked_mul_budget(w, budget)?;
                debug_assert_eq!(next, cyc[(idx + 1) % cyc.len()]);
                idx = (idx + 1) % cyc.len();
            }
            let dest = cyc[idx];
            out[dest].add_assign_owned(&val);
            budget.check_value_bits(out[dest].bit_len())?;
        }
    }
    Ok(out)
}

fn faddeev_leverrier_char_poly(m: &[SignedInt], n: usize) -> Vec<SignedInt> {
    // Returns [c_0, c_1, ..., c_{n-1}, 1] where p(t) = det(tI - M).
    let mut c = vec![SignedInt::ZERO; n + 1];
    c[n] = SignedInt::ONE;
    let mut b = vec![SignedInt::ZERO; n * n];
    for i in 0..n {
        b[i * n + i] = SignedInt::ONE;
    }

    for k in 1..=n {
        // M * B_{k-1}
        let mut mb = vec![SignedInt::ZERO; n * n];
        for r in 0..n {
            for col in 0..n {
                let mut s = SignedInt::ZERO;
                for t in 0..n {
                    s = s.add_ref(&m[r * n + t].mul_ref(&b[t * n + col]));
                }
                mb[r * n + col] = s;
            }
        }
        let mut tr = SignedInt::ZERO;
        for i in 0..n {
            tr = tr.add_ref(&mb[i * n + i]);
        }
        let ck = tr
            .neg_ref()
            .div_exact(k as u64)
            .expect("exact Faddeev trace");
        c[n - k] = ck.clone();
        if k < n {
            // B_k = M*B_{k-1} + c_{n-k} * I
            for i in 0..n {
                mb[i * n + i] = mb[i * n + i].add_ref(&ck);
            }
            b = mb;
        }
    }
    c
}

fn poly_mul_mod(
    a: &[SignedInt],
    b: &[SignedInt],
    char_poly: &[SignedInt],
    n: usize,
    budget: &BitBudget,
) -> Result<Vec<SignedInt>, EvalError> {
    let mut prod = vec![SignedInt::ZERO; 2 * n];
    for (i, ai) in a.iter().enumerate() {
        if ai.is_zero() {
            continue;
        }
        for (j, bj) in b.iter().enumerate() {
            if !bj.is_zero() {
                prod[i + j] = prod[i + j].add_ref(&ai.mul_ref(bj));
            }
        }
    }
    // Reduce degrees >= n using t^n = -sum_{i=0..n-1} char_poly[i] * t^i.
    for deg in (n..prod.len()).rev() {
        let lead = core::mem::replace(&mut prod[deg], SignedInt::ZERO);
        if lead.is_zero() {
            continue;
        }
        for i in 0..n {
            if !char_poly[i].is_zero() {
                prod[deg - n + i] = prod[deg - n + i].sub_ref(&lead.mul_ref(&char_poly[i]));
            }
        }
    }
    prod.truncate(n);
    if let Some(limit) = budget.max_value_bits {
        // Only check bit growth against generous multiple during polynomial reduction
        // (intermediate cancellations happen in characteristic polynomials).
        let cap = limit.saturating_mul(4);
        for v in &prod {
            let bits = v.to_bigint().bits();
            if bits > cap {
                return Err(EvalError::Budget(
                    blind_bigint::LimitError::ValueBitsExceeded { bits, limit },
                ));
            }
        }
    }
    Ok(prod)
}

fn poly_pow_mod_t(
    steps: &Nat,
    char_poly: &[SignedInt],
    n: usize,
    budget: &BitBudget,
) -> Result<Vec<SignedInt>, EvalError> {
    let mut acc = vec![SignedInt::ZERO; n];
    acc[0] = SignedInt::ONE;
    let mut base = vec![SignedInt::ZERO; n];
    base[1] = SignedInt::ONE; // t

    let bytes = steps.to_le_bytes();
    let total_bits = steps.bit_len();
    for bit_idx in 0..total_bits {
        let byte = bytes[(bit_idx / 8) as usize];
        if ((byte >> (bit_idx % 8)) & 1) == 1 {
            acc = poly_mul_mod(&acc, &base, char_poly, n, budget)?;
        }
        if bit_idx + 1 < total_bits {
            base = poly_mul_mod(&base, &base, char_poly, n, budget)?;
        }
    }
    Ok(acc)
}
