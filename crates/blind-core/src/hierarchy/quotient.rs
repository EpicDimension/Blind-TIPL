use blind_bigint::Nat;
use blind_ir::{
    classify_l0_topology, CompactOp, Hasher128, IrHash, L0Topology, RegionIr, RegionItem,
};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;
use std::hash::Hash;
use std::sync::Arc;

use crate::d0::{compile_leaf_matrix, LeafNode, MaskKey, MatrixHash, NatMatrix, SupportHash};
use crate::hierarchy::lift::has_deltas_anywhere;
use crate::hierarchy::summary::{
    guard_relevant_mask, is_unipotent_order_three, is_unipotent_order_two,
};
use crate::pool::evict::{insert_cold, CacheEntry, EvictKey, GuardKey};
pub use crate::pool::evict::{CachedLowerPlan, CachedProjCycle, ProjCycleCompiled, ProjCycleShape};
use crate::pool::Pool;

const MAX_LEAF_REL_VARS: usize = 8;

/// Alpha-normalized 128-bit structural quotient key for a `RegionIr` subtree.
#[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug)]
pub struct QuotientKey(pub [u8; 16]);
#[derive(Clone, Debug)]
pub struct AlphaNorm {
    pub key: QuotientKey,
    pub canon_to_orig: Vec<u32>,
    pub orig_to_canon: Vec<u32>,
}
#[derive(Clone, Debug)]
pub enum QuotientSummary {
    PureD0 {
        mat_hash: MatrixHash,
        support_hash: SupportHash,
        unipotent_order: u8,
    },
    GuardedD0 {
        guard_key: GuardKey,
        relevant_mask: MaskKey,
    },
    PureD0Tree {
        width: usize,
        depth: usize,
    },
    AffineDelta {
        topology: L0Topology,
        guard_mask: u64,
        delta_count: usize,
    },
    General {
        topology: Option<L0Topology>,
    },
}
#[derive(Clone, Debug)]
pub struct PureD0TreeEntry {
    pub entry_mask: MaskKey,
    pub timer_sig: SmallVec<[Nat; 4]>,
    pub mat_hash: MatrixHash,
    pub support_hash: SupportHash,
    pub unipotent_order: u8,
    pub first_mat_hash: Option<MatrixHash>,
}
#[derive(Clone, Debug, Default)]
pub struct GuardedD0CacheEntry {
    pub transitions: FxHashMap<MaskKey, (MaskKey, MatrixHash)>,
    pub cycles: FxHashMap<MaskKey, (usize, MatrixHash)>,
}
pub(crate) type TreeBucket = ((QuotientKey, MaskKey), Vec<PureD0TreeEntry>);
pub(crate) type GuardedBucket = ((GuardKey, MaskKey), GuardedD0CacheEntry);
#[derive(Debug, Default)]
pub(crate) struct HierQuotientCache {
    pub(crate) summaries: FxHashMap<QuotientKey, CacheEntry<QuotientSummary>>,
    pub(crate) ir_to_quotient: FxHashMap<IrHash, QuotientKey>,
    pub(crate) pure_d0_trees: FxHashMap<[u8; 16], CacheEntry<TreeBucket>>,
    pub(crate) guarded_d0: FxHashMap<[u8; 16], CacheEntry<GuardedBucket>>,
    pub(crate) lower_plans: FxHashMap<IrHash, CacheEntry<CachedLowerPlan>>,
    pub(crate) proj_cycles: FxHashMap<IrHash, CacheEntry<CachedProjCycle>>,
}
impl HierQuotientCache {
    pub(crate) fn len(&self) -> usize {
        self.summaries.len()
            + self.pure_d0_trees.len()
            + self.guarded_d0.len()
            + self.lower_plans.len()
            + self.proj_cycles.len()
    }
}
#[inline]
fn mix64(x: u64) -> u64 {
    let x = x.wrapping_add(0x9e37_79b9_7f4a_7c15);
    ((x ^ (x >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9) ^ (x >> 27))
        .wrapping_mul(0x94d0_49bb_1331_11eb)
        ^ (x >> 31)
}
fn uf_find(p: &mut [usize], mut x: usize) -> usize {
    while p[x] != x {
        (p[x], x) = (p[p[x]], p[x]);
    }
    x
}
pub(super) fn mask_tag128(tag: u8, prefix: &[u8], mask: &MaskKey) -> [u8; 16] {
    let mut h = Hasher128::new();
    h.write_u8(tag);
    h.write_bytes(prefix);
    h.write_u32(mask.words.len() as u32);
    for &w in &mask.words {
        h.write_u64(w);
    }
    h.finish().0
}
fn guard_bkey(gk: GuardKey, rel: &MaskKey) -> [u8; 16] {
    match gk {
        GuardKey::Leaf(lm) => mask_tag128(1, &lm.0, rel),
        GuardKey::Ir(ih) => mask_tag128(2, &ih.0, rel),
    }
}

#[must_use]
pub fn alpha_normalize(region: &RegionIr) -> AlphaNorm {
    let w = region.width;
    if w == 0 {
        return AlphaNorm {
            key: QuotientKey(Hasher128::new().finish().0),
            canon_to_orig: Vec::new(),
            orig_to_canon: Vec::new(),
        };
    }
    let (mut calls, mut citems) = (Vec::new(), Vec::new());
    let (mut wl, mut par, mut used, mut seen, mut st) = (
        vec![0u64; w],
        (0..w).collect::<Vec<_>>(),
        vec![false; w],
        vec![usize::MAX; w],
        0usize,
    );
    let mut touch = |v: u32, anc: Option<u32>, tag: u64, par: &mut [usize]| {
        let vi = v as usize;
        wl[vi] ^= mix64(tag);
        used[vi] = true;
        if seen[vi] == usize::MAX {
            seen[vi] = st;
            st += 1;
        }
        if let Some(a) = anc {
            let (ra, rb) = (uf_find(par, a as usize), uf_find(par, vi));
            if ra != rb {
                par[rb] = ra;
            }
        }
    };
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    let tag =
                        ((op.nsrc as u64) << 16) | ((op.nguard as u64) << 8) | (op.ntarget as u64);
                    let mut anc = None;
                    for (r, vs) in [
                        (0x100, op.src_slice()),
                        (0x200, op.guard_slice()),
                        (0x300, op.target_slice()),
                    ] {
                        for &v in vs {
                            touch(v, anc, r ^ tag, &mut par);
                            anc.get_or_insert(v);
                        }
                    }
                    if let Some(a) = anc {
                        citems.push((a as usize, Some(*op), 0));
                    }
                }
            }
            RegionItem::CallNode {
                timer: t,
                guard: g,
                counter: c,
                child,
                local_to_parent: l2p,
            } => {
                let cn = alpha_normalize(child);
                let ck = u64::from_le_bytes(cn.key.0[..8].try_into().unwrap());
                touch(*t, None, 0x601 ^ ck, &mut par);
                for (b, v) in [(0x701, *g), (0x801, *c)] {
                    if let Some(v) = v {
                        touch(v, Some(*t), b ^ ck, &mut par);
                    }
                }
                for (li, &olv) in cn.canon_to_orig.iter().enumerate() {
                    touch(
                        l2p[olv as usize],
                        Some(*t),
                        0x901 ^ ck ^ ((li as u64) << 12),
                        &mut par,
                    );
                }
                citems.push((*t as usize, None, calls.len()));
                calls.push((*t, *g, *c, l2p, cn));
            }
        }
    }
    let (mut comps, mut lid) = (vec![(Vec::new(), Vec::new()); w], vec![0u32; w]);
    for (v, &u) in used.iter().enumerate() {
        if u {
            comps[uf_find(&mut par, v)].0.push(v);
        }
    }
    for (a, op, ci) in citems {
        comps[uf_find(&mut par, a)].1.push((op, ci));
    }
    let mut hashed = Vec::new();
    for (mut vs, items) in comps {
        if vs.is_empty() {
            continue;
        }
        vs.sort_by_key(|&v| (wl[v], seen[v]));
        for (li, &v) in vs.iter().enumerate() {
            lid[v] = li as u32;
        }
        let mut h = Hasher128::new();
        h.write_u64(vs.len() as u64);
        h.write_u64(items.len() as u64);
        for (op_opt, ci) in items {
            if let Some(op) = op_opt {
                let m = op.remap(&lid);
                h.write_bytes(&[0, m.nsrc, m.nguard, m.ntarget]);
                for &v in m
                    .src_slice()
                    .iter()
                    .chain(m.guard_slice())
                    .chain(m.target_slice())
                {
                    h.write_u32(v);
                }
            } else {
                let (t, g, c, l2p, ref cn) = calls[ci];
                h.write_u8(1);
                h.write_u32(lid[t as usize]);
                h.write_u32(g.map_or(u32::MAX, |v| lid[v as usize]));
                h.write_u32(c.map_or(u32::MAX, |v| lid[v as usize]));
                h.write_bytes(&cn.key.0);
                h.write_u64(l2p.len() as u64);
                for &olv in &cn.canon_to_orig {
                    h.write_u32(lid[l2p[olv as usize] as usize]);
                }
            }
        }
        hashed.push((QuotientKey(h.finish().0), vs));
    }
    hashed.sort_by_key(|(k, _)| *k);
    let (mut c2o, mut o2c, mut rh) = (Vec::with_capacity(w), vec![0u32; w], Hasher128::new());
    rh.write_u64(region.depth as u64);
    rh.write_u8(
        (u8::from(region.has_deltas) << 2)
            | (u8::from(region.has_guards) << 1)
            | u8::from(region.has_calls),
    );
    rh.write_u64(hashed.len() as u64);
    for (ch, vars) in hashed {
        rh.write_bytes(&ch.0);
        c2o.extend(vars.into_iter().map(|v| v as u32));
    }
    c2o.extend(
        used.iter()
            .enumerate()
            .filter(|&(_, &u)| !u)
            .map(|(v, _)| v as u32),
    );
    for (ci, &ov) in c2o.iter().enumerate() {
        o2c[ov as usize] = ci as u32;
    }
    AlphaNorm {
        key: QuotientKey(rh.finish().0),
        canon_to_orig: c2o,
        orig_to_canon: o2c,
    }
}

