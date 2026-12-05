use blind_bigint::Nat;
use blind_codec::decode;
pub use blind_codec::Limits;
use blind_ir::{
    decompose_region, lower_tree, CompactOp, ComponentPart, IrHash, RegionDecomposition, RegionIr,
};
use rustc_hash::{FxHashMap, FxHashSet};
use std::sync::Arc;

use crate::d0::{
    GuardFlowPlan, MaskKey, MatrixHash, NatMatrix, SupportGraph, SupportHash, SupportMatrix,
};
use crate::hierarchy::eval_region_with_pool;
use crate::hierarchy::summary::{build_child_summary, ChildSummary};
use crate::types::{EvalError, EvalResult, PoolConfig, PoolStats, StopResult};

#[derive(Clone, Debug)]
enum CachedDecomp {
    Singleton,
    Multi(Arc<RegionDecomposition>),
}

#[derive(Clone, Debug)]
struct CacheEntry<T> {
    value: T,
    bytes: usize,
    last_used: u64,
}

/// Content-addressed interning & LRU memory-governed execution Pool.
pub struct Pool {
    config: PoolConfig,
    clock: u64,
    tracked_bytes: usize,
    stats: PoolStats,
    pid_index: FxHashMap<(Nat, Limits), IrHash>,
    ir_cache: FxHashMap<IrHash, CacheEntry<Arc<RegionIr>>>,
    decomp_cache: FxHashMap<IrHash, CacheEntry<CachedDecomp>>,
    matrix_cache: FxHashMap<MatrixHash, CacheEntry<Arc<NatMatrix>>>,
    support_cache: FxHashMap<SupportHash, CacheEntry<SupportGraph>>,
    guard_flows: FxHashMap<IrHash, CacheEntry<GuardFlowPlan>>,
    child_summaries: FxHashMap<IrHash, CacheEntry<ChildSummary>>,
    d0_ir_to_pair: FxHashMap<IrHash, (MatrixHash, SupportHash)>,
    dirty_irs: FxHashSet<IrHash>,
    dirty_matrices: FxHashSet<MatrixHash>,
    dirty_supports: FxHashSet<SupportHash>,
    dirty_summaries: FxHashSet<IrHash>,
    dirty_d0_links: FxHashSet<IrHash>,
    dirty_pid_index: FxHashSet<(Nat, Limits)>,
}

impl Default for Pool {
    fn default() -> Self {
        Self::new(PoolConfig::default())
    }
}

impl Pool {
    #[must_use]
    pub fn new(config: PoolConfig) -> Self {
        let stats = PoolStats {
            max_ram_bytes: config.max_ram_bytes,
            ..PoolStats::default()
        };
        Self {
            config,
            clock: 0,
            tracked_bytes: 0,
            stats,
            pid_index: FxHashMap::default(),
            ir_cache: FxHashMap::default(),
            decomp_cache: FxHashMap::default(),
            matrix_cache: FxHashMap::default(),
            support_cache: FxHashMap::default(),
            guard_flows: FxHashMap::default(),
            child_summaries: FxHashMap::default(),
            d0_ir_to_pair: FxHashMap::default(),
            dirty_irs: FxHashSet::default(),
            dirty_matrices: FxHashSet::default(),
            dirty_supports: FxHashSet::default(),
            dirty_summaries: FxHashSet::default(),
            dirty_d0_links: FxHashSet::default(),
            dirty_pid_index: FxHashSet::default(),
        }
    }

    #[must_use]
    pub const fn config(&self) -> PoolConfig {
        self.config
    }

    #[must_use]
    pub fn stats(&self) -> PoolStats {
        let mut s = self.stats;
        s.tracked_bytes = self.tracked_bytes;
        s.max_ram_bytes = self.config.max_ram_bytes;
        s.ir_entries = self.ir_cache.len();
        s.matrix_entries = self.matrix_cache.len();
        s.support_entries = self.support_cache.len();
        s.guard_face_entries = self.guard_flows.values().map(|e| e.value.faces.len()).sum();
        s.summary_entries = self.child_summaries.len();
        s
    }

    #[inline]
    fn tick(&mut self) -> u64 {
        self.clock = self.clock.wrapping_add(1);
        self.clock
    }

