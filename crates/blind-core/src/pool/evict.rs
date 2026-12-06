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
use crate::hierarchy::stop::DateSlice;
use crate::hierarchy::summary::ChildSummary;
use crate::types::PoolStats;
use smallvec::SmallVec;

/// Periodic / pre-periodic zero-mask orbit of a child variable.
#[derive(Clone, Debug)]
pub struct ChildOrbit {
    pub prefix: usize,
    pub zeros: Vec<bool>,
}

impl ChildOrbit {
    #[must_use]
    pub fn period(&self) -> usize {
        self.zeros.len() - self.prefix
    }

    #[must_use]
    pub fn empty(&self, tick: &Nat) -> bool {
        let idx = if let Some(tu) = tick.to_u64().map(|t| t as usize) {
            if tu < self.prefix {
                tu
            } else {
                self.prefix + ((tu - self.prefix) % self.period())
            }
        } else {
            self.prefix
                + tick
                    .sub_u64_checked(self.prefix as u64)
                    .unwrap()
                    .div_rem_u64(self.period() as u64)
                    .1 as usize
        };
        self.zeros[idx]
    }

    /// Earliest `index in begin..=end` where `empty(base + index * increment)` holds.
    #[must_use]
    pub fn stride_nat(&self, base: &Nat, inc: &Nat, begin: &Nat, end: &Nat) -> Option<Nat> {
        if begin > end {
            return None;
        }
        if inc.is_zero() {
            return self.empty(base).then(|| begin.clone());
        }
        let period = self.period() as u64;
        let inc_mod = inc.div_rem_u64(period).1;
        let div = gcd_u64(period, inc_mod);
        let modu = period / div;
        let inv = if modu > 1 {
            mod_inv_u64(inc_mod / div, modu)?
        } else {
            0
        };
        let pref = Nat::from_u64(self.prefix as u64);
        let cyc_begin = if base >= &pref {
            begin.clone()
        } else {
            let (q, r) = pref.sub_checked(base).unwrap().div_rem(inc);
            let k = if r.is_zero() { q } else { q.add_u64(1) };
            if begin >= &k {
                begin.clone()
            } else {
                k
            }
        };
        let mut best: Option<Nat> = None;
        for (at, &is_zero) in self.zeros.iter().enumerate() {
            if !is_zero {
                continue;
            }
            let cand = if at < self.prefix {
                let at_n = Nat::from_u64(at as u64);
                (base <= &at_n)
                    .then(|| {
                        let (idx, rem) = at_n.sub_checked(base).unwrap().div_rem(inc);
                        (rem.is_zero() && &idx >= begin && &idx <= end).then_some(idx)
                    })
                    .flatten()
            } else {
                let res_mod = ((at as u64 % period) + period - base.div_rem_u64(period).1) % period;
                if res_mod.is_multiple_of(div) {
                    let cb = cyc_begin.div_rem_u64(modu).1;
                    let d = (((res_mod / div) % modu) * inv % modu + modu - cb) % modu;
                    let idx = cyc_begin.add_u64(d);
                    (&idx <= end).then_some(idx)
                } else {
                    None
                }
            };
            if let Some(idx) = cand {
                best = Some(best.map_or(idx.clone(), |b| b.min_ref(&idx).clone()));
            }
        }
        best
    }
}

fn gcd_u64(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        (a, b) = (b, a % b);
    }
    a
}

fn mod_inv_u64(a: u64, m: u64) -> Option<u64> {
    let (mut t, mut nt, mut r, mut nr) = (0i128, 1i128, m as i128, (a % m) as i128);
    while nr != 0 {
        let q = r / nr;
        (t, nt, r, nr) = (nt, t - q * nt, nr, r - q * nr);
    }
    (r <= 1).then(|| {
        if t < 0 {
            (t + m as i128) as u64
        } else {
            t as u64
        }
    })
}

