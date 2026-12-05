use blind_bigint::{BitBudget, Nat};
use blind_ir::CompactOp;
use rustc_hash::FxHashMap;
use std::sync::Arc;

use crate::d0::matrix::NatMatrix;
use crate::d0::support::MaskKey;
use crate::types::{EvalError, EvalResult, StopResult};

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
        let mut state = initial.to_vec();
        let mut mask = MaskKey::from_state(&state);
        if let Some(sv) = stop_variable {
            if !mask.test(sv) {
                return Ok(EvalResult {
                    values: state,
                    steps: Nat::ZERO,
                    first_zero: StopResult::Found(Nat::ZERO),
                    terminated: true,
                });
            }
        }
        if steps.is_zero() {
            return Ok(EvalResult {
                values: state,
                steps: Nat::ZERO,
                first_zero: if stop_variable.is_some() {
                    StopResult::UpTo(Nat::ZERO)
                } else {
                    StopResult::Never
                },
                terminated: false,
            });
        }

        let mut done = Nat::ZERO;
        let mut rem = steps.clone();
        let mut visited: FxHashMap<MaskKey, usize> = FxHashMap::default();
        let mut history: Vec<(MaskKey, Arc<NatMatrix>)> = Vec::new();

        while !rem.is_zero() {
            if let Some(&cyc_start) = visited.get(&mask) {
                // We closed a deterministic mask cycle of length L!
                let cyc_len = history.len() - cyc_start;
                if let Some(sv) = stop_variable {
                    // Check if stop_var hits zero inside the cycle.
                    for (offset, (cm, _)) in history[cyc_start..].iter().enumerate() {
                        if !cm.test(sv) {
                            // Advance offset steps (actually cm was already checked at entry,
                            // except offset 0 == mask was checked right before loop).
                            for j in 0..offset {
                                state = history[cyc_start + j].1.mul_vec(&state, budget)?;
                                done = done.add_u64(1);
                            }
                            return Ok(EvalResult {
                                values: state,
                                steps: done.clone(),
                                first_zero: StopResult::Found(done),
                                terminated: true,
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
                return Ok(EvalResult {
                    values: state,
                    steps: done,
                    first_zero: StopResult::Never,
                    terminated: false,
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
                    return Ok(EvalResult {
                        values: state,
                        steps: done.clone(),
                        first_zero: StopResult::Found(done),
                        terminated: true,
                    });
                }
            }
        }

        // Horizon reached without closing cycle. If stop_variable is queried, probe up to 128 more
        // mask transitions cheaply (without matrix-vector multiplication!) to see if Never/Found is known.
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
            }
        }

        Ok(EvalResult {
            values: state,
            steps: done,
            first_zero,
            terminated: false,
        })
    }
}
