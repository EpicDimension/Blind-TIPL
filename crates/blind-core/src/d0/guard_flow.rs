use blind_bigint::{BitBudget, Nat};
use blind_ir::{CompactOp, Hasher128};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;
use std::sync::Arc;

use crate::d0::crt::{
    build_op_guard_specs, compute_face_watches_u64, ComponentOrbitPlan, CrtQueryResult128,
    OpGuardSpec,
};
use crate::d0::matrix::NatMatrix;
use crate::d0::support::{MaskKey, SupportHash, SupportMatrix};
use crate::literal::{check_state_budget, step_ops_nat, try_step_ops_u64};
use crate::types::{EvalError, EvalResult, StopResult};

/// Outcome of [`GuardFlowPlan::evaluate_until_predicate`] and
/// [`GuardFlowPlan::evaluate_until_conjunctions`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PredicateEvalResult {
    pub eval: EvalResult,
    /// `true` iff evaluation stopped because `pred(&mask)` (or a trigger conjunction)
    /// matched at entry, after a step, or on the resulting mask when `steps` completed.
    pub triggered: bool,
}

/// Lazy face compiler and mask-cycle / CRT accelerator for conditional D0 (`GuardFlow`).
///
/// Key theorem: in D0 without deltas, positivity at every intermediate instruction cut inside
/// a pass is 100% determined by the entry positivity bitmask (projected onto guard-relevant vars).
#[derive(Clone, Debug)]
pub struct GuardFlowPlan {
    pub ops: Vec<CompactOp>,
    pub width: usize,
    /// Bitmask of variables whose initial positivity can influence any guard in `ops`.
    pub relevant_mask: MaskKey,
    /// Projected relevant entry mask -> compiled exact pass matrix `M`.
    pub faces: FxHashMap<MaskKey, Arc<NatMatrix>>,
    /// Sibling cache: projected relevant entry mask -> `SupportMatrix` for fast bitwise transitions.
    pub(crate) face_supports: FxHashMap<MaskKey, SupportMatrix>,
    /// Sibling cache: projected relevant entry mask -> guard-stripped active D0 ops for fast stepping.
    pub(crate) face_ops: FxHashMap<MaskKey, Vec<CompactOp>>,
    /// Projected relevant entry mask -> active-op bitset signature for `NatMatrix` deduplication.
    pub(crate) face_active_sigs: FxHashMap<MaskKey, SmallVec<[u64; 2]>>,
    /// Active-op bitset signature -> shared compiled `NatMatrix`.
    pub(crate) active_matrices: FxHashMap<SmallVec<[u64; 2]>, Arc<NatMatrix>>,
    /// Projected relevant entry mask -> `(watch_zero_mask, enable_conjunctions)`.
    pub(crate) face_watches: FxHashMap<MaskKey, (u64, SmallVec<[u64; 16]>)>,
    /// Exact full entry mask -> `(next_full_mask, face_matrix)`.
    pub transitions: FxHashMap<MaskKey, (MaskKey, Arc<NatMatrix>)>,
    /// Cycle entry full mask -> `(cycle_len, cycle_matrix)`.
    pub cycles: FxHashMap<MaskKey, (usize, Arc<NatMatrix>)>,
    op_guard_specs: Vec<OpGuardSpec>,
}

struct SpanSegment {
    face_key: MaskKey,
    len: u128,
}

enum LiteralSpanExit {
    StopFound,
    PredTriggered,
    Continue,
}

struct EvalCursor {
    state: Vec<Nat>,
    mask: MaskKey,
    done: Nat,
    rem: Nat,
    visited: VisitedMap,
    segments: SmallVec<[SpanSegment; 8]>,
    u64_state: Option<SmallVec<[u64; 16]>>,
}

impl EvalCursor {
    fn sync_state(&mut self) {
        sync_u64_to_state(&mut self.u64_state, &mut self.state);
    }

    fn current_mask(&self) -> MaskKey {
        mask_from_states(&self.u64_state, &self.state)
    }

