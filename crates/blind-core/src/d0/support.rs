use blind_bigint::Nat;
use blind_ir::Hasher128;
use core::fmt;
use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;

use crate::d0::crt::{ComponentOrbitPlan, CrtQueryResult128};
use crate::d0::matrix::NatMatrix;
use crate::types::StopResult;

/// Deterministic 128-bit hash of a binary support pattern.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub struct SupportHash(pub [u8; 16]);

impl fmt::Debug for SupportHash {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        for b in self.0 {
            write!(f, "{b:02x}")?;
        }
        Ok(())
    }
}

/// Compact bitmask key: inline `u64` for width <= 64, heap `SmallVec` only when wider.
#[derive(Clone, PartialEq, Eq, Hash, PartialOrd, Ord, Debug)]
pub struct MaskKey {
    pub words: SmallVec<[u64; 1]>,
}

impl MaskKey {
    #[must_use]
    pub fn zeros(width: usize) -> Self {
        let nwords = width.div_ceil(64).max(1);
        Self {
            words: smallvec::smallvec![0u64; nwords],
        }
    }

    #[inline]
    #[must_use]
    pub fn from_u64(mask: u64) -> Self {
        Self {
            words: smallvec::smallvec![mask],
        }
    }

    #[must_use]
    pub fn from_state(state: &[Nat]) -> Self {
        if state.len() <= 64 {
            let mut mask = 0u64;
            for (i, v) in state.iter().enumerate() {
                if !v.is_zero() {
                    mask |= 1u64 << i;
                }
            }
            return Self::from_u64(mask);
        }
        let mut key = Self::zeros(state.len());
        for (i, v) in state.iter().enumerate() {
            if !v.is_zero() {
                key.set(i);
            }
        }
        key
    }

    #[inline]
    pub fn set(&mut self, bit: usize) {
        self.words[bit / 64] |= 1u64 << (bit % 64);
    }

    #[inline]
    #[must_use]
    pub fn test(&self, bit: usize) -> bool {
        ((self.words[bit / 64] >> (bit % 64)) & 1) != 0
    }

    #[inline]
    pub fn or_assign(&mut self, other: &Self) {
        for (a, b) in self.words.iter_mut().zip(other.words.iter()) {
            *a |= *b;
        }
    }

    #[inline]
    #[must_use]
    pub fn bit_and(&self, mask: &Self) -> Self {
        if self.words.len() == 1 && mask.words.len() == 1 {
            return Self::from_u64(self.words[0] & mask.words[0]);
        }
        let words = self
            .words
            .iter()
            .zip(mask.words.iter())
            .map(|(a, b)| a & b)
            .collect();
        Self { words }
    }

    #[inline]
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        core::mem::size_of::<Self>()
            + if self.words.spilled() {
                self.words.capacity() * 8
            } else {
                0
            }
    }
}

/// Column-major boolean matrix representing `M > 0`.
#[derive(Clone, Debug)]
pub struct SupportMatrix {
    pub width: usize,
    pub cols_reach: Vec<MaskKey>,
    pub hash: SupportHash,
}

impl SupportMatrix {
    #[must_use]
    pub fn from_nat_matrix(m: &NatMatrix) -> Self {
        debug_assert_eq!(m.rows, m.cols);
        let w = m.cols;
        let mut h = Hasher128::new();
        h.write_u64(w as u64);
        let cols_reach = if w <= 64 {
            let mut cols = Vec::with_capacity(w);
            for c in 0..w {
                let mut col_mask = 0u64;
                for r in 0..w {
                    if !m.get(r, c).is_zero() {
                        col_mask |= 1u64 << r;
                        h.write_u64((r * w + c) as u64);
                    }
                }
                cols.push(MaskKey::from_u64(col_mask));
            }
            cols
        } else {
            let mut cols = vec![MaskKey::zeros(w); w];
            for (c, col_mask) in cols.iter_mut().enumerate().take(w) {
                for r in 0..w {
                    if !m.get(r, c).is_zero() {
                        col_mask.set(r);
                        h.write_u64((r * w + c) as u64);
                    }
                }
            }
            cols
        };
        Self {
            width: w,
            cols_reach,
            hash: SupportHash(h.finish().0),
        }
    }

