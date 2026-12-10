//! `GF(2)` linear-layer XOR Straight-Line Program (SLP) synthesizer (`cols <= 64`).
//!
//! Two-tier exact-verified, zero-float architecture:
//! - **Tier 1 (Exact Branch-and-Bound):** For small matrices (`rows <= 8 && cols <= 8` or
//!   explicit `exact_limit`), runs iterative-deepening branch-and-bound with optimality-preserving
//!   `dist == 1` target absorption, exact `max_dist` lower bounds, and exact Meet-In-The-Middle
//!   (`rem_budget == rem.len() + 1`) pruning.
//! - **Tier 2 (Incremental Bitmask Boyar-Peralta + RNBP Multi-Start):** Maintains exact
//!   Boyar-Peralta distances `dist[i]` and an exact per-candidate reduction bitmask
//!   `cand_mask[v]` (`u64` for `<= 64` unique targets) updated incrementally via
//!   degree-reduced `reachable(S, t ^ v ^ w, d - 2)` checks and deterministic `SplitMix64`
//!   multi-starts (`32x32` FIPS 197 AES MixColumns in `<= 97` XORs in `< 100 ms`).

use rustc_hash::{FxHashMap, FxHashSet};

use super::{Gf2Circuit, Gf2Output, Gf2XorOp};

const EXACT_BB_NODE_BUDGET: usize = 80_000;

/// Deterministic SplitMix64 PRNG (zero floats, zero external deps).
#[derive(Debug, Clone)]
struct SplitMix64(u64);

impl SplitMix64 {
    fn new(seed: u64) -> Self {
        Self(seed.wrapping_add(0x9E37_79B9_7F4A_7C15))
    }

    #[inline]
    fn next_u64(&mut self) -> u64 {
        let mut z = self.0;
        self.0 = z.wrapping_add(0x9E37_79B9_7F4A_7C15);
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }
}

fn parse_matrix(matrix: &[Vec<u8>]) -> (usize, Vec<u64>) {
    if matrix.is_empty() {
        return (0, Vec::new());
    }
    let cols = matrix[0].len();
    assert!(cols <= 64, "gf2_xor supports at most 64 columns (got {cols})");
    let mut masks = Vec::with_capacity(matrix.len());
    for (r, row) in matrix.iter().enumerate() {
        assert_eq!(row.len(), cols, "matrix row {r} has len {}, expected {cols}", row.len());
        let mut m = 0u64;
        for (c, &bit) in row.iter().enumerate() {
            assert!(bit <= 1, "matrix[{r}][{c}] = {bit} is not in GF(2)");
            if bit == 1 {
                m |= 1u64 << c;
            }
        }
        masks.push(m);
    }
    (cols, masks)
}

/// Incremental Boyar-Peralta basis state with O(1) `in_p12` lookup and exact bitmask-OR pruning.
struct BpState {
    basis: Vec<u64>,
    in_basis: FxHashSet<u64>,
    non_units: Vec<(u8, u64)>,
    suffix_or: Vec<u64>,
    max_pc: Vec<[u8; 8]>,
    p2_vec: Vec<(u64, usize, usize, u64)>,
    p2_idx: FxHashMap<u64, usize>,
    in_p12: FxHashSet<u64>,
    ops: Vec<Gf2XorOp>,
}

impl BpState {
    fn new(cols: usize) -> Self {
        let mut basis = Vec::with_capacity(cols + 128);
        let mut in_basis = FxHashSet::default();
        let mut in_p12 = FxHashSet::default();
        in_p12.insert(0);
        for j in 0..cols {
            let u = 1u64 << j;
            basis.push(u);
            in_basis.insert(u);
            in_p12.insert(u);
        }

        let init_pairs = cols * cols.saturating_sub(1) / 2;
        let mut p2_vec = Vec::with_capacity(init_pairs + 4096);
        let mut p2_idx = FxHashMap::default();
        for a in 0..cols {
            let ba = basis[a];
            for (b, &bb) in basis.iter().enumerate().take(cols).skip(a + 1) {
                let v = ba ^ bb;
                in_p12.insert(v);
                if !in_basis.contains(&v) && !p2_idx.contains_key(&v) {
                    let idx = p2_vec.len();
                    p2_vec.push((v, a, b, 0u64));
                    p2_idx.insert(v, idx);
                }
            }
        }

        Self {
            basis,
            in_basis,
            non_units: Vec::with_capacity(128),
            suffix_or: vec![0u64],
            max_pc: vec![[0, 1, 2, 3, 4, 5, 6, 7]],
            p2_vec,
            p2_idx,
            in_p12,
            ops: Vec::with_capacity(128),
        }
    }