    fn take_exit(
        &mut self,
        exit: LiteralSpanExit,
        stop_variable: Option<usize>,
    ) -> Option<PredicateEvalResult> {
        match exit {
            LiteralSpanExit::StopFound => {
                self.sync_state();
                Some(make_pred_res(
                    core::mem::take(&mut self.state),
                    self.done.clone(),
                    StopResult::Found(self.done.clone()),
                    true,
                    false,
                ))
            }
            LiteralSpanExit::PredTriggered => {
                self.sync_state();
                let fz = if stop_variable.is_some() {
                    StopResult::UpTo(self.done.clone())
                } else {
                    StopResult::Never
                };
                Some(make_pred_res(
                    core::mem::take(&mut self.state),
                    self.done.clone(),
                    fz,
                    false,
                    true,
                ))
            }
            LiteralSpanExit::Continue => None,
        }
    }
}

impl GuardFlowPlan {
    #[must_use]
    pub fn new(ops: Vec<CompactOp>, width: usize) -> Self {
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
        let op_guard_specs = if width <= 64 {
            build_op_guard_specs(&ops)
        } else {
            Vec::new()
        };
        Self {
            ops,
            width,
            relevant_mask,
            faces: FxHashMap::default(),
            face_supports: FxHashMap::default(),
            face_ops: FxHashMap::default(),
            face_active_sigs: FxHashMap::default(),
            active_matrices: FxHashMap::default(),
            face_watches: FxHashMap::default(),
            transitions: FxHashMap::default(),
            cycles: FxHashMap::default(),
            op_guard_specs,
        }
    }

    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        fn map_bytes<V>(m: &FxHashMap<MaskKey, V>, val_b: impl Fn(&V) -> usize) -> usize {
            m.iter()
                .map(|(k, v)| k.approx_bytes() + val_b(v) + 16)
                .sum()
        }
        core::mem::size_of::<Self>()
            + self.ops.capacity() * core::mem::size_of::<CompactOp>()
            + self.op_guard_specs.capacity() * core::mem::size_of::<OpGuardSpec>()
            + self.relevant_mask.approx_bytes()
            + map_bytes(&self.faces, |v| v.approx_bytes())
            + map_bytes(&self.face_supports, |s| s.approx_bytes())
            + map_bytes(&self.face_ops, |v| {
                v.capacity() * core::mem::size_of::<CompactOp>() + 8
            })
            + map_bytes(&self.face_watches, |(_, c)| c.len() * 8 + 16)
            + map_bytes(&self.transitions, |(n, _)| n.approx_bytes() + 8)
            + map_bytes(&self.cycles, |(_, m)| m.approx_bytes() + 8)
    }

    pub(crate) fn compile_face_support(&mut self, key: &MaskKey) {
        if self.face_supports.contains_key(key) {
            return;
        }
        let w = self.width;
        let mut pos: SmallVec<[bool; 64]> = (0..w).map(|i| key.test(i)).collect();
        let mut active_ops = Vec::with_capacity(self.ops.len());
        let mut sig: SmallVec<[u64; 2]> =
            smallvec::smallvec![0u64; self.ops.len().div_ceil(64).max(1)];
        for (idx, op) in self.ops.iter().enumerate() {
            if op.guard_slice().iter().all(|&g| pos[g as usize]) {
                sig[idx / 64] |= 1u64 << (idx % 64);
                let s = op.sources[0] as usize;
                let s_pos = pos[s];
                pos[s] = false;
                if s_pos {
                    for &d in op.target_slice() {
                        pos[d as usize] = true;
                    }
                }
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
        self.face_active_sigs.insert(key.clone(), sig);
    }

    /// Lazily materialize or reuse an active-op-deduplicated `NatMatrix` for a compiled face key.
    pub(crate) fn ensure_face_matrix(&mut self, key: &MaskKey) -> Arc<NatMatrix> {
        if let Some(m) = self.faces.get(key) {
            return Arc::clone(m);
        }
        if let Some(shared) = self
            .face_active_sigs
            .get(key)
            .and_then(|sig| self.active_matrices.get(sig))
        {
            let cloned = Arc::clone(shared);
            self.faces.insert(key.clone(), Arc::clone(&cloned));
            return cloned;
        }
        let mat = Arc::new(NatMatrix::from_d0_ops(&self.face_ops[key], self.width));
        if let Some(sig) = self.face_active_sigs.get(key) {
            self.active_matrices.insert(sig.clone(), Arc::clone(&mat));
        }
        self.faces.insert(key.clone(), Arc::clone(&mat));
        mat
    }

    fn ensure_face_watches(&mut self, face_key: &MaskKey) -> (u64, SmallVec<[u64; 16]>) {
        if let Some((wz, fc)) = self.face_watches.get(face_key) {
            return (*wz, fc.clone());
        }
        let watches = compute_face_watches_u64(&self.ops, &self.op_guard_specs, face_key.words[0]);
        self.face_watches.insert(face_key.clone(), watches.clone());
        watches
    }

    pub fn evaluate(
        &mut self,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
        budget: &BitBudget,
    ) -> Result<EvalResult, EvalError> {
        Ok(self
            .evaluate_until_conjunctions(initial, steps, stop_variable, budget, &[])?
            .eval)
    }

    /// Step exact D0 masked dynamics, stopping immediately before a pass where ANY conjunction
    /// `req` in `trigger_conjunctions` holds (`(mask & req) == req`), or when `stop_variable`
    /// becomes zero, `steps` completes, or CRT/cycle analysis proves neither can ever occur.
    pub fn evaluate_until_conjunctions(
        &mut self,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
        budget: &BitBudget,
        trigger_conjunctions: &[u64],
    ) -> Result<PredicateEvalResult, EvalError> {
        self.evaluate_core(
            initial,
            steps,
            stop_variable,
            budget,
            (self.width <= 64).then_some(trigger_conjunctions),
            |mask| {
                let w0 = mask.words[0];
                trigger_conjunctions.iter().any(|&req| (w0 & req) == req)
            },
        )
    }

    /// Step exact D0 masked dynamics, stopping immediately before executing a pass where
    /// `pred(&mask)` is `true` (or when `stop_variable` becomes zero, `steps` completes,
    /// or a mask cycle closes with `pred == false` everywhere).
    pub fn evaluate_until_predicate<F>(
        &mut self,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
        budget: &BitBudget,
        pred: F,
    ) -> Result<PredicateEvalResult, EvalError>
    where
        F: FnMut(&MaskKey) -> bool,
    {
        self.evaluate_core(initial, steps, stop_variable, budget, None, pred)
    }

    fn evaluate_core<F>(
        &mut self,
        initial: &[Nat],
        steps: &Nat,
        stop_variable: Option<usize>,
        budget: &BitBudget,
        trigger_conjunctions: Option<&[u64]>,
        mut pred: F,
    ) -> Result<PredicateEvalResult, EvalError>
    where
        F: FnMut(&MaskKey) -> bool,
    {
        let state = initial.to_vec();
        let mask = MaskKey::from_state(&state);
        if let Some(early) = check_entry_conditions(&state, &mask, steps, stop_variable, &mut pred)
        {
            return Ok(early);
        }

        let u64_state = try_to_u64_state(&state, self.width, budget);
        let mut cur = EvalCursor {
            state,
            mask,
            done: Nat::ZERO,
            rem: steps.clone(),
            visited: VisitedMap::new(self.width),
            segments: SmallVec::new(),
            u64_state,
        };
        let relevant_mask = self.relevant_mask.clone();

        while !cur.rem.is_zero() {
            if let Some((cyc_seg, cyc_off)) = cur.visited.get(&cur.mask) {
                return self.finish_visited_cycle(&mut cur, cyc_seg, cyc_off, budget);
            }

            let face_key = cur.mask.bit_and(&relevant_mask);
            self.compile_face_support(&face_key);

            if let Some(triggers) = trigger_conjunctions {
                if let Some(outcome) =
                    self.try_crt_face_step(&face_key, &mut cur, stop_variable, budget, triggers)?
                {
                    match outcome {
                        Some(res) => return Ok(res),
                        None => continue,
                    }
                }
            }

            let exit = self.step_literal_span(
                &face_key,
                &relevant_mask,
                &mut cur,
                stop_variable,
                budget,
                &mut pred,
            )?;
            if let Some(res) = cur.take_exit(exit, stop_variable) {
                return Ok(res);
            }
        }

        cur.sync_state();
        let first_zero =
            self.probe_horizon(&cur.mask, &cur.done, stop_variable, &mut cur.visited, pred);
        Ok(PredicateEvalResult {
            eval: EvalResult {
                values: cur.state,
                steps: cur.done,
                first_zero,
                terminated: false,
            },
            triggered: false,
        })
    }

    fn try_crt_face_step(
        &mut self,
        face_key: &MaskKey,
        cur: &mut EvalCursor,
        stop_variable: Option<usize>,
        budget: &BitBudget,
        trigger_conjunctions: &[u64],
    ) -> Result<Option<Option<PredicateEvalResult>>, EvalError> {
        let (watch_zero_mask, mut all_conj) = self.ensure_face_watches(face_key);
        let Some(plan) = ComponentOrbitPlan::from_support_u64(
            &self.face_supports[face_key],
            self.width,
            cur.mask.words[0],
        ) else {
            return Ok(None);
        };
        for &req in trigger_conjunctions {
            if !all_conj.contains(&req) {
                all_conj.push(req);
            }
        }
        let max_t = cur.rem.to_u128().unwrap_or(u128::MAX);
        match plan.earliest_any_event_u128(1, max_t, stop_variable, watch_zero_mask, &all_conj) {
            CrtQueryResult128::ProvenNever => {
                let jump = cur.rem.clone();
                self.apply_face_jump(face_key, &jump, cur, budget)?;
                cur.sync_state();
                Ok(Some(Some(make_pred_res(
                    core::mem::take(&mut cur.state),
                    cur.done.add_ref(&cur.rem),
                    StopResult::Never,
                    false,
                    false,
                ))))
            }
            CrtQueryResult128::NoneInWindow => {
                let jump_nat = if cur.rem.to_u128().is_some() {
                    cur.rem.clone()
                } else {
                    Nat::from_u128(max_t)
                };
                let jump_u128 = jump_nat.to_u128().unwrap_or(max_t);
                self.advance_crt_span(face_key, &jump_nat, jump_u128, cur, budget)?;
                Ok(Some(None))
            }
            CrtQueryResult128::HitAt(k) => {
                debug_assert!(k >= 1);
                cur.visited.insert(&cur.mask, (cur.segments.len(), 0));
                let jump_nat = Nat::from_u128(k);
                self.apply_face_jump(face_key, &jump_nat, cur, budget)?;
                cur.done = cur.done.add_ref(&jump_nat);
                let next_mask = cur.current_mask();
                if let Ok(k64) = u64::try_from(k) {
                    debug_assert_eq!(next_mask.words[0], plan.mask_at(k64));
                }
                let exit = if stop_variable.is_some_and(|sv| !next_mask.test(sv)) {
                    LiteralSpanExit::StopFound
                } else if trigger_conjunctions
                    .iter()
                    .any(|&req| (next_mask.words[0] & req) == req)
                {
                    LiteralSpanExit::PredTriggered
                } else {
                    cur.rem = cur.rem.sub_checked(&jump_nat).unwrap();
                    cur.segments.push(SpanSegment {
                        face_key: face_key.clone(),
                        len: k,
                    });
                    cur.mask = next_mask;
                    return Ok(Some(None));
                };
                Ok(Some(cur.take_exit(exit, stop_variable)))
            }
            CrtQueryResult128::TooComplex => Ok(None),
        }
    }

    fn advance_crt_span(
        &mut self,
        face_key: &MaskKey,
        jump_nat: &Nat,
        jump_u128: u128,
        cur: &mut EvalCursor,
        budget: &BitBudget,
    ) -> Result<(), EvalError> {
        self.apply_face_jump(face_key, jump_nat, cur, budget)?;
        cur.done = cur.done.add_ref(jump_nat);
        cur.rem = cur.rem.sub_checked(jump_nat).unwrap();
        cur.mask = cur.current_mask();
        cur.segments.push(SpanSegment {
            face_key: face_key.clone(),
            len: jump_u128,
        });
        Ok(())
    }

    fn apply_face_jump(
        &mut self,
        face_key: &MaskKey,
        jump: &Nat,
        cur: &mut EvalCursor,
        budget: &BitBudget,
    ) -> Result<(), EvalError> {
        if let Some(j64) = jump.to_u64().filter(|&j| j <= 16) {
            flush_small_span(
                &self.face_ops[face_key],
                j64,
                budget,
                &mut cur.u64_state,
                &mut cur.state,
            )
        } else {
            let mat = self.ensure_face_matrix(face_key);
            cur.sync_state();
            cur.state = mat.apply_power(&cur.state, jump, budget)?;
            cur.u64_state = try_to_u64_state(&cur.state, self.width, budget);
            Ok(())
        }
    }

    fn finish_visited_cycle(
        &mut self,
        cur: &mut EvalCursor,
        cyc_seg: usize,
        cyc_off: usize,
        budget: &BitBudget,
    ) -> Result<PredicateEvalResult, EvalError> {
        cur.sync_state();
        let mut raw_chunks: SmallVec<[(MaskKey, u128); 8]> = SmallVec::new();
        let first_len = cur.segments[cyc_seg].len - cyc_off as u128;
        if first_len > 0 {
            raw_chunks.push((cur.segments[cyc_seg].face_key.clone(), first_len));
        }
        for seg in &cur.segments[cyc_seg + 1..] {
            if seg.len > 0 {
                raw_chunks.push((seg.face_key.clone(), seg.len));
            }
        }
        let chunks: SmallVec<[(Arc<NatMatrix>, u128); 8]> = raw_chunks
            .into_iter()
            .map(|(fk, l)| (self.ensure_face_matrix(&fk), l))
            .collect();
        let cyc_len: u128 = chunks.iter().map(|(_, l)| *l).sum();
        let mut next_done = cur.done.clone();

        if chunks.len() == 1 {
            cur.state = chunks[0].0.apply_power(&cur.state, &cur.rem, budget)?;
            next_done = next_done.add_ref(&cur.rem);
        } else {
            let cyc_mat = if let Some(m) = usize::try_from(cyc_len)
                .ok()
                .and_then(|cl| self.cycles.get(&cur.mask).filter(|(len, _)| *len == cl))
                .map(|(_, m)| Arc::clone(m))
            {
                m
            } else {
                let mut acc = chunks[0].0.pow(&Nat::from_u128(chunks[0].1), budget)?;
                for (m, len) in &chunks[1..] {
                    let p = m.pow(&Nat::from_u128(*len), budget)?;
                    acc = p.mul_mat(&acc, budget)?;
                }
                let arc = Arc::new(acc);
                if let Ok(cl) = usize::try_from(cyc_len) {
                    self.cycles.insert(cur.mask.clone(), (cl, Arc::clone(&arc)));
                }
                arc
            };

            let cyc_nat = Nat::from_u128(cyc_len);
            let (laps, tail_nat) = cur.rem.div_rem(&cyc_nat);
            if !laps.is_zero() {
                cur.state = cyc_mat.apply_power(&cur.state, &laps, budget)?;
                next_done = next_done.add_ref(&laps.mul_ref(&cyc_nat));
            }
            let mut rem_tail = tail_nat.to_u128().unwrap_or(0);
            for (m, len) in &chunks {
                if rem_tail == 0 {
                    break;
                }
                let take = rem_tail.min(*len);
                cur.state = m.apply_power(&cur.state, &Nat::from_u128(take), budget)?;
                next_done = next_done.add_ref(&Nat::from_u128(take));
                rem_tail -= take;
            }
        }
        Ok(make_pred_res(
            core::mem::take(&mut cur.state),
            next_done,
            StopResult::Never,
            false,
            false,
        ))
    }

    fn step_literal_span<F>(
        &mut self,
        face_key: &MaskKey,
        relevant_mask: &MaskKey,
        cur: &mut EvalCursor,
        stop_variable: Option<usize>,
        budget: &BitBudget,
        mut pred: F,
    ) -> Result<LiteralSpanExit, EvalError>
    where
        F: FnMut(&MaskKey) -> bool,
    {
        let width = self.width;
        let rel_u64 = relevant_mask.words[0];
        let face_u64 = face_key.words[0];
        let seg_idx = cur.segments.len();
        let max_run = cur.rem.to_u64().unwrap_or(65536).min(65536);
        let mut run_len: u64 = 0;
        let mut cur_mask = cur.mask.clone();
        let smat = &self.face_supports[face_key];

        let mut exit = LiteralSpanExit::Continue;
        while run_len < max_run {
            cur.visited.insert(&cur_mask, (seg_idx, run_len as usize));
            let next_mask = smat.step(&cur_mask);
            run_len += 1;

            if stop_variable.is_some_and(|sv| !next_mask.test(sv)) {
                cur_mask = next_mask;
                exit = LiteralSpanExit::StopFound;
                break;
            }
            if pred(&next_mask) {
                cur_mask = next_mask;
                exit = LiteralSpanExit::PredTriggered;
                break;
            }
            let face_changed = if width <= 64 {
                (next_mask.words[0] & rel_u64) != face_u64
            } else {
                next_mask.bit_and(relevant_mask) != *face_key
            };
            cur_mask = next_mask;
            if run_len == max_run || face_changed || cur.visited.contains_key(&cur_mask) {
                break;
            }
        }

        self.apply_face_jump(face_key, &Nat::from_u64(run_len), cur, budget)?;
        cur.done = cur.done.add_u64(run_len);
        if matches!(exit, LiteralSpanExit::Continue) {
            cur.rem = cur.rem.sub_u64_checked(run_len).unwrap();
            cur.segments.push(SpanSegment {
                face_key: face_key.clone(),
                len: run_len as u128,
            });
            cur.mask = cur_mask;
        }
        Ok(exit)
    }

    fn probe_horizon<F>(
        &mut self,
        mask: &MaskKey,
        done: &Nat,
        stop_variable: Option<usize>,
        visited: &mut VisitedMap,
        mut pred: F,
    ) -> StopResult
    where
        F: FnMut(&MaskKey) -> bool,
    {
        let Some(sv) = stop_variable else {
            return StopResult::Never;
        };
        let mut first_zero = StopResult::UpTo(done.clone());
        let mut probe_mask = mask.clone();
        let mut probe_step = done.clone();
        for _ in 0..128 {
            if visited.contains_key(&probe_mask) {
                first_zero = StopResult::Never;
                break;
            }
            visited.insert(&probe_mask, (usize::MAX, 0));
            let face_key = probe_mask.bit_and(&self.relevant_mask);
            self.compile_face_support(&face_key);
            probe_mask = self.face_supports[&face_key].step(&probe_mask);
            probe_step = probe_step.add_u64(1);
            if !probe_mask.test(sv) {
                first_zero = StopResult::Found(probe_step);
                break;
            }
            if pred(&probe_mask) {
                break;
            }
        }
        first_zero
    }
}

#[inline]
fn make_pred_res(
    values: Vec<Nat>,
    steps: Nat,
    first_zero: StopResult,
    terminated: bool,
    triggered: bool,
) -> PredicateEvalResult {
    PredicateEvalResult {
        eval: EvalResult {
            values,
            steps,
            first_zero,
            terminated,
        },
        triggered,
    }
}

fn check_entry_conditions<F>(
    state: &[Nat],
    mask: &MaskKey,
    steps: &Nat,
    stop_variable: Option<usize>,
    mut pred: F,
) -> Option<PredicateEvalResult>
where
    F: FnMut(&MaskKey) -> bool,
{
    if stop_variable.is_some_and(|sv| !mask.test(sv)) {
        return Some(make_pred_res(
            state.to_vec(),
            Nat::ZERO,
            StopResult::Found(Nat::ZERO),
            true,
            false,
        ));
    }
    if steps.is_zero() || pred(mask) {
        let fz = if stop_variable.is_some() {
            StopResult::UpTo(Nat::ZERO)
        } else {
            StopResult::Never
        };
        return Some(make_pred_res(
            state.to_vec(),
            Nat::ZERO,
            fz,
            false,
            !steps.is_zero() || pred(mask),
        ));
    }
    None
}

#[inline]
fn mask_from_states(u64_state: &Option<SmallVec<[u64; 16]>>, state: &[Nat]) -> MaskKey {
    if let Some(u) = u64_state {
        let mut m = 0u64;
        for (i, &v) in u.iter().enumerate() {
            if v != 0 {
                m |= 1u64 << i;
            }
        }
        MaskKey::from_u64(m)
    } else {
        MaskKey::from_state(state)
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
            Self::SmallU64(v) => v.iter().find(|&&(k, _)| k == key.words[0]).map(|&(_, p)| p),
            Self::U64(m) => m.get(&key.words[0]).copied(),
            Self::Wide(m) => m.get(key).copied(),
        }
    }

    #[inline]
    fn contains_key(&self, key: &MaskKey) -> bool {
        self.get(key).is_some()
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
                let mut map: FxHashMap<u64, (usize, usize)> = v.iter().copied().collect();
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
    let mut cols_reach = vec![MaskKey::zeros(width); width];
    let mut h = Hasher128::new();
    h.write_u64(width as u64);
    for (c, col) in cols_reach.iter_mut().enumerate() {
        for (r, rm) in row_reach.iter().enumerate() {
            if rm.test(c) {
                col.set(r);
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
        if (0..run_len).all(|_| try_step_ops_u64(ops, u)) {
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

    /// Appends `len` ops producing an unguarded cycle of exact period `len - 1` on `start..start+len`.
    fn add_cycle_ops(ops: &mut Vec<CompactOp>, start: u32, len: u32) {
        for i in (0..len).rev() {
            ops.push(CompactOp::from_slices(
                &[start + i],
                &[],
                &[start + (i + 1) % len],
            ));
        }
    }

    #[test]
    fn predicate_stops_at_entry_and_respects_stop_priority() {
        let ops = vec![
            CompactOp::from_slices(&[0], &[], &[1]),
            CompactOp::from_slices(&[1], &[], &[0]),
        ];
        let mut gf = GuardFlowPlan::new(ops, 2);
        let b = BitBudget::default();
        let t10 = Nat::from_u64(10);
        let res = gf
            .evaluate_until_predicate(
                &[Nat::from_u64(3), Nat::from_u64(5)],
                &t10,
                Some(0),
                &b,
                |m| m.test(1),
            )
            .unwrap();
        assert!(res.triggered && !res.eval.terminated && res.eval.steps == Nat::ZERO);
        assert_eq!(res.eval.first_zero, StopResult::UpTo(Nat::ZERO));

        let sres = gf
            .evaluate_until_predicate(&[Nat::ZERO, Nat::from_u64(5)], &t10, Some(0), &b, |m| {
                m.test(1)
            })
            .unwrap();
        assert!(!sres.triggered && sres.eval.terminated);
        assert_eq!(sres.eval.first_zero, StopResult::Found(Nat::ZERO));
    }

    #[test]
    fn predicate_stops_on_trigger_and_handles_cycle_never_triggered() {
        let ops = vec![
            CompactOp::from_slices(&[1], &[], &[0]),
            CompactOp::from_slices(&[2], &[], &[1]),
            CompactOp::from_slices(&[0], &[], &[2]),
        ];
        let mut gf = GuardFlowPlan::new(ops, 3);
        let budget = BitBudget::default();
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
        assert_eq!(res.eval.steps, Nat::from_u64(2));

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
        assert_eq!(cyc_res.eval.steps, Nat::from_u64(1_000_000));
        assert_eq!(cyc_res.eval.first_zero, StopResult::Never);
    }

    #[test]
    fn predicate_boundary_stop_priority_and_probe_halt() {
        let mut gf = GuardFlowPlan::new(vec![CompactOp::from_slices(&[0], &[0], &[1])], 2);
        let res = gf
            .evaluate_until_predicate(
                &[Nat::from_u64(4), Nat::ZERO],
                &Nat::from_u64(5),
                Some(0),
                &BitBudget::default(),
                |m| m.test(1),
            )
            .unwrap();
        assert!(!res.triggered && res.eval.terminated);
        assert_eq!(res.eval.first_zero, StopResult::Found(Nat::from_u64(1)));
    }

    #[test]
    fn crt_smoke_3_cycles_and_never() {
        // Cycles of periods 3, 5, 7 => lcm = 105.
        let mut ops = Vec::new();
        let mut init = vec![Nat::ZERO; 18];
        let mut trig = 0u64;
        for (start, len) in [(0u32, 4u32), (4, 6), (10, 8)] {
            add_cycle_ops(&mut ops, start, len);
            init[start as usize] = Nat::ONE;
            trig |= 1u64 << (start + len - 1);
        }
        let mut gf = GuardFlowPlan::new(ops, 18);
        let res = gf
            .evaluate_until_conjunctions(
                &init,
                &Nat::from_u64(500),
                None,
                &BitBudget::default(),
                &[trig],
            )
            .unwrap();
        assert!(res.triggered);
        assert_eq!(res.eval.steps, Nat::from_u64(105));
    }
}