#[must_use]
pub fn quotient_key(region: &RegionIr) -> QuotientKey {
    alpha_normalize(region).key
}

#[must_use]
pub fn unipotent_order_up_to_three(m: &NatMatrix) -> u8 {
    if m.is_identity() {
        1
    } else if is_unipotent_order_two(m) {
        2
    } else {
        u8::from(is_unipotent_order_three(m)) * 3
    }
}

#[must_use]
pub fn permute_mask_to_canon(mask: &MaskKey, c2o: &[u32]) -> MaskKey {
    let mut out = MaskKey::zeros(c2o.len());
    for (ci, &ov) in c2o.iter().enumerate() {
        if (ov as usize) < mask.words.len() * 64 && mask.test(ov as usize) {
            out.set(ci);
        }
    }
    out
}

#[must_use]
pub fn permute_nat_matrix_to_canon(m: &NatMatrix, c2o: &[u32]) -> NatMatrix {
    let n = c2o.len();
    if c2o.iter().enumerate().all(|(i, &v)| v as usize == i) {
        return m.clone();
    }
    let data = c2o
        .iter()
        .flat_map(|&or| {
            c2o.iter()
                .map(move |&oc| m.get(or as usize, oc as usize).clone())
        })
        .collect();
    NatMatrix::from_dense(n, n, data)
}