    fn rebuild_suffix_tables(&mut self) {
        let n = self.non_units.len();
        self.suffix_or.resize(n + 1, 0);
        self.suffix_or[n] = 0;
        for i in (0..n).rev() {
            self.suffix_or[i] = self.suffix_or[i + 1] | self.non_units[i].1;
        }
        self.max_pc.resize(n + 1, [0; 8]);
        for i in 0..=n {
            let mut row = [0u8; 8];
            let mut acc = 0u8;
            for k in 1..8 {
                let w = if i + k - 1 < n { self.non_units[i + k - 1].0 } else { 1 };
                acc = acc.saturating_add(w);
                row[k] = acc;
            }
            self.max_pc[i] = row;
        }
    }

    fn add_gate(&mut self, a: usize, b: usize) -> (u64, usize) {
        let (lhs, rhs) = if a < b { (a, b) } else { (b, a) };
        let mask = self.basis[lhs] ^ self.basis[rhs];
        let dst = self.basis.len();
        self.ops.push(Gf2XorOp { dst, lhs, rhs, mask });

        if let Some(pos) = self.p2_idx.remove(&mask) {
            self.p2_vec.swap_remove(pos);
            if pos < self.p2_vec.len() {
                let moved_v = self.p2_vec[pos].0;
                self.p2_idx.insert(moved_v, pos);
            }
        }

        self.in_basis.insert(mask);
        self.in_p12.insert(mask);

        let w = mask.count_ones() as u8;
        if w > 1 {
            let ins = self.non_units.partition_point(|&(ew, _)| ew > w);
            self.non_units.insert(ins, (w, mask));
            self.rebuild_suffix_tables();
        }

        let new_start = self.p2_vec.len();
        for i in 0..dst {
            let v = self.basis[i] ^ mask;
            self.in_p12.insert(v);
            if v != 0 && !self.in_basis.contains(&v) && !self.p2_idx.contains_key(&v) {
                let idx = self.p2_vec.len();
                self.p2_vec.push((v, i, dst, 0u64));
                self.p2_idx.insert(v, idx);
            }
        }
        self.basis.push(mask);
        (mask, new_start)
    }

    #[inline]
    fn reachable(&self, x: u64, k: usize) -> bool {
        if x == 0 || (x.count_ones() as usize) <= k {
            return true;
        }
        match k {
            0 => false,
            1 => self.in_basis.contains(&x),
            2 => self.in_p12.contains(&x),
            _ => self.reachable_rec(0, x, k),
        }
    }

    fn reachable_rec(&self, start: usize, mut x: u64, mut k: usize) -> bool {
        let or_mask = self.suffix_or[start];
        let uncovered = (x & !or_mask).count_ones() as usize;
        if uncovered > k {
            return false;
        }
        x &= or_mask;
        k -= uncovered;
        let pc = x.count_ones() as usize;
        if x == 0 || pc <= k {
            return true;
        }
        match k {
            0 => return false,
            1 => return self.in_basis.contains(&x),
            2 => return self.in_p12.contains(&x),
            _ => {}
        }
        let n = self.non_units.len();
        if start >= n || (pc as u8) > self.max_pc[start][k.min(7)] {
            return false;
        }

        if k == 3 {
            let max_p12_pc = self.max_pc[0][2];
            for &(w, u) in &self.non_units[start..] {
                if (pc as u8) > w.saturating_add(max_p12_pc) {
                    break;
                }
                let y = x ^ u;
                let ypc = y.count_ones() as u8;
                if ypc <= 2 || (ypc <= max_p12_pc && self.in_p12.contains(&y)) {
                    return true;
                }
            }
            return false;
        }

        let km1 = (k - 1) as u32;
        for &(_, u) in &self.non_units[start..] {
            if (x ^ u).count_ones() <= km1 {
                return true;
            }
        }
        for i in start..n {
            let (w, u) = self.non_units[i];
            if (pc as u8) > w.saturating_add(self.max_pc[i + 1][(k - 1).min(7)]) {
                break;
            }
            if self.reachable_rec(i + 1, x ^ u, k - 1) {
                return true;
            }
        }
        false
    }