    #[inline]
    #[must_use]
    pub fn step_u64(&self, mut in_u64: u64) -> u64 {
        debug_assert!(self.width <= 64);
        let mut out = 0u64;
        while in_u64 != 0 {
            let col = in_u64.trailing_zeros() as usize;
            if col < self.width {
                out |= self.cols_reach[col].words[0];
            }
            in_u64 &= in_u64 - 1;
        }
        out
    }

    #[must_use]
    pub fn step(&self, mask: &MaskKey) -> MaskKey {
        if self.width <= 64 {
            return MaskKey::from_u64(self.step_u64(mask.words[0]));
        }
        let mut next = MaskKey::zeros(self.width);
        for (wi, &word) in mask.words.iter().enumerate() {
            let mut w = word;
            while w != 0 {
                let tz = w.trailing_zeros() as usize;
                let col = wi * 64 + tz;
                if col < self.width {
                    next.or_assign(&self.cols_reach[col]);
                }
                w &= w - 1;
            }
        }
        next
    }

    /// Backward dependency cone of `target` for `width <= 64`: all variables with a path to `target`.
    #[must_use]
    pub fn backward_cone_u64(&self, target: usize) -> u64 {
        debug_assert!(self.width <= 64);
        if target >= self.width {
            return 0;
        }
        let mut cone = 1u64 << target;
        loop {
            let mut next = cone;
            for (c, col) in self.cols_reach.iter().enumerate().take(self.width) {
                if ((next >> c) & 1) == 0 && (col.words[0] & cone) != 0 {
                    next |= 1u64 << c;
                }
            }
            if next == cone {
                return cone;
            }
            cone = next;
        }
    }

    /// Backward dependency cone of `target` for arbitrary width.
    #[must_use]
    pub fn backward_cone(&self, target: usize) -> MaskKey {
        if self.width <= 64 {
            return MaskKey::from_u64(self.backward_cone_u64(target));
        }
        let mut cone = MaskKey::zeros(self.width);
        if target >= self.width {
            return cone;
        }
        cone.set(target);
        loop {
            let mut changed = false;
            for (c, col) in self.cols_reach.iter().enumerate().take(self.width) {
                if !cone.test(c)
                    && col
                        .words
                        .iter()
                        .zip(&cone.words)
                        .any(|(&a, &b)| (a & b) != 0)
                {
                    cone.set(c);
                    changed = true;
                }
            }
            if !changed {
                return cone;
            }
        }
    }

    /// Restrict `SupportMatrix` columns and targets to `cone` (`width <= 64`).
    #[must_use]
    pub fn restrict_to_cone_u64(&self, cone: u64) -> Self {
        debug_assert!(self.width <= 64);
        let cols_reach = (0..self.width)
            .map(|c| {
                let m = if ((cone >> c) & 1) != 0 {
                    self.cols_reach[c].words[0] & cone
                } else {
                    0
                };
                MaskKey::from_u64(m)
            })
            .collect();
        Self {
            width: self.width,
            cols_reach,
            hash: self.hash,
        }
    }

    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        core::mem::size_of::<Self>()
            + self
                .cols_reach
                .iter()
                .map(MaskKey::approx_bytes)
                .sum::<usize>()
    }
}

#[derive(Clone, Debug)]
pub struct SupportNode {
    pub next: MaskKey,
    pub dist_to_cycle: usize,
    pub cycle_id: usize,
    pub cycle_offset: usize,
}

/// Lazy support orbit graph: expands only visited masks and shares canonically rotated cycles.
#[derive(Clone, Debug)]
pub struct SupportGraph {
    pub matrix: SupportMatrix,
    pub nodes: FxHashMap<MaskKey, SupportNode>,
    pub cycles: Vec<Vec<MaskKey>>,
    pub first_zeros: FxHashMap<(MaskKey, usize), StopResult>,
    pub dirty_first_zeros: FxHashSet<(MaskKey, usize)>,
    pub first_zero_hits: u64,
    pub first_zero_misses: u64,
}

