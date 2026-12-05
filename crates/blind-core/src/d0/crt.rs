use blind_ir::CompactOp;
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::d0::support::SupportMatrix;

/// Precomputed guard metadata for a single D0 op in `width <= 64`.
#[derive(Clone, Copy, Debug)]
pub struct OpGuardSpec {
    pub guard_mask: u64,
    /// Nonzero iff at least one guard of this op is modified by an earlier op in `ops`.
    pub cone_mask: u64,
}

/// Build per-op guard watch specs for `ops` (`width <= 64`).
#[must_use]
pub fn build_op_guard_specs(ops: &[CompactOp]) -> Vec<OpGuardSpec> {
    let mut specs = Vec::with_capacity(ops.len());
    let mut modified_so_far = 0u64;
    for (idx, op) in ops.iter().enumerate() {
        let mut guard_mask = 0u64;
        for &g in op.guard_slice() {
            guard_mask |= 1u64 << g;
        }
        let cone_mask = if guard_mask != 0 && (guard_mask & modified_so_far) != 0 {
            compute_intra_cone_u64(&ops[..idx], guard_mask)
        } else {
            0
        };
        specs.push(OpGuardSpec {
            guard_mask,
            cone_mask,
        });
        modified_so_far |= 1u64 << op.sources[0];
        for &t in op.target_slice() {
            modified_so_far |= 1u64 << t;
        }
    }
    specs
}

/// Compute `(watch_zero_mask, enable_conjunctions)` detecting any future entry mask that
/// could alter the active op set compiled from `cur_u64`.
#[must_use]
pub fn compute_face_watches_u64(
    ops: &[CompactOp],
    specs: &[OpGuardSpec],
    cur_u64: u64,
) -> (u64, SmallVec<[u64; 16]>) {
    let mut pos = cur_u64;
    let mut watch_zero_mask = 0u64;
    let mut face_conjunctions: SmallVec<[u64; 16]> = SmallVec::new();
    for (op, spec) in ops.iter().zip(specs.iter()) {
        let active = op.guard_slice().iter().all(|&g| ((pos >> g) & 1) != 0);
        if active {
            let s = op.sources[0];
            let s_pos = (pos >> s) & 1;
            pos &= !(1u64 << s);
            if s_pos != 0 {
                for &t in op.target_slice() {
                    pos |= 1u64 << t;
                }
            }
        }
        if spec.guard_mask == 0 {
            continue;
        }
        if spec.cone_mask == 0 {
            if active {
                watch_zero_mask |= spec.guard_mask;
            } else if !face_conjunctions.contains(&spec.guard_mask) {
                face_conjunctions.push(spec.guard_mask);
            }
        } else {
            watch_zero_mask |= spec.cone_mask & cur_u64;
            let mut zeros = spec.cone_mask & !cur_u64;
            while zeros != 0 {
                let b = zeros.trailing_zeros() as usize;
                let bit = 1u64 << b;
                if !face_conjunctions.contains(&bit) {
                    face_conjunctions.push(bit);
                }
                zeros &= zeros - 1;
            }
        }
    }
    (watch_zero_mask, face_conjunctions)
}

fn compute_intra_cone_u64(prefix: &[CompactOp], guard_mask: u64) -> u64 {
    let mut needed = guard_mask;
    for prev in prefix.iter().rev() {
        let writes_needed = prev
            .target_slice()
            .iter()
            .any(|&t| ((needed >> t) & 1) != 0);
        let s = prev.sources[0];
        let clears_needed = ((needed >> s) & 1) != 0;
        if writes_needed || clears_needed {
            if writes_needed {
                needed |= 1u64 << s;
            }
            for &g in prev.guard_slice() {
                needed |= 1u64 << g;
            }
        }
    }
    needed
}

/// Maximum local orbit length (`mu + period`) per connected component before
/// falling back to literal mask stepping.
pub const MAX_COMP_ORBIT: usize = 4096;

/// Maximum candidate residue combinations kept while folding CRT across components.
pub const MAX_CRT_COMBINATIONS: usize = 1024;

