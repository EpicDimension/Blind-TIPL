use crate::d0::matrix::NatMatrix;
use crate::hierarchy::lift::{classify_hierarchy_kind, HierarchyClass};
use blind_bigint::Nat;
use blind_codec::{decode, Limits};
use blind_ir::{
    classify_l0_topology, find_synchronized_pair, lower_tree, prune_dead_at_cut, CompactOp,
    Hasher128, L0Topology, RegionIr, ResourceLoopKind,
};
use core::fmt;
use rustc_hash::FxHashMap;
use smallvec::SmallVec;
use std::collections::BTreeMap;
use std::time::Instant;

/// Orthogonal classification of a `RegionIr` by which execution engine handles it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum EngineClass {
    TrivialNoOp,
    PureD0Unguarded,
    GuardFlowD0,
    NonrenewableL0,
    FiniteSupplyL0,
    ResourceLoopDeltaClosed,
    ResourceLoopAutonomousD0,
    ResourceLoopMixed,
    SynchronizedPairL0,
    GeneralL0,
    Hierarchical(usize),
}

impl EngineClass {
    #[must_use]
    pub fn label(&self) -> String {
        match self {
            Self::TrivialNoOp => "TrivialNoOp".to_string(),
            Self::PureD0Unguarded => "PureD0Unguarded".to_string(),
            Self::GuardFlowD0 => "GuardFlowD0".to_string(),
            Self::NonrenewableL0 => "NonrenewableL0".to_string(),
            Self::FiniteSupplyL0 => "FiniteSupplyL0".to_string(),
            Self::ResourceLoopDeltaClosed => "ResourceLoopDeltaClosed".to_string(),
            Self::ResourceLoopAutonomousD0 => "ResourceLoopAutonomousD0".to_string(),
            Self::ResourceLoopMixed => "ResourceLoopMixed".to_string(),
            Self::SynchronizedPairL0 => "SynchronizedPairL0".to_string(),
            Self::GeneralL0 => "GeneralL0".to_string(),
            Self::Hierarchical(d) => format!("Hierarchical({d})"),
        }
    }
}

impl fmt::Display for EngineClass {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(&self.label())
    }
}

/// Per-class aggregate metrics from a PID coverage census.
#[derive(Debug, Clone, PartialEq)]
pub struct CensusClassStats {
    pub class: EngineClass,
    pub label: String,
    pub count: u64,
    pub percentage: f64,
    pub samples: Vec<String>,
}

/// Sub-engine aggregate metrics for `Hierarchical(_)` PIDs in a census.
#[derive(Debug, Clone, PartialEq)]
pub struct HierarchyBreakdownStats {
    pub class: HierarchyClass,
    pub label: String,
    pub count: u64,
    pub percentage: f64,
    pub total_percentage: f64,
    pub samples: Vec<String>,
}

/// A single equivalence class in the structural quotient summary.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QuotientClass {
    pub hash_hex: String,
    pub count: u64,
    pub min_pid: String,
}

/// Equivalence-class compression metrics for `PureD0Unguarded` and `GuardFlowD0`.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct QuotientSummary {
    pub d0_total: u64,
    pub d0_unique_matrices: u64,
    pub d0_top_classes: Vec<QuotientClass>,
    pub guard_flow_total: u64,
    pub guard_flow_unique_classes: u64,
    pub guard_flow_top_classes: Vec<QuotientClass>,
}

/// Summary report returned by `run_census`.
#[derive(Debug, Clone, PartialEq)]
pub struct CensusReport {
    pub start: Nat,
    pub count: u64,
    pub total_decoded: u64,
    pub decode_errors: u64,
    pub elapsed_ms: f64,
    pub pids_per_sec: f64,
    pub classes: Vec<CensusClassStats>,
    pub hierarchy_breakdown: Vec<HierarchyBreakdownStats>,
    pub quotient: Option<QuotientSummary>,
}

fn hierarchy_slot(cls: HierarchyClass) -> usize {
    match cls {
        HierarchyClass::PureD0Tree => 0,
        HierarchyClass::AutonomousCalls => 1,
        HierarchyClass::ConstantTimerLinear => 2,
        HierarchyClass::GeneralHierarchical => 3,
    }
}