    #[inline]
    fn reduces_dist(&self, target: u64, cur_d: usize, v: u64) -> bool {
        debug_assert!(cur_d >= 1);
        self.reachable(target ^ v, cur_d - 1)
    }

    /// Sets `bit` on every existing candidate `v` in `p2_vec` for which `reachable(tw ^ v, req_k)`.
    fn mark_newly_reachable(&mut self, tw: u64, req_k: usize, bit: u64) {
        match req_k {
            0 => {
                if let Some(&idx) = self.p2_idx.get(&tw) {
                    self.p2_vec[idx].3 |= bit;
                }
            }
            1 => {
                if let Some(&idx) = self.p2_idx.get(&tw) {
                    self.p2_vec[idx].3 |= bit;
                }
                for &s in &self.basis {
                    if let Some(&idx) = self.p2_idx.get(&(tw ^ s)) {
                        self.p2_vec[idx].3 |= bit;
                    }
                }
            }
            _ => {
                for c_idx in 0..self.p2_vec.len() {
                    if (self.p2_vec[c_idx].3 & bit) == 0 {
                        let v = self.p2_vec[c_idx].0;
                        if self.reachable(tw ^ v, req_k) {
                            self.p2_vec[c_idx].3 |= bit;
                        }
                    }
                }
            }
        }
    }
}

