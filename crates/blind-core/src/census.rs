use crate::hierarchy::lift::{classify_hierarchy_kind, HierarchyClass};
use blind_bigint::Nat;
use blind_codec::{decode, Limits};
use blind_ir::{
    classify_l0_topology, find_synchronized_pair, lower_tree, prune_dead_at_cut, CompactOp,
    L0Topology, RegionIr, ResourceLoopKind,
};
use core::fmt;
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

/// Decode and classify `count` consecutive PIDs starting from `start` under `limits`.
#[must_use]
pub fn run_census(start: &Nat, count: u64, limits: &Limits, sample_cap: usize) -> CensusReport {
    let t0 = Instant::now();
    let mut counts: BTreeMap<EngineClass, (u64, Vec<String>)> = BTreeMap::new();
    let mut hier_counts = [0u64; 4];
    let mut hier_samples: [Vec<String>; 4] = std::array::from_fn(|_| Vec::new());
    let mut total_decoded = 0u64;
    let mut decode_errors = 0u64;
    let mut pid = start.clone();

    for _ in 0..count {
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
            }
            Err(_) => {
                decode_errors += 1;
            }
        }
        pid = pid.add_u64(1);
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

    CensusReport {
        start: start.clone(),
        count,
        total_decoded,
        decode_errors,
        elapsed_ms,
        pids_per_sec,
        classes,
        hierarchy_breakdown,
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
    }
}