    /// Analyze (cook) a PID under `Limits`, sharing `RegionIr` across sublanguages via `IrHash`.
    pub fn analyze(
        &mut self,
        pid: &Nat,
        limits: &Limits,
        max_instructions: Option<usize>,
    ) -> Result<Arc<RegionIr>, EvalError> {
        let key = (pid.clone(), *limits);
        if let Some(hash) = self.pid_index.get(&key).copied() {
            let now = self.tick();
            if let Some(entry) = self.ir_cache.get_mut(&hash) {
                entry.last_used = now;
                self.stats.ir_hits += 1;
                return Ok(Arc::clone(&entry.value));
            }
        }
        self.stats.ir_misses += 1;
        let nodes = decode(pid, limits, max_instructions)?;
        let ir = lower_tree(&nodes)?;
        self.intern_ir(ir.clone());
        self.pid_index.insert(key.clone(), ir.ir_hash);
        self.dirty_pid_index.insert(key);
        self.enforce_budget();
        Ok(ir)
    }

    pub fn intern_ir(&mut self, ir: Arc<RegionIr>) -> IrHash {
        let hash = ir.ir_hash;
        let now = self.tick();
        if let Some(entry) = self.ir_cache.get_mut(&hash) {
            entry.last_used = now;
            return hash;
        }
        let bytes = ir.approx_bytes();
        self.tracked_bytes += bytes;
        self.ir_cache.insert(
            hash,
            CacheEntry {
                value: ir,
                bytes,
                last_used: now,
            },
        );
        self.dirty_irs.insert(hash);
        hash
    }

    pub fn intern_matrix_and_support(
        &mut self,
        mat: NatMatrix,
    ) -> (MatrixHash, SupportHash, Arc<NatMatrix>) {
        let mhash = mat.hash;
        let now = self.tick();
        let mat_arc = if let Some(entry) = self.matrix_cache.get_mut(&mhash) {
            entry.last_used = now;
            self.stats.matrix_hits += 1;
            Arc::clone(&entry.value)
        } else {
            self.stats.matrix_misses += 1;
            let bytes = mat.approx_bytes();
            let arc = Arc::new(mat);
            self.tracked_bytes += bytes;
            self.matrix_cache.insert(
                mhash,
                CacheEntry {
                    value: Arc::clone(&arc),
                    bytes,
                    last_used: now,
                },
            );
            self.dirty_matrices.insert(mhash);
            arc
        };

        let smat = SupportMatrix::from_nat_matrix(&mat_arc);
        let shash = smat.hash;
        if let Some(entry) = self.support_cache.get_mut(&shash) {
            entry.last_used = now;
            self.stats.support_hits += 1;
        } else {
            self.stats.support_misses += 1;
            let sgraph = SupportGraph::new(smat);
            let bytes = sgraph.approx_bytes();
            self.tracked_bytes += bytes;
            self.support_cache.insert(
                shash,
                CacheEntry {
                    value: sgraph,
                    bytes,
                    last_used: now,
                },
            );
            self.dirty_supports.insert(shash);
        }

        (mhash, shash, mat_arc)
    }

    pub fn insert_loaded_ir(&mut self, ir: Arc<RegionIr>) {
        let hash = ir.ir_hash;
        if self.ir_cache.contains_key(&hash) {
            return;
        }
        let bytes = ir.approx_bytes();
        let now = self.tick();
        self.tracked_bytes += bytes;
        self.ir_cache.insert(
            hash,
            CacheEntry {
                value: ir,
                bytes,
                last_used: now,
            },
        );
        self.stats.disk_loads += 1;
    }

    pub fn insert_loaded_d0_link(
        &mut self,
        ir_hash: IrHash,
        mat_hash: MatrixHash,
        sup_hash: SupportHash,
    ) {
        if self.d0_ir_to_pair.contains_key(&ir_hash) {
            return;
        }
        self.d0_ir_to_pair.insert(ir_hash, (mat_hash, sup_hash));
        self.stats.disk_loads += 1;
    }

    /// Insert a persisted `(pid, limits) -> ir_hash` mapping loaded from disk
    /// without marking it dirty or mutating `tracked_bytes`.
    pub fn insert_loaded_pid_index(&mut self, pid: Nat, limits: Limits, ir_hash: IrHash) {
        let key = (pid, limits);
        if self.pid_index.contains_key(&key) {
            return;
        }
        self.pid_index.insert(key, ir_hash);
        self.stats.disk_loads += 1;
    }

    pub fn insert_loaded_matrix(&mut self, mat: NatMatrix) {
        let mhash = mat.hash;
        if self.matrix_cache.contains_key(&mhash) {
            return;
        }
        let bytes = mat.approx_bytes();
        let now = self.tick();
        self.tracked_bytes += bytes;
        self.matrix_cache.insert(
            mhash,
            CacheEntry {
                value: Arc::new(mat),
                bytes,
                last_used: now,
            },
        );
        self.stats.disk_loads += 1;
    }