/// Fast incremental-bitmask Boyar-Peralta / RNBP for `targets.len() <= 64`.
fn run_bp_incremental_64(
    cols: usize,
    targets: &[u64],
    mode: u8,
    seed: u64,
    best_known: usize,
) -> Option<Vec<Gf2XorOp>> {
    debug_assert!(targets.len() <= 64);
    let m = targets.len();
    let mut state = BpState::new(cols);
    let mut dist: Vec<usize> = targets
        .iter()
        .map(|&t| (t.count_ones() as usize).saturating_sub(1))
        .collect();
    let mut active_mask: u64 = 0;
    for (i, &d) in dist.iter().enumerate() {
        if d > 0 {
            active_mask |= 1u64 << i;
        }
    }

    for entry in &mut state.p2_vec {
        let v = entry.0;
        let mut mask = 0u64;
        for (i, &t) in targets.iter().enumerate() {
            if (t & v) == v {
                mask |= 1u64 << i;
            }
        }
        entry.3 = mask;
    }

    let mut rng = SplitMix64::new(seed);
    let mut dropped: Vec<(usize, usize)> = Vec::with_capacity(m);
    let mut unchanged: Vec<(usize, usize)> = Vec::with_capacity(m);
    let mut recheck_ones: Vec<(usize, usize)> = Vec::with_capacity(256);

    while active_mask != 0 {
        let n_active = active_mask.count_ones() as usize;
        if state.ops.len() + n_active >= best_known {
            return None;
        }

        // 1. Instant completion for `dist == 1` targets (choosing highest cross-target gain).
        let mut best_d1: Option<(usize, u32)> = None;
        let mut d1_ties = 0u64;
        let mut scan = active_mask;
        while scan != 0 {
            let i = scan.trailing_zeros() as usize;
            scan &= scan - 1;
            if dist[i] == 1 {
                let p2_i = state.p2_idx[&targets[i]];
                let gain = (state.p2_vec[p2_i].3 & (active_mask & !(1u64 << i))).count_ones();
                match best_d1 {
                    None => {
                        best_d1 = Some((i, gain));
                        d1_ties = 1;
                    }
                    Some((_, bg)) if gain > bg => {
                        best_d1 = Some((i, gain));
                        d1_ties = 1;
                    }
                    Some((_, bg)) if gain == bg => {
                        d1_ties += 1;
                        if mode != 0 && rng.next_u64().is_multiple_of(d1_ties) {
                            best_d1 = Some((i, gain));
                        }
                    }
                    _ => {}
                }
            }
        }

        let (chosen_v, a, b, chosen_mask, completed_idx) = if let Some((t_idx, _)) = best_d1 {
            let t = targets[t_idx];
            let (_, a, b, rmask) = state.p2_vec[state.p2_idx[&t]];
            (t, a, b, rmask, Some(t_idx))
        } else {
            if state.ops.len() + n_active + 1 >= best_known {
                return None;
            }
            let use_loss = mode != 2;
            let mut best_delta = 0u32;
            let mut best_loss = u64::MAX;
            let mut best_entry: Option<(u64, usize, usize, u64)> = None;
            let mut ties = 0u64;

            for &(v, a, b, rmask) in &state.p2_vec {
                let hit = rmask & active_mask;
                let delta = hit.count_ones();
                if delta < best_delta || delta == 0 {
                    continue;
                }
                let sq_loss = if use_loss {
                    let mut loss = 0u64;
                    let mut h = hit;
                    while h != 0 {
                        let i = h.trailing_zeros() as usize;
                        h &= h - 1;
                        loss += (2 * dist[i] - 1) as u64;
                    }
                    loss
                } else {
                    0
                };
                let better = delta > best_delta || (use_loss && delta == best_delta && sq_loss < best_loss);
                let tied = delta == best_delta && (!use_loss || sq_loss == best_loss);
                if better {
                    best_delta = delta;
                    best_loss = sq_loss;
                    best_entry = Some((v, a, b, rmask));
                    ties = 1;
                } else if tied {
                    ties += 1;
                    if mode != 0 && rng.next_u64().is_multiple_of(ties) {
                        best_entry = Some((v, a, b, rmask));
                    }
                }
            }
            let (v, a, b, rmask) = best_entry.expect("at least one pair reduces active target");
            (v, a, b, rmask, None)
        };

        if let Some(t_idx) = completed_idx {
            active_mask &= !(1u64 << t_idx);
            dist[t_idx] = 0;
        }
        dropped.clear();
        unchanged.clear();
        let mut scan = active_mask;
        while scan != 0 {
            let i = scan.trailing_zeros() as usize;
            scan &= scan - 1;
            if ((chosen_mask >> i) & 1) == 1 {
                dropped.push((i, dist[i]));
            } else {
                unchanged.push((i, dist[i]));
            }
        }

        for &(i, old_d) in &unchanged {
            if old_d >= 2 {
                state.mark_newly_reachable(targets[i] ^ chosen_v, old_d - 2, 1u64 << i);
            }
        }

        recheck_ones.clear();
        for &(i, old_d) in &dropped {
            let bit = 1u64 << i;
            for (c_idx, entry) in state.p2_vec.iter_mut().enumerate() {
                if (entry.3 & bit) != 0 {
                    entry.3 &= !bit;
                    if entry.0 != chosen_v {
                        recheck_ones.push((c_idx, i));
                    }
                }
            }
            if old_d >= 3 {
                state.mark_newly_reachable(targets[i] ^ chosen_v, old_d - 3, bit);
            }
        }

        let removed_pos = state.p2_idx.get(&chosen_v).copied();
        let last_old_idx = state.p2_vec.len() - 1;
        let (_, new_start) = state.add_gate(a, b);
        for &(i, _) in &dropped {
            dist[i] -= 1;
        }

        for &(orig_idx, i) in &recheck_ones {
            let c_idx = match removed_pos {
                Some(rpos) if orig_idx == last_old_idx => rpos,
                _ => orig_idx,
            };
            if c_idx < new_start {
                let bit = 1u64 << i;
                if (state.p2_vec[c_idx].3 & bit) == 0
                    && state.reduces_dist(targets[i], dist[i], state.p2_vec[c_idx].0)
                {
                    state.p2_vec[c_idx].3 |= bit;
                }
            }
        }

        for c_idx in new_start..state.p2_vec.len() {
            let v = state.p2_vec[c_idx].0;
            let mut rmask = 0u64;
            let mut s_act = active_mask;
            while s_act != 0 {
                let i = s_act.trailing_zeros() as usize;
                s_act &= s_act - 1;
                if state.reduces_dist(targets[i], dist[i], v) {
                    rmask |= 1u64 << i;
                }
            }
            state.p2_vec[c_idx].3 = rmask;
        }
    }

    Some(state.ops)
}