pub(crate) fn build_quotient_summary_with<F>(
    region: &RegionIr,
    c2o: &[u32],
    mut intern: F,
) -> QuotientSummary
where
    F: FnMut(NatMatrix) -> (MatrixHash, SupportHash, Arc<NatMatrix>),
{
    let Some(ops) = region.flat_ops() else {
        return if region.has_calls && !has_deltas_anywhere(region) {
            QuotientSummary::PureD0Tree {
                width: region.width,
                depth: region.depth,
            }
        } else {
            QuotientSummary::General { topology: None }
        };
    };
    if !region.has_deltas && !region.has_guards {
        let mat = permute_nat_matrix_to_canon(&NatMatrix::from_d0_ops(ops, region.width), c2o);
        let unipotent_order = unipotent_order_up_to_three(&mat);
        let (mat_hash, support_hash, _) = intern(mat);
        return QuotientSummary::PureD0 {
            mat_hash,
            support_hash,
            unipotent_order,
        };
    }
    if !region.has_deltas {
        let relevant_mask = guard_relevant_mask(ops, region.width, None);
        let guard_key = compile_leaf_matrix(ops, region.width, MAX_LEAF_REL_VARS)
            .map_or(GuardKey::Ir(region.ir_hash), |lm| GuardKey::Leaf(lm.hash));
        return QuotientSummary::GuardedD0 {
            guard_key,
            relevant_mask,
        };
    }
    let guard_mask = ops
        .iter()
        .flat_map(|o| o.guard_slice())
        .fold(
            0u64,
            |m, &g| if (g as usize) < 64 { m | (1 << g) } else { m },
        );
    QuotientSummary::AffineDelta {
        topology: classify_l0_topology(ops, region.width),
        guard_mask,
        delta_count: ops.iter().filter(|op| op.is_delta()).count(),
    }
}

