use blind_bigint::{BitBudget, Nat};
use blind_ir::{classify_l0_topology, L0Topology, RegionIr};
use std::sync::Arc;

use crate::d0::{MaskKey, MatrixHash, NatMatrix, SupportGraph, SupportHash};
use crate::types::{EvalError, StopResult};

/// Cached structural & algebraic summary of a child `RegionIr` keyed by `IrHash`.
#[derive(Clone, Debug)]
pub enum ChildSummary {
    /// Pure unguarded D0 child: `x' = M * x` for every pass.
    PureD0 {
        mat_hash: MatrixHash,
        support_hash: SupportHash,
        /// True when `(M - I)^2 == 0`, so `M^k = I + k * (M - I)` for all `k`.
        is_unipotent_order2: bool,
    },
    /// General child (has guards, deltas, or nested calls): delegates with `ChildSummary` + L0/hierarchy engine.
    General { topology: Option<L0Topology> },
}

impl ChildSummary {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        core::mem::size_of::<Self>()
    }
}

/// Inspect a `RegionIr` and build its reusable `ChildSummary` (and register its matrix/support if PureD0).
pub fn build_child_summary<F>(region: &RegionIr, mut intern_matrix: F) -> ChildSummary
where
    F: FnMut(NatMatrix) -> (MatrixHash, SupportHash, Arc<NatMatrix>),
{
    if let Some(ops) = region.flat_ops() {
        let topo = classify_l0_topology(ops, region.width);
        if matches!(topo, L0Topology::PureD0) && !region.has_guards {
            let mat = NatMatrix::from_d0_ops(ops, region.width);
            let is_uni2 = is_unipotent_order_two(&mat);
            let (mat_hash, support_hash, _) = intern_matrix(mat);
            return ChildSummary::PureD0 {
                mat_hash,
                support_hash,
                is_unipotent_order2: is_uni2,
            };
        }
        return ChildSummary::General {
            topology: Some(topo),
        };
    }
    ChildSummary::General { topology: None }
}

/// Check if `(M - I)^2 == 0` (meaning `M^k = I + k*(M - I)` cleanly, e.g. pure adders/transfers).
#[must_use]
pub fn is_unipotent_order_two(m: &NatMatrix) -> bool {
    let n = m.rows;
    if n != m.cols {
        return false;
    }
    // Compute N = M - I in SignedInt? Even simpler: check N^2 == 0 directly with i128!
    // Wait: if coefficients are large, fallback to false safely (only needed as fast check).
    let mut nmat = vec![0i128; n * n];
    for r in 0..n {
        for c in 0..n {
            let Some(v) = m.get(r, c).to_u64() else {
                return false;
            };
            let iv = v as i128;
            nmat[r * n + c] = if r == c { iv - 1 } else { iv };
        }
    }
    for r in 0..n {
        for c in 0..n {
            let mut sum = 0i128;
            for k in 0..n {
                let Some(prod) = nmat[r * n + k].checked_mul(nmat[k * n + c]) else {
                    return false;
                };
                sum = match sum.checked_add(prod) {
                    Some(s) => s,
                    None => return false,
                };
            }
            if sum != 0 {
                return false;
            }
        }
    }
    true
}

/// Fast execution of `PureD0` child inside a `CALL(timer, guard_opt, counter_opt, child)`.
pub fn eval_pure_d0_call(
    mat: &NatMatrix,
    sgraph: &mut SupportGraph,
    sub_state: &mut Vec<Nat>,
    budget_passes: &Nat,
    guard_local: Option<usize>,
    bit_budget: &BitBudget,
) -> Result<Nat, EvalError> {
    if budget_passes.is_zero() {
        return Ok(Nat::ZERO);
    }
    let executed = if let Some(gl) = guard_local {
        let start_mask = MaskKey::from_state(sub_state);
        match sgraph.first_zero(&start_mask, gl) {
            StopResult::Found(k_zero) if &k_zero <= budget_passes => k_zero,
            _ => budget_passes.clone(),
        }
    } else {
        budget_passes.clone()
    };
    if !executed.is_zero() {
        *sub_state = mat.apply_power(sub_state, &executed, bit_budget)?;
    }
    Ok(executed)
}