/// Fallback Boyar-Peralta for rectangular matrices with `> 64` unique non-unit target rows.
fn run_bp_general(
    cols: usize,
    targets: &[u64],
    mode: u8,
    seed: u64,
    best_known: usize,
) -> Option<Vec<Gf2XorOp>> {
    let mut state = BpState::new(cols);
    let mut dist: Vec<usize> = targets
        .iter()
        .map(|&t| (t.count_ones() as usize).saturating_sub(1))
        .collect();
    let mut active: Vec<usize> = (0..targets.len()).filter(|&i| dist[i] > 0).collect();
    let mut rng = SplitMix64::new(seed);
    let mut reduce_buf: Vec<usize> = Vec::with_capacity(targets.len());

    while !active.is_empty() {
        if state.ops.len() + active.len() >= best_known {
            return None;
        }
        if let Some(pos) = active.iter().position(|&idx| dist[idx] == 1) {
            let t_idx = active.swap_remove(pos);
            let t = targets[t_idx];
            let (_, a, b, _) = state.p2_vec[state.p2_idx[&t]];
            reduce_buf.clear();
            for &j in &active {
                if dist[j] > 1 && state.reduces_dist(targets[j], dist[j], t) {
                    reduce_buf.push(j);
                }
            }
            state.add_gate(a, b);
            dist[t_idx] = 0;
            for &j in &reduce_buf {
                dist[j] -= 1;
            }
            continue;
        }
        if state.ops.len() + active.len() + 1 >= best_known {
            return None;
        }
        active.sort_unstable_by_key(|&idx| (dist[idx], idx));
        let n_act = active.len();
        let mut best_delta = 0u64;
        let mut best_loss = u64::MAX;
        let mut best_ab: Option<(u64, usize, usize)> = None;
        let mut ties = 0u64;
        for &(v, a, b, _) in &state.p2_vec {
            let mut delta = 0u64;
            let mut loss = 0u64;
            let mut pruned = false;
            for (pos, &idx) in active.iter().enumerate() {
                if delta + ((n_act - pos) as u64) < best_delta {
                    pruned = true;
                    break;
                }
                let d = dist[idx];
                if state.reduces_dist(targets[idx], d, v) {
                    delta += 1;
                    loss += (2 * d - 1) as u64;
                }
            }
            if pruned || delta == 0 {
                continue;
            }
            if delta > best_delta || (delta == best_delta && loss < best_loss) {
                best_delta = delta;
                best_loss = loss;
                best_ab = Some((v, a, b));
                ties = 1;
            } else if delta == best_delta && loss == best_loss {
                ties += 1;
                if mode != 0 && rng.next_u64().is_multiple_of(ties) {
                    best_ab = Some((v, a, b));
                }
            }
        }
        let (v, a, b) = best_ab.expect("at least one pair reduces active target");
        reduce_buf.clear();
        for &idx in &active {
            if state.reduces_dist(targets[idx], dist[idx], v) {
                reduce_buf.push(idx);
            }
        }
        state.add_gate(a, b);
        for &idx in &reduce_buf {
            dist[idx] -= 1;
        }
    }
    Some(state.ops)
}

fn find_xor_pair(basis: &[u64], target: u64) -> Option<(usize, usize)> {
    for a in 0..basis.len() {
        let want = basis[a] ^ target;
        for (b, &bb) in basis.iter().enumerate().skip(a + 1) {
            if bb == want {
                return Some((a, b));
            }
        }
    }
    None
}

fn exact_dist_small(basis: &[u64], in_basis: &FxHashSet<u64>, target: u64, cap: usize) -> usize {
    if in_basis.contains(&target) {
        return 0;
    }
    if cap == 0 {
        return 1;
    }
    for &ba in basis {
        if in_basis.contains(&(target ^ ba)) {
            return 1;
        }
    }
    if cap == 1 {
        return 2;
    }
    for a in 0..basis.len() {
        let x = target ^ basis[a];
        for &bb in &basis[(a + 1)..] {
            if in_basis.contains(&(x ^ bb)) {
                return 2;
            }
        }
    }
    3
}