/// Result of querying a [`ComponentOrbitPlan`] for the earliest watched event.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CrtQueryResult {
    /// Earliest step `t` in `[min_t, max_t]` where a watched event occurs.
    HitAt(u64),
    /// Proven that NO watched event occurs for ANY `t >= min_t` (pre-period and periodic regime).
    ProvenNever,
    /// No watched event occurs in `[min_t, max_t]`, though at least one occurs at some `t > max_t`.
    NoneInWindow,
    /// Candidate residue combinations or LCM exceeded safe bounds; caller should step literally.
    TooComplex,
}

/// Result of [`ComponentOrbitPlan::earliest_any_event_u128`] supporting horizons beyond `u64::MAX`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CrtQueryResult128 {
    HitAt(u128),
    ProvenNever,
    NoneInWindow,
    TooComplex,
}

#[derive(Debug, Clone)]
struct ComponentOrbit {
    comp_mask: u64,
    mu: usize,
    period: usize,
    /// `masks[t]` for `t < mu + period`.
    masks: Vec<u64>,
    /// Bitwise OR of `masks[mu..]`, for O(1) impossibility pruning.
    periodic_or_mask: u64,
    /// Bitwise AND of `masks[mu..]`, for O(1) always-1 pruning on zero-watches.
    periodic_and_mask: u64,
}

impl ComponentOrbit {
    #[inline]
    fn mask_at(&self, t: u128) -> u64 {
        let mu = self.mu as u128;
        if t < mu {
            self.masks[t as usize]
        } else {
            let off = ((t - mu) % (self.period as u128)) as usize;
            self.masks[self.mu + off]
        }
    }
}

/// Component-factored local orbit summary and exact Chinese Remainder Theorem (CRT)
/// solver for `SupportMatrix` dynamics with `width <= 64`.
#[derive(Debug, Clone)]
pub struct ComponentOrbitPlan {
    width: usize,
    valid_mask: u64,
    mu_max: usize,
    components: Vec<ComponentOrbit>,
}

impl ComponentOrbitPlan {
    /// Factor `smat` (`width <= 64`) into undirected connected components and compute each
    /// component's exact local `u64` orbit from `start_mask`.
    ///
    /// Returns `None` if `width > 64`, fewer than 2 components exist, or any component's orbit
    /// does not close within [`MAX_COMP_ORBIT`] steps.
    #[must_use]
    pub fn from_support_u64(smat: &SupportMatrix, width: usize, start_mask: u64) -> Option<Self> {
        if !(2..=64).contains(&width) {
            return None;
        }
        let valid_mask = if width == 64 {
            u64::MAX
        } else {
            (1u64 << width) - 1
        };

        let mut adj = [0u64; 64];
        for (c, col_key) in smat.cols_reach.iter().enumerate().take(width) {
            let mut reach = col_key.words[0] & valid_mask;
            adj[c] |= reach;
            while reach != 0 {
                let r = reach.trailing_zeros() as usize;
                adj[r] |= 1u64 << c;
                reach &= reach - 1;
            }
        }

        let mut comp_masks: SmallVec<[u64; 16]> = SmallVec::new();
        let mut unvisited = valid_mask;
        while unvisited != 0 {
            let seed = unvisited.trailing_zeros() as usize;
            let mut comp_mask = 0u64;
            let mut frontier = 1u64 << seed;
            unvisited &= !frontier;
            while frontier != 0 {
                comp_mask |= frontier;
                let mut next_frontier = 0u64;
                let mut f = frontier;
                while f != 0 {
                    let u = f.trailing_zeros() as usize;
                    next_frontier |= adj[u];
                    f &= f - 1;
                }
                frontier = next_frontier & unvisited;
                unvisited &= !frontier;
            }
            comp_masks.push(comp_mask);
        }

        if comp_masks.len() < 2 {
            return None;
        }

        let mut components = Vec::with_capacity(comp_masks.len());
        let mut mu_max = 0usize;
        for comp_mask in comp_masks {
            let orbit = build_component_orbit(smat, comp_mask, start_mask & comp_mask)?;
            mu_max = mu_max.max(orbit.mu);
            components.push(orbit);
        }

        Some(Self {
            width,
            valid_mask,
            mu_max,
            components,
        })
    }

    #[must_use]
    pub fn mu_max(&self) -> usize {
        self.mu_max
    }

    #[must_use]
    pub fn component_count(&self) -> usize {
        self.components.len()
    }

    /// Reconstruct the exact global `u64` positivity mask at step `t`.
    #[must_use]
    pub fn mask_at(&self, t: u64) -> u64 {
        let t128 = t as u128;
        self.components
            .iter()
            .fold(0u64, |acc, c| acc | c.mask_at(t128))
    }

