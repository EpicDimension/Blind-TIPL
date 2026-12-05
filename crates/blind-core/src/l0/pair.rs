use core::cmp::Ordering;

use blind_bigint::{BitBudget, Nat};
use blind_ir::{find_synchronized_pair, CompactOp};
use smallvec::SmallVec;

use crate::l0::phase::eval_l0_collaborative;
use crate::types::{EvalError, EvalResult, StopResult};

#[inline]
fn is_pair_delta(op: &CompactOp, u: u32, v: u32) -> bool {
    op.is_delta()
        && ((op.sources[0] == u && op.sources[1] == v)
            || (op.sources[0] == v && op.sources[1] == u))
}

#[inline]
fn has_disjoint_roles(op: &CompactOp) -> bool {
    let s = op.src_slice();
    let g = op.guard_slice();
    let t = op.target_slice();
    !s.iter().any(|x| g.contains(x) || t.contains(x)) && !g.iter().any(|x| t.contains(x))
}

fn rewrite_var_slice(
    slice: &[u32],
    replace: Option<(u32, u32)>,
    drop: Option<u32>,
) -> SmallVec<[u32; 2]> {
    let mut out: SmallVec<[u32; 2]> = SmallVec::new();
    for &x in slice {
        if drop == Some(x) {
            continue;
        }
        let y = match replace {
            Some((from, to)) if x == from => to,
            _ => x,
        };
        if !out.contains(&y) {
            out.push(y);
        }
    }
    out.sort_unstable();
    out
}

fn build_reduced_ops(
    ops: &[CompactOp],
    keep: u32,
    elim: u32,
    equal_pair: bool,
) -> Option<Vec<CompactOp>> {
    let (replace, drop) = if equal_pair {
        (Some((elim, keep)), None)
    } else {
        (None, Some(elim))
    };
    let mut reduced = Vec::with_capacity(ops.len());
    for &op in ops {
        let g = rewrite_var_slice(op.guard_slice(), replace, drop);
        let t = rewrite_var_slice(op.target_slice(), replace, drop);
        let new_op = if is_pair_delta(&op, keep, elim) {
            CompactOp::from_slices(&[keep], &g, &t)
        } else {
            CompactOp::from_slices(op.src_slice(), &g, &t)
        };
        if !has_disjoint_roles(&new_op) {
            return None;
        }
        reduced.push(new_op);
    }
    Some(reduced)
}