    pub fn insert_loaded_support(&mut self, graph: SupportGraph) {
        let shash = graph.matrix.hash;
        if self.support_cache.contains_key(&shash) {
            return;
        }
        let bytes = graph.approx_bytes();
        let now = self.tick();
        self.tracked_bytes += bytes;
        self.support_cache.insert(
            shash,
            CacheEntry {
                value: graph,
                bytes,
                last_used: now,
            },
        );
        self.stats.disk_loads += 1;
    }

    pub fn insert_loaded_summary(&mut self, ir_hash: IrHash, summary: ChildSummary) {
        if self.child_summaries.contains_key(&ir_hash) {
            return;
        }
        let bytes = summary.approx_bytes();
        let now = self.tick();
        self.tracked_bytes += bytes;
        self.child_summaries.insert(
            ir_hash,
            CacheEntry {
                value: summary,
                bytes,
                last_used: now,
            },
        );
        self.stats.disk_loads += 1;
    }

    pub fn get_ir(&self, hash: &IrHash) -> Option<&Arc<RegionIr>> {
        self.ir_cache.get(hash).map(|e| &e.value)
    }

    pub fn get_matrix(&self, hash: &MatrixHash) -> Option<&Arc<NatMatrix>> {
        self.matrix_cache.get(hash).map(|e| &e.value)
    }

    /// Return `Some(decomp)` for multi-component/sink regions, or `None` for singletons
    /// without cloning `RegionIr` into `decomp_cache`.
    pub fn get_or_decompose(&mut self, region: &RegionIr) -> Option<Arc<RegionDecomposition>> {
        let hash = region.ir_hash;
        let now = self.tick();
        if let Some(entry) = self.decomp_cache.get_mut(&hash) {
            entry.last_used = now;
            return match &entry.value {
                CachedDecomp::Singleton => None,
                CachedDecomp::Multi(d) => Some(Arc::clone(d)),
            };
        }
        let decomp = decompose_region(region);
        if decomp.parts.len() <= 1 && decomp.write_only_sinks.is_empty() {
            self.tracked_bytes += 1;
            self.decomp_cache.insert(
                hash,
                CacheEntry {
                    value: CachedDecomp::Singleton,
                    bytes: 1,
                    last_used: now,
                },
            );
            self.enforce_budget();
            return None;
        }
        let decomp = Arc::new(decomp);
        let bytes = decomp_approx_bytes(&decomp);
        self.tracked_bytes += bytes;
        self.decomp_cache.insert(
            hash,
            CacheEntry {
                value: CachedDecomp::Multi(Arc::clone(&decomp)),
                bytes,
                last_used: now,
            },
        );
        self.enforce_budget();
        Some(decomp)
    }

    pub fn get_support(&self, hash: &SupportHash) -> Option<&SupportGraph> {
        self.support_cache.get(hash).map(|e| &e.value)
    }

    pub fn get_summary(&self, hash: &IrHash) -> Option<&ChildSummary> {
        self.child_summaries.get(hash).map(|e| &e.value)
    }

    pub fn get_d0_link(&self, hash: &IrHash) -> Option<&(MatrixHash, SupportHash)> {
        self.d0_ir_to_pair.get(hash)
    }

    #[must_use]
    pub const fn pid_index(&self) -> &FxHashMap<(Nat, Limits), IrHash> {
        &self.pid_index
    }

    pub fn ir_entries(&self) -> impl Iterator<Item = (&IrHash, &Arc<RegionIr>)> {
        self.ir_cache.iter().map(|(h, e)| (h, &e.value))
    }

    pub fn matrix_entries(&self) -> impl Iterator<Item = (&MatrixHash, &Arc<NatMatrix>)> {
        self.matrix_cache.iter().map(|(h, e)| (h, &e.value))
    }

    pub fn support_entries(&self) -> impl Iterator<Item = (&SupportHash, &SupportGraph)> {
        self.support_cache.iter().map(|(h, e)| (h, &e.value))
    }

    pub fn summary_entries(&self) -> impl Iterator<Item = (&IrHash, &ChildSummary)> {
        self.child_summaries.iter().map(|(h, e)| (h, &e.value))
    }

    pub fn d0_links(&self) -> impl Iterator<Item = (&IrHash, &(MatrixHash, SupportHash))> {
        self.d0_ir_to_pair.iter()
    }

