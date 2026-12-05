use blind_bigint::Nat;
use blind_ir::Hasher128;
use core::fmt;
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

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

    #[must_use]
    pub fn from_state(state: &[Nat]) -> Self {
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
        let mut cols_reach = vec![MaskKey::zeros(w); w];
        let mut h = Hasher128::new();
        h.write_u64(w as u64);
        for (c, col_mask) in cols_reach.iter_mut().enumerate().take(w) {
            for r in 0..w {
                if !m.get(r, c).is_zero() {
                    col_mask.set(r);
                    h.write_u64((r * w + c) as u64);
                }
            }
        }
        Self {
            width: w,
            cols_reach,
            hash: SupportHash(h.finish().0),
        }
    }

    #[must_use]
    pub fn step(&self, mask: &MaskKey) -> MaskKey {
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
}

impl SupportGraph {
    #[must_use]
    pub fn new(matrix: SupportMatrix) -> Self {
        Self {
            matrix,
            nodes: FxHashMap::default(),
            cycles: Vec::new(),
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
        self.matrix.approx_bytes() + node_bytes + cycle_bytes + 64
    }

    /// Ensure `start` and its entire orbit to a cycle are populated lazily.
    pub fn ensure_orbit(&mut self, start: &MaskKey) {
        if self.nodes.contains_key(start) {
            return;
        }
        let mut path: Vec<MaskKey> = Vec::new();
        let mut pos_map: FxHashMap<MaskKey, usize> = FxHashMap::default();
        let mut cur = start.clone();

        loop {
            if let Some(existing) = self.nodes.get(&cur).cloned() {
                // Attach tail `path` into `existing`'s already-known cycle!
                let cycle_len = self.cycles[existing.cycle_id].len();
                for (i, m) in path.iter().enumerate().rev() {
                    let dist = path.len() - i + existing.dist_to_cycle;
                    let next_m = if i + 1 < path.len() {
                        path[i + 1].clone()
                    } else {
                        cur.clone()
                    };
                    let offset = if existing.dist_to_cycle == 0 {
                        (existing.cycle_offset + cycle_len - ((path.len() - i) % cycle_len))
                            % cycle_len
                    } else {
                        existing.cycle_offset
                    };
                    self.nodes.insert(
                        m.clone(),
                        SupportNode {
                            next: next_m,
                            dist_to_cycle: dist,
                            cycle_id: existing.cycle_id,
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

    /// Exact first-zero query on the support orbit from `start`.
    pub fn first_zero(&mut self, start: &MaskKey, stop_var: usize) -> StopResult {
        if !start.test(stop_var) {
            return StopResult::Found(Nat::ZERO);
        }
        self.ensure_orbit(start);
        let start_node = self.nodes.get(start).unwrap().clone();
        let mut cur = start.clone();
        for step in 0..start_node.dist_to_cycle {
            if !cur.test(stop_var) {
                return StopResult::Found(Nat::from_u64(step as u64));
            }
            cur = self.nodes[&cur].next.clone();
        }
        let cyc_entry = self.nodes.get(&cur).unwrap();
        let cyc = &self.cycles[cyc_entry.cycle_id];
        let clen = cyc.len();
        let offset = cyc_entry.cycle_offset;
        for d in 0..clen {
            let m = &cyc[(offset + d) % clen];
            if !m.test(stop_var) {
                return StopResult::Found(Nat::from_u64((start_node.dist_to_cycle + d) as u64));
            }
        }
        StopResult::Never
    }
}
