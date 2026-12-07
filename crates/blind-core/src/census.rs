use crate::d0::leaf_matrix::compile_leaf_matrix;
use crate::d0::matrix::NatMatrix;
use crate::hierarchy::lift::{classify_hierarchy_kind, HierarchyClass};
use crate::hierarchy::macro_lower::is_macro_lowerable;
use crate::hierarchy::partial_auto::{
    is_finite_prefix_controller_region, is_idempotent_call_region, is_partial_auto_extractable,
};
use crate::l0::cone_unroll::is_cone_closed_l0;
use crate::l0::grading::{compile_grading_plan, KerFaceKind};
use crate::l0::periodic_block::{analyze_core_outer_quotient, is_outer_d0_quotient_covered};
use blind_bigint::Nat;
use blind_codec::{decode, Limits};
use blind_ir::{
    classify_l0_topology, find_synchronized_pair, has_finite_prefix_to_covered, lower_tree,
    prune_coexistence_prefix, prune_dead_at_cut, prune_post_pass1, CompactOp, L0Topology, RegionIr,
    RegionItem, ResourceLoopKind,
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
    PostPass1PrefixL0,
    GradedKerFaceL0,
    OuterD0QuotientL0,
    ConeClosedL0,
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
            Self::PostPass1PrefixL0 => "PostPass1PrefixL0".to_string(),
            Self::GradedKerFaceL0 => "GradedKerFaceL0".to_string(),
            Self::OuterD0QuotientL0 => "OuterD0QuotientL0".to_string(),
            Self::ConeClosedL0 => "ConeClosedL0".to_string(),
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

/// Sub-class aggregate metrics for Wave 18 L0 coverage & remaining `GeneralL0` frontier.
#[derive(Debug, Clone, PartialEq)]
pub struct L0FrontierStats {
    pub label: String,
    pub count: u64,
    pub percentage: f64,
    pub total_percentage: f64,
    pub samples: Vec<String>,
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
    pub l0_frontier: Vec<L0FrontierStats>,
    pub quotient: Option<QuotientSummary>,
}

fn is_bounded_macro_l0(ir: &RegionIr) -> bool {
    if !ir.has_calls || ir.width == 0 || ir.width > 128 {
        return false;
    }
    let (mut events, mut calls, mut emitted) = (0usize, 0usize, 0usize);
    for item in &ir.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                events += ops.len();
                emitted += ops.len();
            }
            RegionItem::CallNode { child, .. } => {
                let Some(ops) = child.flat_ops().filter(|_| !child.has_calls) else {
                    return false;
                };
                if ops.len() != 1 {
                    return false;
                }
                calls += 1;
                events += 3;
                emitted += 7;
            }
        }
        if events > 256 || calls > 12 || emitted > 512 {
            return false;
        }
    }
    calls > 0
}

const HIER_SUB_SLOTS: usize = 8;

fn hierarchy_sub_slot(ir: &RegionIr, cls: HierarchyClass) -> usize {
    match cls {
        HierarchyClass::PureD0Tree => 0,
        HierarchyClass::AutonomousCalls => 1,
        HierarchyClass::ConstantTimerLinear => 2,
        HierarchyClass::GeneralHierarchical
            if is_bounded_macro_l0(ir) || is_macro_lowerable(ir) =>
        {
            3
        }
        HierarchyClass::GeneralHierarchical if is_partial_auto_extractable(ir) => 4,
        HierarchyClass::GeneralHierarchical if is_idempotent_call_region(ir) => 5,
        HierarchyClass::GeneralHierarchical if is_finite_prefix_controller_region(ir) => 6,
        HierarchyClass::GeneralHierarchical => 7,
    }
}

fn hierarchy_label_rank(label: &str) -> usize {
    match label {
        "PureD0Tree" => 0,
        "AutonomousCalls" => 1,
        "ConstantTimerLinear" => 2,
        "BoundedMacroL0" => 3,
        "PartialAutonomousCalls" => 4,
        "IdempotentCallSummary" => 5,
        "FinitePrefixController" => 6,
        _ => 7,
    }
}

const L0_FRONTIER_LABELS: [&str; 7] = [
    "GradedKerFacePureD0",
    "GradedKerFaceCoveredL0",
    "OuterD0Disjoint",
    "OuterD0DownstreamCore",
    "GeneralL0GradedResidual",
    "GeneralL0GuardedCoupled",
    "GeneralL0UnguardedCoupled",
];