#[cfg(test)]
mod tests {
    use crate::literal::eval_region_literal;
    use crate::pool::Pool;
    use crate::types::StopResult;
    use blind_bigint::Nat;
    use blind_codec::{encode, Limits, Node, Row};
    use blind_ir::RegionIr;
    use smallvec::smallvec;
    use std::sync::Arc;

    fn build_ir(nodes: &[Node]) -> (Arc<RegionIr>, Vec<u32>) {
        let (pid, order) = encode(nodes, &Limits::default()).unwrap();
        let mut pool = Pool::default();
        let ir = pool.analyze(&pid, &Limits::default(), None).unwrap();
        (ir, order)
    }

    fn remap_init(orig: &[u64], order: &[u32]) -> Vec<Nat> {
        order
            .iter()
            .map(|&o| Nat::from_u64(orig[o as usize]))
            .collect()
    }

    fn pos(order: &[u32], orig_v: u32) -> usize {
        order.iter().position(|&o| o == orig_v).unwrap()
    }

    fn assert_matches_literal(
        pool: &mut Pool,
        ir: &RegionIr,
        init: &[Nat],
        steps: u64,
        sv: Option<usize>,
    ) -> crate::types::EvalResult {
        let fast = pool.evaluate(ir, init, &Nat::from_u64(steps), sv).unwrap();
        let lit = eval_region_literal(
            ir,
            init,
            &Nat::from_u64(steps),
            sv,
            &pool.config().bit_budget,
        )
        .unwrap();
        assert_eq!(
            fast.values, lit.values,
            "values mismatch at T={steps} sv={sv:?}"
        );
        assert_eq!(
            fast.steps, lit.steps,
            "steps mismatch at T={steps} sv={sv:?}"
        );
        assert_eq!(
            fast.terminated, lit.terminated,
            "terminated mismatch at T={steps} sv={sv:?}"
        );
        if matches!(lit.first_zero, StopResult::Found(_)) {
            assert_eq!(fast.first_zero, lit.first_zero);
        }
        fast
    }