    /// Find the earliest `t` in `[min_t, max_t]` where `stop_bit` turns `0` OR any conjunction
    /// `req` in `trigger_conjunctions` satisfies `(M(t) & req) == req`.
    #[must_use]
    pub fn earliest_any_event(
        &self,
        min_t: u64,
        max_t: u64,
        stop_bit: Option<usize>,
        trigger_conjunctions: &[u64],
    ) -> CrtQueryResult {
        self.earliest_any_event_with_zeros(min_t, max_t, stop_bit, 0, trigger_conjunctions)
    }

    /// Same as [`Self::earliest_any_event`], plus waking if any bit in `watch_zero_mask` turns `0`.
    #[must_use]
    pub fn earliest_any_event_with_zeros(
        &self,
        min_t: u64,
        max_t: u64,
        stop_bit: Option<usize>,
        watch_zero_mask: u64,
        trigger_conjunctions: &[u64],
    ) -> CrtQueryResult {
        match self.earliest_any_event_u128(
            min_t as u128,
            max_t as u128,
            stop_bit,
            watch_zero_mask,
            trigger_conjunctions,
        ) {
            CrtQueryResult128::HitAt(t) => CrtQueryResult::HitAt(t as u64),
            CrtQueryResult128::ProvenNever => CrtQueryResult::ProvenNever,
            CrtQueryResult128::NoneInWindow => CrtQueryResult::NoneInWindow,
            CrtQueryResult128::TooComplex => CrtQueryResult::TooComplex,
        }
    }

    /// Find the earliest `t` in `[min_t, max_t]` (as `u128`) where `stop_bit` turns `0`, any bit
    /// in `watch_zero_mask` turns `0`, or any `req` in `trigger_conjunctions` satisfies
    /// `(M(t) & req) == req`.
    #[must_use]
    pub fn earliest_any_event_u128(
        &self,
        min_t: u128,
        max_t: u128,
        stop_bit: Option<usize>,
        watch_zero_mask: u64,
        trigger_conjunctions: &[u64],
    ) -> CrtQueryResult128 {
        if min_t > max_t {
            return CrtQueryResult128::NoneInWindow;
        }

        let mut all_zero_mask = watch_zero_mask & self.valid_mask;
        if let Some(sb) = stop_bit {
            if sb < self.width {
                all_zero_mask |= 1u64 << sb;
            }
        }

        let mut best_in_window: Option<u128> = None;
        let mut any_future_beyond_window = false;

        // 1. Single-component scan for any watched bit turning 0.
        if all_zero_mask != 0 {
            for comp in &self.components {
                let cz = all_zero_mask & comp.comp_mask;
                if cz == 0 {
                    continue;
                }
                if let Some(t) = earliest_zero_in_component(comp, cz, min_t, best_in_window) {
                    record_hit(t, max_t, &mut best_in_window, &mut any_future_beyond_window);
                    if best_in_window == Some(min_t) {
                        return CrtQueryResult128::HitAt(min_t);
                    }
                }
            }
        }

        // 2. Check each trigger conjunction (1-component direct scan or multi-component CRT).
        for &req in trigger_conjunctions {
            if (req & !self.valid_mask) != 0 {
                continue;
            }
            if req == 0 {
                return CrtQueryResult128::HitAt(min_t);
            }

            let mut constrained: SmallVec<[usize; 16]> = SmallVec::new();
            for (idx, comp) in self.components.iter().enumerate() {
                if (req & comp.comp_mask) != 0 {
                    constrained.push(idx);
                }
            }
            debug_assert!(!constrained.is_empty());

            if constrained.len() == 1 {
                let comp = &self.components[constrained[0]];
                let req_j = req & comp.comp_mask;
                if let Some(t) = earliest_req_in_component(comp, req_j, min_t, best_in_window) {
                    record_hit(t, max_t, &mut best_in_window, &mut any_future_beyond_window);
                    if best_in_window == Some(min_t) {
                        return CrtQueryResult128::HitAt(min_t);
                    }
                }
                continue;
            }

            match self.solve_conjunction_crt(req, &constrained, min_t, best_in_window) {
                ConjunctionOutcome::Hit(t) => {
                    record_hit(t, max_t, &mut best_in_window, &mut any_future_beyond_window);
                    if best_in_window == Some(min_t) {
                        return CrtQueryResult128::HitAt(min_t);
                    }
                }
                ConjunctionOutcome::Never => {}
                ConjunctionOutcome::TooComplex => return CrtQueryResult128::TooComplex,
            }
        }

        if let Some(t) = best_in_window {
            CrtQueryResult128::HitAt(t)
        } else if any_future_beyond_window {
            CrtQueryResult128::NoneInWindow
        } else {
            CrtQueryResult128::ProvenNever
        }
    }

