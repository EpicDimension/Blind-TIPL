pub mod decompose;
pub mod hash;
pub mod ir;
pub mod lower;

pub use decompose::{
    classify_l0_topology, decompose_region, find_synchronized_pair, prune_dead_at_cut,
    ComponentPart, L0Topology, RegionDecomposition, ResourceLoopKind,
};
pub use hash::{Hasher128, IrHash};
pub use ir::{CompactOp, PortSignature, RegionIr, RegionItem};
pub use lower::{lower_tree, region_from_flat_ops};

#[cfg(test)]
mod tests {
    use super::*;
    use blind_bigint::Nat;
    use blind_codec::{decode, translate, Limits};

    #[test]
    fn ir_hash_decoupled_from_limits_and_pid() {
        let l0_pid = Nat::from_u64(343);
        let can_pid = translate(&l0_pid, &Limits::l0(), &Limits::default()).unwrap();
        assert_eq!(can_pid, Nat::from_u64(507));

        let ir_l0 = lower_tree(&decode(&l0_pid, &Limits::l0(), None).unwrap()).unwrap();
        let ir_can = lower_tree(&decode(&can_pid, &Limits::default(), None).unwrap()).unwrap();
        assert_eq!(ir_l0.ir_hash, ir_can.ir_hash);
    }

    #[test]
    fn topology_distinguishes_type_a_and_type_b() {
        // PID 1771 in L0: delta(d, e) -> ... closing loop through D0 chain (Type A)
        let tree_1771 = decode(&Nat::from_u64(1771), &Limits::l0(), None).unwrap();
        let ir_1771 = lower_tree(&tree_1771).unwrap();
        let decomp = decompose_region(&ir_1771);
        for part in &decomp.parts {
            if let Some(ops) = part.region.flat_ops() {
                let topo = classify_l0_topology(ops, part.region.width);
                assert!(
                    matches!(
                        topo,
                        L0Topology::ResourceLoop {
                            kind: ResourceLoopKind::DeltaClosed,
                            ..
                        } | L0Topology::FiniteSupply { .. }
                            | L0Topology::Nonrenewable
                    ),
                    "unexpected topology for 1771: {topo:?}"
                );
            }
        }

        // Autonomous D0 cycle feeding a delta: (0,1 -> 2), (3 -> 4), (4 -> 3), wait -> (0,3->5)
        let ops_type_b = vec![
            CompactOp::from_slices(&[0, 3], &[], &[5]),
            CompactOp::from_slices(&[3], &[], &[4]),
            CompactOp::from_slices(&[4], &[], &[3]),
        ];
        assert!(matches!(
            classify_l0_topology(&ops_type_b, 6),
            L0Topology::ResourceLoop {
                kind: ResourceLoopKind::AutonomousD0,
                ..
            }
        ));
    }
}