pub(super) fn ctx_peek<K: Eq + Hash + Copy, V, R>(
    p: &mut Pool,
    sel: fn(&mut HierQuotientCache) -> &mut FxHashMap<K, CacheEntry<V>>,
    k: K,
    ev: EvictKey,
    f: impl FnOnce(&V) -> Option<R>,
) -> Option<R> {
    p.with_qctx(|c| {
        let e = sel(c.qcache).get_mut(&k)?;
        let out = f(&e.value)?;
        *c.clock = c.clock.wrapping_add(1);
        e.last_used = *c.clock;
        c.touches.push((e.last_used, ev));
        Some(out)
    })
}

pub(super) fn ctx_put<K: Eq + Hash + Copy, V>(
    p: &mut Pool,
    sel: fn(&mut HierQuotientCache) -> &mut FxHashMap<K, CacheEntry<V>>,
    k: K,
    ev: EvictKey,
    init: impl FnOnce() -> V,
    mutate: impl FnOnce(&mut V) -> usize,
) {
    p.with_qctx(|c| {
        *c.clock = c.clock.wrapping_add(1);
        let now = *c.clock;
        let e = sel(c.qcache).entry(k).or_insert_with(|| CacheEntry {
            value: init(),
            bytes: 0,
            last_used: now,
        });
        let old = e.bytes;
        e.last_used = now;
        e.bytes = mutate(&mut e.value);
        *c.tracked_bytes = c.tracked_bytes.saturating_sub(old) + e.bytes;
        c.touches.push((now, ev));
    });
}

fn pc_peek<R>(p: &mut Pool, h: IrHash, f: impl FnOnce(&CachedProjCycle) -> Option<R>) -> Option<R> {
    ctx_peek(p, |q| &mut q.proj_cycles, h, EvictKey::ProjCycle(h), f)
}
fn pc_put(p: &mut Pool, h: IrHash, u: impl FnOnce(&mut CachedProjCycle)) {
    let f = |c: &mut CachedProjCycle| {
        u(c);
        48 + c.traces.len() * 160
    };
    ctx_put(
        p,
        |q| &mut q.proj_cycles,
        h,
        EvictKey::ProjCycle(h),
        CachedProjCycle::default,
        f,
    );
}

fn mutate_guarded(
    p: &mut Pool,
    gk: GuardKey,
    rel: &MaskKey,
    mat: NatMatrix,
    f: impl FnOnce(&mut GuardedD0CacheEntry, MatrixHash),
) -> Arc<NatMatrix> {
    let ((mh, _, arc), bk) = (
        p.intern_matrix_and_support_opt(mat, false),
        guard_bkey(gk, rel),
    );
    let init = || ((gk, rel.clone()), GuardedD0CacheEntry::default());
    let upd = |(_, g): &mut GuardedBucket| {
        f(g, mh);
        64 + g.transitions.len() * 64 + g.cycles.len() * 48
    };
    ctx_put(
        p,
        |q| &mut q.guarded_d0,
        bk,
        EvictKey::GuardedD0(bk),
        init,
        upd,
    );
    arc
}

impl Pool {
    pub fn warm_quotient_tree(&mut self, region: &RegionIr) {
        for it in &region.items {
            if let RegionItem::CallNode { child, .. } = it {
                self.warm_quotient_tree(child);
            }
        }
        let _ = self.get_or_build_quotient_summary(region);
    }

    pub fn get_or_build_quotient_summary(
        &mut self,
        region: &RegionIr,
    ) -> (AlphaNorm, QuotientSummary) {
        let norm = alpha_normalize(region);
        let qk = norm.key;
        let ev = EvictKey::Quotient(qk);
        if let Some(hit) = ctx_peek(self, |q| &mut q.summaries, qk, ev, |s| Some(s.clone())) {
            self.with_qctx(|c| {
                c.stats.summary_hits += 1;
                c.qcache.ir_to_quotient.entry(region.ir_hash).or_insert(qk);
            });
            return (norm, hit);
        }
        let s = build_quotient_summary_with(region, &norm.canon_to_orig, |m| {
            self.intern_matrix_and_support_opt(m, false)
        });
        self.with_qctx(|c| {
            c.stats.summary_misses += 1;
            c.qcache.ir_to_quotient.insert(region.ir_hash, qk);
        });
        let s2 = s.clone();
        ctx_put(self, |q| &mut q.summaries, qk, ev, || s2, |_| 64);
        (norm, s)
    }