/// Classify a `RegionIr` into its execution engine family without cooking matrices.
#[must_use]
pub fn classify_region_engine(ir: &RegionIr) -> EngineClass {
    if ir.depth > 0 || ir.has_calls {
        return EngineClass::Hierarchical(ir.depth.max(1));
    }
    let Some(ops) = ir.flat_ops() else {
        return EngineClass::TrivialNoOp;
    };
    if ops.is_empty() || ir.width == 0 {
        return EngineClass::TrivialNoOp;
    }
    if !ir.has_deltas {
        return if ir.has_guards {
            EngineClass::GuardFlowD0
        } else {
            EngineClass::PureD0Unguarded
        };
    }
    match classify_l0_topology(ops, ir.width) {
        L0Topology::PureD0 => {
            let pruned = prune_dead_at_cut(ops, ir.width);
            if pruned.iter().any(|op| op.nguard > 0) {
                EngineClass::GuardFlowD0
            } else {
                EngineClass::PureD0Unguarded
            }
        }
        L0Topology::Nonrenewable => EngineClass::NonrenewableL0,
        L0Topology::FiniteSupply { .. } => EngineClass::FiniteSupplyL0,
        L0Topology::ResourceLoop { kind, .. } => match kind {
            ResourceLoopKind::DeltaClosed => EngineClass::ResourceLoopDeltaClosed,
            ResourceLoopKind::AutonomousD0 => EngineClass::ResourceLoopAutonomousD0,
            ResourceLoopKind::Mixed => EngineClass::ResourceLoopMixed,
        },
        L0Topology::GeneralL0 => {
            if is_synchronized_pair_covered(ops, ir.width) {
                EngineClass::SynchronizedPairL0
            } else {
                EngineClass::GeneralL0
            }
        }
    }
}

fn is_synchronized_pair_covered(ops: &[CompactOp], width: usize) -> bool {
    let mut cur = prune_dead_at_cut(ops, width);
    loop {
        match classify_l0_topology(&cur, width) {
            L0Topology::PureD0
            | L0Topology::Nonrenewable
            | L0Topology::FiniteSupply { .. }
            | L0Topology::ResourceLoop { .. } => return true,
            L0Topology::GeneralL0 => {}
        }
        let Some((u, v)) = find_synchronized_pair(&cur, width) else {
            return false;
        };
        let mut next = Vec::with_capacity(cur.len());
        for &op in &cur {
            let mut g: SmallVec<[u32; 2]> = SmallVec::new();
            for &x in op.guard_slice() {
                let y = if x == v { u } else { x };
                if !g.contains(&y) {
                    g.push(y);
                }
            }
            g.sort_unstable();
            let mut t: SmallVec<[u32; 2]> = SmallVec::new();
            for &x in op.target_slice() {
                let y = if x == v { u } else { x };
                if !t.contains(&y) {
                    t.push(y);
                }
            }
            t.sort_unstable();
            if op.is_delta()
                && ((op.sources[0] == u && op.sources[1] == v)
                    || (op.sources[0] == v && op.sources[1] == u))
            {
                next.push(CompactOp::from_slices(&[u], &g, &t));
            } else {
                next.push(CompactOp::from_slices(op.src_slice(), &g, &t));
            }
        }
        cur = prune_dead_at_cut(&next, width);
    }
}

const GUARD_FLOW_QUOTIENT_MAX_REL_VARS: usize = 8;
const QUOTIENT_TOP_K: usize = 10;

fn hash_to_hex(bytes: &[u8; 16]) -> String {
    let mut s = String::with_capacity(32);
    for b in bytes {
        use core::fmt::Write;
        let _ = write!(s, "{b:02x}");
    }
    s
}

/// Compute exact matrix quotient fingerprint for `PureD0Unguarded`.
fn pure_d0_quotient_hash(ir: &RegionIr) -> [u8; 16] {
    let ops = ir.flat_ops().unwrap_or(&[]);
    if !ir.has_deltas {
        return NatMatrix::from_d0_ops(ops, ir.width).hash.0;
    }
    let pruned = prune_dead_at_cut(ops, ir.width);
    NatMatrix::from_d0_ops(&pruned, ir.width).hash.0
}