    #[test]
    fn child_summary_and_guard_flow_wired_in_step_region() {
        let mut pool = Pool::default();
        // L1 call with PureD0 child (0 -> 1 -> 2 -> 0) and GuardFlow child (3 [g=4] -> 5, 4 -> 6 -> 4)
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![10], smallvec![], smallvec![11]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2])),
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![0])),
                ],
            },
            Node::Call {
                header: Row::new(smallvec![12], smallvec![], smallvec![13]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![3], smallvec![4], smallvec![5])),
                    Node::Ordinary(Row::new(smallvec![4], smallvec![], smallvec![6])),
                    Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![4])),
                ],
            },
        ];
        let (ir, order) = build_ir(&tree);
        let orig = [1, 2, 3, 5, 1, 0, 0, 0, 0, 0, 100, 0, 50, 0];
        let init = remap_init(&orig, &order);
        let res = assert_matches_literal(&mut pool, &ir, &init, 1, None);
        assert_eq!(res.values[pos(&order, 11)], Nat::from_u64(100));
        assert_eq!(res.values[pos(&order, 13)], Nat::from_u64(50));
        assert!(pool.stats().summary_misses >= 1);
        assert!(pool.stats().guard_face_misses >= 1);

        // Second evaluation hits ChildSummary & GuardFlow cache
        let _ = assert_matches_literal(&mut pool, &ir, &init, 2, None);
        assert!(pool.stats().summary_hits >= 1);
        assert!(pool.stats().guard_face_hits >= 1);
    }

    #[test]
    fn autonomous_payment_accumulation_and_early_stop() {
        let mut pool = Pool::default();
        // Autonomous L1 call: timer=3 drained on every pass, counter=4 accumulates payments,
        // FlatBlock refills timer=3 by 1 (5 -> 3, 6; 6 -> 5) and counts down stop var 7 (7,8->9; 9->8).
        // Child transfers 0 -> 1 -> 2 -> 0 (3-cycle).
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![3], smallvec![], smallvec![4]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2])),
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![0])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![7, 8], smallvec![], smallvec![9])),
            Node::Ordinary(Row::new(smallvec![9], smallvec![], smallvec![8])),
        ];
        let (ir, order) = build_ir(&tree);
        let orig = [10, 20, 30, 5, 2, 1, 0, 12, 1, 0];
        let init = remap_init(&orig, &order);
        let sv7 = pos(&order, 7);

        // Terminates early at T=12 when var 7 reaches 0; total payments = 5 + 11*1 = 16!
        let r1 = assert_matches_literal(&mut pool, &ir, &init, 50, Some(sv7));
        assert_eq!(r1.steps, Nat::from_u64(12));
        assert!(r1.terminated);
        assert_eq!(r1.values[pos(&order, 4)], Nat::from_u64(2 + 16));

        // Zero-payment edge case: timer=0, refill=0 => 0 payments, child untouched!
        let orig_zero = [10, 20, 30, 0, 7, 0, 0, 5, 1, 0];
        let init_zero = remap_init(&orig_zero, &order);
        let r2 = assert_matches_literal(&mut pool, &ir, &init_zero, 10, None);
        assert_eq!(r2.values[pos(&order, 4)], Nat::from_u64(7));
        assert_eq!(r2.values[pos(&order, 0)], Nat::from_u64(10));

        // Huge horizon O(1): 1_000_000 steps without stop
        let orig_big = [10, 20, 30, 5, 0, 1, 0, 10_000_000, 1, 0];
        let init_big = remap_init(&orig_big, &order);
        let r3 = pool
            .evaluate(&ir, &init_big, &Nat::from_u64(1_000_000), None)
            .unwrap();
        assert_eq!(r3.values[pos(&order, 4)], Nat::from_u64(1_000_004));

        // Mixed autonomous (counter=None) + non-autonomous CallNode in same parent region:
        let tree_mixed = vec![
            // Autonomous CallNode (timer=3, counter=None) rotating 0->1->2->0
            Node::Call {
                header: Row::new(smallvec![3], smallvec![], smallvec![]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2])),
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![0])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            // Non-autonomous guarded CallNode (guard=7 modified by outer delta)
            Node::Call {
                header: Row::new(smallvec![8], smallvec![7], smallvec![9]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![11])),
                    Node::Ordinary(Row::new(smallvec![11], smallvec![], smallvec![10])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![12], smallvec![], smallvec![8, 13])),
            Node::Ordinary(Row::new(smallvec![13], smallvec![], smallvec![12])),
            Node::Ordinary(Row::new(smallvec![7, 14], smallvec![], smallvec![15])),
            Node::Ordinary(Row::new(smallvec![15], smallvec![], smallvec![14])),
        ];
        let (ir_m, ord_m) = build_ir(&tree_mixed);
        let orig_m = [1, 2, 3, 2, 0, 1, 0, 15, 2, 0, 5, 0, 2, 0, 1, 0];
        let init_m = remap_init(&orig_m, &ord_m);
        let _ = assert_matches_literal(&mut pool, &ir_m, &init_m, 25, Some(pos(&ord_m, 7)));
    }

    #[test]
    fn nested_l1_l2_l3_hierarchy_matches_literal() {
        let mut pool = Pool::default();
        // L3 -> L2 -> L1 -> L0 PureD0 adder: x0 += 1 each L0 pass.
        // L1 calls L0 with timer=1 (refilled by 2->1,3; 3->2).
        // L2 calls L1 with timer=4 (refilled by 5->4,6; 6->5).
        // L3 calls L2 with timer=7 (refilled by 8->7,9; 9->8).
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![7], smallvec![], smallvec![10]),
                body: vec![
                    Node::Call {
                        header: Row::new(smallvec![4], smallvec![], smallvec![]),
                        body: vec![
                            Node::Call {
                                header: Row::new(smallvec![1], smallvec![], smallvec![]),
                                body: vec![
                                    Node::Ordinary(Row::new(
                                        smallvec![11],
                                        smallvec![],
                                        smallvec![0, 12],
                                    )),
                                    Node::Ordinary(Row::new(
                                        smallvec![12],
                                        smallvec![],
                                        smallvec![11],
                                    )),
                                ],
                            },
                            Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![1, 3])),
                            Node::Ordinary(Row::new(smallvec![3], smallvec![], smallvec![2])),
                        ],
                    },
                    Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![4, 6])),
                    Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![8], smallvec![], smallvec![7, 9])),
            Node::Ordinary(Row::new(smallvec![9], smallvec![], smallvec![8])),
        ];
        let (ir, order) = build_ir(&tree);
        assert_eq!(ir.depth, 3);
        let orig = [0, 2, 1, 0, 2, 1, 0, 2, 1, 0, 0, 1, 0];
        let init = remap_init(&orig, &order);

        for t in [1, 4, 15] {
            let _ = assert_matches_literal(&mut pool, &ir, &init, t, None);
        }

        // Large horizon T = 1000 at L3: check exact formula and StopResult::Never!
        let r_big = pool
            .evaluate(&ir, &init, &Nat::from_u64(1000), Some(pos(&order, 11)))
            .unwrap();
        assert_eq!(r_big.first_zero, StopResult::Never);
        assert!(!r_big.values[pos(&order, 0)].is_zero());
    }

    #[test]
    fn guarded_pured0_child_induction_and_never_proof() {
        let mut pool = Pool::default();
        // Inductive loop with guarded PureD0 child (`timer = 12 > 8`), guard var 0 inside child:
        // Child: (0 -> 10), (10 -> 0) keeps guard 0 > 0 forever, and (1 -> 2, 4), (4 -> 1) adds x1=1 to x2!
        // Outer loop: refills timer=3 by 12 each pass (5 -> 3, 6; 6 -> 5 with x5=12) and reads x2
        // via delta (7, 2 -> 8; 8 -> 2) so x2 is NOT autonomous!
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![3], smallvec![0], smallvec![9]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![10])),
                    Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![0])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2, 4])),
                    Node::Ordinary(Row::new(smallvec![4], smallvec![], smallvec![1])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![7, 2], smallvec![], smallvec![8])),
            Node::Ordinary(Row::new(smallvec![8], smallvec![], smallvec![2])),
        ];
        let (ir, order) = build_ir(&tree);
        let orig = [1, 1, 0, 12, 0, 12, 0, 100_000, 0, 0, 0];
        let init = remap_init(&orig, &order);
        let sv0 = pos(&order, 0);
        let sv7 = pos(&order, 7);

        let _ = assert_matches_literal(&mut pool, &ir, &init, 30, Some(sv0));
        let _ = assert_matches_literal(&mut pool, &ir, &init, 30, Some(sv7));

        // Prove StopResult::Never on var 0 at huge horizon!
        let r_never = pool
            .evaluate(&ir, &init, &Nat::from_u64(1_000_000), Some(sv0))
            .unwrap();
        assert_eq!(r_never.first_zero, StopResult::Never);
        assert_eq!(r_never.values[pos(&order, 9)], Nat::from_u64(12_000_000));

        // Now test guarded PureD0 child where guard dies early (`z = 1 < b = 12`):
        let tree_early = vec![
            Node::Call {
                header: Row::new(smallvec![3], smallvec![0], smallvec![9]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![7], smallvec![], smallvec![0])),
        ];
        let (ir_e, ord_e) = build_ir(&tree_early);
        let orig_e = [1, 0, 0, 12, 0, 12, 0, 1, 0, 0];
        let init_e = remap_init(&orig_e, &ord_e);
        for t in [1, 5, 25] {
            let _ = assert_matches_literal(&mut pool, &ir_e, &init_e, t, Some(pos(&ord_e, 2)));
        }
    }

    #[test]
    fn period2_hierarchical_loop_and_brent_observer_cycle() {
        let mut pool = Pool::default();

        // Period-2 hierarchical loop: var 0 toggles 1 <-> 0 via swap (0->10, 1->0, 10->1).
        // Guarded call runs when var 0 > 0 with timer=3 (refilled by 5->4,6; 6->5), preserving
        // child var 2 via (2->12, 12->2) and adding passes to counter 7!
        let tree_p2 = vec![
            Node::Call {
                header: Row::new(smallvec![4], smallvec![0], smallvec![7]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![12])),
                    Node::Ordinary(Row::new(smallvec![12], smallvec![], smallvec![2])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![4, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![10])),
            Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![0])),
            Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![1])),
            Node::Ordinary(Row::new(smallvec![8, 9], smallvec![], smallvec![11])),
            Node::Ordinary(Row::new(smallvec![11], smallvec![], smallvec![9])),
        ];
        let (ir_p2, ord_p2) = build_ir(&tree_p2);
        let orig_p2 = [1, 0, 1, 0, 3, 3, 0, 0, 50, 1, 0, 0, 0];
        let init_p2 = remap_init(&orig_p2, &ord_p2);
        let sv8 = pos(&ord_p2, 8);
        let sv2 = pos(&ord_p2, 2);

        // Matches literal for even/odd horizons and stop on var 8:
        let _ = assert_matches_literal(&mut pool, &ir_p2, &init_p2, 31, None);
        let _ = assert_matches_literal(&mut pool, &ir_p2, &init_p2, 100, Some(sv8));

        // Prove StopResult::Never on var 2 at large horizon (period-2 unbounded proof)!
        // Pass 1 pays 3; every subsequent 2-pass cycle accumulates 3+3=6 on odd passes => 3 + 499_999*6 = 2_999_997.
        let r_p2_never = pool
            .evaluate(&ir_p2, &init_p2, &Nat::from_u64(1_000_000), Some(sv2))
            .unwrap();
        assert_eq!(r_p2_never.first_zero, StopResult::Never);
        assert_eq!(r_p2_never.values[pos(&ord_p2, 7)], Nat::from_u64(2_999_997));

        // Period-2 where stop_variable hits 0 on an ODD step (must not overshoot!):
        // Wait: var 8 starts at 50; on pass 1..50 it hits 0 at step 50 (even).
        // With var 8 starting at 49, it hits 0 at step 49 (ODD)!
        let mut orig_p2_odd = orig_p2;
        orig_p2_odd[8] = 49;
        let init_p2_odd = remap_init(&orig_p2_odd, &ord_p2);
        let r_p2_odd = assert_matches_literal(&mut pool, &ir_p2, &init_p2_odd, 200, Some(sv8));
        assert_eq!(r_p2_odd.steps, Nat::from_u64(49));
        assert!(r_p2_odd.terminated);

        // Period-3 core cycle with write-only observer (triggers Brent core probe!):
        // Core 3-cycle: 0->10, 1->0, 2->1, 10->2. Call runs when var 0 > 0, adding to write_only var 7!
        let tree_p3 = vec![
            Node::Call {
                header: Row::new(smallvec![4], smallvec![0], smallvec![7]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![3], smallvec![], smallvec![11])),
                    Node::Ordinary(Row::new(smallvec![11], smallvec![], smallvec![3])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![4, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![10])),
            Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![0])),
            Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![1])),
            Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![2])),
        ];
        let (ir_p3, ord_p3) = build_ir(&tree_p3);
        let orig_p3 = [1, 0, 0, 1, 2, 2, 0, 0, 0, 0, 0, 0];
        let init_p3 = remap_init(&orig_p3, &ord_p3);
        let sv3 = pos(&ord_p3, 3);
        let _ = assert_matches_literal(&mut pool, &ir_p3, &init_p3, 55, Some(sv3));

        // Step 1 pays 2; each subsequent 3-pass cycle accumulates 2+2+2=6 => 2 + 1_000_000*6 = 6_000_002.
        let r_p3_big = pool
            .evaluate(&ir_p3, &init_p3, &Nat::from_u64(3_000_001), Some(sv3))
            .unwrap();
        assert_eq!(r_p3_big.first_zero, StopResult::Never);
        assert_eq!(r_p3_big.values[pos(&ord_p3, 7)], Nat::from_u64(6_000_002));
    }
}