    pub(crate) fn ensure_guarded_d0_key(
        &mut self,
        child: &RegionIr,
        ops: &[CompactOp],
    ) -> GuardKey {
        let h = child.ir_hash;
        if let Some(gk) = self.with_qctx(|c| {
            c.leaf_matrices
                .get(&h)
                .map(|e| GuardKey::Leaf(e.value.hash))
        }) {
            return gk;
        }
        let Some(lm) = compile_leaf_matrix(ops, child.width, MAX_LEAF_REL_VARS) else {
            return GuardKey::Ir(h);
        };
        let gk = GuardKey::Leaf(lm.hash);
        let b =
            core::mem::size_of_val(&lm) + lm.nodes.capacity() * core::mem::size_of::<LeafNode>();
        let ev = EvictKey::LeafMatrix(h);
        self.with_qctx(|c| {
            if let Some(ts) = insert_cold(c.leaf_matrices, h, lm, b, c.clock, c.tracked_bytes) {
                c.touches.push((ts, ev));
            }
        });
        gk
    }

    pub(crate) fn lookup_guarded_d0_transition(
        &mut self,
        gk: GuardKey,
        rel: &MaskKey,
        mask: &MaskKey,
    ) -> Option<(MaskKey, Arc<NatMatrix>)> {
        let bk = guard_bkey(gk, rel);
        let f = |(_, g): &GuardedBucket| g.transitions.get(mask).cloned();
        let hit = ctx_peek(self, |q| &mut q.guarded_d0, bk, EvictKey::GuardedD0(bk), f)
            .and_then(|(nm, mh)| Some((nm, Arc::clone(self.get_matrix(&mh)?))));
        self.with_qctx(|c| {
            if hit.is_some() {
                c.stats.guard_face_hits += 1
            } else {
                c.stats.guard_face_misses += 1
            }
        });
        hit
    }

    pub(crate) fn insert_guarded_d0_transition(
        &mut self,
        gk: GuardKey,
        rel: &MaskKey,
        mask: &MaskKey,
        next_mask: &MaskKey,
        mat: NatMatrix,
    ) -> Arc<NatMatrix> {
        mutate_guarded(self, gk, rel, mat, |g, mh| {
            if g.transitions.len() < 128 {
                g.transitions.insert(mask.clone(), (next_mask.clone(), mh));
            }
        })
    }

    pub(crate) fn lookup_guarded_d0_cycle(
        &mut self,
        gk: GuardKey,
        rel: &MaskKey,
        start_mask: &MaskKey,
    ) -> Option<Arc<NatMatrix>> {
        let bk = guard_bkey(gk, rel);
        let f = |(_, g): &GuardedBucket| g.cycles.get(start_mask).copied();
        let (_, mh) = ctx_peek(self, |q| &mut q.guarded_d0, bk, EvictKey::GuardedD0(bk), f)?;
        self.get_matrix(&mh).map(Arc::clone)
    }

    pub(crate) fn insert_guarded_d0_cycle(
        &mut self,
        gk: GuardKey,
        rel: &MaskKey,
        start_mask: &MaskKey,
        cyc_len: usize,
        mat: NatMatrix,
    ) -> Arc<NatMatrix> {
        mutate_guarded(self, gk, rel, mat, |g, mh| {
            if g.cycles.len() < 64 {
                g.cycles.insert(start_mask.clone(), (cyc_len, mh));
            }
        })
    }

    #[must_use]
    pub(crate) fn has_flat_lower_plan(&mut self, h: IrHash) -> bool {
        self.with_qctx(|c| {
            c.qcache.lower_plans.get(&h).is_some_and(|e| {
                e.value
                    .variants
                    .iter()
                    .any(|(bm, v)| *bm == u64::MAX && v.as_ref().is_some_and(|t| t.2))
            })
        })
    }

    pub fn get_or_build_lower_plan<F: FnOnce() -> Option<(Arc<RegionIr>, Vec<u32>, bool)>>(
        &mut self,
        h: IrHash,
        bm: u64,
        build: F,
    ) -> Option<(Arc<RegionIr>, Vec<u32>, bool)> {
        let ev = EvictKey::LowerPlan(h);
        let f = |p: &CachedLowerPlan| p.variants.iter().find(|v| v.0 == bm).map(|v| v.1.clone());
        if let Some(res) = ctx_peek(self, |q| &mut q.lower_plans, h, ev, f) {
            return res;
        }
        let built = build();
        let (b2, init) = (built.clone(), CachedLowerPlan::default);
        let upd = |p: &mut CachedLowerPlan| -> usize {
            if p.variants.len() < 8 {
                p.variants.push((bm, b2));
            }
            32 + p.variants.len() * 128
        };
        ctx_put(self, |q| &mut q.lower_plans, h, ev, init, upd);
        built
    }