/// Compute canonical `relevant_mask` + sorted projected-face `NatMatrix::hash` fingerprint
/// for `GuardFlowD0` when guard-relevant variables `<= 8`, falling back to `IrHash` otherwise.
/// (Wave 7 hook: replace per-face `NatMatrix::hash` with `LeafMatrixHash` when available.)
fn guard_flow_quotient_hash(ir: &RegionIr) -> [u8; 16] {
    let raw_ops = ir.flat_ops().unwrap_or(&[]);
    let pruned_buf;
    let ops = if ir.has_deltas {
        pruned_buf = prune_dead_at_cut(raw_ops, ir.width);
        &pruned_buf[..]
    } else {
        raw_ops
    };
    let width = ir.width;
    let mut rel = vec![false; width];
    for op in ops.iter().rev() {
        if op.target_slice().iter().any(|&t| rel[t as usize]) {
            for &s in op.src_slice() {
                rel[s as usize] = true;
            }
        }
        for &g in op.guard_slice() {
            rel[g as usize] = true;
        }
    }
    let rel_vars: SmallVec<[usize; 8]> = (0..width).filter(|&i| rel[i]).collect();
    if rel_vars.len() > GUARD_FLOW_QUOTIENT_MAX_REL_VARS {
        return ir.ir_hash.0;
    }

    let mut h = Hasher128::new();
    h.write_bytes(b"GF_FACE_MAP_V1");
    h.write_u64(width as u64);
    h.write_u64(rel_vars.len() as u64);
    for &v in &rel_vars {
        h.write_u64(v as u64);
    }

    let num_faces = 1usize << rel_vars.len();
    let mut pos: SmallVec<[bool; 64]> = smallvec::smallvec![false; width];
    let mut active: Vec<CompactOp> = Vec::with_capacity(ops.len());
    if ops.len() <= 64 {
        let mut sig_cache: SmallVec<[(u64, [u8; 16]); 16]> = SmallVec::new();
        for sub in 0..num_faces {
            pos.fill(false);
            for (bit_idx, &var_idx) in rel_vars.iter().enumerate() {
                if ((sub >> bit_idx) & 1) != 0 {
                    pos[var_idx] = true;
                }
            }
            active.clear();
            let mut sig = 0u64;
            for (idx, op) in ops.iter().enumerate() {
                if op.guard_slice().iter().all(|&g| pos[g as usize]) {
                    sig |= 1u64 << idx;
                    if core::mem::replace(&mut pos[op.sources[0] as usize], false) {
                        for &d in op.target_slice() {
                            pos[d as usize] = true;
                        }
                    }
                    active.push(CompactOp::from_slices(
                        op.src_slice(),
                        &[],
                        op.target_slice(),
                    ));
                }
            }
            let mat_hash = if let Some((_, cached)) = sig_cache.iter().find(|(s, _)| *s == sig) {
                *cached
            } else {
                let mh = NatMatrix::from_d0_ops(&active, width).hash.0;
                sig_cache.push((sig, mh));
                mh
            };
            h.write_u64(sub as u64);
            h.write_bytes(&mat_hash);
        }
    } else {
        let mut sig_cache: FxHashMap<SmallVec<[u64; 2]>, [u8; 16]> = FxHashMap::default();
        let sig_words = ops.len().div_ceil(64).max(1);
        for sub in 0..num_faces {
            pos.fill(false);
            for (bit_idx, &var_idx) in rel_vars.iter().enumerate() {
                if ((sub >> bit_idx) & 1) != 0 {
                    pos[var_idx] = true;
                }
            }
            active.clear();
            let mut sig: SmallVec<[u64; 2]> = smallvec::smallvec![0u64; sig_words];
            for (idx, op) in ops.iter().enumerate() {
                if op.guard_slice().iter().all(|&g| pos[g as usize]) {
                    sig[idx / 64] |= 1u64 << (idx % 64);
                    if core::mem::replace(&mut pos[op.sources[0] as usize], false) {
                        for &d in op.target_slice() {
                            pos[d as usize] = true;
                        }
                    }
                    active.push(CompactOp::from_slices(
                        op.src_slice(),
                        &[],
                        op.target_slice(),
                    ));
                }
            }
            let mat_hash = if let Some(&cached) = sig_cache.get(&sig) {
                cached
            } else {
                let mh = NatMatrix::from_d0_ops(&active, width).hash.0;
                sig_cache.insert(sig, mh);
                mh
            };
            h.write_u64(sub as u64);
            h.write_bytes(&mat_hash);
        }
    }

    h.finish().0
}