/// Classify a `RegionIr` into its execution engine family without cooking matrices.
#[must_use]
pub fn classify_region_engine(ir: &RegionIr) -> EngineClass {
    classify_region_engine_with_l0_slot(ir).0
}

fn classify_region_engine_with_l0_slot(ir: &RegionIr) -> (EngineClass, Option<usize>) {
    if ir.depth > 0 || ir.has_calls {
        return (EngineClass::Hierarchical(ir.depth.max(1)), None);
    }
    let Some(ops) = ir.flat_ops() else {
        return (EngineClass::TrivialNoOp, None);
    };
    if ops.is_empty() || ir.width == 0 {
        return (EngineClass::TrivialNoOp, None);
    }
    if !ir.has_deltas {
        let cls = if ir.has_guards {
            EngineClass::GuardFlowD0
        } else {
            EngineClass::PureD0Unguarded
        };
        return (cls, None);
    }
    match classify_l0_topology(ops, ir.width) {
        L0Topology::PureD0 => {
            let pruned = prune_dead_at_cut(ops, ir.width);
            let cls = if pruned.iter().any(|op| op.nguard > 0) {
                EngineClass::GuardFlowD0
            } else {
                EngineClass::PureD0Unguarded
            };
            (cls, None)
        }
        L0Topology::Nonrenewable => (EngineClass::NonrenewableL0, None),
        L0Topology::FiniteSupply { .. } => (EngineClass::FiniteSupplyL0, None),
        L0Topology::ResourceLoop { kind, .. } => {
            let cls = match kind {
                ResourceLoopKind::DeltaClosed => EngineClass::ResourceLoopDeltaClosed,
                ResourceLoopKind::AutonomousD0 => EngineClass::ResourceLoopAutonomousD0,
                ResourceLoopKind::Mixed => EngineClass::ResourceLoopMixed,
            };
            (cls, None)
        }
        L0Topology::GeneralL0 => {
            let pruned = prune_dead_at_cut(ops, ir.width);
            if is_synchronized_pair_covered(&pruned, ir.width, pruned.len() < ops.len()) {
                return (EngineClass::SynchronizedPairL0, None);
            }
            if is_post_pass1_or_finite_prefix_covered(&pruned, ir.width) {
                return (EngineClass::PostPass1PrefixL0, None);
            }
            let gplan = compile_grading_plan(&pruned, ir.width);
            if let Some(ref gp) = gplan {
                match gp.final_kind {
                    KerFaceKind::PureD0 => return (EngineClass::GradedKerFaceL0, Some(0)),
                    KerFaceKind::CoveredL0 => return (EngineClass::GradedKerFaceL0, Some(1)),
                    KerFaceKind::ReducedDelta => {}
                }
            }
            if is_outer_d0_quotient_covered(&pruned, ir.width) {
                let slot = if analyze_core_outer_quotient(&pruned, ir.width)
                    .disjoint_components
                    .len()
                    >= 2
                {
                    2
                } else {
                    3
                };
                return (EngineClass::OuterD0QuotientL0, Some(slot));
            }
            if is_cone_closed_l0(&pruned, ir.width) {
                return (EngineClass::ConeClosedL0, None);
            }
            let slot = if gplan.is_some() {
                4
            } else if pruned.iter().any(|o| o.nguard > 0) {
                5
            } else {
                6
            };
            (EngineClass::GeneralL0, Some(slot))
        }
    }
}

fn is_post_pass1_or_finite_prefix_covered(pruned: &[CompactOp], width: usize) -> bool {
    if let Some(tail) = prune_post_pass1(pruned, width) {
        if !matches!(classify_l0_topology(&tail, width), L0Topology::GeneralL0)
            || is_synchronized_pair_covered(&tail, width, true)
        {
            return true;
        }
    }
    if let Some((_, tail)) = prune_coexistence_prefix(pruned, width) {
        if !matches!(classify_l0_topology(&tail, width), L0Topology::GeneralL0)
            || is_synchronized_pair_covered(&tail, width, true)
            || has_finite_prefix_to_covered(&tail, width)
        {
            return true;
        }
    }
    has_finite_prefix_to_covered(pruned, width)
}