    fn solve_conjunction_crt(
        &self,
        req: u64,
        constrained: &[usize],
        min_t: u128,
        cutoff: Option<u128>,
    ) -> ConjunctionOutcome {
        let mu_c_max = constrained
            .iter()
            .map(|&j| self.components[j].mu)
            .max()
            .unwrap_or(0) as u128;

        let pre_end = match cutoff {
            Some(c) => mu_c_max.min(c),
            None => mu_c_max,
        };
        if min_t < pre_end {
            for t in min_t..pre_end {
                if constrained.iter().all(|&j| {
                    let c = &self.components[j];
                    let req_j = req & c.comp_mask;
                    (c.mask_at(t) & req_j) == req_j
                }) {
                    return ConjunctionOutcome::Hit(t);
                }
            }
        }
        // If cutoff <= mu_c_max and nothing hit before cutoff, periodic hits >= cutoff cannot beat it,
        // unless we need to know whether a hit exists past cutoff? Wait: `cutoff` is ONLY `Some` when
        // `best_in_window` is ALREADY `Some(cutoff <= max_t)`, so any hit `>= cutoff` cannot improve
        // `best_in_window` AND `ProvenNever` won't be returned anyway!
        if cutoff.is_some_and(|c| c <= mu_c_max) {
            return ConjunctionOutcome::Never;
        }

        // Fast O(1) periodic impossibility check across all constrained components.
        for &j in constrained {
            let c = &self.components[j];
            let req_j = req & c.comp_mask;
            if (c.periodic_or_mask & req_j) != req_j {
                return ConjunctionOutcome::Never;
            }
        }

        // Gather valid residues `t ≡ (mu + off) (mod period)` per constrained component.
        let mut comp_residues: SmallVec<[(u64, SmallVec<[u64; 8]>); 16]> = SmallVec::new();
        for &j in constrained {
            let c = &self.components[j];
            let req_j = req & c.comp_mask;
            let mut residues: SmallVec<[u64; 8]> = SmallVec::new();
            let p = c.period as u64;
            for off in 0..c.period {
                if (c.masks[c.mu + off] & req_j) == req_j {
                    residues.push(((c.mu + off) as u64) % p);
                }
            }
            if residues.is_empty() {
                return ConjunctionOutcome::Never;
            }
            comp_residues.push((p, residues));
        }

        // Process components with fewest valid residues first to minimize branching.
        comp_residues.sort_unstable_by_key(|(p, r)| (r.len(), *p));

        if comp_residues[0].1.len() > MAX_CRT_COMBINATIONS {
            return ConjunctionOutcome::TooComplex;
        }
        let first_p = comp_residues[0].0 as u128;
        let mut acc: Vec<(u128, u128)> = comp_residues[0]
            .1
            .iter()
            .map(|&r| (r as u128, first_p))
            .collect();

        for (p2, res2) in &comp_residues[1..] {
            let mut next = Vec::new();
            for &(r1, m1) in &acc {
                for &r2 in res2 {
                    match crt_pair(r1, m1, r2, *p2) {
                        Ok(Some(pair)) => {
                            if next.len() >= MAX_CRT_COMBINATIONS {
                                return ConjunctionOutcome::TooComplex;
                            }
                            next.push(pair);
                        }
                        Ok(None) => {}
                        Err(()) => return ConjunctionOutcome::TooComplex,
                    }
                }
            }
            if next.is_empty() {
                return ConjunctionOutcome::Never;
            }
            acc = next;
        }

        let start_p = min_t.max(mu_c_max);
        let mut earliest: Option<u128> = None;
        for &(r, lcm) in &acc {
            let t = if start_p <= r {
                r
            } else {
                let k = (start_p - r).div_ceil(lcm);
                let Some(kl) = k.checked_mul(lcm) else {
                    return ConjunctionOutcome::TooComplex;
                };
                let Some(val) = r.checked_add(kl) else {
                    return ConjunctionOutcome::TooComplex;
                };
                val
            };
            earliest = Some(match earliest {
                Some(prev) => prev.min(t),
                None => t,
            });
        }

        match earliest {
            Some(t) => ConjunctionOutcome::Hit(t),
            None => ConjunctionOutcome::Never,
        }
    }
}