    pub fn pid_index_entries(&self) -> impl Iterator<Item = (&(Nat, Limits), &IrHash)> {
        self.pid_index.iter()
    }

    pub fn dirty_ir_hashes(&self) -> impl Iterator<Item = &IrHash> {
        self.dirty_irs.iter()
    }

    pub fn dirty_matrix_hashes(&self) -> impl Iterator<Item = &MatrixHash> {
        self.dirty_matrices.iter()
    }

    pub fn dirty_support_hashes(&self) -> impl Iterator<Item = &SupportHash> {
        self.dirty_supports.iter()
    }

    pub fn dirty_summary_hashes(&self) -> impl Iterator<Item = &IrHash> {
        self.dirty_summaries.iter()
    }

    pub fn dirty_d0_link_hashes(&self) -> impl Iterator<Item = &IrHash> {
        self.dirty_d0_links.iter()
    }

    pub fn dirty_pid_index_entries(&self) -> impl Iterator<Item = (&(Nat, Limits), &IrHash)> {
        self.dirty_pid_index
            .iter()
            .filter_map(|key| self.pid_index.get(key).map(|hash| (key, hash)))
    }

    #[must_use]
    pub fn has_dirty(&self) -> bool {
        !(self.dirty_irs.is_empty()
            && self.dirty_matrices.is_empty()
            && self.dirty_supports.is_empty()
            && self.dirty_summaries.is_empty()
            && self.dirty_d0_links.is_empty()
            && self.dirty_pid_index.is_empty())
    }

    pub fn clear_dirty(&mut self) {
        self.dirty_irs.clear();
        self.dirty_matrices.clear();
        self.dirty_supports.clear();
        self.dirty_summaries.clear();
        self.dirty_d0_links.clear();
        self.dirty_pid_index.clear();
    }

    pub fn note_disk_save(&mut self, count: u64) {
        self.stats.disk_saves += count;
    }

    /// Ensure a `ChildSummary` is cached for `region` without cloning it on hits.
    pub fn warm_child_summary(&mut self, region: &RegionIr) {
        let ir_hash = region.ir_hash;
        let now = self.tick();
        if let Some(entry) = self.child_summaries.get_mut(&ir_hash) {
            entry.last_used = now;
            self.stats.summary_hits += 1;
            return;
        }
        let _ = self.build_and_insert_child_summary(region, now);
    }

    pub fn get_or_build_child_summary(&mut self, region: &RegionIr) -> ChildSummary {
        let ir_hash = region.ir_hash;
        let now = self.tick();
        if let Some(entry) = self.child_summaries.get_mut(&ir_hash) {
            entry.last_used = now;
            self.stats.summary_hits += 1;
            return entry.value.clone();
        }
        self.build_and_insert_child_summary(region, now)
    }

    fn build_and_insert_child_summary(&mut self, region: &RegionIr, now: u64) -> ChildSummary {
        let ir_hash = region.ir_hash;
        self.stats.summary_misses += 1;

        // Need to split borrow cleanly using a temporary collection or building matrix outside.
        let mut built_mat: Option<NatMatrix> = None;
        let summary = build_child_summary(region, |m| {
            let mhash = m.hash;
            let smat = SupportMatrix::from_nat_matrix(&m);
            let shash = smat.hash;
            let arc = Arc::new(m.clone());
            built_mat = Some(m);
            (mhash, shash, arc)
        });
        if let Some(mat) = built_mat {
            self.intern_matrix_and_support(mat);
        }
        let bytes = summary.approx_bytes();
        self.tracked_bytes += bytes;
        self.child_summaries.insert(
            ir_hash,
            CacheEntry {
                value: summary.clone(),
                bytes,
                last_used: now,
            },
        );
        self.dirty_summaries.insert(ir_hash);
        self.enforce_budget();
        summary
    }

