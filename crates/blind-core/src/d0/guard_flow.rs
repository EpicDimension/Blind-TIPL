use blind_bigint::{BitBudget, Nat};
use blind_ir::CompactOp;
use rustc_hash::FxHashMap;
use std::sync::Arc;

use crate::d0::matrix::NatMatrix;
use crate::d0::support::MaskKey;
use crate::types::{EvalError, EvalResult, StopResult};

/// Outcome of [`GuardFlowPlan::evaluate_until_predicate`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PredicateEvalResult {
    pub eval: EvalResult,
    /// `true` iff evaluation stopped because `pred(&mask)` returned `true`
    /// (at entry, after a step, or on the resulting mask when `steps` completed).
    pub triggered: bool,
}

/// Lazy face compiler and mask-cycle accelerator for conditional D0 (`GuardFlow`).
///
/// Key theorem: in D0 without deltas, positivity at every intermediate instruction cut inside
/// a pass is 100% determined by the entry positivity bitmask (projected onto guard-relevant vars).
#[derive(Clone, Debug)]
pub struct GuardFlowPlan {
    pub ops: Vec<CompactOp>,
    pub width: usize,
    /// Bitmask of variables whose initial positivity can influence any guard in `ops`.
    pub relevant_mask: MaskKey,
    /// Projected relevant entry mask -> compiled exact pass matrix `M` and pass support summary.
    pub faces: FxHashMap<MaskKey, Arc<NatMatrix>>,
    /// Exact full entry mask -> `(next_full_mask, face_matrix)`.
    pub transitions: FxHashMap<MaskKey, (MaskKey, Arc<NatMatrix>)>,
    /// Cycle entry full mask -> `(cycle_len, cycle_matrix)`.
    pub cycles: FxHashMap<MaskKey, (usize, Arc<NatMatrix>)>,
}

