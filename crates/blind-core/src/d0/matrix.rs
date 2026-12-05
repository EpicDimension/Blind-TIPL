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
        if self.data.iter().all(|v| v.to_u64().is_some()) && x.iter().all(|v| v.to_u64().is_some())
        {
            return self.mul_vec_u64_fast(x, budget);
        }
        let mut out = vec![Nat::ZERO; self.rows];
        for (r, slot) in out.iter_mut().enumerate().take(self.rows) {
            *slot = self.mul_vec_row_exact(r, x, budget)?;
        }
        Ok(out)
    }

    fn mul_vec_u64_fast(&self, x: &[Nat], budget: &BitBudget) -> Result<Vec<Nat>, EvalError> {
        let mut out = Vec::with_capacity(self.rows);
        for r in 0..self.rows {
            let row_start = r * self.cols;
            let mut acc: u128 = 0;
            let mut overflowed = false;
            for c in 0..self.cols {
                let a = self.data[row_start + c].to_u64().unwrap();
                if a == 0 {
                    continue;
                }
                let xv = x[c].to_u64().unwrap();
                if xv == 0 {
                    continue;
                }
                // u64 * u64 never overflows u128.
                let prod = (a as u128) * (xv as u128);
                if let Some(next) = acc.checked_add(prod) {
                    acc = next;
                } else {
                    overflowed = true;
                    break;
                }
            }
            if overflowed {
                out.push(self.mul_vec_row_exact(r, x, budget)?);
            } else {
                budget.check_value_bits(u128_bit_len(acc))?;
                out.push(Nat::from_u128(acc));
            }
        }
        Ok(out)
    }

    fn mul_vec_row_exact(&self, r: usize, x: &[Nat], budget: &BitBudget) -> Result<Nat, EvalError> {
        let mut acc = Nat::ZERO;
        let row_start = r * self.cols;
        for c in 0..self.cols {
            let coeff = &self.data[row_start + c];
            if coeff.is_zero() || x[c].is_zero() {
                continue;
            }
            if coeff.is_one() {
                acc.add_assign_owned(&x[c]);
            } else if x[c].is_one() {
                acc.add_assign_owned(coeff);
            } else {
                let term = coeff.checked_mul_budget(&x[c], budget)?;
                acc.add_assign_owned(&term);
            }
            budget.check_value_bits(acc.bit_len())?;
        }
        Ok(acc)
    }

    pub fn mul_mat(&self, rhs: &Self, budget: &BitBudget) -> Result<Self, EvalError> {
        debug_assert_eq!(self.cols, rhs.rows);
        budget.check_matrix_dims(self.rows, rhs.cols)?;
        if self.data.iter().all(|v| v.to_u64().is_some())
            && rhs.data.iter().all(|v| v.to_u64().is_some())
        {
            if let Some(res) = self.mul_mat_u64_fast(rhs, budget)? {
                return Ok(res);
            }
        }
        self.mul_mat_exact(rhs, budget)
    }

    fn mul_mat_u64_fast(&self, rhs: &Self, budget: &BitBudget) -> Result<Option<Self>, EvalError> {
        let mut acc = vec![0u128; self.rows * rhs.cols];
        for r in 0..self.rows {
            let a_row = r * self.cols;
            let out_row = r * rhs.cols;
            for k in 0..self.cols {
                let aik = self.data[a_row + k].to_u64().unwrap();
                if aik == 0 {
                    continue;
                }
                let aik128 = aik as u128;
                let b_row = k * rhs.cols;
                for c in 0..rhs.cols {
                    let bkj = rhs.data[b_row + c].to_u64().unwrap();
                    if bkj == 0 {
                        continue;
                    }
                    let prod = aik128 * (bkj as u128);
                    let Some(next) = acc[out_row + c].checked_add(prod) else {
                        return Ok(None);
                    };
                    acc[out_row + c] = next;
                }
            }
        }
        let mut out = Vec::with_capacity(acc.len());
        let mut total_bits = 0u64;
        for v in acc {
            let bits = u128_bit_len(v);
            budget.check_value_bits(bits)?;
            total_bits = total_bits.saturating_add(bits);
            out.push(Nat::from_u128(v));
        }
        budget.check_matrix_bits(total_bits)?;
        Ok(Some(Self::from_dense(self.rows, rhs.cols, out)))
    }

    fn mul_mat_exact(&self, rhs: &Self, budget: &BitBudget) -> Result<Self, EvalError> {
        let mut out = vec![Nat::ZERO; self.rows * rhs.cols];
        let mut total_bits = 0u64;

        for r in 0..self.rows {
            let a_row = r * self.cols;
            let out_row = r * rhs.cols;
            for k in 0..self.cols {
                let aik = &self.data[a_row + k];
                if aik.is_zero() {
                    continue;
                }
                let b_row = k * rhs.cols;
                for c in 0..rhs.cols {
                    let bkj = &rhs.data[b_row + c];
                    if bkj.is_zero() {
                        continue;
                    }
                    let idx = out_row + c;
                    if aik.is_one() {
                        out[idx].add_assign_owned(bkj);
                    } else if bkj.is_one() {
                        out[idx].add_assign_owned(aik);
                    } else {
                        let prod = aik.checked_mul_budget(bkj, budget)?;
                        out[idx].add_assign_owned(&prod);
                    }
                    budget.check_value_bits(out[idx].bit_len())?;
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

        // Engine 3.5: Transient zero-row and zero-column core peeling for n > 4.
        if let Some(peeled) = self.try_peel_core_power(x, steps, budget)? {
            return Ok(peeled);
        }

        // Engine 4: Binary exponentiation M^T * x via M^{2^k} applied to vector.
        self.apply_binary_power_vec(x, steps, budget)
    }

    fn submatrix(&self, indices: &[usize]) -> Self {
        let m = indices.len();
        let mut data = Vec::with_capacity(m * m);
        for &r in indices {
            let row_start = r * self.cols;
            for &c in indices {
                data.push(self.data[row_start + c].clone());
            }
        }
        Self::from_dense(m, m, data)
    }

    /// Peel permanently-zero rows (after `row_depth` steps) and write-only sink columns
    /// (last `col_depth` steps) to reduce `n > 4` matrices down to their recurrent core.
    fn try_peel_core_power(
        &self,
        x: &[Nat],
        steps: &Nat,
        budget: &BitBudget,
    ) -> Result<Option<Vec<Nat>>, EvalError> {
        let n = self.rows;
        let mut perm_zero = vec![false; n];
        let mut row_depth = 0usize;
        loop {
            let mut layer = Vec::new();
            for (r, &pz) in perm_zero.iter().enumerate() {
                if !pz && (0..n).all(|c| perm_zero[c] || self.get(r, c).is_zero()) {
                    layer.push(r);
                }
            }
            if layer.is_empty() {
                break;
            }
            for r in layer {
                perm_zero[r] = true;
            }
            row_depth += 1;
        }

        if row_depth == 0 {
            let (dead_col, col_depth) = peel_dead_cols(self);
            if col_depth == 0 {
                return Ok(None);
            }
            return apply_with_col_peel(self, x, steps, &dead_col, col_depth, budget);
        }

        if let Some(t) = steps.to_u64() {
            if t <= row_depth as u64 {
                if t <= 64 {
                    let mut cur = x.to_vec();
                    for _ in 0..t {
                        cur = self.mul_vec(&cur, budget)?;
                    }
                    return Ok(Some(cur));
                }
                return Ok(None);
            }
        }

        let mut cur = x.to_vec();
        for _ in 0..row_depth {
            cur = self.mul_vec(&cur, budget)?;
        }
        let alive: Vec<usize> = (0..n).filter(|&i| !perm_zero[i]).collect();
        if alive.is_empty() {
            return Ok(Some(vec![Nat::ZERO; n]));
        }

        let rem = steps.sub_u64_checked(row_depth as u64).unwrap();
        let sub_m = self.submatrix(&alive);
        let sub_x: Vec<Nat> = alive.iter().map(|&i| cur[i].clone()).collect();
        let (dead_col, col_depth) = peel_dead_cols(&sub_m);
        let sub_res = if col_depth == 0 {
            sub_m.apply_power(&sub_x, &rem, budget)?
        } else if let Some(res) =
            apply_with_col_peel(&sub_m, &sub_x, &rem, &dead_col, col_depth, budget)?
        {
            res
        } else if let Some(edges) = sub_m.as_functional_graph() {
            apply_functional_power(&edges, &sub_x, &rem, budget)?
        } else if (2..=4).contains(&sub_m.rows) {
            sub_m.apply_cayley_hamilton(&sub_x, &rem, budget)?
        } else {
            sub_m.apply_binary_power_vec(&sub_x, &rem, budget)?
        };

        let mut out = vec![Nat::ZERO; n];
        for (&orig_idx, val) in alive.iter().zip(sub_res) {
            out[orig_idx] = val;
        }
        Ok(Some(out))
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

#[inline]
const fn u128_bit_len(v: u128) -> u64 {
    (128 - v.leading_zeros()) as u64
}

fn peel_dead_cols(mat: &NatMatrix) -> (Vec<bool>, usize) {
    let m = mat.rows;
    let mut dead_col = vec![false; m];
    let mut col_depth = 0usize;
    loop {
        let mut layer = Vec::new();
        for (c, &dc) in dead_col.iter().enumerate() {
            if !dc && (0..m).all(|r| dead_col[r] || mat.get(r, c).is_zero()) {
                layer.push(c);
            }
        }
        if layer.is_empty() {
            break;
        }
        for c in layer {
            dead_col[c] = true;
        }
        col_depth += 1;
    }
    (dead_col, col_depth)
}

fn apply_with_col_peel(
    mat: &NatMatrix,
    x: &[Nat],
    steps: &Nat,
    dead_col: &[bool],
    col_depth: usize,
    budget: &BitBudget,
) -> Result<Option<Vec<Nat>>, EvalError> {
    let m = mat.rows;
    let core: Vec<usize> = (0..m).filter(|&i| !dead_col[i]).collect();
    if let Some(t) = steps.to_u64() {
        if t <= col_depth as u64 {
            if t <= 64 {
                let mut cur = x.to_vec();
                for _ in 0..t {
                    cur = mat.mul_vec(&cur, budget)?;
                }
                return Ok(Some(cur));
            }
            return Ok(None);
        }
    }
    if core.is_empty() {
        return Ok(Some(vec![Nat::ZERO; m]));
    }
    let core_steps = steps.sub_u64_checked(col_depth as u64).unwrap();
    let core_m = mat.submatrix(&core);
    let core_x: Vec<Nat> = core.iter().map(|&i| x[i].clone()).collect();
    let core_res = core_m.apply_power(&core_x, &core_steps, budget)?;
    let mut y = vec![Nat::ZERO; m];
    for (&orig_idx, val) in core.iter().zip(core_res) {
        y[orig_idx] = val;
    }
    for _ in 0..col_depth {
        y = mat.mul_vec(&y, budget)?;
    }
    Ok(Some(y))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn nat_vec(vals: &[u64]) -> Vec<Nat> {
        vals.iter().copied().map(Nat::from_u64).collect()
    }

    #[test]
    fn mul_vec_and_mul_mat_u128_fast_path_and_overflow_fallback() {
        let budget = BitBudget::default();
        // Row 0 fits in u64, Row 1 fits in u128 (> u64::MAX), Row 2 overflows u128.
        let m = NatMatrix::from_dense(
            3,
            2,
            vec![
                Nat::from_u64(3),
                Nat::from_u64(4),
                Nat::from_u64(u64::MAX),
                Nat::from_u64(0),
                Nat::from_u64(u64::MAX),
                Nat::from_u64(u64::MAX),
            ],
        );
        let x = vec![Nat::from_u64(u64::MAX), Nat::from_u64(u64::MAX)];
        let y = m.mul_vec(&x, &budget).unwrap();
        assert_eq!(y[0], Nat::from_u128(7u128 * (u64::MAX as u128)));
        assert_eq!(
            y[1],
            Nat::from_u128((u64::MAX as u128) * (u64::MAX as u128))
        );
        let expected_r2 = m.mul_vec_row_exact(2, &x, &budget).unwrap();
        assert_eq!(y[2], expected_r2);

        // Small u64 path produces zero-heap Nat::Small values.
        let m_small = NatMatrix::from_dense(2, 2, nat_vec(&[2, 3, 5, 7]));
        let x_small = nat_vec(&[11, 13]);
        let y_small = m_small.mul_vec(&x_small, &budget).unwrap();
        assert_eq!(y_small, nat_vec(&[61, 146]));
        assert!(y_small.iter().all(|v| v.heap_bytes() == 0));

        // mul_mat overflow fallback matches mul_mat_exact.
        let sq = NatMatrix::from_dense(2, 2, vec![Nat::from_u64(u64::MAX); 4]);
        let prod_fast = sq.mul_mat(&sq, &budget).unwrap();
        let prod_exact = sq.mul_mat_exact(&sq, &budget).unwrap();
        assert_eq!(prod_fast, prod_exact);

        // BitBudget enforcement in u128 fast path.
        let tight = BitBudget {
            max_value_bits: Some(64),
            ..BitBudget::default()
        };
        let err = m_small
            .mul_vec(&[Nat::from_u64(u64::MAX), Nat::from_u64(1)], &tight)
            .unwrap_err();
        assert!(matches!(err, EvalError::Budget(_)));
    }

    #[test]
    fn apply_power_core_peeling_matches_binary_power() {
        let budget = BitBudget::default();
        // 9x9: vars 0->1->2->3 (zero-row chain), {3,4,5} non-functional core,
        // 3->6->7->8 (write-only sink chain).
        let mut d = vec![0u64; 81];
        d[9] = 1;
        d[2 * 9 + 1] = 2;
        d[3 * 9 + 2] = 1; // transient chain enters core at var 3
                          // 3x3 core on {3,4,5}
        d[3 * 9 + 3] = 1;
        d[3 * 9 + 4] = 1;
        d[4 * 9 + 4] = 1;
        d[4 * 9 + 5] = 1;
        d[5 * 9 + 3] = 1;
        d[5 * 9 + 5] = 1;
        // Write-only sink chain {6,7,8}
        d[6 * 9 + 3] = 2;
        d[6 * 9 + 5] = 1;
        d[7 * 9 + 6] = 1;
        d[8 * 9 + 7] = 3;
        let mat = NatMatrix::from_dense(9, 9, nat_vec(&d));
        let x0 = nat_vec(&[5, 2, 7, 1, 3, 4, 9, 8, 6]);
        for t in [0u64, 1, 2, 3, 4, 5, 8, 9, 10, 15, 30] {
            let steps = Nat::from_u64(t);
            let got = mat.apply_power(&x0, &steps, &budget).unwrap();
            let exp = mat.apply_binary_power_vec(&x0, &steps, &budget).unwrap();
            assert_eq!(got, exp, "9x9 peeled mismatch at step {t}");
        }

        // 7x7: vars 0->1->2 (zero-row chain) where var 1 fans out to {3,4} (non-functional),
        // leaving a 4x4 functional graph permutation on {3,4,5,6}.
        let mut d7 = vec![0u64; 49];
        d7[7] = 1;
        d7[3 * 7 + 1] = 1;
        d7[4 * 7 + 1] = 1;
        d7[2 * 7 + 1] = 1;
        d7[5 * 7 + 2] = 1;
        d7[4 * 7 + 3] = 1;
        d7[5 * 7 + 4] = 1;
        d7[6 * 7 + 5] = 1;
        d7[3 * 7 + 6] = 1;
        let mat7 = NatMatrix::from_dense(7, 7, nat_vec(&d7));
        let x7 = nat_vec(&[3, 5, 2, 1, 4, 6, 7]);
        for t in [1u64, 4, 9, 25] {
            let steps = Nat::from_u64(t);
            let got = mat7.apply_power(&x7, &steps, &budget).unwrap();
            let exp = mat7.apply_binary_power_vec(&x7, &steps, &budget).unwrap();
            assert_eq!(got, exp, "7x7 functional core mismatch at step {t}");
        }

        // Nilpotent 6x6 chain: all zeros for steps >= 6, even at T = 10^12.
        let mut nil = vec![0u64; 36];
        for i in 0..5 {
            nil[(i + 1) * 6 + i] = i as u64 + 1;
        }
        let mat_nil = NatMatrix::from_dense(6, 6, nat_vec(&nil));
        let x_nil = nat_vec(&[1, 2, 3, 4, 5, 6]);
        for t in [3u64, 5, 6, 12] {
            let steps = Nat::from_u64(t);
            let got = mat_nil.apply_power(&x_nil, &steps, &budget).unwrap();
            let exp = mat_nil
                .apply_binary_power_vec(&x_nil, &steps, &budget)
                .unwrap();
            assert_eq!(got, exp, "nilpotent mismatch at step {t}");
        }
        let huge = mat_nil
            .apply_power(&x_nil, &Nat::from_u64(1_000_000_000_000), &budget)
            .unwrap();
        assert_eq!(huge, vec![Nat::ZERO; 6]);
    }
}