    pub fn eval_pure_d0_cached(
        &mut self,
        ir_hash: IrHash,
        ops: &[CompactOp],
        width: usize,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
    ) -> Result<EvalResult, EvalError> {
        let (mhash, shash) = if let Some(&pair) = self.d0_ir_to_pair.get(&ir_hash) {
            pair
        } else {
            let mat = NatMatrix::from_d0_ops(ops, width);
            let (mh, sh, _) = self.intern_matrix_and_support(mat);
            self.d0_ir_to_pair.insert(ir_hash, (mh, sh));
            self.dirty_d0_links.insert(ir_hash);
            (mh, sh)
        };

        let budget = self.config.bit_budget;

        if let Some(sv) = stop_variable {
            if !self.matrix_cache.contains_key(&mhash) || !self.support_cache.contains_key(&shash) {
                let mat = NatMatrix::from_d0_ops(ops, width);
                self.intern_matrix_and_support(mat);
            } else {
                let now = self.tick();
                if let Some(me) = self.matrix_cache.get_mut(&mhash) {
                    me.last_used = now;
                    self.stats.matrix_hits += 1;
                }
                if let Some(se) = self.support_cache.get_mut(&shash) {
                    se.last_used = now;
                    self.stats.support_hits += 1;
                }
            }
            let mat = Arc::clone(&self.matrix_cache[&mhash].value);
            let start_mask = MaskKey::from_state(initial);
            let sentry = self.support_cache.get_mut(&shash).unwrap();
            let old_bytes = sentry.bytes;
            let stop_res = sentry.value.first_zero(&start_mask, sv);
            let new_bytes = sentry.value.approx_bytes();
            sentry.bytes = new_bytes;
            if new_bytes != old_bytes {
                self.dirty_supports.insert(shash);
            }
            self.tracked_bytes = self.tracked_bytes.saturating_sub(old_bytes) + new_bytes;
            self.enforce_budget();

            match stop_res {
                StopResult::Found(t) if &t <= steps => {
                    let values = mat.apply_power(initial, &t, &budget)?;
                    return Ok(EvalResult {
                        values,
                        steps: t.clone(),
                        first_zero: StopResult::Found(t),
                        terminated: true,
                    });
                }
                known => {
                    let values = mat.apply_power(initial, steps, &budget)?;
                    return Ok(EvalResult {
                        values,
                        steps: steps.clone(),
                        first_zero: known,
                        terminated: false,
                    });
                }
            }
        }

        let now = self.tick();
        let mat = if let Some(me) = self.matrix_cache.get_mut(&mhash) {
            me.last_used = now;
            self.stats.matrix_hits += 1;
            Arc::clone(&me.value)
        } else {
            let mat = NatMatrix::from_d0_ops(ops, width);
            self.intern_matrix_and_support(mat).2
        };

        let values = mat.apply_power(initial, steps, &budget)?;
        Ok(EvalResult {
            values,
            steps: steps.clone(),
            first_zero: StopResult::Never,
            terminated: false,
        })
    }

    pub fn eval_guard_flow(
        &mut self,
        ir_hash: IrHash,
        ops: &[CompactOp],
        width: usize,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
    ) -> Result<EvalResult, EvalError> {
        let now = self.tick();
        if !self.guard_flows.contains_key(&ir_hash) {
            self.stats.guard_face_misses += 1;
            let gf = GuardFlowPlan::new(ops.to_vec(), width);
            let bytes = gf.approx_bytes();
            self.tracked_bytes += bytes;
            self.guard_flows.insert(
                ir_hash,
                CacheEntry {
                    value: gf,
                    bytes,
                    last_used: now,
                },
            );
        } else {
            self.stats.guard_face_hits += 1;
        }
        let budget = self.config.bit_budget;
        let entry = self.guard_flows.get_mut(&ir_hash).unwrap();
        entry.last_used = now;
        let old_bytes = entry.bytes;
        let res = entry
            .value
            .evaluate(initial, steps, stop_variable, &budget)?;
        let new_bytes = entry.value.approx_bytes();
        entry.bytes = new_bytes;
        self.tracked_bytes = self.tracked_bytes.saturating_sub(old_bytes) + new_bytes;
        self.enforce_budget();
        Ok(res)
    }

    /// Evaluate a `RegionIr` directly.
    pub fn evaluate(
        &mut self,
        region: &RegionIr,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
    ) -> Result<EvalResult, EvalError> {
        eval_region_with_pool(self, region, initial, steps, stop_variable)
    }

    /// Evict cold LRU entries until `tracked_bytes <= config.max_ram_bytes`.
    #[inline]
    pub fn enforce_budget(&mut self) {
        if self.tracked_bytes <= self.config.max_ram_bytes {
            return;
        }
        self.enforce_budget_slow();
    }