/// Attempt exact synchronized-pair contraction on a flat L0 component.
///
/// If `(u, v)` satisfies [`find_synchronized_pair`], `state[u] - state[v]` is invariant at
/// every intra-pass and inter-pass cut. All deltas between `{u, v}` collapse to exact D0
/// transfers on the smaller variable (`u` when equal, `lo` when unequal), strictly decreasing
/// the delta count by at least 1 and delegating recursively to [`eval_l0_collaborative`].
pub fn try_eval_synchronized_pair(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
) -> Result<Option<EvalResult>, EvalError> {
    let Some((u, v)) = find_synchronized_pair(ops, width) else {
        return Ok(None);
    };

    match initial[u as usize].cmp(&initial[v as usize]) {
        Ordering::Equal => {
            let Some(reduced_ops) = build_reduced_ops(ops, u, v, true) else {
                return Ok(None);
            };
            let reduced_stop =
                stop_variable.map(|sv| if sv == v as usize { u as usize } else { sv });
            let mut res = eval_l0_collaborative(
                &reduced_ops,
                width,
                initial,
                steps,
                reduced_stop,
                budget,
                enable_dynamic,
            )?;
            res.values[v as usize] = res.values[u as usize].clone();
            Ok(Some(res))
        }
        Ordering::Greater | Ordering::Less => {
            let (hi, lo) = if initial[u as usize] > initial[v as usize] {
                (u, v)
            } else {
                (v, u)
            };
            let d = initial[hi as usize]
                .sub_checked(&initial[lo as usize])
                .unwrap();
            let Some(reduced_ops) = build_reduced_ops(ops, lo, hi, false) else {
                return Ok(None);
            };
            let mut reduced_init = initial.to_vec();
            reduced_init[hi as usize] = Nat::ZERO;

            let stop_is_hi = stop_variable == Some(hi as usize);
            let reduced_stop = if stop_is_hi { None } else { stop_variable };
            let mut res = eval_l0_collaborative(
                &reduced_ops,
                width,
                &reduced_init,
                steps,
                reduced_stop,
                budget,
                enable_dynamic,
            )?;

            let lo_val = &res.values[lo as usize];
            budget.check_value_bits(lo_val.bit_len().max(d.bit_len()))?;
            let hi_val = lo_val.add_ref(&d);
            budget.check_value_bits(hi_val.bit_len())?;
            res.values[hi as usize] = hi_val;

            if stop_is_hi {
                res.first_zero = StopResult::Never;
                res.terminated = false;
            }
            Ok(Some(res))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::literal::eval_region_literal;
    use blind_codec::{decode, Limits};
    use blind_ir::{classify_l0_topology, lower_tree, L0Topology};

    fn check_pid_parity(pid: u64, initial: &[u64], steps: u64, stop_var: Option<usize>) {
        let tree = decode(&Nat::from_u64(pid), &Limits::l0(), None).unwrap();
        let ir = lower_tree(&tree).unwrap();
        let ops = ir.flat_ops().unwrap();
        assert!(
            initial.len() >= ir.width,
            "pid {pid} width={} > init {}",
            ir.width,
            initial.len()
        );
        let init_nat: Vec<Nat> = initial[..ir.width]
            .iter()
            .map(|&x| Nat::from_u64(x))
            .collect();
        let budget = BitBudget::default();
        let lit =
            eval_region_literal(&ir, &init_nat, &Nat::from_u64(steps), stop_var, &budget).unwrap();
        for enable_dyn in [false, true] {
            let fast = eval_l0_collaborative(
                ops,
                ir.width,
                &init_nat,
                &Nat::from_u64(steps),
                stop_var,
                &budget,
                enable_dyn,
            )
            .unwrap();
            assert_eq!(
                fast.values, lit.values,
                "pid={pid} init={initial:?} steps={steps} sv={stop_var:?} dyn={enable_dyn}"
            );
            assert_eq!(
                fast.steps, lit.steps,
                "pid={pid} steps mismatch sv={stop_var:?} dyn={enable_dyn}"
            );
            assert_eq!(
                fast.terminated, lit.terminated,
                "pid={pid} terminated mismatch sv={stop_var:?} dyn={enable_dyn}"
            );
            if lit.terminated {
                assert_eq!(fast.first_zero, lit.first_zero, "pid={pid} first_zero");
            }
        }
    }

    #[test]
    fn synchronized_pair_and_deadcut_pids_match_literal_all_regimes() {
        let pids = [
            4693u64,
            4801,
            5990,
            5991,
            6398,
            6416,
            1_000_016,
            1_000_129,
            1_000_000_632,
            1_000_000_870,
        ];
        for pid in pids {
            let tree = decode(&Nat::from_u64(pid), &Limits::l0(), None).unwrap();
            let ir = lower_tree(&tree).unwrap();
            let ops = ir.flat_ops().unwrap();
            let w = ir.width;

            // Locate synchronized pair (if any) so we test d=0, d>0, d<0, and stop on u & v.
            let pair = find_synchronized_pair(ops, w);
            let mut configs: Vec<Vec<u64>> =
                vec![(0..w).map(|i| (i as u64) + 3).collect(), vec![7u64; w]];
            if let Some((u, v)) = pair {
                let mut eq = (0..w).map(|i| (i as u64) + 2).collect::<Vec<_>>();
                eq[v as usize] = eq[u as usize];
                configs.push(eq);

                let mut u_gt = (0..w).map(|i| (i as u64) + 2).collect::<Vec<_>>();
                u_gt[u as usize] = 19;
                u_gt[v as usize] = 5;
                configs.push(u_gt);

                let mut v_gt = (0..w).map(|i| (i as u64) + 2).collect::<Vec<_>>();
                v_gt[u as usize] = 4;
                v_gt[v as usize] = 17;
                configs.push(v_gt);
            }

            let mut stop_vars = vec![None, Some(0)];
            if let Some((u, v)) = pair {
                stop_vars.push(Some(u as usize));
                stop_vars.push(Some(v as usize));
            }
            if w > 1 && !stop_vars.contains(&Some(w - 1)) {
                stop_vars.push(Some(w - 1));
            }

            for cfg in &configs {
                for steps in [1u64, 8, 9, 25] {
                    for &sv in &stop_vars {
                        check_pid_parity(pid, cfg, steps, sv);
                    }
                }
            }
        }
    }

    #[test]
    fn synchronized_pair_pids_huge_horizon_t1e12() {
        let budget = BitBudget::default();
        let t_huge = Nat::from_u64(1_000_000_000_000);
        let pids = [
            4693u64,
            4801,
            5990,
            5991,
            6398,
            6416,
            1_000_016,
            1_000_129,
            1_000_000_632,
            1_000_000_870,
        ];
        for pid in pids {
            let tree = decode(&Nat::from_u64(pid), &Limits::l0(), None).unwrap();
            let ir = lower_tree(&tree).unwrap();
            let ops = ir.flat_ops().unwrap();
            let w = ir.width;
            let pair = find_synchronized_pair(ops, w);

            // d = 0, d > 0, d < 0 regimes at T = 10^12
            let mut eq = vec![Nat::from_u64(5); w];
            if let Some((u, v)) = pair {
                eq[v as usize] = eq[u as usize].clone();
            }
            for init_case in [0usize, 1, 2] {
                let mut init = eq.clone();
                if let Some((u, v)) = pair {
                    match init_case {
                        0 => {}
                        1 => {
                            init[u as usize] = Nat::from_u64(17);
                            init[v as usize] = Nat::from_u64(5);
                        }
                        _ => {
                            init[u as usize] = Nat::from_u64(5);
                            init[v as usize] = Nat::from_u64(17);
                        }
                    }
                } else if init_case > 0 {
                    continue;
                }

                let mut stops = vec![None, Some(0)];
                if let Some((u, v)) = pair {
                    stops.push(Some(u as usize));
                    stops.push(Some(v as usize));
                }
                for sv in stops {
                    let res = eval_l0_collaborative(ops, w, &init, &t_huge, sv, &budget, true);
                    match res {
                        Ok(r) => {
                            if let (Some((u, v)), Some(s)) = (pair, sv) {
                                if (init_case == 1 && s == u as usize)
                                    || (init_case == 2 && s == v as usize)
                                {
                                    assert_eq!(r.first_zero, StopResult::Never);
                                    assert!(!r.terminated);
                                }
                            }
                        }
                        Err(EvalError::Budget(_)) => {
                            // Exponential growth hitting BitBudget is valid and exact.
                        }
                        Err(e) => panic!("unexpected error on pid={pid}: {e:?}"),
                    }
                }
            }
        }
    }

    #[test]
    fn dead_at_cut_and_extended_reservoir_classification() {
        // 1000000870: (0,1|2|3,4)(3||2)(2,3|0|1)(0,5||6)
        // After dead-at-cut removes (2,3|0|1), remaining ops are nonrenewable!
        let tree_870 = decode(&Nat::from_u64(1_000_000_870), &Limits::l0(), None).unwrap();
        let ir_870 = lower_tree(&tree_870).unwrap();
        let ops_870 = ir_870.flat_ops().unwrap();
        let topo_870 = classify_l0_topology(ops_870, ir_870.width);
        assert_ne!(
            topo_870,
            L0Topology::GeneralL0,
            "870 should not be GeneralL0: {topo_870:?}"
        );

        // 1000000632, 1000000636, 1000000704, 1000000708: extended reservoir finite cut
        for pid in [
            1_000_000_632u64,
            1_000_000_636,
            1_000_000_704,
            1_000_000_708,
        ] {
            let tree = decode(&Nat::from_u64(pid), &Limits::l0(), None).unwrap();
            let ir = lower_tree(&tree).unwrap();
            let ops = ir.flat_ops().unwrap();
            let topo = classify_l0_topology(ops, ir.width);
            assert!(
                matches!(topo, L0Topology::ResourceLoop { .. }),
                "expected ResourceLoop for {pid}, got {topo:?}"
            );
        }
    }

    #[test]
    fn guarded_synchronized_pair_and_empty_target_collapse() {
        // (0, 1 | 2 | ) with (2 | | 0, 1) and (3 | 0 | 2)
        // Here (0, 1) is a synchronized pair with u=0, v=1 in guards/targets and empty-target delta!
        let ops = vec![
            CompactOp::from_slices(&[0, 1], &[2], &[]),
            CompactOp::from_slices(&[2], &[], &[0, 1]),
            CompactOp::from_slices(&[3], &[0, 1], &[2]),
            CompactOp::from_slices(&[4], &[], &[3]),
        ];
        assert_eq!(find_synchronized_pair(&ops, 5), Some((0, 1)));
        let budget = BitBudget::default();
        for (a, b) in [(5u64, 5u64), (12, 5), (5, 12)] {
            for sv in [None, Some(0), Some(1), Some(2)] {
                let init = vec![
                    Nat::from_u64(a),
                    Nat::from_u64(b),
                    Nat::from_u64(3),
                    Nat::from_u64(4),
                    Nat::from_u64(2),
                ];
                let region = blind_ir::region_from_flat_ops(ops.clone(), 5);
                let lit =
                    eval_region_literal(&region, &init, &Nat::from_u64(20), sv, &budget).unwrap();
                let fast =
                    eval_l0_collaborative(&ops, 5, &init, &Nat::from_u64(20), sv, &budget, true)
                        .unwrap();
                assert_eq!(fast.values, lit.values);
                assert_eq!(fast.steps, lit.steps);
                assert_eq!(fast.terminated, lit.terminated);
                if lit.terminated {
                    assert_eq!(fast.first_zero, lit.first_zero);
                }
            }
        }
    }

    #[test]
    fn wave7_frontier_pids_parity_t1e12_and_coverage() {
        use blind_ir::decompose::is_parametric_guard_covered;

        let covered_pids = [
            196_501u64,
            196_609,
            169_694,
            185_246,
            206_869,
            227_605,
            4_293_967_314,
            4_293_967_318,
            4_293_967_515,
            4_293_967_533,
            4_293_967_605,
            4_293_967_857,
            18_446_744_073_709_451_743,
            18_446_744_073_709_451_745,
        ];
        for pid in covered_pids {
            let ir =
                lower_tree(&decode(&Nat::from_u64(pid), &Limits::l0(), None).unwrap()).unwrap();
            let ops = ir.flat_ops().unwrap();
            assert!(
                is_parametric_guard_covered(ops, ir.width),
                "expected static coverage for pid={pid}"
            );
        }

        let all_pids = [
            196_501u64,
            169_694,
            185_246,
            4_293_967_314,
            4_293_967_318,
            4_293_967_399,
            18_446_744_073_709_451_743,
        ];
        let budget = BitBudget::default();
        let t_huge = Nat::from_u64(1_000_000_000_000);
        for pid in all_pids {
            let ir =
                lower_tree(&decode(&Nat::from_u64(pid), &Limits::l0(), None).unwrap()).unwrap();
            let ops = ir.flat_ops().unwrap();
            let w = ir.width;

            let init_all_pos: Vec<u64> = (0..w).map(|i| (i as u64) + 3).collect();
            let init_zero_guards: Vec<u64> = (0..w)
                .map(|i| if i < 2 { (i as u64) + 5 } else { 0 })
                .collect();
            let mut init_alt = vec![2u64; w];
            init_alt[0] = 9;
            if w > 2 {
                init_alt[2] = 0;
            }

            let mut stops = vec![None, Some(0)];
            if w > 1 {
                stops.push(Some(1));
                stops.push(Some(w - 1));
            }
            for init in [&init_all_pos, &init_zero_guards, &init_alt] {
                for steps in [1u64, 2, 3, 8, 9, 15, 30] {
                    for &sv in &stops {
                        check_pid_parity(pid, init, steps, sv);
                    }
                }
                let init_nat: Vec<Nat> = init.iter().map(|&v| Nat::from_u64(v)).collect();
                for &sv in &stops {
                    for dyn_en in [false, true] {
                        let res =
                            eval_l0_collaborative(ops, w, &init_nat, &t_huge, sv, &budget, dyn_en)
                                .unwrap();
                        assert_eq!(res.values.len(), w);
                        if res.terminated {
                            assert!(res.values[sv.unwrap()].is_zero());
                        }
                    }
                }
            }
        }
    }
}