fn is_synchronized_pair_covered(ops: &[CompactOp], width: usize, mut recheck: bool) -> bool {
    let mut cur_buf: Vec<CompactOp>;
    let mut cur: &[CompactOp] = ops;
    loop {
        if recheck {
            match classify_l0_topology(cur, width) {
                L0Topology::PureD0
                | L0Topology::Nonrenewable
                | L0Topology::FiniteSupply { .. }
                | L0Topology::ResourceLoop { .. } => return true,
                L0Topology::GeneralL0 => {}
            }
        }
        let Some((u, v)) = find_synchronized_pair(cur, width) else {
            return false;
        };
        let mut next = Vec::with_capacity(cur.len());
        for &op in cur {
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
        cur_buf = prune_dead_at_cut(&next, width);
        cur = &cur_buf;
        recheck = true;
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

/// Compute canonical ROBDD `LeafMatrixHash` fingerprint for `GuardFlowD0` when
/// guard-relevant variables `<= 8`, falling back to `IrHash` otherwise.
fn guard_flow_quotient_hash(ir: &RegionIr) -> [u8; 16] {
    let raw_ops = ir.flat_ops().unwrap_or(&[]);
    let pruned_buf;
    let ops = if ir.has_deltas {
        pruned_buf = prune_dead_at_cut(raw_ops, ir.width);
        &pruned_buf[..]
    } else {
        raw_ops
    };
    compile_leaf_matrix(ops, ir.width, GUARD_FLOW_QUOTIENT_MAX_REL_VARS)
        .map_or(ir.ir_hash.0, |lm| lm.hash.0)
}

struct WorkerPartial {
    counts: BTreeMap<EngineClass, (u64, Vec<String>)>,
    hier_counts: [u64; HIER_SUB_SLOTS],
    hier_samples: [Vec<String>; HIER_SUB_SLOTS],
    l0_counts: [u64; 7],
    l0_samples: [Vec<String>; 7],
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
    let mut hier_counts = [0u64; HIER_SUB_SLOTS];
    let mut hier_samples: [Vec<String>; HIER_SUB_SLOTS] = std::array::from_fn(|_| Vec::new());
    let mut l0_counts = [0u64; 7];
    let mut l0_samples: [Vec<String>; 7] = std::array::from_fn(|_| Vec::new());
    let mut total_decoded = 0u64;
    let mut decode_errors = 0u64;
    let mut d0_total = 0u64;
    let mut d0_classes: FxHashMap<[u8; 16], (u64, Nat)> = FxHashMap::default();
    let mut gf_total = 0u64;
    let mut gf_classes: FxHashMap<[u8; 16], (u64, Nat)> = FxHashMap::default();
    let fast_l0 = limits.max_depth == Some(0) && !with_quotient;
    if fast_l0 {
        if let Some(start_u64) = chunk_start.to_u64() {
            if start_u64.checked_add(chunk_count).is_some() {
                for offset in 0..chunk_count {
                    let p = start_u64 + offset;
                    if let Some(cls) = crate::l0::fast_census::try_classify_l0_u64_fast(
                        p,
                        limits.max_deltas,
                        limits.max_variables,
                    ) {
                        total_decoded += 1;
                        let entry = counts.entry(cls).or_insert_with(|| (0, Vec::new()));
                        entry.0 += 1;
                        if entry.1.len() < sample_cap {
                            entry.1.push(p.to_string());
                        }
                        continue;
                    }
                    let nat_p = Nat::from_u64(p);
                    match decode(&nat_p, limits, None).and_then(|nodes| lower_tree(&nodes)) {
                        Ok(ir) => {
                            total_decoded += 1;
                            let (cls, l0_slot) = classify_region_engine_with_l0_slot(&ir);
                            let entry = counts.entry(cls).or_insert_with(|| (0, Vec::new()));
                            entry.0 += 1;
                            if entry.1.len() < sample_cap {
                                entry.1.push(p.to_string());
                            }
                            if let Some(slot) = l0_slot {
                                l0_counts[slot] += 1;
                                if l0_samples[slot].len() < sample_cap {
                                    l0_samples[slot].push(p.to_string());
                                }
                            }
                        }
                        Err(_) => decode_errors += 1,
                    }
                }
                return WorkerPartial {
                    counts,
                    hier_counts,
                    hier_samples,
                    l0_counts,
                    l0_samples,
                    total_decoded,
                    decode_errors,
                    d0_total,
                    d0_classes,
                    gf_total,
                    gf_classes,
                };
            }
        }
    }
    let mut pid = chunk_start;

    for _ in 0..chunk_count {
        match decode(&pid, limits, None).and_then(|nodes| lower_tree(&nodes)) {
            Ok(ir) => {
                total_decoded += 1;
                let (cls, l0_slot) = classify_region_engine_with_l0_slot(&ir);
                let entry = counts.entry(cls).or_insert_with(|| (0, Vec::new()));
                entry.0 += 1;
                if entry.1.len() < sample_cap {
                    entry.1.push(pid.to_decimal_string());
                }
                if let Some(slot) = l0_slot {
                    l0_counts[slot] += 1;
                    if l0_samples[slot].len() < sample_cap {
                        l0_samples[slot].push(pid.to_decimal_string());
                    }
                }
                if matches!(cls, EngineClass::Hierarchical(_)) {
                    let hcls = classify_hierarchy_kind(&ir);
                    let slot = hierarchy_sub_slot(&ir, hcls);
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
        l0_counts,
        l0_samples,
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
    let mut hier_counts = [0u64; HIER_SUB_SLOTS];
    let mut hier_samples: [Vec<String>; HIER_SUB_SLOTS] = std::array::from_fn(|_| Vec::new());
    let mut l0_counts = [0u64; 7];
    let mut l0_samples: [Vec<String>; 7] = std::array::from_fn(|_| Vec::new());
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
        for slot in 0..HIER_SUB_SLOTS {
            hier_counts[slot] += p.hier_counts[slot];
            if hier_samples[slot].len() < sample_cap {
                let need = sample_cap - hier_samples[slot].len();
                hier_samples[slot].extend(p.hier_samples[slot].iter().take(need).cloned());
            }
        }
        for slot in 0..7 {
            l0_counts[slot] += p.l0_counts[slot];
            if l0_samples[slot].len() < sample_cap {
                let need = sample_cap - l0_samples[slot].len();
                l0_samples[slot].extend(p.l0_samples[slot].iter().take(need).cloned());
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
            (HierarchyClass::GeneralHierarchical, "BoundedMacroL0"),
            (
                HierarchyClass::GeneralHierarchical,
                "PartialAutonomousCalls",
            ),
            (HierarchyClass::GeneralHierarchical, "IdempotentCallSummary"),
            (
                HierarchyClass::GeneralHierarchical,
                "FinitePrefixController",
            ),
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
                .then_with(|| hierarchy_label_rank(&a.label).cmp(&hierarchy_label_rank(&b.label)))
        });
        list
    };

    let l0_total: u64 = l0_counts.iter().sum();
    let l0_frontier = if l0_total == 0 {
        Vec::new()
    } else {
        let mut list: Vec<L0FrontierStats> = L0_FRONTIER_LABELS
            .into_iter()
            .enumerate()
            .filter(|(idx, _)| l0_counts[*idx] > 0)
            .map(|(idx, label)| {
                let cnt = l0_counts[idx];
                L0FrontierStats {
                    label: label.to_string(),
                    count: cnt,
                    percentage: (cnt as f64) * 100.0 / (l0_total as f64),
                    total_percentage: (cnt as f64) * 100.0 / denom,
                    samples: std::mem::take(&mut l0_samples[idx]),
                }
            })
            .collect();
        list.sort_by(|a, b| b.count.cmp(&a.count).then_with(|| a.label.cmp(&b.label)));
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
        l0_frontier,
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

        let canon = run_census(&Nat::from_u64(1), 1000, &Limits::default(), 3);
        let hier_class_sum: u64 = canon
            .classes
            .iter()
            .filter(|c| matches!(c.class, EngineClass::Hierarchical(_)))
            .map(|c| c.count)
            .sum();
        assert!(hier_class_sum > 0);
        let hier_sub_sum: u64 = canon.hierarchy_breakdown.iter().map(|h| h.count).sum();
        assert_eq!(hier_sub_sum, hier_class_sum);
        assert!(canon
            .hierarchy_breakdown
            .iter()
            .any(|h| h.label == "BoundedMacroL0" && h.count > 0));
        assert!(canon.quotient.is_none());
        for pid in [526u64, 528, 570] {
            let nodes = decode(&Nat::from_u64(pid), &Limits::default(), None).unwrap();
            let ir = lower_tree(&nodes).unwrap();
            assert_eq!(
                classify_hierarchy_kind(&ir),
                HierarchyClass::GeneralHierarchical
            );
            assert!(is_bounded_macro_l0(&ir));
        }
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
