use blind_bigint::{BitBudget, Nat};
use blind_ir::{CompactOp, Hasher128};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;
use std::sync::Arc;

use crate::d0::matrix::NatMatrix;
use crate::d0::support::{MaskKey, SupportHash, SupportMatrix};
use crate::literal::{check_state_budget, step_ops_nat, try_step_ops_u64};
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
    /// Sibling cache: projected relevant entry mask -> `SupportMatrix` for fast bitwise transitions.
    pub(crate) face_supports: FxHashMap<MaskKey, SupportMatrix>,
    /// Sibling cache: projected relevant entry mask -> guard-stripped active D0 ops for fast stepping.
    pub(crate) face_ops: FxHashMap<MaskKey, Vec<CompactOp>>,
    /// Exact full entry mask -> `(next_full_mask, face_matrix)`.
    pub transitions: FxHashMap<MaskKey, (MaskKey, Arc<NatMatrix>)>,
    /// Cycle entry full mask -> `(cycle_len, cycle_matrix)`.
    pub cycles: FxHashMap<MaskKey, (usize, Arc<NatMatrix>)>,
}

struct SpanSegment {
    face_key: MaskKey,
    len: usize,
}

impl GuardFlowPlan {
    #[must_use]
    pub fn new(ops: Vec<CompactOp>, width: usize) -> Self {
        // Single reverse pass: positivity at any intra-pass cut depends only on entry vars
        // that appear as guards or feed a downstream relevant target within the SAME pass.
        let mut relevant = vec![false; width];
        for op in ops.iter().rev() {
            if op.target_slice().iter().any(|&t| relevant[t as usize]) {
                for &s in op.src_slice() {
                    relevant[s as usize] = true;
                }
            }
            for &g in op.guard_slice() {
                relevant[g as usize] = true;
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
            face_supports: FxHashMap::default(),
            face_ops: FxHashMap::default(),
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
        let face_sup_b: usize = self
            .face_supports
            .iter()
            .map(|(k, s)| k.approx_bytes() + s.approx_bytes() + 16)
            .sum();
        let face_ops_b: usize = self
            .face_ops
            .iter()
            .map(|(k, v)| k.approx_bytes() + v.capacity() * core::mem::size_of::<CompactOp>() + 24)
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
            + face_sup_b
            + face_ops_b
            + trans_b
            + cyc_b
    }

    /// Compile the support matrix and stripped ops for a projected face key without building
    /// a dense `NatMatrix` until `apply_power` or cycle composition actually needs it.
    fn compile_face_support(&mut self, key: &MaskKey) -> (&SupportMatrix, &[CompactOp]) {
        if !self.face_supports.contains_key(key) {
            let w = self.width;
            let mut pos: SmallVec<[bool; 64]> = (0..w).map(|i| key.test(i)).collect();
            let mut active_ops = Vec::with_capacity(self.ops.len());
            for op in &self.ops {
                if op.guard_slice().iter().all(|&g| pos[g as usize]) {
                    let s = op.sources[0] as usize;
                    let s_pos = pos[s];
                    pos[s] = false;
                    if s_pos {
                        for &d in op.target_slice() {
                            pos[d as usize] = true;
                        }
                    }
                    // Vars outside `relevant_mask` never feed guards, so if an op's guard passed,
                    // executing `(s -> targets)` unconditionally is always exact.
                    active_ops.push(CompactOp::from_slices(
                        op.src_slice(),
                        &[],
                        op.target_slice(),
                    ));
                }
            }
            let smat = support_matrix_from_d0_ops(&active_ops, w);
            self.face_supports.insert(key.clone(), smat);
            self.face_ops.insert(key.clone(), active_ops);
        }
        (&self.face_supports[key], &self.face_ops[key])
    }

    /// Lazily materialize the exact dense `NatMatrix` for a previously compiled face key.
    fn ensure_face_matrix(&mut self, key: &MaskKey) -> Arc<NatMatrix> {
        if let Some(m) = self.faces.get(key) {
            return Arc::clone(m);
        }
        let mat = Arc::new(NatMatrix::from_d0_ops(&self.face_ops[key], self.width));
        self.faces.insert(key.clone(), Arc::clone(&mat));
        mat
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
        let width = self.width;
        let mut visited = VisitedMap::new(width);
        let mut segments: SmallVec<[SpanSegment; 8]> = SmallVec::new();
        let relevant_mask = self.relevant_mask.clone();
        let rel_u64 = relevant_mask.words[0];
        let mut u64_state = try_to_u64_state(&state, width, budget);

        while !rem.is_zero() {
            if let Some((cyc_seg, cyc_off)) = visited.get(&mask) {
                sync_u64_to_state(&mut u64_state, &mut state);
                // Closed a deterministic mask cycle where every mask had sv != 0 and pred == false.
                let mut raw_chunks: SmallVec<[(MaskKey, usize); 8]> = SmallVec::new();
                let first_len = segments[cyc_seg].len - cyc_off;
                if first_len > 0 {
                    raw_chunks.push((segments[cyc_seg].face_key.clone(), first_len));
                }
                for seg in &segments[cyc_seg + 1..] {
                    if seg.len > 0 {
                        raw_chunks.push((seg.face_key.clone(), seg.len));
                    }
                }
                let chunks: SmallVec<[(Arc<NatMatrix>, usize); 8]> = raw_chunks
                    .into_iter()
                    .map(|(fk, l)| (self.ensure_face_matrix(&fk), l))
                    .collect();
                let cyc_len: usize = chunks.iter().map(|(_, l)| *l).sum();

                if chunks.len() == 1 {
                    state = chunks[0].0.apply_power(&state, &rem, budget)?;
                    done = done.add_ref(&rem);
                } else {
                    let cyc_mat = if let Some((clen, m)) = self.cycles.get(&mask) {
                        debug_assert_eq!(*clen, cyc_len);
                        Arc::clone(m)
                    } else {
                        let mut acc = chunks[0]
                            .0
                            .pow(&Nat::from_u64(chunks[0].1 as u64), budget)?;
                        for (m, len) in &chunks[1..] {
                            let p = m.pow(&Nat::from_u64(*len as u64), budget)?;
                            acc = p.mul_mat(&acc, budget)?;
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
                    let mut rem_tail = tail as usize;
                    for (m, len) in &chunks {
                        if rem_tail == 0 {
                            break;
                        }
                        let take = rem_tail.min(*len);
                        state = m.apply_power(&state, &Nat::from_u64(take as u64), budget)?;
                        done = done.add_u64(take as u64);
                        rem_tail -= take;
                    }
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

            let face_key = mask.bit_and(&relevant_mask);
            let face_u64 = face_key.words[0];
            let seg_idx = segments.len();
            let max_run = rem.to_u64().unwrap_or(65536).min(65536);
            let mut run_len: u64 = 0;
            let mut cur_mask = mask;
            let (smat, active_ops) = self.compile_face_support(&face_key);

            let mut stop_found = false;
            let mut pred_triggered = false;
            while run_len < max_run {
                visited.insert(&cur_mask, (seg_idx, run_len as usize));
                let next_mask = if width <= 64 {
                    MaskKey::from_u64(smat.step_u64(cur_mask.words[0]))
                } else {
                    smat.step(&cur_mask)
                };
                run_len += 1;

                if let Some(sv) = stop_variable {
                    let sv_zero = if width <= 64 {
                        ((next_mask.words[0] >> sv) & 1) == 0
                    } else {
                        !next_mask.test(sv)
                    };
                    if sv_zero {
                        cur_mask = next_mask;
                        stop_found = true;
                        break;
                    }
                }
                if pred(&next_mask) {
                    cur_mask = next_mask;
                    pred_triggered = true;
                    break;
                }
                let face_changed = if width <= 64 {
                    (next_mask.words[0] & rel_u64) != face_u64
                } else {
                    next_mask.bit_and(&relevant_mask) != face_key
                };
                if run_len == max_run || face_changed || visited.contains_key(&next_mask) {
                    cur_mask = next_mask;
                    break;
                }
                cur_mask = next_mask;
            }

            if run_len <= 16 {
                flush_small_span(active_ops, run_len, budget, &mut u64_state, &mut state)?;
            } else {
                let mat = self.ensure_face_matrix(&face_key);
                sync_u64_to_state(&mut u64_state, &mut state);
                state = mat.apply_power(&state, &Nat::from_u64(run_len), budget)?;
                u64_state = try_to_u64_state(&state, width, budget);
            }
            done = done.add_u64(run_len);

            if stop_found {
                sync_u64_to_state(&mut u64_state, &mut state);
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
            if pred_triggered {
                sync_u64_to_state(&mut u64_state, &mut state);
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

            rem = rem.sub_u64_checked(run_len).unwrap();
            segments.push(SpanSegment {
                face_key,
                len: run_len as usize,
            });
            mask = cur_mask;
        }

        sync_u64_to_state(&mut u64_state, &mut state);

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
                visited.insert(&probe_mask, (usize::MAX, 0));
                let face_key = probe_mask.bit_and(&self.relevant_mask);
                let (smat, _) = self.compile_face_support(&face_key);
                probe_mask = smat.step(&probe_mask);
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

#[allow(clippy::large_enum_variant)]
enum VisitedMap {
    SmallU64(SmallVec<[(u64, (usize, usize)); 8]>),
    U64(FxHashMap<u64, (usize, usize)>),
    Wide(FxHashMap<MaskKey, (usize, usize)>),
}

impl VisitedMap {
    fn new(width: usize) -> Self {
        if width <= 64 {
            Self::SmallU64(SmallVec::new())
        } else {
            Self::Wide(FxHashMap::default())
        }
    }

    #[inline]
    fn get(&self, key: &MaskKey) -> Option<(usize, usize)> {
        match self {
            Self::SmallU64(v) => {
                let w = key.words[0];
                v.iter().find(|&&(k, _)| k == w).map(|&(_, pos)| pos)
            }
            Self::U64(m) => m.get(&key.words[0]).copied(),
            Self::Wide(m) => m.get(key).copied(),
        }
    }

    #[inline]
    fn contains_key(&self, key: &MaskKey) -> bool {
        match self {
            Self::SmallU64(v) => {
                let w = key.words[0];
                v.iter().any(|&(k, _)| k == w)
            }
            Self::U64(m) => m.contains_key(&key.words[0]),
            Self::Wide(m) => m.contains_key(key),
        }
    }

    #[inline]
    fn insert(&mut self, key: &MaskKey, val: (usize, usize)) {
        match self {
            Self::SmallU64(v) => {
                let w = key.words[0];
                if let Some(entry) = v.iter_mut().find(|&&mut (k, _)| k == w) {
                    entry.1 = val;
                    return;
                }
                if v.len() < 8 {
                    v.push((w, val));
                    return;
                }
                let mut map = FxHashMap::with_capacity_and_hasher(32, Default::default());
                for &(k, pos) in v.iter() {
                    map.insert(k, pos);
                }
                map.insert(w, val);
                *self = Self::U64(map);
            }
            Self::U64(m) => {
                m.insert(key.words[0], val);
            }
            Self::Wide(m) => {
                m.insert(key.clone(), val);
            }
        }
    }
}

fn try_to_u64_state(
    state: &[Nat],
    width: usize,
    budget: &BitBudget,
) -> Option<SmallVec<[u64; 16]>> {
    if width > 64 || budget.max_value_bits.is_some_and(|b| b < 64) {
        return None;
    }
    state.iter().map(Nat::to_u64).collect()
}

fn sync_u64_to_state(u64_state: &mut Option<SmallVec<[u64; 16]>>, state: &mut [Nat]) {
    if let Some(u) = u64_state.take() {
        for (dst, &val) in state.iter_mut().zip(u.iter()) {
            *dst = Nat::from_u64(val);
        }
    }
}

fn support_matrix_from_d0_ops(ops: &[CompactOp], width: usize) -> SupportMatrix {
    let cols_reach = if width <= 64 {
        let mut row_reach: SmallVec<[u64; 64]> = (0..width).map(|i| 1u64 << i).collect();
        for op in ops {
            let s = op.sources[0] as usize;
            let src = row_reach[s];
            row_reach[s] = 0;
            if src != 0 {
                for &d in op.target_slice() {
                    row_reach[d as usize] |= src;
                }
            }
        }
        let mut cols = vec![0u64; width];
        for (r, &rm) in row_reach.iter().enumerate() {
            let mut w = rm;
            while w != 0 {
                let c = w.trailing_zeros() as usize;
                cols[c] |= 1u64 << r;
                w &= w - 1;
            }
        }
        cols.into_iter().map(MaskKey::from_u64).collect()
    } else {
        let mut row_reach: Vec<MaskKey> = (0..width)
            .map(|i| {
                let mut m = MaskKey::zeros(width);
                m.set(i);
                m
            })
            .collect();
        for op in ops {
            let s = op.sources[0] as usize;
            let src = core::mem::replace(&mut row_reach[s], MaskKey::zeros(width));
            for &d in op.target_slice() {
                row_reach[d as usize].or_assign(&src);
            }
        }
        let mut cols = vec![MaskKey::zeros(width); width];
        for (r, rm) in row_reach.iter().enumerate() {
            for (c, col) in cols.iter_mut().enumerate() {
                if rm.test(c) {
                    col.set(r);
                }
            }
        }
        cols
    };
    let mut h = Hasher128::new();
    h.write_u64(width as u64);
    for (c, col) in cols_reach.iter().enumerate() {
        for r in 0..width {
            if col.test(r) {
                h.write_u64((r * width + c) as u64);
            }
        }
    }
    SupportMatrix {
        width,
        cols_reach,
        hash: SupportHash(h.finish().0),
    }
}

fn flush_small_span(
    ops: &[CompactOp],
    run_len: u64,
    budget: &BitBudget,
    u64_state: &mut Option<SmallVec<[u64; 16]>>,
    state: &mut [Nat],
) -> Result<(), EvalError> {
    if let Some(u) = u64_state.as_mut() {
        let snap = u.clone();
        let mut ok = true;
        for _ in 0..run_len {
            if !try_step_ops_u64(ops, u) {
                ok = false;
                break;
            }
        }
        if ok {
            return Ok(());
        }
        *u = snap;
        sync_u64_to_state(u64_state, state);
    }
    for _ in 0..run_len {
        step_ops_nat(ops, state);
        check_state_budget(state, budget)?;
    }
    Ok(())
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

    #[test]
    fn multiface_cycle_and_same_face_batch_run() {
        // Multi-face transient + 2-face cycle: [5,0,0] -> [0,5,0] <-> [0,0,5]
        // (in pass 3 from [0,0,5], (2->0) feeds (0->1) intra-pass -> [0,5,0]).
        let ops = vec![
            CompactOp::from_slices(&[2], &[2], &[0]),
            CompactOp::from_slices(&[1], &[1], &[2]),
            CompactOp::from_slices(&[0], &[0], &[1]),
        ];
        let mut gf = GuardFlowPlan::new(ops, 3);
        let budget = BitBudget::default();
        let res = gf
            .evaluate_until_predicate(
                &[Nat::from_u64(5), Nat::ZERO, Nat::ZERO],
                &Nat::from_u64(100_000),
                None,
                &budget,
                |m| m.test(0) && m.test(2),
            )
            .unwrap();
        assert!(!res.triggered);
        assert_eq!(res.eval.steps, Nat::from_u64(100_000));
        assert_eq!(res.eval.first_zero, StopResult::Never);
        // Even T >= 2 lands on [0, 0, 5]
        assert_eq!(
            res.eval.values,
            vec![Nat::ZERO, Nat::ZERO, Nat::from_u64(5)]
        );

        // Same-face 62-var shift chain waking pred at step 61 (width = 62, u64 fast path).
        let chain_ops: Vec<CompactOp> = (0u32..61)
            .rev()
            .map(|i| CompactOp::from_slices(&[i], &[], &[i + 1]))
            .collect();
        let mut gf2 = GuardFlowPlan::new(chain_ops, 62);
        let mut init = vec![Nat::ZERO; 62];
        init[0] = Nat::from_u64(42);
        let wake = gf2
            .evaluate_until_predicate(&init, &Nat::from_u64(100), None, &budget, |m| m.test(61))
            .unwrap();
        assert!(wake.triggered);
        assert_eq!(wake.eval.steps, Nat::from_u64(61));
        assert_eq!(wake.eval.values[61], Nat::from_u64(42));
    }
}