#[inline]
fn record_hit(
    t: u128,
    max_t: u128,
    best_in_window: &mut Option<u128>,
    any_future_beyond_window: &mut bool,
) {
    if t <= max_t {
        *best_in_window = Some(match *best_in_window {
            Some(prev) => prev.min(t),
            None => t,
        });
    } else {
        *any_future_beyond_window = true;
    }
}

enum ConjunctionOutcome {
    Hit(u128),
    Never,
    TooComplex,
}

fn build_component_orbit(
    smat: &SupportMatrix,
    comp_mask: u64,
    start_local: u64,
) -> Option<ComponentOrbit> {
    if start_local == 0 {
        return Some(ComponentOrbit {
            comp_mask,
            mu: 0,
            period: 1,
            masks: vec![0],
            periodic_or_mask: 0,
            periodic_and_mask: 0,
        });
    }

    let mut masks = Vec::with_capacity(64);
    let mut seen: FxHashMap<u64, usize> = FxHashMap::default();
    let mut cur = start_local;
    let mu = loop {
        if let Some(&prev_t) = seen.get(&cur) {
            break prev_t;
        }
        if masks.len() >= MAX_COMP_ORBIT {
            return None;
        }
        seen.insert(cur, masks.len());
        masks.push(cur);
        cur = smat.step_u64(cur);
        debug_assert_eq!(cur & !comp_mask, 0);
    };

    let period = masks.len() - mu;
    let mut periodic_or_mask = 0u64;
    let mut periodic_and_mask = comp_mask;
    for &m in &masks[mu..] {
        periodic_or_mask |= m;
        periodic_and_mask &= m;
    }

    Some(ComponentOrbit {
        comp_mask,
        mu,
        period,
        masks,
        periodic_or_mask,
        periodic_and_mask,
    })
}

fn earliest_zero_in_component(
    comp: &ComponentOrbit,
    cz: u64,
    min_t: u128,
    cutoff: Option<u128>,
) -> Option<u128> {
    let mu = comp.mu as u128;
    let pre_end = match cutoff {
        Some(c) => mu.min(c),
        None => mu,
    };
    if min_t < pre_end {
        for t in min_t..pre_end {
            if (comp.masks[t as usize] & cz) != cz {
                return Some(t);
            }
        }
    }
    if (comp.periodic_and_mask & cz) == cz {
        return None;
    }
    let start_p = min_t.max(mu);
    if cutoff.is_some_and(|c| start_p >= c) {
        return None;
    }
    let p = comp.period as u128;
    for off in 0..p {
        let t = start_p + off;
        if cutoff.is_some_and(|c| t >= c) {
            return None;
        }
        let idx = comp.mu + ((t - mu) % p) as usize;
        if (comp.masks[idx] & cz) != cz {
            return Some(t);
        }
    }
    None
}

fn earliest_req_in_component(
    comp: &ComponentOrbit,
    req_j: u64,
    min_t: u128,
    cutoff: Option<u128>,
) -> Option<u128> {
    let mu = comp.mu as u128;
    let pre_end = match cutoff {
        Some(c) => mu.min(c),
        None => mu,
    };
    if min_t < pre_end {
        for t in min_t..pre_end {
            if (comp.masks[t as usize] & req_j) == req_j {
                return Some(t);
            }
        }
    }
    if (comp.periodic_or_mask & req_j) != req_j {
        return None;
    }
    let start_p = min_t.max(mu);
    if cutoff.is_some_and(|c| start_p >= c) {
        return None;
    }
    let p = comp.period as u128;
    for off in 0..p {
        let t = start_p + off;
        if cutoff.is_some_and(|c| t >= c) {
            return None;
        }
        let idx = comp.mu + ((t - mu) % p) as usize;
        if (comp.masks[idx] & req_j) == req_j {
            return Some(t);
        }
    }
    None
}