fn absorb_gf2_targets(
    basis: &mut Vec<u64>,
    in_basis: &mut FxHashSet<u64>,
    rem: &mut Vec<u64>,
    ops: &mut Vec<Gf2XorOp>,
) {
    loop {
        let mut progressed = false;
        let mut i = 0;
        while i < rem.len() {
            let t = rem[i];
            if in_basis.contains(&t) {
                rem.swap_remove(i);
                progressed = true;
                continue;
            }
            if let Some((a, b)) = find_xor_pair(basis, t) {
                ops.push(Gf2XorOp { dst: basis.len(), lhs: a, rhs: b, mask: t });
                basis.push(t);
                in_basis.insert(t);
                rem.swap_remove(i);
                progressed = true;
            } else {
                i += 1;
            }
        }
        if !progressed {
            break;
        }
    }
}

/// Tier 1 exact iterative-deepening branch-and-bound for `GF(2)` XOR SLPs.
fn exact_gf2_idfs(
    basis: &[u64],
    in_basis: &FxHashSet<u64>,
    rem: &[u64],
    ops: &[Gf2XorOp],
    budget: usize,
    nodes_left: &mut usize,
) -> Option<Vec<Gf2XorOp>> {
    if *nodes_left == 0 {
        return None;
    }
    *nodes_left -= 1;

    let mut cur_basis = basis.to_vec();
    let mut cur_set = in_basis.clone();
    let mut cur_rem = rem.to_vec();
    let mut cur_ops = ops.to_vec();

    let ops_before = cur_ops.len();
    absorb_gf2_targets(&mut cur_basis, &mut cur_set, &mut cur_rem, &mut cur_ops);
    let used = cur_ops.len() - ops_before;
    if used > budget {
        return None;
    }
    let rem_budget = budget - used;

    if cur_rem.is_empty() {
        return Some(cur_ops);
    }
    if rem_budget <= cur_rem.len() {
        return None;
    }
    for &t in &cur_rem {
        if exact_dist_small(&cur_basis, &cur_set, t, rem_budget) > rem_budget {
            return None;
        }
    }

    if rem_budget == cur_rem.len() + 1 {
        let mut needed: FxHashSet<u64> = FxHashSet::default();
        for &t in &cur_rem {
            for &s in &cur_basis {
                let v = t ^ s;
                if v != 0 && !cur_set.contains(&v) {
                    needed.insert(v);
                }
            }
        }
        for v in needed {
            if let Some((a, b)) = find_xor_pair(&cur_basis, v) {
                let mut nb = cur_basis.clone();
                let mut ns = cur_set.clone();
                let mut nr = cur_rem.clone();
                let mut no = cur_ops.clone();
                no.push(Gf2XorOp { dst: nb.len(), lhs: a, rhs: b, mask: v });
                nb.push(v);
                ns.insert(v);
                absorb_gf2_targets(&mut nb, &mut ns, &mut nr, &mut no);
                if nr.is_empty() && no.len() <= cur_ops.len() + rem_budget {
                    return Some(no);
                }
            }
        }
        return None;
    }

    let mut unlock_count: FxHashMap<u64, u32> = FxHashMap::default();
    for &t in &cur_rem {
        for &s in &cur_basis {
            let v = t ^ s;
            if v != 0 && !cur_set.contains(&v) {
                *unlock_count.entry(v).or_insert(0) += 1;
            }
        }
    }

    let mut seen: FxHashSet<u64> = FxHashSet::default();
    let mut cands: Vec<(u32, u64, usize, usize)> = Vec::new();
    for a in 0..cur_basis.len() {
        let ba = cur_basis[a];
        for (b, &bb) in cur_basis.iter().enumerate().skip(a + 1) {
            let v = ba ^ bb;
            if v != 0 && !cur_set.contains(&v) && seen.insert(v) {
                cands.push((unlock_count.get(&v).copied().unwrap_or(0), v, a, b));
            }
        }
    }
    cands.sort_unstable_by(|x, y| y.0.cmp(&x.0).then_with(|| x.1.cmp(&y.1)));

    for (_, v, a, b) in cands {
        if *nodes_left == 0 {
            return None;
        }
        cur_ops.push(Gf2XorOp { dst: cur_basis.len(), lhs: a, rhs: b, mask: v });
        cur_basis.push(v);
        cur_set.insert(v);
        if let Some(sol) = exact_gf2_idfs(&cur_basis, &cur_set, &cur_rem, &cur_ops, rem_budget - 1, nodes_left) {
            return Some(sol);
        }
        cur_ops.pop();
        cur_set.remove(&v);
        cur_basis.pop();
    }
    None
}