impl SupportGraph {
    #[must_use]
    pub fn new(matrix: SupportMatrix) -> Self {
        Self {
            matrix,
            nodes: FxHashMap::default(),
            cycles: Vec::new(),
            first_zeros: FxHashMap::default(),
            dirty_first_zeros: FxHashSet::default(),
            first_zero_hits: 0,
            first_zero_misses: 0,
        }
    }

    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        let node_bytes: usize = self
            .nodes
            .iter()
            .map(|(k, v)| {
                k.approx_bytes() + v.next.approx_bytes() + core::mem::size_of::<SupportNode>()
            })
            .sum();
        let cycle_bytes: usize = self
            .cycles
            .iter()
            .map(|c| c.iter().map(MaskKey::approx_bytes).sum::<usize>() + 24)
            .sum();
        let fz_bytes: usize = self
            .first_zeros
            .iter()
            .map(|((m, _), res)| {
                m.approx_bytes()
                    + 16
                    + match res {
                        StopResult::Never => 0,
                        StopResult::Found(t) | StopResult::UpTo(t) => t.heap_bytes(),
                    }
            })
            .sum();
        self.matrix.approx_bytes() + node_bytes + cycle_bytes + fz_bytes + 64
    }

    /// Ensure `start` and its entire orbit to a cycle are populated lazily.
    pub fn ensure_orbit(&mut self, start: &MaskKey) {
        if self.nodes.contains_key(start) {
            return;
        }
        if self.matrix.width <= 64 && start.words.len() == 1 {
            self.ensure_orbit_u64(start.words[0]);
            return;
        }
        let mut path: Vec<MaskKey> = Vec::new();
        let mut pos_map: FxHashMap<MaskKey, usize> = FxHashMap::default();
        let mut cur = start.clone();

        loop {
            if let Some((edist, ecid, eoff)) = self
                .nodes
                .get(&cur)
                .map(|e| (e.dist_to_cycle, e.cycle_id, e.cycle_offset))
            {
                // Attach tail `path` into `existing`'s already-known cycle!
                let cycle_len = self.cycles[ecid].len();
                for (i, m) in path.iter().enumerate().rev() {
                    let dist = path.len() - i + edist;
                    let next_m = if i + 1 < path.len() {
                        path[i + 1].clone()
                    } else {
                        cur.clone()
                    };
                    let offset = if edist == 0 {
                        (eoff + cycle_len - ((path.len() - i) % cycle_len)) % cycle_len
                    } else {
                        eoff
                    };
                    self.nodes.insert(
                        m.clone(),
                        SupportNode {
                            next: next_m,
                            dist_to_cycle: dist,
                            cycle_id: ecid,
                            cycle_offset: offset,
                        },
                    );
                }
                return;
            }

            if let Some(&cyc_start) = pos_map.get(&cur) {
                // Discovered a new cycle: canonically rotate to lexicographically minimal MaskKey.
                let raw_cycle = &path[cyc_start..];
                let min_pos = raw_cycle
                    .iter()
                    .enumerate()
                    .min_by(|(_, a), (_, b)| a.cmp(b))
                    .map(|(i, _)| i)
                    .unwrap_or(0);
                let mut rotated = Vec::with_capacity(raw_cycle.len());
                rotated.extend_from_slice(&raw_cycle[min_pos..]);
                rotated.extend_from_slice(&raw_cycle[..min_pos]);
                let cid = self.cycles.len();
                let clen = rotated.len();
                self.cycles.push(rotated);

                for i in cyc_start..path.len() {
                    let rel = i - cyc_start;
                    let offset = (rel + clen - min_pos) % clen;
                    let next_m = if i + 1 < path.len() {
                        path[i + 1].clone()
                    } else {
                        path[cyc_start].clone()
                    };
                    self.nodes.insert(
                        path[i].clone(),
                        SupportNode {
                            next: next_m,
                            dist_to_cycle: 0,
                            cycle_id: cid,
                            cycle_offset: offset,
                        },
                    );
                }
                for i in (0..cyc_start).rev() {
                    let dist = cyc_start - i;
                    self.nodes.insert(
                        path[i].clone(),
                        SupportNode {
                            next: path[i + 1].clone(),
                            dist_to_cycle: dist,
                            cycle_id: cid,
                            cycle_offset: (clen - min_pos) % clen,
                        },
                    );
                }
                return;
            }

            pos_map.insert(cur.clone(), path.len());
            let next = self.matrix.step(&cur);
            path.push(cur);
            cur = next;
        }
    }

    fn ensure_orbit_u64(&mut self, start: u64) {
        let mut path: Vec<u64> = Vec::new();
        let mut pos_map: FxHashMap<u64, usize> = FxHashMap::default();
        let mut cur = start;

        loop {
            let cur_key = MaskKey::from_u64(cur);
            if let Some((edist, ecid, eoff)) = self
                .nodes
                .get(&cur_key)
                .map(|e| (e.dist_to_cycle, e.cycle_id, e.cycle_offset))
            {
                let cycle_len = self.cycles[ecid].len();
                for (i, &m) in path.iter().enumerate().rev() {
                    let dist = path.len() - i + edist;
                    let next_u64 = if i + 1 < path.len() { path[i + 1] } else { cur };
                    let offset = if edist == 0 {
                        (eoff + cycle_len - ((path.len() - i) % cycle_len)) % cycle_len
                    } else {
                        eoff
                    };
                    self.nodes.insert(
                        MaskKey::from_u64(m),
                        SupportNode {
                            next: MaskKey::from_u64(next_u64),
                            dist_to_cycle: dist,
                            cycle_id: ecid,
                            cycle_offset: offset,
                        },
                    );
                }
                return;
            }

            if let Some(&cyc_start) = pos_map.get(&cur) {
                let raw_cycle = &path[cyc_start..];
                let min_pos = raw_cycle
                    .iter()
                    .enumerate()
                    .min_by_key(|&(_, &v)| v)
                    .map(|(i, _)| i)
                    .unwrap_or(0);
                let clen = raw_cycle.len();
                let mut rotated = Vec::with_capacity(clen);
                for &v in &raw_cycle[min_pos..] {
                    rotated.push(MaskKey::from_u64(v));
                }
                for &v in &raw_cycle[..min_pos] {
                    rotated.push(MaskKey::from_u64(v));
                }
                let cid = self.cycles.len();
                self.cycles.push(rotated);

                for i in cyc_start..path.len() {
                    let rel = i - cyc_start;
                    let offset = (rel + clen - min_pos) % clen;
                    let next_u64 = if i + 1 < path.len() {
                        path[i + 1]
                    } else {
                        path[cyc_start]
                    };
                    self.nodes.insert(
                        MaskKey::from_u64(path[i]),
                        SupportNode {
                            next: MaskKey::from_u64(next_u64),
                            dist_to_cycle: 0,
                            cycle_id: cid,
                            cycle_offset: offset,
                        },
                    );
                }
                for i in (0..cyc_start).rev() {
                    let dist = cyc_start - i;
                    self.nodes.insert(
                        MaskKey::from_u64(path[i]),
                        SupportNode {
                            next: MaskKey::from_u64(path[i + 1]),
                            dist_to_cycle: dist,
                            cycle_id: cid,
                            cycle_offset: (clen - min_pos) % clen,
                        },
                    );
                }
                return;
            }

            pos_map.insert(cur, path.len());
            let next = self.matrix.step_u64(cur);
            path.push(cur);
            cur = next;
        }
    }

    /// Insert a persisted `(mask, stop_var) -> StopResult` fact loaded from disk without dirtying.
    pub fn insert_loaded_first_zero(&mut self, mask: MaskKey, stop_var: usize, result: StopResult) {
        self.first_zeros.insert((mask, stop_var), result);
    }

    /// Iterate over all cached `first_zero` facts.
    pub fn first_zero_entries(&self) -> impl Iterator<Item = (&(MaskKey, usize), &StopResult)> {
        self.first_zeros.iter()
    }

    /// Iterate over newly computed `first_zero` facts since the last `clear_dirty_first_zeros`.
    pub fn dirty_first_zero_entries(
        &self,
    ) -> impl Iterator<Item = (&(MaskKey, usize), &StopResult)> {
        self.dirty_first_zeros
            .iter()
            .filter_map(|k| self.first_zeros.get(k).map(|v| (k, v)))
    }

    /// Clear dirty tracking for `first_zero` facts after persistence.
    pub fn clear_dirty_first_zeros(&mut self) {
        self.dirty_first_zeros.clear();
    }

    /// Return `(first_zero_hits, first_zero_misses)` observed on this `SupportGraph`.
    #[must_use]
    pub const fn first_zero_stats(&self) -> (u64, u64) {
        (self.first_zero_hits, self.first_zero_misses)
    }

    /// Exact cone-sliced + CRT-accelerated `first_zero` without mutating orbit tables.
    /// Slices to `backward_cone(stop_var)` so unrelated high-period components never stall queries.
    #[must_use]
    pub fn first_zero_cone_crt(&self, start: &MaskKey, stop_var: usize) -> StopResult {
        if stop_var >= self.matrix.width || !start.test(stop_var) {
            return StopResult::Found(Nat::ZERO);
        }
        if self.matrix.width <= 64 && start.words.len() == 1 {
            let cone = self.matrix.backward_cone_u64(stop_var);
            let start_c = start.words[0] & cone;
            let sliced = self.matrix.restrict_to_cone_u64(cone);
            if let Some(plan) =
                ComponentOrbitPlan::from_support_u64(&sliced, self.matrix.width, start_c)
            {
                match plan.earliest_any_event_u128(0, u128::MAX, Some(stop_var), 0, &[]) {
                    CrtQueryResult128::HitAt(t) => return StopResult::Found(Nat::from_u128(t)),
                    CrtQueryResult128::ProvenNever => return StopResult::Never,
                    CrtQueryResult128::NoneInWindow | CrtQueryResult128::TooComplex => {}
                }
            }
            let stop_bit = 1u64 << stop_var;
            let mut seen = FxHashSet::default();
            let mut cur = start_c;
            let mut step = 0u64;
            while seen.insert(cur) {
                if (cur & stop_bit) == 0 {
                    return StopResult::Found(Nat::from_u64(step));
                }
                cur = sliced.step_u64(cur);
                step += 1;
            }
            return StopResult::Never;
        }
        let cone = self.matrix.backward_cone(stop_var);
        let mut seen = FxHashSet::default();
        let mut cur = start.bit_and(&cone);
        let mut step = 0u64;
        while seen.insert(cur.clone()) {
            if !cur.test(stop_var) {
                return StopResult::Found(Nat::from_u64(step));
            }
            cur = self.matrix.step(&cur).bit_and(&cone);
            step += 1;
        }
        StopResult::Never
    }

    /// Exact first-zero query on the support orbit from `start`, using cached facts when present.
    /// For wide graphs (`width > 8`), uses backward cone slicing + CRT so unrelated high-period
    /// components never stall queries; for compact graphs (`width <= 8`), populates `nodes`/`cycles`.
    pub fn first_zero(&mut self, start: &MaskKey, stop_var: usize) -> StopResult {
        if !start.test(stop_var) {
            return StopResult::Found(Nat::ZERO);
        }
        let key = (start.clone(), stop_var);
        if let Some(cached) = self.first_zeros.get(&key) {
            self.first_zero_hits += 1;
            return cached.clone();
        }
        self.first_zero_misses += 1;
        let result = if self.matrix.width > 8 {
            self.first_zero_cone_crt(start, stop_var)
        } else {
            self.ensure_orbit(start);
            let dist = self.nodes.get(start).unwrap().dist_to_cycle;
            let mut cur = start;
            let mut out = None;
            for step in 0..dist {
                if !cur.test(stop_var) {
                    out = Some(StopResult::Found(Nat::from_u64(step as u64)));
                    break;
                }
                cur = &self.nodes[cur].next;
            }
            match out {
                Some(found) => found,
                None => {
                    let cyc_entry = &self.nodes[cur];
                    let cyc = &self.cycles[cyc_entry.cycle_id];
                    let clen = cyc.len();
                    let offset = cyc_entry.cycle_offset;
                    let mut found = StopResult::Never;
                    for d in 0..clen {
                        let m = &cyc[(offset + d) % clen];
                        if !m.test(stop_var) {
                            found = StopResult::Found(Nat::from_u64((dist + d) as u64));
                            break;
                        }
                    }
                    found
                }
            }
        };
        self.first_zeros.insert(key.clone(), result.clone());
        self.dirty_first_zeros.insert(key);
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn build_shifted_matrices() -> (SupportMatrix, SupportMatrix) {
        // 8x8 graph: 0 -> 1 -> 2 -> 3 <-> 4, 5 -> 6 (self-loop), 7 -> 0.
        // Embed the exact same transitions into 64x64 and 65x65 (which forces multi-word path).
        let edges = [
            (0, 1),
            (1, 2),
            (2, 3),
            (3, 4),
            (4, 3),
            (5, 6),
            (6, 6),
            (7, 0),
        ];
        let make = |n: usize| {
            let mut data = vec![Nat::ZERO; n * n];
            for &(c, r) in &edges {
                data[r * n + c] = Nat::ONE;
            }
            SupportMatrix::from_nat_matrix(&NatMatrix::from_dense(n, n, data))
        };
        (make(64), make(65))
    }

    #[test]
    fn u64_fast_path_matches_generic_across_widths() {
        let (m64, m65) = build_shifted_matrices();
        let mut g64 = SupportGraph::new(m64);
        let mut g65 = SupportGraph::new(m65);

        let mut s64_a = MaskKey::zeros(64);
        let mut s65_a = MaskKey::zeros(65);
        for bit in [0usize, 5, 7] {
            s64_a.set(bit);
            s65_a.set(bit);
        }

        // Step parity
        let next64 = g64.matrix.step(&s64_a);
        let next65 = g65.matrix.step(&s65_a);
        assert_eq!(next64.words[0], next65.words[0]);
        assert_eq!(g64.matrix.step_u64(s64_a.words[0]), next64.words[0]);

        // Orbit & first_zero parity across multiple stop vars
        for sv in 0..8 {
            assert_eq!(
                g64.first_zero(&s64_a, sv),
                g65.first_zero(&s65_a, sv),
                "first_zero mismatch for sv={sv}"
            );
        }

        // Attach a second starting mask whose tail merges into the already-populated cycle.
        let mut s64_b = MaskKey::zeros(64);
        let mut s65_b = MaskKey::zeros(65);
        s64_b.set(1);
        s65_b.set(1);
        for sv in 0..8 {
            assert_eq!(
                g64.first_zero(&s64_b, sv),
                g65.first_zero(&s65_b, sv),
                "merged tail mismatch for sv={sv}"
            );
        }
        assert_eq!(g64.cycles.len(), g65.cycles.len());
    }

    #[test]
    fn first_zero_cache_hits_misses_and_dirty_tracking() {
        let (m64, _) = build_shifted_matrices();
        let mut g = SupportGraph::new(m64);
        let mut start = MaskKey::zeros(64);
        start.set(0);
        start.set(5);

        // Initial query misses and marks dirty.
        assert_eq!(g.first_zero(&start, 0), StopResult::Found(Nat::ONE));
        assert_eq!(g.first_zero_stats(), (0, 1));
        assert_eq!(g.dirty_first_zero_entries().count(), 1);

        // Repeat query hits without adding dirty entries.
        assert_eq!(g.first_zero(&start, 0), StopResult::Found(Nat::ONE));
        assert_eq!(g.first_zero_stats(), (1, 1));
        g.clear_dirty_first_zeros();
        assert_eq!(g.dirty_first_zero_entries().count(), 0);

        // Loaded fact hydrates cleanly without dirtying and yields immediate hit.
        let mut loaded_mask = MaskKey::zeros(64);
        loaded_mask.set(3);
        g.insert_loaded_first_zero(loaded_mask.clone(), 3, StopResult::Never);
        assert_eq!(g.dirty_first_zero_entries().count(), 0);
        assert_eq!(g.first_zero(&loaded_mask, 3), StopResult::Never);
        assert_eq!(g.first_zero_stats(), (2, 1));
    }
}
