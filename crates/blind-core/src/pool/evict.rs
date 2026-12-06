use blind_bigint::Nat;
use blind_codec::Limits;
use blind_ir::{ComponentPart, IrHash, RegionDecomposition, RegionIr};
use rustc_hash::FxHashMap;
use std::cmp::Reverse;
use std::collections::BinaryHeap;
use std::sync::Arc;

use crate::d0::power::PowerTouch;
use crate::d0::{
    GuardFlowPlan, LeafMatrix, LeafMatrixHash, LeafNode, MatrixHash, NatMatrix, SupportGraph,
    SupportHash,
};
use crate::hierarchy::summary::ChildSummary;
use crate::types::PoolStats;

use super::Pool;

#[derive(Clone, Debug)]
pub(super) enum CachedDecomp {
    Singleton,
    Multi(Arc<RegionDecomposition>),
}

#[derive(Clone, Debug)]
pub(super) struct CacheEntry<T> {
    pub(super) value: T,
    pub(super) bytes: usize,
    pub(super) last_used: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub(super) enum GuardKey {
    Leaf(LeafMatrixHash),
    Ir(IrHash),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub(super) enum EvictKey {
    Matrix(MatrixHash),
    Support(SupportHash),
    LeafMatrix(IrHash),
    GuardFlow(GuardKey),
    Summary(IrHash),
    Decomp(IrHash),
    Ir(IrHash),
    PowerPlan(MatrixHash),
    PowerProduct(u64),
}

/// Indexed LRU min-heap (`BinaryHeap<Reverse<(timestamp, EvictKey)>>`) with lazy staleness checks.
#[derive(Debug, Default)]
pub(super) struct EvictHeap {
    heap: BinaryHeap<Reverse<(u64, EvictKey)>>,
}

impl EvictHeap {
    #[inline]
    pub(super) fn push(&mut self, ts: u64, key: EvictKey) {
        self.heap.push(Reverse((ts, key)));
    }

    #[inline]
    pub(super) fn pop(&mut self) -> Option<(u64, EvictKey)> {
        self.heap.pop().map(|Reverse(item)| item)
    }

    #[inline]
    pub(super) fn len(&self) -> usize {
        self.heap.len()
    }

    pub(super) fn rebuild(&mut self, items: Vec<Reverse<(u64, EvictKey)>>) {
        self.heap = BinaryHeap::from(items);
    }
}

impl Pool {
    #[inline]
    pub(super) fn live_cache_entries(&self) -> usize {
        self.ir_cache.len()
            + self.decomp_cache.len()
            + self.matrix_cache.len()
            + self.support_cache.len()
            + self.leaf_matrices.len()
            + self.guard_flows.len()
            + self.child_summaries.len()
            + self.power_cache.plans.len()
            + self.power_cache.products.len()
    }

    #[inline]
    pub(super) fn record_touch(&mut self, ts: u64, key: EvictKey) {
        self.evict_heap.push(ts, key);
        if self.evict_heap.len() > self.live_cache_entries() * 2 + 64 {
            self.rebuild_evict_heap();
        }
    }

    pub fn insert_loaded_ir(&mut self, ir: Arc<RegionIr>) {
        let (h, b) = (ir.ir_hash, ir.approx_bytes());
        if let Some(ts) = insert_cold(
            &mut self.ir_cache,
            h,
            ir,
            b,
            &mut self.clock,
            &mut self.tracked_bytes,
        ) {
            self.record_touch(ts, EvictKey::Ir(h));
            self.stats.disk_loads += 1;
        }
    }

    pub fn insert_loaded_d0_link(
        &mut self,
        ir_hash: IrHash,
        mat_hash: MatrixHash,
        sup_hash: SupportHash,
    ) {
        if self
            .d0_ir_to_pair
            .insert(ir_hash, (mat_hash, sup_hash))
            .is_none()
        {
            self.stats.disk_loads += 1;
        }
    }

    /// Insert a persisted `(pid, limits) -> ir_hash` mapping loaded from disk without dirtying.
    pub fn insert_loaded_pid_index(&mut self, pid: Nat, limits: Limits, ir_hash: IrHash) {
        if self.pid_index.insert((pid, limits), ir_hash).is_none() {
            self.stats.disk_loads += 1;
        }
    }

    pub fn insert_loaded_matrix(&mut self, mat: NatMatrix) {
        let (h, b) = (mat.hash, mat.approx_bytes());
        if let Some(ts) = insert_cold(
            &mut self.matrix_cache,
            h,
            Arc::new(mat),
            b,
            &mut self.clock,
            &mut self.tracked_bytes,
        ) {
            self.record_touch(ts, EvictKey::Matrix(h));
            self.stats.disk_loads += 1;
        }
    }

    pub fn insert_loaded_support(&mut self, graph: SupportGraph) {
        let (h, b) = (graph.matrix.hash, graph.approx_bytes());
        if let Some(ts) = insert_cold(
            &mut self.support_cache,
            h,
            graph,
            b,
            &mut self.clock,
            &mut self.tracked_bytes,
        ) {
            self.record_touch(ts, EvictKey::Support(h));
            self.stats.disk_loads += 1;
        }
    }

    pub fn insert_loaded_summary(&mut self, ir_hash: IrHash, summary: ChildSummary) {
        let b = summary.approx_bytes();
        if let Some(ts) = insert_cold(
            &mut self.child_summaries,
            ir_hash,
            summary,
            b,
            &mut self.clock,
            &mut self.tracked_bytes,
        ) {
            self.record_touch(ts, EvictKey::Summary(ir_hash));
            self.stats.disk_loads += 1;
        }
    }

    /// Insert a persisted reverse `(kind, hash) -> min_pid` mapping loaded from disk
    /// without marking it dirty.
    pub fn insert_loaded_reverse_pid(&mut self, kind: u8, hash: [u8; 16], min_pid: Nat) {
        let changed = match kind {
            1 => update_min_pid(&mut self.reverse_matrix_pids, MatrixHash(hash), &min_pid),
            2 => update_min_pid(&mut self.reverse_leaf_pids, LeafMatrixHash(hash), &min_pid),
            _ => false,
        };
        if changed {
            self.stats.disk_loads += 1;
        }
    }

    pub(super) fn record_power_touches(&mut self, touches: &[PowerTouch]) {
        for &touch in touches {
            match touch {
                PowerTouch::Plan(mh, ts) => self.record_touch(ts, EvictKey::PowerPlan(mh)),
                PowerTouch::Product(id, ts) => self.record_touch(ts, EvictKey::PowerProduct(id)),
            }
        }
    }

    pub(super) fn rebuild_evict_heap(&mut self) {
        let mut items = Vec::with_capacity(
            self.ir_cache.len()
                + self.decomp_cache.len()
                + self.matrix_cache.len()
                + self.support_cache.len()
                + self.leaf_matrices.len()
                + self.guard_flows.len()
                + self.child_summaries.len()
                + self.power_cache.plans.len()
                + self.power_cache.products.len(),
        );
        macro_rules! push_all {
            ($map:expr, $ctor:path) => {
                for (&k, e) in &$map {
                    items.push(Reverse((e.last_used, $ctor(k))));
                }
            };
        }
        push_all!(self.guard_flows, EvictKey::GuardFlow);
        push_all!(self.leaf_matrices, EvictKey::LeafMatrix);
        push_all!(self.support_cache, EvictKey::Support);
        push_all!(self.matrix_cache, EvictKey::Matrix);
        push_all!(self.child_summaries, EvictKey::Summary);
        push_all!(self.decomp_cache, EvictKey::Decomp);
        push_all!(self.ir_cache, EvictKey::Ir);
        push_all!(self.power_cache.plans, EvictKey::PowerPlan);
        for (&id, key) in &self.power_cache.product_ids {
            if let Some(pe) = self.power_cache.products.get(key) {
                items.push(Reverse((pe.last_used, EvictKey::PowerProduct(id))));
            }
        }
        self.evict_heap.rebuild(items);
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
        let mut rebuilt = false;
        while self.tracked_bytes > self.config.max_ram_bytes {
            let Some((ts, victim)) = self.evict_heap.pop() else {
                if !rebuilt {
                    rebuilt = true;
                    self.rebuild_evict_heap();
                    continue;
                }
                break;
            };
            let removed_bytes = match victim {
                EvictKey::Matrix(h) => {
                    if self.matrix_cache.get(&h).is_none_or(|e| e.last_used != ts) {
                        continue;
                    }
                    self.dirty_matrices.remove(&h);
                    self.matrix_cache.remove(&h).map_or(0, |e| e.bytes)
                }
                EvictKey::Support(h) => {
                    if self.support_cache.get(&h).is_none_or(|e| e.last_used != ts) {
                        continue;
                    }
                    self.dirty_supports.remove(&h);
                    self.support_cache.remove(&h).map_or(0, |e| e.bytes)
                }
                EvictKey::LeafMatrix(h) => {
                    if self.leaf_matrices.get(&h).is_none_or(|e| e.last_used != ts) {
                        continue;
                    }
                    self.leaf_matrices.remove(&h).map_or(0, |e| e.bytes)
                }
                EvictKey::GuardFlow(h) => {
                    if self.guard_flows.get(&h).is_none_or(|e| e.last_used != ts) {
                        continue;
                    }
                    self.guard_flows.remove(&h).map_or(0, |e| e.bytes)
                }
                EvictKey::Summary(h) => {
                    if self
                        .child_summaries
                        .get(&h)
                        .is_none_or(|e| e.last_used != ts)
                    {
                        continue;
                    }
                    self.dirty_summaries.remove(&h);
                    self.child_summaries.remove(&h).map_or(0, |e| e.bytes)
                }
                EvictKey::Decomp(h) => {
                    if self.decomp_cache.get(&h).is_none_or(|e| e.last_used != ts) {
                        continue;
                    }
                    self.decomp_cache.remove(&h).map_or(0, |e| e.bytes)
                }
                EvictKey::Ir(h) => {
                    if self.ir_cache.get(&h).is_none_or(|e| e.last_used != ts) {
                        continue;
                    }
                    self.pid_index.retain(|_, v| *v != h);
                    self.dirty_pid_index
                        .retain(|k| self.pid_index.contains_key(k));
                    self.dirty_irs.remove(&h);
                    self.ir_cache.remove(&h).map_or(0, |e| e.bytes)
                }
                EvictKey::PowerPlan(h) => {
                    if self
                        .power_cache
                        .plans
                        .get(&h)
                        .is_none_or(|e| e.last_used != ts)
                    {
                        continue;
                    }
                    self.power_cache.remove_plan(&h)
                }
                EvictKey::PowerProduct(id) => {
                    let is_live = self
                        .power_cache
                        .product_ids
                        .get(&id)
                        .and_then(|k| self.power_cache.products.get(k))
                        .is_some_and(|e| e.last_used == ts);
                    if !is_live {
                        continue;
                    }
                    self.power_cache.remove_product_by_id(id)
                }
            };
            self.tracked_bytes = self.tracked_bytes.saturating_sub(removed_bytes);
            self.stats.evictions += 1;
        }
    }
}

pub(super) fn insert_cold<K: Eq + core::hash::Hash, V>(
    map: &mut FxHashMap<K, CacheEntry<V>>,
    key: K,
    value: V,
    bytes: usize,
    clock: &mut u64,
    tracked_bytes: &mut usize,
) -> Option<u64> {
    if map.contains_key(&key) {
        return None;
    }
    *clock = clock.wrapping_add(1);
    let ts = *clock;
    *tracked_bytes += bytes;
    map.insert(
        key,
        CacheEntry {
            value,
            bytes,
            last_used: ts,
        },
    );
    Some(ts)
}

pub(super) fn update_min_pid<K: Eq + core::hash::Hash>(
    map: &mut FxHashMap<K, Nat>,
    key: K,
    pid: &Nat,
) -> bool {
    match map.get_mut(&key) {
        Some(existing) if pid < existing => {
            *existing = pid.clone();
            true
        }
        Some(_) => false,
        None => {
            map.insert(key, pid.clone());
            true
        }
    }
}

pub(super) fn get_or_insert_guard<'a, K: Eq + core::hash::Hash>(
    map: &'a mut FxHashMap<K, CacheEntry<GuardFlowPlan>>,
    key: K,
    (ops, width, now): (&[blind_ir::CompactOp], usize, u64),
    (tracked_bytes, stats): (&mut usize, &mut PoolStats),
) -> &'a mut CacheEntry<GuardFlowPlan> {
    if map.contains_key(&key) {
        stats.guard_face_hits += 1;
        return map.get_mut(&key).unwrap();
    }
    stats.guard_face_misses += 1;
    let gf = GuardFlowPlan::new(ops.to_vec(), width);
    let bytes = gf.approx_bytes();
    *tracked_bytes += bytes;
    map.entry(key).or_insert(CacheEntry {
        value: gf,
        bytes,
        last_used: now,
    })
}

pub(super) fn leaf_matrix_approx_bytes(lm: &LeafMatrix) -> usize {
    let mut total =
        core::mem::size_of::<LeafMatrix>() + lm.nodes.capacity() * core::mem::size_of::<LeafNode>();
    for node in &lm.nodes {
        if let LeafNode::Leaf { mat, .. } = node {
            total += mat.approx_bytes();
        }
    }
    total
}

pub(super) fn decomp_approx_bytes(d: &RegionDecomposition) -> usize {
    let mut total = core::mem::size_of::<RegionDecomposition>()
        + d.parts.capacity() * core::mem::size_of::<ComponentPart>()
        + (d.untouched_vars.capacity() + d.write_only_sinks.capacity()) * 4;
    for part in &d.parts {
        total += (part.local_to_parent.capacity() + part.additive_local_sinks.capacity()) * 4
            + part.region.approx_bytes();
    }
    total
}