fn finalize_gf2_circuit(
    rows: usize,
    cols: usize,
    row_masks: &[u64],
    ops: Vec<Gf2XorOp>,
    proved_optimal: bool,
) -> Gf2Circuit {
    let mut mask_to_reg: FxHashMap<u64, usize> = FxHashMap::default();
    for j in 0..cols {
        mask_to_reg.insert(1u64 << j, j);
    }
    for op in &ops {
        mask_to_reg.entry(op.mask).or_insert(op.dst);
    }

    let output_map = row_masks
        .iter()
        .map(|&m| Gf2Output {
            target_mask: m,
            reg: if m == 0 { None } else { Some(mask_to_reg[&m]) },
        })
        .collect();

    let xor_count = ops.len();
    Gf2Circuit { rows, cols, ops, output_map, xor_count, proved_optimal }
}

/// Synthesizes a `GF(2)` XOR Straight-Line Program for a binary matrix (`cols <= 64`).
pub fn synthesize_gf2_xor(matrix: &[Vec<u8>], exact_limit: Option<usize>) -> Gf2Circuit {
    let rows = matrix.len();
    let (cols, row_masks) = parse_matrix(matrix);

    let mut target_set: FxHashSet<u64> = FxHashSet::default();
    let mut targets: Vec<u64> = Vec::new();
    for &m in &row_masks {
        if m != 0 && m.count_ones() > 1 && target_set.insert(m) {
            targets.push(m);
        }
    }
    targets.sort_unstable();

    if targets.is_empty() {
        return finalize_gf2_circuit(rows, cols, &row_masks, Vec::new(), true);
    }

    let lb = targets.len();
    let mut best_ops: Vec<Gf2XorOp> = Vec::new();
    let mut best_count = usize::MAX;

    let num_trials: usize = if cols <= 8 { 24 } else if cols <= 16 { 12 } else { 8 };
    for trial in 0..num_trials {
        let (mode, seed) = match trial {
            0 => (0u8, 0x1234_5678_9ABC_DEF0u64),
            k => (
                if k % 3 == 2 { 2u8 } else { 1u8 },
                0xA5A5_5A5A_1357_2468u64.wrapping_add((k as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15)),
            ),
        };
        let res = if targets.len() <= 64 {
            run_bp_incremental_64(cols, &targets, mode, seed, best_count)
        } else {
            run_bp_general(cols, &targets, mode, seed, best_count)
        };
        if let Some(ops) = res {
            if ops.len() < best_count {
                best_count = ops.len();
                best_ops = ops;
                if best_count == lb {
                    return finalize_gf2_circuit(rows, cols, &row_masks, best_ops, true);
                }
            }
        }
    }

    let run_exact = exact_limit.is_some() || (rows <= 8 && cols <= 8 && best_count <= 18);
    let mut proved_optimal = best_count == lb;

    if run_exact && !proved_optimal {
        let cap = exact_limit
            .map(|lim| lim.min(best_count.saturating_sub(1)))
            .unwrap_or_else(|| (lb + 4).min(best_count.saturating_sub(1)));

        let mut init_basis = Vec::with_capacity(cols);
        let mut init_set = FxHashSet::default();
        for j in 0..cols {
            let u = 1u64 << j;
            init_basis.push(u);
            init_set.insert(u);
        }

        let mut proved_below = lb;
        for budget in lb..=cap {
            let mut nodes = EXACT_BB_NODE_BUDGET;
            if let Some(sol) = exact_gf2_idfs(&init_basis, &init_set, &targets, &[], budget, &mut nodes) {
                best_count = sol.len();
                best_ops = sol;
                proved_optimal = best_count <= proved_below;
                break;
            }
            if nodes > 0 {
                proved_below = budget + 1;
            } else {
                break;
            }
        }
        if best_count <= proved_below {
            proved_optimal = true;
        }
    }

    finalize_gf2_circuit(rows, cols, &row_masks, best_ops, proved_optimal)
}