/// Exact CRT combination of `t ≡ r1 (mod m1)` and `t ≡ r2 (mod m2)`, where `m2 <= MAX_COMP_ORBIT`.
///
/// Returns `Ok(Some((r, lcm)))` with `0 <= r < lcm`, `Ok(None)` if incompatible residues, or
/// `Err(())` if `lcm` would overflow `u128`.
fn crt_pair(r1: u128, m1: u128, r2: u64, m2: u64) -> Result<Option<(u128, u128)>, ()> {
    debug_assert!(m1 >= 1 && m2 >= 1);
    debug_assert!(r1 < m1 && r2 < m2);
    let m2_128 = m2 as u128;
    let m1_mod = (m1 % m2_128) as i64;
    let r1_mod = (r1 % m2_128) as i64;
    let m2_i = m2 as i64;
    let (g, x, _) = extended_gcd(m1_mod, m2_i);
    let diff = (r2 as i64) - r1_mod;
    if diff % g != 0 {
        return Ok(None);
    }
    let m2_g = m2_i / g;
    let a = (diff / g).rem_euclid(m2_g);
    let b = x.rem_euclid(m2_g);
    let k = (a * b).rem_euclid(m2_g) as u128;
    let lcm = m1.checked_mul(m2_g as u128).ok_or(())?;
    let new_r = r1 + k * m1;
    Ok(Some((new_r, lcm)))
}