/// Per-`IrHash` cached hierarchy acceleration state stored inside `Pool::hier_cache`.
#[derive(Clone, Debug, Default)]
pub struct HierEntry {
    pub stop: crate::hierarchy::stop::StopCacheEntry,
    pub payment: Option<PaymentCacheEntry>,
    pub child_orbits: Vec<CachedChildOrbit>,
}

impl HierEntry {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        let pay_b = self
            .payment
            .as_ref()
            .map_or(0, PaymentCacheEntry::approx_bytes);
        let orb_b: usize = self
            .child_orbits
            .iter()
            .map(CachedChildOrbit::approx_bytes)
            .sum();
        core::mem::size_of::<Self>() + self.stop.approx_bytes() + pay_b + orb_b
    }
}

#[derive(Clone, Debug)]
pub struct CachedChildOrbit {
    pub mask: u64,
    pub stop_var: usize,
    pub orbit: ChildOrbit,
}

impl CachedChildOrbit {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        core::mem::size_of::<Self>() + self.orbit.zeros.capacity()
    }
}

#[derive(Clone, Debug)]
pub struct PaymentCacheEntry {
    pub shape: PaymentShape,
    pub calendars: Vec<CachedCalendar>,
}

impl PaymentCacheEntry {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        let cal_b: usize = self
            .calendars
            .iter()
            .map(CachedCalendar::approx_bytes)
            .sum();
        core::mem::size_of::<Self>() + self.shape.approx_bytes() + cal_b
    }
}

#[derive(Clone, Debug)]
pub struct CachedCalendar {
    pub mask: u64,
    pub exact_control: SmallVec<[Nat; 4]>,
    pub masks: Vec<u64>,
    pub phases: Vec<Vec<Option<ChildPayment>>>,
    pub repeat: usize,
    pub compiled: Option<CompiledCalendar>,
}

impl CachedCalendar {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        let ctrl_b: usize = self.exact_control.iter().map(Nat::heap_bytes).sum();
        let mut total = core::mem::size_of::<Self>()
            + ctrl_b
            + self.masks.capacity() * 8
            + self.phases.capacity() * core::mem::size_of::<Vec<Option<ChildPayment>>>();
        for ph in &self.phases {
            for p in ph.iter().flatten() {
                total += p.masks.capacity() * 8 + p.paid.heap_bytes() + p.residual.heap_bytes();
            }
        }
        if let Some(ref comp) = self.compiled {
            total += comp.prefix_mat.approx_bytes()
                + comp.cycle_mat.approx_bytes()
                + comp
                    .phase_mats
                    .iter()
                    .map(NatMatrix::approx_bytes)
                    .sum::<usize>();
        }
        total
    }
}

#[derive(Clone, Debug)]
pub struct CompiledCalendar {
    pub phase_mats: Vec<NatMatrix>,
    pub prefix_mat: NatMatrix,
    pub cycle_mat: NatMatrix,
}

#[derive(Clone, Debug)]
pub struct ChildPayment {
    pub masks: Vec<u64>,
    pub repeat: usize,
    pub paid: Nat,
    pub residual: Nat,
}

#[derive(Clone, Debug)]
pub struct PayOp {
    pub src: u8,
    pub need_mask: u64,
    pub target_mask: u64,
    pub targets: SmallVec<[u8; 2]>,
    pub src_slot: Option<u8>,
    pub target_slots: SmallVec<[u8; 2]>,
}

#[derive(Clone, Debug)]
pub enum PayItem {
    Flat(Vec<PayOp>),
    Call {
        timer: u8,
        timer_slot: u8,
        guard_bit: u64,
        counter: Option<u8>,
        counter_slot: Option<u8>,
        body: Vec<PayOp>,
    },
}

#[derive(Clone, Debug)]
pub struct PaymentShape {
    pub width: usize,
    pub control: Vec<usize>,
    pub items: Vec<PayItem>,
}