impl GuardFlowPlan {
    #[must_use]
    pub fn new(ops: Vec<CompactOp>, width: usize) -> Self {
        let mut relevant = vec![false; width];
        for op in &ops {
            for &g in op.guard_slice() {
                relevant[g as usize] = true;
            }
        }
        // Backward slice through `ops` until fixed point so any source/guard that can affect
        // a downstream guard is included in `relevant`.
        let mut changed = true;
        while changed {
            changed = false;
            for op in ops.iter().rev() {
                let affects = op.target_slice().iter().any(|&t| relevant[t as usize]);
                if affects {
                    for &s in op.src_slice().iter().chain(op.guard_slice()) {
                        if !relevant[s as usize] {
                            relevant[s as usize] = true;
                            changed = true;
                        }
                    }
                }
            }
        }
        let mut relevant_mask = MaskKey::zeros(width);
        for (i, &r) in relevant.iter().enumerate() {
            if r {
                relevant_mask.set(i);
            }
        }

        Self {
            ops,
            width,
            relevant_mask,
            faces: FxHashMap::default(),
            transitions: FxHashMap::default(),
            cycles: FxHashMap::default(),
        }
    }

    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        let face_b: usize = self
            .faces
            .iter()
            .map(|(k, v)| k.approx_bytes() + v.approx_bytes() + 16)
            .sum();
        let trans_b: usize = self
            .transitions
            .iter()
            .map(|(k, (n, _))| k.approx_bytes() + n.approx_bytes() + 24)
            .sum();
        let cyc_b: usize = self
            .cycles
            .iter()
            .map(|(k, (_, m))| k.approx_bytes() + m.approx_bytes() + 24)
            .sum();
        core::mem::size_of::<Self>()
            + self.ops.capacity() * core::mem::size_of::<CompactOp>()
            + self.relevant_mask.approx_bytes()
            + face_b
            + trans_b
            + cyc_b
    }

    /// Compile the exact linear D0 matrix for a given entry positivity mask (lazily cached).
    fn compile_face_matrix(&mut self, full_mask: &MaskKey) -> Arc<NatMatrix> {
        let key = full_mask.bit_and(&self.relevant_mask);
        if let Some(m) = self.faces.get(&key) {
            return Arc::clone(m);
        }
        let mut pos: Vec<bool> = (0..self.width).map(|i| key.test(i)).collect();
        let mut active_ops = Vec::with_capacity(self.ops.len());
        for op in &self.ops {
            let guard_ok = op.guard_slice().iter().all(|&g| pos[g as usize]);
            if guard_ok {
                let s = op.sources[0] as usize;
                let s_pos = pos[s];
                pos[s] = false;
                if s_pos {
                    for &d in op.target_slice() {
                        pos[d as usize] = true;
                    }
                }
                // Include op in linear matrix even if s_pos was false at this cut?
                // Careful! For the projected mask, `pos[s]` could only differ on vars OUTSIDE
                // `relevant_mask`! Vars outside `relevant_mask` never feed guards, so if an op's
                // guard passed, executing `(s -> targets)` in `from_d0_ops` is ALWAYS exact!
                active_ops.push(*op);
            }
        }
        let mat = Arc::new(NatMatrix::from_d0_ops(&active_ops, self.width));
        self.faces.insert(key, Arc::clone(&mat));
        mat
    }

    fn step_mask_and_matrix(&mut self, mask: &MaskKey) -> (MaskKey, Arc<NatMatrix>) {
        if let Some((next, mat)) = self.transitions.get(mask) {
            return (next.clone(), Arc::clone(mat));
        }
        let mat = self.compile_face_matrix(mask);
        let mut next = MaskKey::zeros(self.width);
        for r in 0..self.width {
            let mut active = false;
            for c in 0..self.width {
                if mask.test(c) && !mat.get(r, c).is_zero() {
                    active = true;
                    break;
                }
            }
            if active {
                next.set(r);
            }
        }
        self.transitions
            .insert(mask.clone(), (next.clone(), Arc::clone(&mat)));
        (next, mat)
    }

    pub fn evaluate(
        &mut self,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
        budget: &BitBudget,
    ) -> Result<EvalResult, EvalError> {
        Ok(self
            .evaluate_until_predicate(initial, steps, stop_variable, budget, |_| false)?
            .eval)
    }

    /// Step exact D0 masked dynamics, stopping immediately before executing a pass where
    /// `pred(&mask)` is `true` (or when `stop_variable` becomes zero, `steps` completes,
    /// or a mask cycle closes with `pred == false` everywhere).
    ///
    /// Priority at any boundary (`t = 0` or after pass `done`): `stop_variable` zero check
    /// takes priority (`terminated = true`, `triggered = false`, `first_zero = Found(done)`).
    /// Only if not stopped by `stop_variable` is `pred(&mask)` checked.
    pub fn evaluate_until_predicate<F>(
        &mut self,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
        budget: &BitBudget,
        mut pred: F,
    ) -> Result<PredicateEvalResult, EvalError>
    where
        F: FnMut(&MaskKey) -> bool,
    {
        let mut state = initial.to_vec();
        let mut mask = MaskKey::from_state(&state);
        if let Some(sv) = stop_variable {
            if !mask.test(sv) {
                return Ok(PredicateEvalResult {
                    eval: EvalResult {
                        values: state,
                        steps: Nat::ZERO,
                        first_zero: StopResult::Found(Nat::ZERO),
                        terminated: true,
                    },
                    triggered: false,
                });
            }
        }
        if steps.is_zero() {
            return Ok(PredicateEvalResult {
                eval: EvalResult {
                    values: state,
                    steps: Nat::ZERO,
                    first_zero: if stop_variable.is_some() {
                        StopResult::UpTo(Nat::ZERO)
                    } else {
                        StopResult::Never
                    },
                    terminated: false,
                },
                triggered: pred(&mask),
            });
        }
        if pred(&mask) {
            return Ok(PredicateEvalResult {
                eval: EvalResult {
                    values: state,
                    steps: Nat::ZERO,
                    first_zero: if stop_variable.is_some() {
                        StopResult::UpTo(Nat::ZERO)
                    } else {
                        StopResult::Never
                    },
                    terminated: false,
                },
                triggered: true,
            });
        }

        let mut done = Nat::ZERO;
        let mut rem = steps.clone();
        let mut visited: FxHashMap<MaskKey, usize> = FxHashMap::default();
        let mut history: Vec<(MaskKey, Arc<NatMatrix>)> = Vec::new();

        while !rem.is_zero() {
            if let Some(&cyc_start) = visited.get(&mask) {
                // Closed a deterministic mask cycle where every mask had sv != 0 and pred == false.
                let cyc_len = history.len() - cyc_start;
                if let Some(sv) = stop_variable {
                    for (offset, (cm, _)) in history[cyc_start..].iter().enumerate() {
                        if !cm.test(sv) {
                            for j in 0..offset {
                                state = history[cyc_start + j].1.mul_vec(&state, budget)?;
                                done = done.add_u64(1);
                            }
                            return Ok(PredicateEvalResult {
                                eval: EvalResult {
                                    values: state,
                                    steps: done.clone(),
                                    first_zero: StopResult::Found(done),
                                    terminated: true,
                                },
                                triggered: false,
                            });
                        }
                    }
                }

                // Compose or reuse cycle matrix for `mask`.
                let cyc_mat = if let Some((clen, m)) = self.cycles.get(&mask) {
                    debug_assert_eq!(*clen, cyc_len);
                    Arc::clone(m)
                } else {
                    let mut acc = history[cyc_start].1.as_ref().clone();
                    for (_, m) in &history[cyc_start + 1..] {
                        acc = m.mul_mat(&acc, budget)?;
                    }
                    let arc = Arc::new(acc);
                    self.cycles
                        .insert(mask.clone(), (cyc_len, Arc::clone(&arc)));
                    arc
                };

                let (laps, tail) = rem.div_rem_u64(cyc_len as u64);
                if !laps.is_zero() {
                    state = cyc_mat.apply_power(&state, &laps, budget)?;
                    let jumped = laps.mul_ref(&Nat::from_u64(cyc_len as u64));
                    done = done.add_ref(&jumped);
                }
                for j in 0..tail as usize {
                    state = history[cyc_start + j].1.mul_vec(&state, budget)?;
                    done = done.add_u64(1);
                }
                return Ok(PredicateEvalResult {
                    eval: EvalResult {
                        values: state,
                        steps: done,
                        first_zero: StopResult::Never,
                        terminated: false,
                    },
                    triggered: false,
                });
            }

            visited.insert(mask.clone(), history.len());
            let (next_mask, mat) = self.step_mask_and_matrix(&mask);
            history.push((mask, Arc::clone(&mat)));

            state = mat.mul_vec(&state, budget)?;
            done = done.add_u64(1);
            rem = rem.sub_u64_checked(1).unwrap();
            mask = next_mask;

            if let Some(sv) = stop_variable {
                if !mask.test(sv) {
                    return Ok(PredicateEvalResult {
                        eval: EvalResult {
                            values: state,
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        },
                        triggered: false,
                    });
                }
            }

            if pred(&mask) {
                return Ok(PredicateEvalResult {
                    eval: EvalResult {
                        values: state,
                        steps: done.clone(),
                        first_zero: if stop_variable.is_some() {
                            StopResult::UpTo(done)
                        } else {
                            StopResult::Never
                        },
                        terminated: false,
                    },
                    triggered: true,
                });
            }
        }

        // Horizon reached without closing cycle or triggering predicate.
        // If stop_variable is queried, probe up to 128 future D0 mask transitions cheaply
        // (halting probe if pred triggers, since pure D0 does not apply past that point).
        let mut first_zero = if stop_variable.is_some() {
            StopResult::UpTo(done.clone())
        } else {
            StopResult::Never
        };
        if let Some(sv) = stop_variable {
            let mut probe_mask = mask;
            let mut probe_step = done.clone();
            for _ in 0..128 {
                if visited.contains_key(&probe_mask) {
                    first_zero = StopResult::Never;
                    break;
                }
                visited.insert(probe_mask.clone(), history.len());
                let (next_m, mat) = self.step_mask_and_matrix(&probe_mask);
                history.push((probe_mask, mat));
                probe_mask = next_m;
                probe_step = probe_step.add_u64(1);
                if !probe_mask.test(sv) {
                    first_zero = StopResult::Found(probe_step);
                    break;
                }
                if pred(&probe_mask) {
                    break;
                }
            }
        }

        Ok(PredicateEvalResult {
            eval: EvalResult {
                values: state,
                steps: done,
                first_zero,
                terminated: false,
            },
            triggered: false,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn predicate_stops_at_entry_and_respects_stop_priority() {
        // Simple D0 cycle: 0 -> 1, 1 -> 0
        let ops = vec![
            CompactOp::from_slices(&[0], &[], &[1]),
            CompactOp::from_slices(&[1], &[], &[0]),
        ];
        let mut gf = GuardFlowPlan::new(ops, 2);
        let budget = BitBudget::default();

        // Triggered at t=0 when x1 > 0
        let res = gf
            .evaluate_until_predicate(
                &[Nat::from_u64(3), Nat::from_u64(5)],
                &Nat::from_u64(10),
                Some(0),
                &budget,
                |m| m.test(1),
            )
            .unwrap();
        assert!(res.triggered);
        assert!(!res.eval.terminated);
        assert_eq!(res.eval.steps, Nat::ZERO);
        assert_eq!(res.eval.first_zero, StopResult::UpTo(Nat::ZERO));
        assert_eq!(res.eval.values, vec![Nat::from_u64(3), Nat::from_u64(5)]);

        // Stop variable zero at t=0 takes priority over pred(&mask) == true
        let stop_res = gf
            .evaluate_until_predicate(
                &[Nat::ZERO, Nat::from_u64(5)],
                &Nat::from_u64(10),
                Some(0),
                &budget,
                |m| m.test(1),
            )
            .unwrap();
        assert!(!stop_res.triggered);
        assert!(stop_res.eval.terminated);
        assert_eq!(stop_res.eval.steps, Nat::ZERO);
        assert_eq!(stop_res.eval.first_zero, StopResult::Found(Nat::ZERO));
    }

    #[test]
    fn predicate_stops_on_trigger_and_handles_cycle_never_triggered() {
        // Flip-flop: (0 -> 2), (1 -> 0), (2 -> 1), then x3 accumulates.
        //Wait: 0->2, 1->0, 2->1 rotates (0,1)->(1,2)->(2,0) if only one is nonzero?
        // Actually: (0->2), (2->1) in one pass: x0 goes to x2, then x2 goes to x1!
        // Let's make a 2-step period: (0 -> 2), (1 -> 0), (2 -> 1) -> x0->x2->x1 in pass 1?
        // Order: (1 -> 0), (2 -> 1), (0 -> 2):
        // Pass 1 from [1, 0, 0]: 1->0 (0), 2->1 (0), 0->2 ([0, 0, 1]).
        // Pass 2 from [0, 0, 1]: 1->0 (0), 2->1 ([0, 1, 0]), 0->2 ([0, 1, 0]).
        // Pass 3 from [0, 1, 0]: 1->0 ([1, 0, 0]), 2->1 ([1, 0, 0]), 0->2 ([0, 0, 1])!
        let ops = vec![
            CompactOp::from_slices(&[1], &[], &[0]),
            CompactOp::from_slices(&[2], &[], &[1]),
            CompactOp::from_slices(&[0], &[], &[2]),
        ];
        let mut gf = GuardFlowPlan::new(ops, 3);
        let budget = BitBudget::default();

        // Starting [1, 0, 0], pred(x1 > 0) triggers after pass 2 (mask [0, 1, 0])!
        let res = gf
            .evaluate_until_predicate(
                &[Nat::from_u64(7), Nat::ZERO, Nat::ZERO],
                &Nat::from_u64(100),
                None,
                &budget,
                |m| m.test(1),
            )
            .unwrap();
        assert!(res.triggered);
        assert!(!res.eval.terminated);
        assert_eq!(res.eval.steps, Nat::from_u64(2));
        assert_eq!(
            res.eval.values,
            vec![Nat::ZERO, Nat::from_u64(7), Nat::ZERO]
        );

        // Cycle where pred(x0 && x1 && x2) is never true -> jumps all 10^6 steps via cycle!
        let cyc_res = gf
            .evaluate_until_predicate(
                &[Nat::from_u64(7), Nat::ZERO, Nat::ZERO],
                &Nat::from_u64(1_000_000),
                None,
                &budget,
                |m| m.test(0) && m.test(1),
            )
            .unwrap();
        assert!(!cyc_res.triggered);
        assert!(!cyc_res.eval.terminated);
        assert_eq!(cyc_res.eval.steps, Nat::from_u64(1_000_000));
        assert_eq!(cyc_res.eval.first_zero, StopResult::Never);
    }

    #[test]
    fn predicate_boundary_stop_priority_and_probe_halt() {
        // x0 -> x1 (with guard x0), so after 1 pass x0 = 0 and x1 > 0.
        let ops = vec![CompactOp::from_slices(&[0], &[0], &[1])];
        let mut gf = GuardFlowPlan::new(ops, 2);
        let budget = BitBudget::default();

        // After pass 1, x0==0 AND x1>0: stop_variable=Some(0) must take priority over pred(x1)!
        let res = gf
            .evaluate_until_predicate(
                &[Nat::from_u64(4), Nat::ZERO],
                &Nat::from_u64(5),
                Some(0),
                &budget,
                |m| m.test(1),
            )
            .unwrap();
        assert!(!res.triggered);
        assert!(res.eval.terminated);
        assert_eq!(res.eval.steps, Nat::from_u64(1));
        assert_eq!(res.eval.first_zero, StopResult::Found(Nat::from_u64(1)));
    }
}