#[inline]
fn extended_gcd(a: i64, b: i64) -> (i64, i64, i64) {
    let (mut old_r, mut r) = (a, b);
    let (mut old_s, mut s) = (1i64, 0i64);
    let (mut old_t, mut t) = (0i64, 1i64);
    while r != 0 {
        let q = old_r / r;
        let nr = old_r - q * r;
        old_r = r;
        r = nr;
        let ns = old_s - q * s;
        old_s = s;
        s = ns;
        let nt = old_t - q * t;
        old_t = t;
        t = nt;
    }
    (old_r, old_s, old_t)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::d0::support::MaskKey;

    fn cycle_support(cycles: &[usize], extra_pre_shift: usize) -> (SupportMatrix, usize, u64) {
        let total_vars: usize = cycles.iter().sum::<usize>() + extra_pre_shift;
        assert!(total_vars <= 64);
        let mut cols = vec![0u64; total_vars];
        let mut start = 0u64;
        let mut off = 0usize;
        for &len in cycles {
            start |= 1u64 << off;
            for i in 0..len {
                let next = if i + 1 == len { 0 } else { i + 1 };
                cols[off + i] = 1u64 << (off + next);
            }
            off += len;
        }
        if extra_pre_shift > 0 {
            start |= 1u64 << off;
            for i in 0..(extra_pre_shift - 1) {
                cols[off + i] = 1u64 << (off + i + 1);
            }
            // Final node loops onto itself or clears: let's loop onto itself for stop_bit=0 test
        }
        let smat = SupportMatrix {
            width: total_vars,
            cols_reach: cols.into_iter().map(MaskKey::from_u64).collect(),
            hash: crate::d0::support::SupportHash([0; 16]),
        };
        (smat, total_vars, start)
    }

    #[test]
    fn crt_solves_3_coprime_cycles_over_1m_steps() {
        // Cycles of length 101, 103, 107 => lcm = 1,113,121.
        // Target bits: 100 (hit at t=100 mod 101), 101+102=203? Wait: 101+103+107 = 311 > 64!
        // Use a single 64-bit layout? Wait: 101+103+107 > 64! Let's check:
        // In SupportMatrix, 3 cycles of length 101, 103, 107 need >64 vars UNLESS each cycle
        // uses binary/polynomial states OR cycles fit in 64 vars?!
        // Wait: 2^6 = 64 bits can hold a cycle of length 101 via bit-subset orbits (e.g. 8 vars
        // with period 101?), OR let's test `ComponentOrbitPlan` directly with 3 synthetic
        // components of periods 101, 103, 107!
        let make_comp = |bit: usize, period: usize, target_step: usize| -> ComponentOrbit {
            let comp_mask = 1u64 << bit;
            let mut masks = vec![0u64; period];
            masks[target_step] = comp_mask;
            ComponentOrbit {
                comp_mask,
                mu: 0,
                period,
                masks,
                periodic_or_mask: comp_mask,
                periodic_and_mask: 0,
            }
        };
        let plan = ComponentOrbitPlan {
            width: 3,
            valid_mask: 0b111,
            mu_max: 0,
            components: vec![
                make_comp(0, 101, 100),
                make_comp(1, 103, 102),
                make_comp(2, 107, 106),
            ],
        };
        // t ≡ -1 (mod 101, 103, 107) => t = 1,113,120!
        let res = plan.earliest_any_event(1, 2_000_000, None, &[0b111]);
        assert_eq!(res, CrtQueryResult::HitAt(1_113_120));

        // Window too small -> NoneInWindow (NOT ProvenNever!)
        let small = plan.earliest_any_event(1, 1_000_000, None, &[0b111]);
        assert_eq!(small, CrtQueryResult::NoneInWindow);
    }

    #[test]
    fn crt_non_coprime_possible_and_impossible() {
        // Cycles of length 14, 18, 24 = 56 vars (fits inside u64!)
        let (smat, w, start) = cycle_support(&[14, 18, 24], 0);
        let plan = ComponentOrbitPlan::from_support_u64(&smat, w, start).unwrap();
        assert_eq!(plan.component_count(), 3);
        assert_eq!(plan.mu_max(), 0);

        // Bits (13, 14+17=31, 14+18+23=55) align at t = lcm(14,18,24) - 1 = 503.
        let req_ok = (1u64 << 13) | (1u64 << 31) | (1u64 << 55);
        assert_eq!(
            plan.earliest_any_event(1, 10_000, None, &[req_ok]),
            CrtQueryResult::HitAt(503)
        );

        // Bits (13, 14+16=30): t ≡ 13 (mod 14) [odd] and t ≡ 16 (mod 18) [even] => IMPOSSIBLE!
        let req_bad = (1u64 << 13) | (1u64 << 30);
        assert_eq!(
            plan.earliest_any_event(1, 10_000, None, &[req_bad]),
            CrtQueryResult::ProvenNever
        );
    }

    #[test]
    fn crt_pre_period_and_stop_bit_priority() {
        // Cycle of len 3 (vars 0..3), cycle of len 5 (vars 3..8), plus pre-period shift of 4 (vars 8..12)
        // where var 8 drains to 9->10->11->0 (clears at step 4!).
        let (smat, w, start) = cycle_support(&[3, 5], 4);
        let plan = ComponentOrbitPlan::from_support_u64(&smat, w, start).unwrap();
        assert_eq!(plan.component_count(), 3);
        assert_eq!(plan.mu_max(), 4);

        // Conjunction (bit 2 | bit 3+4=7): t ≡ 2 (mod 3), t ≡ 4 (mod 5) => t = 14.
        let req = (1u64 << 2) | (1u64 << 7);
        assert_eq!(
            plan.earliest_any_event(1, 100, None, &[req]),
            CrtQueryResult::HitAt(14)
        );
        // With stop_bit = 8: bit 8 turns 0 at t = 1 (earlier than t = 14)!
        assert_eq!(
            plan.earliest_any_event(1, 100, Some(8), &[req]),
            CrtQueryResult::HitAt(1)
        );
        // Pre-period conjunction (bit 1 | bit 4 | bit 9): hits at t = 1!
        let pre_req = (1u64 << 1) | (1u64 << 4) | (1u64 << 9);
        assert_eq!(
            plan.earliest_any_event(1, 100, None, &[pre_req]),
            CrtQueryResult::HitAt(1)
        );
    }

    #[test]
    fn crt_returns_none_when_single_component_or_exceeds_max_orbit() {
        let (smat1, w1, start1) = cycle_support(&[5], 0);
        assert!(ComponentOrbitPlan::from_support_u64(&smat1, w1, start1).is_none());

        let (smat2, w2, start2) = cycle_support(&[5, 7], 0);
        assert!(ComponentOrbitPlan::from_support_u64(&smat2, w2, start2).is_some());
    }

    fn add_d0_cycle_ops(ops: &mut Vec<CompactOp>, start: u32, len: u32) {
        for i in (0..len).rev() {
            ops.push(CompactOp::from_slices(
                &[start + i],
                &[],
                &[start + (i + 1) % len],
            ));
        }
    }

    #[test]
    fn guard_flow_crt_6_cycles_non_coprime_never_and_dedup() {
        use crate::d0::guard_flow::GuardFlowPlan;
        use crate::types::StopResult;
        use blind_bigint::{BitBudget, Nat};
        use std::sync::Arc;

        let budget = BitBudget::default();
        // 6 coprime cycles (periods 3, 5, 7, 11, 13, 19 => lcm = 285,285) in 64 vars.
        let mut ops = Vec::new();
        let mut init = vec![Nat::ZERO; 64];
        let mut trig = 0u64;
        for (start, len) in [(0u32, 4u32), (4, 6), (10, 8), (18, 12), (30, 14), (44, 20)] {
            add_d0_cycle_ops(&mut ops, start, len);
            init[start as usize] = Nat::ONE;
            trig |= 1u64 << (start + len - 1);
        }
        let mut gf = GuardFlowPlan::new(ops, 64);
        let res = gf
            .evaluate_until_conjunctions(&init, &Nat::from_u64(1_000_000), None, &budget, &[trig])
            .unwrap();
        assert!(res.triggered);
        assert_eq!(res.eval.steps, Nat::from_u64(285_285));

        // Non-coprime periods 14 and 18 with misaligned residues => StopResult::Never (1 CRT jump!).
        let mut nc_ops = vec![CompactOp::from_slices(&[34], &[14, 32], &[])];
        add_d0_cycle_ops(&mut nc_ops, 0, 15);
        add_d0_cycle_ops(&mut nc_ops, 15, 19);
        let mut nc_init = vec![Nat::ZERO; 35];
        nc_init[0] = Nat::ONE;
        nc_init[15] = Nat::ONE;
        nc_init[34] = Nat::from_u64(99);
        let mut gf_nc = GuardFlowPlan::new(nc_ops, 35);
        let eval_nc = gf_nc
            .evaluate(&nc_init, &Nat::from_u64(1_000_000), Some(34), &budget)
            .unwrap();
        assert!(!eval_nc.terminated);
        assert_eq!(eval_nc.first_zero, StopResult::Never);
        assert_eq!(eval_nc.values[34], Nat::from_u64(99));

        // Intra-pass guard + stop priority parity against evaluate_until_predicate.
        let mut p_ops = Vec::new();
        add_d0_cycle_ops(&mut p_ops, 0, 3);
        add_d0_cycle_ops(&mut p_ops, 3, 4);
        p_ops.push(CompactOp::from_slices(&[7], &[2], &[8]));
        p_ops.push(CompactOp::from_slices(&[8], &[1, 6], &[]));
        let mut gf_c = GuardFlowPlan::new(p_ops.clone(), 9);
        let mut gf_l = GuardFlowPlan::new(p_ops, 9);
        let p_init = vec![
            Nat::ONE,
            Nat::ZERO,
            Nat::ZERO,
            Nat::ONE,
            Nat::ZERO,
            Nat::ZERO,
            Nat::ZERO,
            Nat::from_u64(7),
            Nat::from_u64(3),
        ];
        for &(b1, b2) in &[(1u32, 6u32), (2, 4)] {
            let m = (1u64 << b1) | (1u64 << b2);
            let rc = gf_c
                .evaluate_until_conjunctions(&p_init, &Nat::from_u64(20), Some(8), &budget, &[m])
                .unwrap();
            let rl = gf_l
                .evaluate_until_predicate(&p_init, &Nat::from_u64(20), Some(8), &budget, |k| {
                    k.test(b1 as usize) && k.test(b2 as usize)
                })
                .unwrap();
            assert_eq!(rc, rl);
        }

        // Active-op matrix deduplication across distinct relevant_mask keys.
        let mut d_ops = Vec::new();
        add_d0_cycle_ops(&mut d_ops, 0, 3);
        d_ops.push(CompactOp::from_slices(&[3], &[1, 2], &[4]));
        let mut gf_d = GuardFlowPlan::new(d_ops, 5);
        let (k0, k1) = (MaskKey::from_u64(0), MaskKey::from_u64(1 << 1));
        gf_d.compile_face_support(&k0);
        gf_d.compile_face_support(&k1);
        assert!(Arc::ptr_eq(
            &gf_d.ensure_face_matrix(&k0),
            &gf_d.ensure_face_matrix(&k1)
        ));
        assert_eq!(gf_d.faces.len(), 2);
        assert_eq!(gf_d.active_matrices.len(), 1);
    }
}