impl PaymentShape {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        core::mem::size_of::<Self>()
            + self.control.capacity() * 8
            + self.items.capacity() * core::mem::size_of::<PayItem>()
    }
}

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
    Hier(IrHash),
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
        self.heap.pop().map(|Reverse(x)| x)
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
            + self.ir_cache.len()
            + self.hier_cache.len()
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
                + self.hier_cache.len()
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
        push_all!(self.hier_cache, EvictKey::Hier);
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
                EvictKey::Hier(h) => {
                    if self.hier_cache.get(&h).is_none_or(|e| e.last_used != ts) {
                        continue;
                    }
                    self.hier_cache.remove(&h).map_or(0, |e| e.bytes)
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

impl Pool {
    fn touch_hier_entry<R, F: FnOnce(&mut HierEntry) -> R>(&mut self, ir_hash: IrHash, f: F) -> R {
        let now = self.tick();
        if !self.hier_cache.contains_key(&ir_hash) {
            let entry = HierEntry::default();
            let bytes = entry.approx_bytes();
            self.tracked_bytes += bytes;
            self.hier_cache.insert(
                ir_hash,
                CacheEntry {
                    value: entry,
                    bytes,
                    last_used: now,
                },
            );
        }
        let (out, old_b, new_b) = {
            let e = self.hier_cache.get_mut(&ir_hash).unwrap();
            e.last_used = now;
            let old_b = e.bytes;
            let out = f(&mut e.value);
            let new_b = e.value.approx_bytes();
            e.bytes = new_b;
            (out, old_b, new_b)
        };
        self.tracked_bytes = self.tracked_bytes.saturating_sub(old_b) + new_b;
        self.record_touch(now, EvictKey::Hier(ir_hash));
        self.enforce_budget();
        out
    }

    fn peek_hier<R, F: FnOnce(&mut HierEntry) -> Option<R>>(
        &mut self,
        ir_hash: IrHash,
        f: F,
    ) -> Option<R> {
        let now = self.tick();
        let found = self.hier_cache.get_mut(&ir_hash).and_then(|e| {
            let out = f(&mut e.value)?;
            e.last_used = now;
            Some(out)
        });
        if found.is_some() {
            self.record_touch(now, EvictKey::Hier(ir_hash));
        }
        found
    }

    pub(crate) fn get_or_build_dag_bound<F: FnOnce() -> Option<(u64, bool)>>(
        &mut self,
        ir_hash: IrHash,
        build: F,
    ) -> Option<(u64, bool)> {
        if let Some(cached) = self.peek_hier(ir_hash, |he| he.stop.dag_bound) {
            return cached;
        }
        let val = build();
        self.touch_hier_entry(ir_hash, |he| {
            he.stop.dag_bound = Some(val);
            val
        })
    }

    pub(crate) fn lookup_hier_support_edge(
        &mut self,
        ir_hash: IrHash,
        mask: u64,
    ) -> Option<(u64, i32)> {
        self.peek_hier(ir_hash, |he| he.stop.support_edges.get(&mask).copied())
    }

    pub(crate) fn insert_hier_support_edge(
        &mut self,
        ir_hash: IrHash,
        mask: u64,
        next_mask: u64,
        cost: i32,
        cap: usize,
    ) {
        self.touch_hier_entry(ir_hash, |he| {
            if he.stop.support_edges.len() < cap {
                he.stop.support_edges.insert(mask, (next_mask, cost));
            }
        });
    }

    pub(crate) fn get_or_build_date_slice<F: FnOnce() -> Option<DateSlice>>(
        &mut self,
        region: &RegionIr,
        stop_var: usize,
        cap: usize,
        build: F,
    ) -> Option<DateSlice> {
        let ir_hash = region.ir_hash;
        if let Some(cached) =
            self.peek_hier(ir_hash, |he| he.stop.date_slices.get(&stop_var).cloned())
        {
            return cached;
        }
        let val = build();
        self.touch_hier_entry(ir_hash, |he| {
            if he.stop.date_slices.len() < cap {
                he.stop.date_slices.insert(stop_var, val.clone());
            }
            val
        })
    }

    pub(crate) fn get_or_build_payment_shape<F: FnOnce() -> Option<PaymentShape>>(
        &mut self,
        ir_hash: IrHash,
        build: F,
    ) -> Option<PaymentShape> {
        if let Some(shape) =
            self.peek_hier(ir_hash, |he| he.payment.as_ref().map(|p| p.shape.clone()))
        {
            return Some(shape);
        }
        let shape = build()?;
        self.touch_hier_entry(ir_hash, |he| {
            if he.payment.is_none() {
                he.payment = Some(PaymentCacheEntry {
                    shape: shape.clone(),
                    calendars: Vec::new(),
                });
            }
        });
        Some(shape)
    }

    pub(crate) fn lookup_payment_calendar(
        &mut self,
        ir_hash: IrHash,
        mask: u64,
        exact_ctrl: &SmallVec<[Nat; 4]>,
    ) -> Option<CachedCalendar> {
        self.peek_hier(ir_hash, |he| {
            let pay = he.payment.as_mut()?;
            let idx = pay
                .calendars
                .iter()
                .position(|c| c.mask == mask && &c.exact_control == exact_ctrl)?;
            if idx != 0 {
                pay.calendars.swap(0, idx);
            }
            Some(pay.calendars[0].clone())
        })
    }

    pub(crate) fn insert_payment_calendar(
        &mut self,
        ir_hash: IrHash,
        cal: CachedCalendar,
        cap: usize,
    ) {
        self.touch_hier_entry(ir_hash, |he| {
            if let Some(ref mut pay) = he.payment {
                if !pay
                    .calendars
                    .iter()
                    .any(|c| c.mask == cal.mask && c.exact_control == cal.exact_control)
                {
                    if pay.calendars.len() >= cap {
                        pay.calendars.pop();
                    }
                    pay.calendars.insert(0, cal);
                }
            }
        });
    }

    pub(crate) fn store_compiled_calendar(
        &mut self,
        ir_hash: IrHash,
        mask: u64,
        exact_ctrl: &SmallVec<[Nat; 4]>,
        comp: CompiledCalendar,
    ) {
        self.touch_hier_entry(ir_hash, |he| {
            if let Some(c) = he.payment.as_mut().and_then(|p| {
                p.calendars
                    .iter_mut()
                    .find(|c| c.mask == mask && &c.exact_control == exact_ctrl)
            }) {
                if c.compiled.is_none() {
                    c.compiled = Some(comp);
                }
            }
        });
    }

    pub(crate) fn get_or_build_child_orbit<F: FnOnce() -> Option<ChildOrbit>>(
        &mut self,
        ir_hash: IrHash,
        mask: u64,
        stop_var: usize,
        cap: usize,
        build: F,
    ) -> Option<ChildOrbit> {
        if let Some(orb) = self.peek_hier(ir_hash, |he| {
            he.child_orbits
                .iter()
                .find(|o| o.mask == mask && o.stop_var == stop_var)
                .map(|o| o.orbit.clone())
        }) {
            return Some(orb);
        }
        let orbit = build()?;
        self.touch_hier_entry(ir_hash, |he| {
            if he.child_orbits.len() >= cap {
                he.child_orbits.remove(0);
            }
            he.child_orbits.push(CachedChildOrbit {
                mask,
                stop_var,
                orbit: orbit.clone(),
            });
            Some(orbit)
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::PoolConfig;

    #[test]
    fn hier_cache_enforces_lru_eviction_and_tracked_bytes() {
        let mut pool = Pool::new(PoolConfig {
            max_ram_bytes: 2500,
            ..Default::default()
        });
        let hs: Vec<IrHash> = (1u8..=8).map(|i| IrHash([i; 16])).collect();
        for &h in &hs {
            pool.get_or_build_child_orbit(h, 1, 0, 4, || {
                Some(ChildOrbit {
                    prefix: 0,
                    zeros: vec![false; 64],
                })
            });
            assert!(pool.tracked_bytes <= 2500);
        }
        assert!(
            pool.stats().evictions > 0
                && !pool.hier_cache.contains_key(&hs[0])
                && pool.hier_cache.contains_key(&hs[7])
        );
    }
}