struct WorkerPartial {
    counts: BTreeMap<EngineClass, (u64, Vec<String>)>,
    hier_counts: [u64; 4],
    hier_samples: [Vec<String>; 4],
    total_decoded: u64,
    decode_errors: u64,
    d0_total: u64,
    d0_classes: FxHashMap<[u8; 16], (u64, Nat)>,
    gf_total: u64,
    gf_classes: FxHashMap<[u8; 16], (u64, Nat)>,
}

fn run_census_chunk(
    chunk_start: Nat,
    chunk_count: u64,
    limits: &Limits,
    sample_cap: usize,
    with_quotient: bool,
) -> WorkerPartial {
    let mut counts: BTreeMap<EngineClass, (u64, Vec<String>)> = BTreeMap::new();
    let mut hier_counts = [0u64; 4];
    let mut hier_samples: [Vec<String>; 4] = std::array::from_fn(|_| Vec::new());
    let mut total_decoded = 0u64;
    let mut decode_errors = 0u64;
    let mut d0_total = 0u64;
    let mut d0_classes: FxHashMap<[u8; 16], (u64, Nat)> = FxHashMap::default();
    let mut gf_total = 0u64;
    let mut gf_classes: FxHashMap<[u8; 16], (u64, Nat)> = FxHashMap::default();
    let mut pid = chunk_start;

    for _ in 0..chunk_count {
        match decode(&pid, limits, None).and_then(|nodes| lower_tree(&nodes)) {
            Ok(ir) => {
                total_decoded += 1;
                let cls = classify_region_engine(&ir);
                let entry = counts.entry(cls).or_insert_with(|| (0, Vec::new()));
                entry.0 += 1;
                if entry.1.len() < sample_cap {
                    entry.1.push(pid.to_decimal_string());
                }
                if matches!(cls, EngineClass::Hierarchical(_)) {
                    let hcls = classify_hierarchy_kind(&ir);
                    let slot = hierarchy_slot(hcls);
                    hier_counts[slot] += 1;
                    if hier_samples[slot].len() < sample_cap {
                        hier_samples[slot].push(pid.to_decimal_string());
                    }
                }
                if with_quotient {
                    match cls {
                        EngineClass::PureD0Unguarded => {
                            d0_total += 1;
                            let h = pure_d0_quotient_hash(&ir);
                            d0_classes
                                .entry(h)
                                .and_modify(|e| e.0 += 1)
                                .or_insert_with(|| (1, pid.clone()));
                        }
                        EngineClass::GuardFlowD0 => {
                            gf_total += 1;
                            let h = guard_flow_quotient_hash(&ir);
                            gf_classes
                                .entry(h)
                                .and_modify(|e| e.0 += 1)
                                .or_insert_with(|| (1, pid.clone()));
                        }
                        _ => {}
                    }
                }
            }
            Err(_) => {
                decode_errors += 1;
            }
        }
        pid = pid.add_u64(1);
    }

    WorkerPartial {
        counts,
        hier_counts,
        hier_samples,
        total_decoded,
        decode_errors,
        d0_total,
        d0_classes,
        gf_total,
        gf_classes,
    }
}

fn build_top_classes(map: FxHashMap<[u8; 16], (u64, Nat)>) -> (u64, Vec<QuotientClass>) {
    let unique = map.len() as u64;
    let mut entries: Vec<([u8; 16], u64, Nat)> =
        map.into_iter().map(|(h, (c, p))| (h, c, p)).collect();
    entries.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.2.cmp(&b.2)));
    entries.truncate(QUOTIENT_TOP_K);
    let top = entries
        .into_iter()
        .map(|(h, count, min_pid)| QuotientClass {
            hash_hex: hash_to_hex(&h),
            count,
            min_pid: min_pid.to_decimal_string(),
        })
        .collect();
    (unique, top)
}

/// Decode and classify `count` consecutive PIDs starting from `start` under `limits`.
#[must_use]
pub fn run_census(start: &Nat, count: u64, limits: &Limits, sample_cap: usize) -> CensusReport {
    run_census_with_options(start, count, limits, sample_cap, None, false)
}