    fn enforce_budget_slow(&mut self) {
        while self.tracked_bytes > self.config.max_ram_bytes {
            // Find globally oldest entry across caches.
            #[derive(Clone, Copy)]
            enum Victim {
                Matrix(MatrixHash),
                Support(SupportHash),
                GuardFlow(IrHash),
                Summary(IrHash),
                Decomp(IrHash),
                Ir(IrHash),
            }

            let mut best: Option<(u64, Victim)> = None;
            for (&h, e) in &self.guard_flows {
                if best.is_none_or(|(t, _)| e.last_used < t) {
                    best = Some((e.last_used, Victim::GuardFlow(h)));
                }
            }
            for (&h, e) in &self.support_cache {
                if best.is_none_or(|(t, _)| e.last_used < t) {
                    best = Some((e.last_used, Victim::Support(h)));
                }
            }
            for (&h, e) in &self.matrix_cache {
                if best.is_none_or(|(t, _)| e.last_used < t) {
                    best = Some((e.last_used, Victim::Matrix(h)));
                }
            }
            for (&h, e) in &self.child_summaries {
                if best.is_none_or(|(t, _)| e.last_used < t) {
                    best = Some((e.last_used, Victim::Summary(h)));
                }
            }
            for (&h, e) in &self.decomp_cache {
                if best.is_none_or(|(t, _)| e.last_used < t) {
                    best = Some((e.last_used, Victim::Decomp(h)));
                }
            }
            for (&h, e) in &self.ir_cache {
                if best.is_none_or(|(t, _)| e.last_used < t) {
                    best = Some((e.last_used, Victim::Ir(h)));
                }
            }

            let Some((_, victim)) = best else {
                break;
            };
            let removed_bytes = match victim {
                Victim::Matrix(h) => {
                    self.dirty_matrices.remove(&h);
                    self.matrix_cache.remove(&h).map_or(0, |e| e.bytes)
                }
                Victim::Support(h) => {
                    self.dirty_supports.remove(&h);
                    self.support_cache.remove(&h).map_or(0, |e| e.bytes)
                }
                Victim::GuardFlow(h) => self.guard_flows.remove(&h).map_or(0, |e| e.bytes),
                Victim::Summary(h) => {
                    self.dirty_summaries.remove(&h);
                    self.child_summaries.remove(&h).map_or(0, |e| e.bytes)
                }
                Victim::Decomp(h) => self.decomp_cache.remove(&h).map_or(0, |e| e.bytes),
                Victim::Ir(h) => {
                    self.pid_index.retain(|_, v| *v != h);
                    self.dirty_pid_index
                        .retain(|k| self.pid_index.contains_key(k));
                    self.dirty_irs.remove(&h);
                    self.ir_cache.remove(&h).map_or(0, |e| e.bytes)
                }
            };
            self.tracked_bytes = self.tracked_bytes.saturating_sub(removed_bytes);
            self.stats.evictions += 1;
        }
    }
}

fn decomp_approx_bytes(d: &RegionDecomposition) -> usize {
    let mut total = core::mem::size_of::<RegionDecomposition>()
        + d.parts.capacity() * core::mem::size_of::<ComponentPart>()
        + (d.untouched_vars.capacity() + d.write_only_sinks.capacity()) * 4;
    for part in &d.parts {
        total += (part.local_to_parent.capacity() + part.additive_local_sinks.capacity()) * 4
            + part.region.approx_bytes();
    }
    total
}

#[cfg(test)]
mod tests {
    use super::*;
    use blind_codec::Limits;

    #[test]
    fn decomp_cache_reuses_and_evicts_under_budget() {
        use blind_ir::region_from_flat_ops;
        let mut pool = Pool::new(PoolConfig {
            max_ram_bytes: 2048,
            ..PoolConfig::default()
        });
        // Singleton region returns None without duplicating RegionIr in decomp_cache.
        let ir = pool
            .analyze(&Nat::from_u64(1771), &Limits::l0(), None)
            .unwrap();
        assert!(pool.get_or_decompose(&ir).is_none());
        assert!(pool.get_or_decompose(&ir).is_none());

        // Multi-component region caches and shares Arc<RegionDecomposition>.
        let multi = region_from_flat_ops(
            vec![
                CompactOp::from_slices(&[0], &[], &[1]),
                CompactOp::from_slices(&[2], &[], &[3]),
            ],
            4,
        );
        let d1 = pool.get_or_decompose(&multi).unwrap();
        let d2 = pool.get_or_decompose(&multi).unwrap();
        assert!(Arc::ptr_eq(&d1, &d2));
        for p in 1u64..=60 {
            let ir_p = pool
                .analyze(&Nat::from_u64(p), &Limits::l0(), None)
                .unwrap();
            let _ = pool.get_or_decompose(&ir_p);
        }
        assert!(pool.stats().evictions > 0);
        assert!(pool.stats().tracked_bytes <= 2048 + 1024);
    }
}