    pub fn get_or_build_proj_cycle_shape<F: FnOnce() -> Option<ProjCycleShape>>(
        &mut self,
        h: IrHash,
        build: F,
    ) -> Option<ProjCycleShape> {
        if let Some(hit) = pc_peek(self, h, |p| p.shape.clone()) {
            return hit;
        }
        let s = build();
        let s2 = s.clone();
        pc_put(self, h, |p| p.shape = Some(s2));
        s
    }

    pub fn lookup_proj_cycle_trace(
        &mut self,
        h: IrHash,
        ne: u64,
        ev: &SmallVec<[Nat; 4]>,
    ) -> Option<Option<ProjCycleCompiled>> {
        pc_peek(self, h, |p| {
            p.traces
                .iter()
                .find(|t| t.0 == ne && &t.1 == ev)
                .map(|t| t.2.clone())
        })
    }

    pub fn insert_proj_cycle_trace(
        &mut self,
        h: IrHash,
        ne: u64,
        ev: SmallVec<[Nat; 4]>,
        plan: Option<ProjCycleCompiled>,
    ) {
        pc_put(self, h, |p| {
            if p.traces.len() < 16 && !p.traces.iter().any(|t| t.0 == ne && t.1 == ev) {
                p.traces.push((ne, ev, plan));
            }
        });
    }

    #[must_use]
    pub fn quotient_cache_counts(&self) -> (usize, usize, usize, usize, usize) {
        self.qcache_counts_tuple()
    }
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn eval_pure_d0_tree_const_timer(
    pool: &mut Pool,
    child: &RegionIr,
    sub_in: &[crate::l0::NewtonPoly],
    b_nat: &Nat,
    guard_local: Option<usize>,
    k_safe: &mut Option<Nat>,
    cap: &Nat,
    deg: usize,
) -> Option<(Vec<crate::l0::NewtonPoly>, Nat)> {
    use crate::hierarchy::{lift, summary};
    if let Some(hit) = summary::eval_pure_d0_tree_const_timer_cached(
        pool,
        child,
        sub_in,
        b_nat,
        guard_local,
        k_safe,
        cap,
        deg,
    ) {
        return Some(hit);
    }
    let b = &pool.config().bit_budget;
    if sub_in.iter().any(|p| p.c[0].is_negative()) {
        return None;
    }
    let vals: Vec<Option<Nat>> = sub_in
        .iter()
        .map(|p| {
            p.c[1..]
                .iter()
                .all(blind_bigint::SignedInt::is_zero)
                .then(|| p.c[0].to_nat().unwrap())
        })
        .collect();
    if let Some(gl) = guard_local {
        let (m1, _, t1) = lift::build_tree_pass(child, &vals, b).ok()??;
        let exec = if b_nat.is_one() {
            Nat::ONE
        } else {
            lift::verify_timers(&t1, &m1, &vals, b)
                .ok()?
                .then_some(())?;
            let mut sg =
                crate::d0::SupportGraph::new(crate::d0::SupportMatrix::from_nat_matrix(&m1));
            let mut mask = crate::d0::MaskKey::zeros(child.width);
            sub_in
                .iter()
                .enumerate()
                .filter(|(_, p)| p.c[0].is_positive())
                .for_each(|(li, _)| mask.set(li));
            let z = match sg.first_zero(&mask, gl) {
                crate::StopResult::Found(z) if &z < b_nat => z,
                _ => b_nat.clone(),
            };
            sub_in
                .iter()
                .filter(|p| &z != b_nat || p.c[0].is_positive())
                .for_each(|p| summary::shrink_horizon(k_safe, p, cap));
            z
        };
        return Some((
            summary::apply_nat_matrix_to_polys(&m1.pow(&exec, b).ok()?, sub_in, deg),
            exec,
        ));
    }
    let (mpow, _) = lift::eval_pure_d0_tree_matrix(child, &vals, b_nat, b, 0).ok()??;
    Some((
        summary::apply_nat_matrix_to_polys(&mpow, sub_in, deg),
        b_nat.clone(),
    ))
}