/// Decode and classify `count` consecutive PIDs with optional multi-threading and structural quotienting.
#[must_use]
pub fn run_census_with_options(
    start: &Nat,
    count: u64,
    limits: &Limits,
    sample_cap: usize,
    threads: Option<usize>,
    with_quotient: bool,
) -> CensusReport {
    let t0 = Instant::now();
    let num_threads = if count == 0 {
        1
    } else {
        let requested = threads.unwrap_or_else(|| {
            if count >= 20_000 {
                std::thread::available_parallelism()
                    .map(|n| n.get())
                    .unwrap_or(1)
            } else {
                1
            }
        });
        requested.max(1).min(count as usize)
    };

    let partials: Vec<WorkerPartial> = if num_threads == 1 {
        vec![run_census_chunk(
            start.clone(),
            count,
            limits,
            sample_cap,
            with_quotient,
        )]
    } else {
        let base = count / (num_threads as u64);
        let rem = count % (num_threads as u64);
        std::thread::scope(|s| {
            let mut handles = Vec::with_capacity(num_threads);
            for i in 0..num_threads {
                let idx = i as u64;
                let sub_len = base + u64::from(idx < rem);
                let off = idx * base + idx.min(rem);
                let chunk_start = start.add_u64(off);
                handles.push(s.spawn(move || {
                    run_census_chunk(chunk_start, sub_len, limits, sample_cap, with_quotient)
                }));
            }
            handles
                .into_iter()
                .map(|h| h.join().expect("census worker thread panicked"))
                .collect()
        })
    };

    let mut counts: BTreeMap<EngineClass, (u64, Vec<String>)> = BTreeMap::new();
    let mut hier_counts = [0u64; 4];
    let mut hier_samples: [Vec<String>; 4] = std::array::from_fn(|_| Vec::new());
    let mut total_decoded = 0u64;
    let mut decode_errors = 0u64;
    let mut d0_total = 0u64;
    let mut d0_map: FxHashMap<[u8; 16], (u64, Nat)> = FxHashMap::default();
    let mut gf_total = 0u64;
    let mut gf_map: FxHashMap<[u8; 16], (u64, Nat)> = FxHashMap::default();

    for p in partials {
        total_decoded += p.total_decoded;
        decode_errors += p.decode_errors;
        for (cls, (cnt, samples)) in p.counts {
            let entry = counts.entry(cls).or_insert_with(|| (0, Vec::new()));
            entry.0 += cnt;
            if entry.1.len() < sample_cap {
                let need = sample_cap - entry.1.len();
                entry.1.extend(samples.into_iter().take(need));
            }
        }
        for slot in 0..4 {
            hier_counts[slot] += p.hier_counts[slot];
            if hier_samples[slot].len() < sample_cap {
                let need = sample_cap - hier_samples[slot].len();
                hier_samples[slot].extend(p.hier_samples[slot].iter().take(need).cloned());
            }
        }
        if with_quotient {
            d0_total += p.d0_total;
            for (h, (cnt, min_pid)) in p.d0_classes {
                d0_map
                    .entry(h)
                    .and_modify(|e| {
                        e.0 += cnt;
                        if min_pid < e.1 {
                            e.1 = min_pid.clone();
                        }
                    })
                    .or_insert((cnt, min_pid));
            }
            gf_total += p.gf_total;
            for (h, (cnt, min_pid)) in p.gf_classes {
                gf_map
                    .entry(h)
                    .and_modify(|e| {
                        e.0 += cnt;
                        if min_pid < e.1 {
                            e.1 = min_pid.clone();
                        }
                    })
                    .or_insert((cnt, min_pid));
            }
        }
    }

    let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
    let pids_per_sec = if elapsed_ms > 0.0 {
        (total_decoded as f64) / (elapsed_ms / 1000.0)
    } else {
        0.0
    };

    let denom = total_decoded.max(1) as f64;
    let mut classes: Vec<CensusClassStats> = counts
        .into_iter()
        .map(|(class, (cnt, samples))| CensusClassStats {
            class,
            label: class.label(),
            count: cnt,
            percentage: if total_decoded == 0 {
                0.0
            } else {
                (cnt as f64) * 100.0 / denom
            },
            samples,
        })
        .collect();
    classes.sort_by(|a, b| b.count.cmp(&a.count).then_with(|| a.class.cmp(&b.class)));

    let hier_total: u64 = hier_counts.iter().sum();
    let hierarchy_breakdown = if hier_total == 0 {
        Vec::new()
    } else {
        let variants = [
            (HierarchyClass::PureD0Tree, "PureD0Tree"),
            (HierarchyClass::AutonomousCalls, "AutonomousCalls"),
            (HierarchyClass::ConstantTimerLinear, "ConstantTimerLinear"),
            (HierarchyClass::GeneralHierarchical, "GeneralHierarchical"),
        ];
        let mut list: Vec<HierarchyBreakdownStats> = variants
            .into_iter()
            .enumerate()
            .filter(|(idx, _)| hier_counts[*idx] > 0)
            .map(|(idx, (class, label))| {
                let cnt = hier_counts[idx];
                HierarchyBreakdownStats {
                    class,
                    label: label.to_string(),
                    count: cnt,
                    percentage: (cnt as f64) * 100.0 / (hier_total as f64),
                    total_percentage: (cnt as f64) * 100.0 / denom,
                    samples: std::mem::take(&mut hier_samples[idx]),
                }
            })
            .collect();
        list.sort_by(|a, b| {
            b.count
                .cmp(&a.count)
                .then_with(|| hierarchy_slot(a.class).cmp(&hierarchy_slot(b.class)))
        });
        list
    };

    let quotient = if with_quotient {
        let (d0_unique_matrices, d0_top_classes) = build_top_classes(d0_map);
        let (guard_flow_unique_classes, guard_flow_top_classes) = build_top_classes(gf_map);
        Some(QuotientSummary {
            d0_total,
            d0_unique_matrices,
            d0_top_classes,
            guard_flow_total: gf_total,
            guard_flow_unique_classes,
            guard_flow_top_classes,
        })
    } else {
        None
    };

    CensusReport {
        start: start.clone(),
        count,
        total_decoded,
        decode_errors,
        elapsed_ms,
        pids_per_sec,
        classes,
        hierarchy_breakdown,
        quotient,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use blind_ir::{region_from_flat_ops, CompactOp};

    #[test]
    fn classify_covers_core_engine_classes() {
        let noop = region_from_flat_ops(Vec::new(), 0);
        assert_eq!(classify_region_engine(&noop), EngineClass::TrivialNoOp);

        let ir_d0 = lower_tree(&decode(&Nat::from_u64(7), &Limits::d0(), None).unwrap()).unwrap();
        assert_eq!(classify_region_engine(&ir_d0), EngineClass::PureD0Unguarded);

        let gf = region_from_flat_ops(vec![CompactOp::from_slices(&[0], &[1], &[2])], 3);
        assert_eq!(classify_region_engine(&gf), EngineClass::GuardFlowD0);

        let nr = region_from_flat_ops(vec![CompactOp::from_slices(&[0, 1], &[], &[2])], 3);
        assert_eq!(classify_region_engine(&nr), EngineClass::NonrenewableL0);

        let ir_1771 =
            lower_tree(&decode(&Nat::from_u64(1771), &Limits::l0(), None).unwrap()).unwrap();
        assert_eq!(
            classify_region_engine(&ir_1771),
            EngineClass::ResourceLoopDeltaClosed
        );

        let auto_d0 = region_from_flat_ops(
            vec![
                CompactOp::from_slices(&[0, 1], &[], &[2]),
                CompactOp::from_slices(&[1], &[], &[3]),
                CompactOp::from_slices(&[3], &[], &[1]),
            ],
            4,
        );
        assert_eq!(
            classify_region_engine(&auto_d0),
            EngineClass::ResourceLoopAutonomousD0
        );

        let ir_call =
            lower_tree(&decode(&Nat::from_u64(19), &Limits::default(), None).unwrap()).unwrap();
        assert_eq!(
            classify_region_engine(&ir_call),
            EngineClass::Hierarchical(1)
        );
    }

    #[test]
    fn run_census_sums_cleanly() {
        let report = run_census(&Nat::from_u64(1), 200, &Limits::l0(), 3);
        assert_eq!(report.total_decoded, 200);
        assert_eq!(report.decode_errors, 0);
        assert!(report.hierarchy_breakdown.is_empty());
        let sum: u64 = report.classes.iter().map(|c| c.count).sum();
        assert_eq!(sum, 200);
        for c in &report.classes {
            assert!(c.samples.len() <= 3);
            assert!(!c.samples.is_empty());
        }

        let canon = run_census(&Nat::from_u64(1), 200, &Limits::default(), 3);
        let hier_class_sum: u64 = canon
            .classes
            .iter()
            .filter(|c| matches!(c.class, EngineClass::Hierarchical(_)))
            .map(|c| c.count)
            .sum();
        assert!(hier_class_sum > 0);
        let hier_sub_sum: u64 = canon.hierarchy_breakdown.iter().map(|h| h.count).sum();
        assert_eq!(hier_sub_sum, hier_class_sum);
        assert!(canon.quotient.is_none());
    }

    #[test]
    fn parallel_census_matches_single_thread_and_computes_quotients() {
        let single =
            run_census_with_options(&Nat::from_u64(1), 500, &Limits::l0(), 4, Some(1), true);
        let parallel =
            run_census_with_options(&Nat::from_u64(1), 500, &Limits::l0(), 4, Some(4), true);
        assert_eq!(single.total_decoded, parallel.total_decoded);
        assert_eq!(single.decode_errors, parallel.decode_errors);
        assert_eq!(single.classes.len(), parallel.classes.len());
        for (a, b) in single.classes.iter().zip(parallel.classes.iter()) {
            assert_eq!(a.class, b.class);
            assert_eq!(a.count, b.count);
            assert_eq!(a.samples, b.samples);
        }
        assert_eq!(single.quotient, parallel.quotient);

        let q = parallel.quotient.expect("quotient should be present");
        let d0_cnt = parallel
            .classes
            .iter()
            .find(|c| c.class == EngineClass::PureD0Unguarded)
            .map_or(0, |c| c.count);
        let gf_cnt = parallel
            .classes
            .iter()
            .find(|c| c.class == EngineClass::GuardFlowD0)
            .map_or(0, |c| c.count);
        assert_eq!(q.d0_total, d0_cnt);
        assert_eq!(q.guard_flow_total, gf_cnt);
        assert!(q.d0_unique_matrices > 0 && q.d0_unique_matrices <= q.d0_total);
        assert!(q.d0_top_classes.len() <= 10);
        for w in q.d0_top_classes.windows(2) {
            assert!(w[0].count >= w[1].count);
            if w[0].count == w[1].count {
                let p0 = Nat::from_decimal_str(&w[0].min_pid).unwrap();
                let p1 = Nat::from_decimal_str(&w[1].min_pid).unwrap();
                assert!(p0 <= p1);
            }
        }
    }

    #[test]
    fn guard_flow_quotient_collapses_equiv_and_falls_back_above_8_rel_vars() {
        // Two syntactically different GuardFlow programs with identical face-matrix mapping:
        // Program A: (0|1->2)
        // Program B: (0|1->2), (0|1->2) (second op never fires after first moves 0->2? Wait:
        // if x0 is emptied on first op, second op also reads x0=0, so same matrix!)
        let ir_a = region_from_flat_ops(vec![CompactOp::from_slices(&[0], &[1], &[2])], 3);
        let ir_b = region_from_flat_ops(
            vec![
                CompactOp::from_slices(&[0], &[1], &[2]),
                CompactOp::from_slices(&[0], &[1], &[2]),
            ],
            3,
        );
        assert_ne!(ir_a.ir_hash, ir_b.ir_hash);
        assert_eq!(
            guard_flow_quotient_hash(&ir_a),
            guard_flow_quotient_hash(&ir_b)
        );

        // 9 guard-relevant variables -> fallback to IrHash
        let ops_9: Vec<CompactOp> = (0u32..9)
            .map(|i| CompactOp::from_slices(&[i], &[i], &[(i + 1) % 9]))
            .collect();
        let ir_9 = region_from_flat_ops(ops_9, 9);
        assert_eq!(guard_flow_quotient_hash(&ir_9), ir_9.ir_hash.0);
    }
}
