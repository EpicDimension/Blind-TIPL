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
    pub triggered: bool,
}

#[derive(Clone, Debug)]
struct CrtFaceCache {
    smat: SupportMatrix,
    exec: Option<Arc<FacePowerPlan>>,
    wz: u64,
    face_conj: SmallVec<[u64; 16]>,
    plan: Option<ComponentOrbitPlan>,
    hint_t: u128,
    last_t0: u128,
    event_key: (Option<usize>, SmallVec<[u64; 4]>),
    all_conj: SmallVec<[u64; 16]>,
    zero_next: Option<u128>,
    conj_next: SmallVec<[Option<u128>; 8]>,
}

/// Lazy face compiler and mask-cycle / CRT accelerator for conditional D0 (`GuardFlow`).
#[derive(Clone, Debug)]
pub struct GuardFlowPlan {
    pub ops: Vec<CompactOp>,
    pub width: usize,
    pub relevant_mask: MaskKey,
    pub faces: FxHashMap<MaskKey, Arc<NatMatrix>>,
    pub(crate) face_supports: FxHashMap<MaskKey, SupportMatrix>,
    pub(crate) face_ops: FxHashMap<MaskKey, Vec<CompactOp>>,
    pub(crate) face_active_sigs: FxHashMap<MaskKey, SmallVec<[u64; 2]>>,
    pub(crate) active_matrices: FxHashMap<SmallVec<[u64; 2]>, Arc<NatMatrix>>,
    active_execs: FxHashMap<SmallVec<[u64; 2]>, Option<Arc<FacePowerPlan>>>,
    pub(crate) face_watches: FxHashMap<MaskKey, (u64, SmallVec<[u64; 16]>)>,
    crt_cache: FxHashMap<u64, CrtFaceCache>,
    pub transitions: FxHashMap<MaskKey, (MaskKey, Arc<NatMatrix>)>,
    pub cycles: FxHashMap<MaskKey, (usize, Arc<NatMatrix>)>,
    op_guard_specs: Vec<OpGuardSpec>,
}

struct EvalCursor<'a> {
    width: usize,
    sv: Option<usize>,
    budget: &'a BitBudget,
    state: Vec<Nat>,
    mask: MaskKey,
    done: Nat,
    rem: Nat,
    rem_u128: Option<u128>,
    done_u128: u128,
    vis: FxHashMap<MaskKey, (usize, usize)>,
    segments: Vec<(MaskKey, u128)>,
    u64_state: Option<SmallVec<[u64; 16]>>,
}

impl<'a> EvalCursor<'a> {
    fn done_nat(&self) -> Nat {
        self.rem_u128
            .map_or_else(|| self.done.clone(), |_| Nat::from_u128(self.done_u128))
    }

    fn sync_state(&mut self) {
        if let Some(u) = self.u64_state.take() {
            for (d, &v) in self.state.iter_mut().zip(u.iter()) {
                *d = Nat::from_u64(v);
            }
        }
    }

    fn finish(&mut self, fz: StopResult, term: bool, trig: bool) -> PredicateEvalResult {
        let done = self.done_nat();
        self.sync_state();
        mk(core::mem::take(&mut self.state), done, fz, term, trig)
    }

    fn step_done(
        &mut self,
        fk: MaskKey,
        k: u128,
        nw0: Option<u64>,
        trig: bool,
    ) -> Option<PredicateEvalResult> {
        if let Some(r) = self.rem_u128.as_mut() {
            self.done_u128 += k;
            *r -= k;
        } else {
            let kn = Nat::from_u128(k);
            self.done = self.done.add_ref(&kn);
            self.rem = self.rem.sub_checked(&kn).unwrap();
        }
        let w0 = nw0.unwrap_or_else(|| mask_w0(&self.u64_state, &self.state));
        self.mask = if self.width <= 64 {
            MaskKey::from_u64(w0)
        } else {
            MaskKey::from_state(&self.state)
        };
        let stop_hit = self.sv.is_some_and(|sv| !self.mask.test(sv));
        if stop_hit || trig {
            let fz = if stop_hit {
                StopResult::Found(self.done_nat())
            } else {
                self.sv
                    .map_or(StopResult::Never, |_| StopResult::UpTo(self.done_nat()))
            };
            return Some(self.finish(fz, stop_hit, !stop_hit));
        }
        self.segments.push((fk, k));
        None
    }
}

impl GuardFlowPlan {
    #[must_use]
    pub fn new(ops: Vec<CompactOp>, width: usize) -> Self {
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
        let mut relevant_mask = MaskKey::zeros(width);
        (0..width)
            .filter(|&i| rel[i])
            .for_each(|i| relevant_mask.set(i));
        let specs = if width <= 64 {
            build_op_guard_specs(&ops)
        } else {
            Vec::new()
        };
        Self {
            op_guard_specs: specs,
            ops,
            width,
            relevant_mask,
            faces: FxHashMap::default(),
            face_supports: FxHashMap::default(),
            face_ops: FxHashMap::default(),
            face_active_sigs: FxHashMap::default(),
            active_matrices: FxHashMap::default(),
            active_execs: FxHashMap::default(),
            face_watches: FxHashMap::default(),
            crt_cache: FxHashMap::default(),
            transitions: FxHashMap::default(),
            cycles: FxHashMap::default(),
        }
    }

    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        let mut b = core::mem::size_of::<Self>() + self.relevant_mask.approx_bytes();
        b += self.ops.capacity() * 32 + self.crt_cache.len() * 320;
        b += self.face_ops.len() * 64 + self.transitions.len() * 48;
        let fv: usize = self.faces.values().map(|v| v.approx_bytes() + 32).sum();
        let fs: usize = self
            .face_supports
            .values()
            .map(|s| s.approx_bytes() + 32)
            .sum();
        let cy: usize = self
            .cycles
            .values()
            .map(|(_, m)| m.approx_bytes() + 32)
            .sum();
        b + fv + fs + cy
    }

    pub(crate) fn compile_face_support(&mut self, key: &MaskKey) {
        if self.face_supports.contains_key(key) {
            return;
        }
        let mut pos: SmallVec<[bool; 64]> = (0..self.width).map(|i| key.test(i)).collect();
        let mut active = Vec::with_capacity(self.ops.len());
        let mut sig: SmallVec<[u64; 2]> =
            smallvec::smallvec![0u64; self.ops.len().div_ceil(64).max(1)];
        for (idx, op) in self.ops.iter().enumerate() {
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
        let (smat, unit) = support_matrix_from_d0_ops(&active, self.width);
        self.active_execs.entry(sig.clone()).or_insert_with(|| {
            unit.then(|| FacePowerPlan::from_support_u64(&smat))
                .flatten()
                .map(Arc::new)
        });
        self.face_supports.insert(key.clone(), smat);
        self.face_ops.insert(key.clone(), active);
        self.face_active_sigs.insert(key.clone(), sig);
    }

    pub(crate) fn ensure_face_matrix(&mut self, key: &MaskKey) -> Arc<NatMatrix> {
        if let Some(m) = self.faces.get(key) {
            return Arc::clone(m);
        }
        let sig = self.face_active_sigs.get(key);
        let mat = sig
            .and_then(|s| self.active_matrices.get(s))
            .map(Arc::clone)
            .unwrap_or_else(|| {
                let m = Arc::new(NatMatrix::from_d0_ops(&self.face_ops[key], self.width));
                if let Some(s) = sig {
                    self.active_matrices.insert(s.clone(), Arc::clone(&m));
                }
                m
            });
        self.faces.insert(key.clone(), Arc::clone(&mat));
        mat
    }

    pub fn evaluate(
        &mut self,
        init: &[Nat],
        steps: &Nat,
        sv: Option<usize>,
        b: &BitBudget,
    ) -> Result<EvalResult, EvalError> {
        Ok(self
            .evaluate_until_conjunctions(init, steps, sv, b, &[])?
            .eval)
    }

    /// Step D0 dynamics until `conj` matches, `sv` hits zero, `steps` finishes, or CRT proves Never.
    pub fn evaluate_until_conjunctions(
        &mut self,
        init: &[Nat],
        steps: &Nat,
        sv: Option<usize>,
        b: &BitBudget,
        conj: &[u64],
    ) -> Result<PredicateEvalResult, EvalError> {
        let tr = (self.width <= 64).then_some(conj);
        let p = |m: &MaskKey| conj.iter().any(|&r| (m.words[0] & r) == r);
        self.eval_core(init, steps, sv, b, tr, p)
    }

    /// Step D0 dynamics until `pred(&mask)` is `true`, `sv` hits zero, `steps` completes, or a cycle closes.
    pub fn evaluate_until_predicate(
        &mut self,
        init: &[Nat],
        steps: &Nat,
        sv: Option<usize>,
        b: &BitBudget,
        pred: impl FnMut(&MaskKey) -> bool,
    ) -> Result<PredicateEvalResult, EvalError> {
        self.eval_core(init, steps, sv, b, None, pred)
    }

    fn eval_core(
        &mut self,
        init: &[Nat],
        steps: &Nat,
        sv: Option<usize>,
        budget: &BitBudget,
        triggers: Option<&[u64]>,
        mut pred: impl FnMut(&MaskKey) -> bool,
    ) -> Result<PredicateEvalResult, EvalError> {
        let (state, mask) = (init.to_vec(), MaskKey::from_state(init));
        if sv.is_some_and(|v| !mask.test(v)) {
            return Ok(mk(
                state,
                Nat::ZERO,
                StopResult::Found(Nat::ZERO),
                true,
                false,
            ));
        }
        if steps.is_zero() || pred(&mask) {
            let fz = sv.map_or(StopResult::Never, |_| StopResult::UpTo(Nat::ZERO));
            return Ok(mk(
                state,
                Nat::ZERO,
                fz,
                false,
                !steps.is_zero() || pred(&mask),
            ));
        }
        let rem_u128 = steps.to_u128();
        let rem = if rem_u128.is_some() {
            Nat::ZERO
        } else {
            steps.clone()
        };
        let cap = usize::from(triggers.is_some()) * 64;
        let u64_state = to_u64_state(self.width, budget, init);
        let mut cur = EvalCursor {
            width: self.width,
            sv,
            budget,
            state,
            mask,
            done: Nat::ZERO,
            rem,
            rem_u128,
            done_u128: 0,
            vis: FxHashMap::with_capacity_and_hasher(cap, Default::default()),
            segments: Vec::with_capacity(cap),
            u64_state,
        };
        let (rel, rel_w0) = (self.relevant_mask.clone(), self.relevant_mask.words[0]);
        while !cur.rem_u128.map_or_else(|| cur.rem.is_zero(), |r| r == 0) {
            if let Some(&(seg, off)) = cur.vis.get(&cur.mask) {
                return self.finish_visited_cycle(cur, seg, off);
            }
            if let Some(trig) = triggers {
                match self.try_crt_step(cur.mask.words[0] & rel_w0, &mut cur, trig)? {
                    Some(Some(res)) => return Ok(res),
                    Some(None) => continue,
                    None => {}
                }
            }
            let fk = cur.mask.bit_and(&rel);
            self.compile_face_support(&fk);
            if let Some(res) = self.step_literal_span(&fk, &rel, &mut cur, &mut pred)? {
                return Ok(res);
            }
        }
        let fz = self.probe_horizon(&mut cur, pred);
        Ok(cur.finish(fz, false, false))
    }

    fn try_crt_step(
        &mut self,
        fk_u64: u64,
        cur: &mut EvalCursor<'_>,
        triggers: &[u64],
    ) -> Result<Option<Option<PredicateEvalResult>>, EvalError> {
        let (cur_w0, fk) = (cur.mask.words[0], MaskKey::from_u64(fk_u64));
        if !self.crt_cache.contains_key(&fk_u64) {
            self.compile_face_support(&fk);
            let smat = self.face_supports[&fk].clone();
            let exec = self.active_execs[&self.face_active_sigs[&fk]].clone();
            let (ops, specs) = (&self.ops, &self.op_guard_specs);
            let (wz, fc) = self
                .face_watches
                .entry(fk.clone())
                .or_insert_with(|| compute_face_watches_u64(ops, specs, fk_u64))
                .clone();
            self.crt_cache.insert(
                fk_u64,
                CrtFaceCache {
                    smat,
                    exec,
                    wz,
                    face_conj: fc,
                    plan: None,
                    hint_t: 0,
                    last_t0: u128::MAX,
                    event_key: (None, SmallVec::new()),
                    all_conj: SmallVec::new(),
                    zero_next: None,
                    conj_next: SmallVec::new(),
                },
            );
        }
        let cache = self.crt_cache.get_mut(&fk_u64).unwrap();
        let m1 = cache.smat.step_u64(cur_w0);
        let m1_hit = cur.sv.is_some_and(|sv| ((m1 >> sv) & 1) == 0)
            || (m1 & cache.wz) != cache.wz
            || cache
                .face_conj
                .iter()
                .chain(triggers)
                .any(|&r| (m1 & r) == r);
        let (k, check_hit) = if m1_hit {
            (1u128, true)
        } else {
            let Some((t0, earliest)) =
                query_cached_crt(cache, self.width, cur_w0, cur.sv, triggers)
            else {
                return Ok(None);
            };
            if earliest == u128::MAX {
                let (ex, jmp) = (
                    cache.exec.clone(),
                    cur.rem_u128.map_or_else(|| cur.rem.clone(), Nat::from_u128),
                );
                self.apply_jump(&fk, ex.as_deref(), &jmp, cur)?;
                if let Some(r) = cur.rem_u128 {
                    cur.done_u128 += r;
                } else {
                    cur.done = cur.done.add_ref(&jmp);
                }
                return Ok(Some(Some(cur.finish(StopResult::Never, false, false))));
            }
            let diff = earliest - t0;
            match cur.rem_u128 {
                Some(r) if diff > r => (r, false),
                _ => {
                    cache.hint_t = earliest + 1;
                    (diff, true)
                }
            }
        };
        let exec = cache.exec.clone();
        if check_hit {
            cur.vis.insert(cur.mask.clone(), (cur.segments.len(), 0));
        }
        let nw0 = self.apply_jump(&fk, exec.as_deref(), &Nat::from_u128(k), cur)?;
        let w0 = nw0.unwrap_or_else(|| mask_w0(&cur.u64_state, &cur.state));
        let hit = check_hit && triggers.iter().any(|&r| (w0 & r) == r);
        Ok(Some(cur.step_done(fk, k, nw0, hit)))
    }

    fn apply_jump(
        &mut self,
        fk: &MaskKey,
        exec: Option<&FacePowerPlan>,
        jump: &Nat,
        cur: &mut EvalCursor<'_>,
    ) -> Result<Option<u64>, EvalError> {
        if let (Some(u), Some(ex), Some(j64)) = (cur.u64_state.as_mut(), exec, jump.to_u64()) {
            if let Some(res) = ex.try_apply_u64(u, cur.mask.words[0], j64, cur.budget) {
                return res.map(Some);
            }
        }
        if let Some(j64) = jump.to_u64().filter(|&j| j <= 16) {
            flush_small_span(&self.face_ops[fk], j64, cur)?;
            return Ok(None);
        }
        let mat = self.ensure_face_matrix(fk);
        cur.sync_state();
        cur.state = mat.apply_power(&cur.state, jump, cur.budget)?;
        cur.u64_state = to_u64_state(self.width, cur.budget, &cur.state);
        Ok(None)
    }

    fn finish_visited_cycle(
        &mut self,
        mut cur: EvalCursor<'_>,
        seg: usize,
        off: usize,
    ) -> Result<PredicateEvalResult, EvalError> {
        cur.sync_state();
        let chunks: SmallVec<[(Arc<NatMatrix>, u128); 8]> = (seg..cur.segments.len())
            .filter_map(|i| {
                let l = cur.segments[i].1 - if i == seg { off as u128 } else { 0 };
                (l > 0).then(|| (self.ensure_face_matrix(&cur.segments[i].0), l))
            })
            .collect();
        let rem = cur.rem_u128.map_or_else(|| cur.rem.clone(), Nat::from_u128);
        let mut done = cur.done_nat();
        if chunks.len() == 1 {
            cur.state = chunks[0].0.apply_power(&cur.state, &rem, cur.budget)?;
            done = done.add_ref(&rem);
            return Ok(mk(cur.state, done, StopResult::Never, false, false));
        }
        let cyc_len: u128 = chunks.iter().map(|(_, l)| *l).sum();
        let cl_opt = usize::try_from(cyc_len).ok();
        let hit = cl_opt.and_then(|cl| self.cycles.get(&cur.mask).filter(|(l, _)| *l == cl));
        let cyc_mat = match hit {
            Some((_, m)) => Arc::clone(m),
            None => {
                let mut acc = chunks[0].0.pow(&Nat::from_u128(chunks[0].1), cur.budget)?;
                for (m, len) in &chunks[1..] {
                    acc = m
                        .pow(&Nat::from_u128(*len), cur.budget)?
                        .mul_mat(&acc, cur.budget)?;
                }
                let arc = Arc::new(acc);
                if let Some(cl) = cl_opt {
                    self.cycles.insert(cur.mask.clone(), (cl, Arc::clone(&arc)));
                }
                arc
            }
        };
        let cyc_nat = Nat::from_u128(cyc_len);
        let (laps, tail) = rem.div_rem(&cyc_nat);
        if !laps.is_zero() {
            cur.state = cyc_mat.apply_power(&cur.state, &laps, cur.budget)?;
            done = done.add_ref(&laps.mul_ref(&cyc_nat));
        }
        let mut rem_tail = tail.to_u128().unwrap_or(0);
        for (m, len) in &chunks {
            let take = rem_tail.min(*len);
            if take > 0 {
                cur.state = m.apply_power(&cur.state, &Nat::from_u128(take), cur.budget)?;
                done = done.add_ref(&Nat::from_u128(take));
                rem_tail -= take;
            }
        }
        Ok(mk(cur.state, done, StopResult::Never, false, false))
    }

    fn step_literal_span(
        &mut self,
        fk: &MaskKey,
        rel: &MaskKey,
        cur: &mut EvalCursor<'_>,
        pred: &mut impl FnMut(&MaskKey) -> bool,
    ) -> Result<Option<PredicateEvalResult>, EvalError> {
        let (rel_u64, face_u64, seg) = (rel.words[0], fk.words[0], cur.segments.len());
        let max_run = cur.rem_u128.map_or(65536, |r| r.min(65536) as u64);
        let (mut run, mut cm, smat) = (0u64, cur.mask.clone(), &self.face_supports[fk]);
        let (mut stop_hit, mut pred_hit) = (false, false);
        while run < max_run {
            cur.vis.insert(cm.clone(), (seg, run as usize));
            let nm = smat.step(&cm);
            run += 1;
            stop_hit = cur.sv.is_some_and(|sv| !nm.test(sv));
            pred_hit = !stop_hit && pred(&nm);
            let same = (self.width <= 64 && (nm.words[0] & rel_u64) == face_u64)
                || (self.width > 64 && nm.bit_and(rel) == *fk);
            cm = nm;
            if stop_hit || pred_hit || run == max_run || !same || cur.vis.contains_key(&cm) {
                break;
            }
        }
        let exec = self.active_execs[&self.face_active_sigs[fk]].clone();
        let nw0 = self.apply_jump(fk, exec.as_deref(), &Nat::from_u64(run), cur)?;
        Ok(cur.step_done(fk.clone(), run as u128, nw0, stop_hit || pred_hit))
    }

    fn probe_horizon(
        &mut self,
        cur: &mut EvalCursor<'_>,
        mut pred: impl FnMut(&MaskKey) -> bool,
    ) -> StopResult {
        let Some(sv) = cur.sv else {
            return StopResult::Never;
        };
        let done = cur.done_nat();
        let (mut pm, mut ps) = (cur.mask.clone(), done.clone());
        for _ in 0..128 {
            if cur.vis.insert(pm.clone(), (usize::MAX, 0)).is_some() {
                return StopResult::Never;
            }
            let fk = pm.bit_and(&self.relevant_mask);
            self.compile_face_support(&fk);
            pm = self.face_supports[&fk].step(&pm);
            ps = ps.add_u64(1);
            if !pm.test(sv) {
                return StopResult::Found(ps);
            }
            if pred(&pm) {
                break;
            }
        }
        StopResult::UpTo(done)
    }
}

fn query_cached_crt(
    c: &mut CrtFaceCache,
    w: usize,
    w0: u64,
    sv: Option<usize>,
    triggers: &[u64],
) -> Option<(u128, u128)> {
    if c.plan.is_none() {
        c.last_t0 = u128::MAX;
        c.plan = Some(ComponentOrbitPlan::from_support_u64(&c.smat, w, w0)?);
    }
    let plan = c.plan.as_mut().unwrap();
    let t0 = (0u128..3)
        .find_map(|d| {
            c.hint_t
                .checked_add(d)
                .filter(|&t| u64::try_from(t).ok().is_some_and(|u| plan.mask_at(u) == w0))
        })
        .unwrap_or_else(|| {
            if let Some(p) = ComponentOrbitPlan::from_support_u64(&c.smat, w, w0) {
                *plan = p;
            }
            c.last_t0 = u128::MAX;
            0
        });
    if t0 == 0 && plan.mask_at(0) != w0 {
        return None;
    }
    if t0 < c.last_t0 || c.event_key.0 != sv || c.event_key.1.as_slice() != triggers {
        let mut all = SmallVec::from_slice(&c.face_conj);
        for &r in triggers {
            if !all.contains(&r) {
                all.push(r);
            }
        }
        c.conj_next = smallvec::smallvec![None; all.len()];
        c.all_conj = all;
        c.event_key = (sv, SmallVec::from_slice(triggers));
        c.zero_next = None;
    }
    c.last_t0 = t0;
    let q = |s, z, cq: &[u64]| match plan.earliest_any_event_u128(t0 + 1, u128::MAX, s, z, cq) {
        CrtQueryResult128::HitAt(t) => Some(t),
        CrtQueryResult128::ProvenNever => Some(u128::MAX),
        CrtQueryResult128::NoneInWindow | CrtQueryResult128::TooComplex => None,
    };
    if c.zero_next.is_none_or(|t| t != u128::MAX && t <= t0) {
        c.zero_next = Some(q(sv, c.wz, &[])?);
    }
    for i in 0..c.all_conj.len() {
        if c.conj_next[i].is_none_or(|t| t != u128::MAX && t <= t0) {
            let r = c.all_conj[i];
            let f = if r.count_ones() == 1 {
                c.exec
                    .as_deref()
                    .and_then(|e| e.hit1(w0, r.trailing_zeros() as usize))
            } else {
                None
            };
            c.conj_next[i] = Some(match f {
                Some(h) => h.map_or(u128::MAX, |s| t0 + s as u128),
                None => q(None, 0, &[r])?,
            });
        }
    }
    let mut best = c.zero_next.unwrap_or(u128::MAX);
    for &x in &c.conj_next {
        best = best.min(x.unwrap_or(u128::MAX));
    }
    Some((t0, best))
}

#[inline]
fn to_u64_state(w: usize, b: &BitBudget, s: &[Nat]) -> Option<SmallVec<[u64; 16]>> {
    (w <= 64 && b.max_value_bits.is_none_or(|m| m >= 64))
        .then(|| s.iter().map(Nat::to_u64).collect::<Option<_>>())
        .flatten()
}

#[inline]
fn mk(
    values: Vec<Nat>,
    steps: Nat,
    first_zero: StopResult,
    terminated: bool,
    triggered: bool,
) -> PredicateEvalResult {
    let eval = EvalResult {
        values,
        steps,
        first_zero,
        terminated,
    };
    PredicateEvalResult { eval, triggered }
}

#[inline]
fn mask_w0(u64_state: &Option<SmallVec<[u64; 16]>>, state: &[Nat]) -> u64 {
    match u64_state {
        Some(u) => u
            .iter()
            .enumerate()
            .fold(0, |m, (i, &v)| m | (u64::from(v != 0) << i)),
        None => (0..state.len().min(64))
            .filter(|&i| !state[i].is_zero())
            .fold(0, |m, i| m | (1 << i)),
    }
}

#[derive(Clone, Debug)]
struct FacePowerPlan {
    edges: Vec<Option<u16>>,
    cycle_of: Vec<Option<(u32, u32)>>,
    cycles: Vec<Vec<u16>>,
    non_cyclic_mask: u64,
}

impl FacePowerPlan {
    fn from_support_u64(smat: &SupportMatrix) -> Option<Self> {
        let w = smat.width;
        if w > 64 {
            return None;
        }
        let mut edges = Vec::with_capacity(w);
        for c in &smat.cols_reach {
            let cw = c.words[0];
            if cw.count_ones() > 1 {
                return None;
            }
            edges.push((cw != 0).then(|| cw.trailing_zeros() as u16));
        }
        let (mut st, mut cycle_of, mut cycles) = (vec![0u8; w], vec![None; w], Vec::new());
        for s in 0..w {
            if st[s] != 0 {
                continue;
            }
            let (mut path, mut cur) = (Vec::new(), s);
            while st[cur] == 0 {
                st[cur] = 1;
                path.push(cur as u16);
                let Some(next) = edges[cur] else { break };
                cur = next as usize;
            }
            if st[cur] == 1 && edges[cur].is_some() {
                if let Some(cs) = path.iter().position(|&v| v as usize == cur) {
                    let cyc = path[cs..].to_vec();
                    for (pos, &n) in cyc.iter().enumerate() {
                        cycle_of[n as usize] = Some((cycles.len() as u32, pos as u32));
                    }
                    cycles.push(cyc);
                }
            }
            path.into_iter().for_each(|v| st[v as usize] = 2);
        }
        let mut non_cyclic_mask = 0u64;
        for (i, c) in cycle_of.iter().enumerate() {
            non_cyclic_mask |= u64::from(c.is_none()) << i;
        }
        Some(Self {
            edges,
            cycle_of,
            cycles,
            non_cyclic_mask,
        })
    }

    fn hit1(&self, mut cur_w0: u64, target: usize) -> Option<Option<u64>> {
        if (cur_w0 & self.non_cyclic_mask) != 0 {
            return None;
        }
        let Some((tcid, tpos)) = self.cycle_of[target] else {
            return Some(None);
        };
        let l = self.cycles[tcid as usize].len() as u32;
        let mut best = u32::MAX;
        while cur_w0 != 0 {
            let j = cur_w0.trailing_zeros() as usize;
            cur_w0 &= cur_w0 - 1;
            if let Some((_, jpos)) = self.cycle_of[j].filter(|&(cid, _)| cid == tcid) {
                let d = (tpos + l - jpos) % l;
                best = best.min(if d == 0 { l } else { d });
            }
        }
        Some((best != u32::MAX).then_some(best as u64))
    }

    #[inline]
    fn dest_of(&self, mut cur: usize, mut rem: u64) -> Option<usize> {
        if rem == 1 {
            return self.edges[cur].map(|d| d as usize);
        }
        while rem > 0 && self.cycle_of[cur].is_none() {
            cur = self.edges[cur]? as usize;
            rem -= 1;
        }
        Some(if rem == 0 {
            cur
        } else {
            let (cid, pos) = self.cycle_of[cur].unwrap();
            let cyc = &self.cycles[cid as usize];
            cyc[(pos as usize + (rem as usize % cyc.len())) % cyc.len()] as usize
        })
    }

    fn try_apply_u64(
        &self,
        x: &mut [u64],
        mut active: u64,
        jump: u64,
        b: &BitBudget,
    ) -> Option<Result<u64, EvalError>> {
        if active.count_ones() > 16 || b.max_value_bits.is_some_and(|m| m < 64) {
            return None;
        }
        let (mut mv, mut nm, mut m) = ([(0u8, 0u64); 16], 0usize, active);
        while m != 0 {
            let j = m.trailing_zeros() as usize;
            m &= m - 1;
            if x[j] >= (1u64 << 59) {
                return None;
            }
            if let Some(d) = self.dest_of(j, jump) {
                mv[nm] = (d as u8, x[j]);
                nm += 1;
            }
        }
        while active != 0 {
            x[active.trailing_zeros() as usize] = 0;
            active &= active - 1;
        }
        let mut nw0 = 0u64;
        for &(d, v) in &mv[..nm] {
            x[d as usize] += v;
            nw0 |= 1u64 << d;
        }
        Some(Ok(nw0))
    }
}

fn support_matrix_from_d0_ops(ops: &[CompactOp], width: usize) -> (SupportMatrix, bool) {
    if width > 64 {
        return (
            SupportMatrix::from_nat_matrix(&NatMatrix::from_d0_ops(ops, width)),
            false,
        );
    }
    let (mut h, mut unit) = (Hasher128::new(), true);
    h.write_u64(width as u64);
    let mut rr: [u64; 64] = core::array::from_fn(|i| u64::from(i < width) << i);
    for op in ops {
        let src = core::mem::replace(&mut rr[op.sources[0] as usize], 0);
        if src != 0 {
            for &d in op.target_slice() {
                unit &= (rr[d as usize] & src) == 0;
                rr[d as usize] |= src;
            }
        }
    }
    let mut cols = [0u64; 64];
    for (r, &rm) in rr.iter().enumerate().take(width) {
        let mut w = rm;
        while w != 0 {
            cols[w.trailing_zeros() as usize] |= 1u64 << r;
            w &= w - 1;
        }
    }
    let mut cols_reach = Vec::with_capacity(width);
    for (c, &col) in cols[..width].iter().enumerate() {
        let mut w = col;
        while w != 0 {
            h.write_u64((w.trailing_zeros() as usize * width + c) as u64);
            w &= w - 1;
        }
        cols_reach.push(MaskKey::from_u64(col));
    }
    let hash = SupportHash(h.finish().0);
    (
        SupportMatrix {
            width,
            cols_reach,
            hash,
        },
        unit,
    )
}

fn flush_small_span(
    ops: &[CompactOp],
    run_len: u64,
    cur: &mut EvalCursor<'_>,
) -> Result<(), EvalError> {
    if let Some(u) = cur.u64_state.as_mut() {
        let (len, mut snap) = (u.len(), [0u64; 64]);
        snap[..len].copy_from_slice(u);
        if (0..run_len).all(|_| try_step_ops_u64(ops, u)) {
            return Ok(());
        }
        u.copy_from_slice(&snap[..len]);
        cur.sync_state();
    }
    for _ in 0..run_len {
        step_ops_nat(ops, &mut cur.state);
        check_state_budget(&cur.state, cur.budget)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn op(s: &[u32], g: &[u32], t: &[u32]) -> CompactOp {
        CompactOp::from_slices(s, g, t)
    }
    fn n(v: u64) -> Nat {
        Nat::from_u64(v)
    }

    #[test]
    fn predicate_entry_trigger_cycle_and_stop_priority() {
        let b = BitBudget::default();
        let ev = |g: &mut GuardFlowPlan, i: &[u64], t, sv, p: fn(&MaskKey) -> bool| {
            let st: Vec<_> = i.iter().copied().map(n).collect();
            g.evaluate_until_predicate(&st, &n(t), sv, &b, p).unwrap()
        };
        let chk = |r: PredicateEvalResult, tr, tm, st, fz| {
            assert!(
                (
                    r.triggered,
                    r.eval.terminated,
                    r.eval.steps,
                    r.eval.first_zero
                ) == (tr, tm, n(st), fz)
            );
        };
        let mut gf = GuardFlowPlan::new(vec![op(&[0], &[], &[1]), op(&[1], &[], &[0])], 2);
        let r1 = ev(&mut gf, &[3, 5], 10, Some(0), |m| m.test(1));
        chk(r1, true, false, 0, StopResult::UpTo(n(0)));
        let r2 = ev(&mut gf, &[0, 5], 10, Some(0), |m| m.test(1));
        chk(r2, false, true, 0, StopResult::Found(n(0)));

        let ops = vec![
            op(&[1], &[], &[0]),
            op(&[2], &[], &[1]),
            op(&[0], &[], &[2]),
        ];
        let mut cyc = GuardFlowPlan::new(ops, 3);
        let hit = ev(&mut cyc, &[7, 0, 0], 100, None, |m| m.test(1));
        chk(hit, true, false, 2, StopResult::Never);
        let nev = ev(&mut cyc, &[7, 0, 0], 1_000_000, None, |m| {
            m.test(0) && m.test(1)
        });
        chk(nev, false, false, 1_000_000, StopResult::Never);

        let mut gf2 = GuardFlowPlan::new(vec![op(&[0], &[0], &[1])], 2);
        let p = ev(&mut gf2, &[4, 0], 5, Some(0), |m| m.test(1));
        chk(p, false, true, 1, StopResult::Found(n(1)));
    }

    #[test]
    fn crt_smoke_3_cycles_and_never() {
        let (mut ops, mut init, mut trig) = (Vec::new(), vec![Nat::ZERO; 18], 0u64);
        for (start, len) in [(0u32, 4u32), (4, 6), (10, 8)] {
            (0..len)
                .rev()
                .for_each(|i| ops.push(op(&[start + i], &[], &[start + (i + 1) % len])));
            init[start as usize] = Nat::ONE;
            trig |= 1u64 << (start + len - 1);
        }
        let mut gf = GuardFlowPlan::new(ops, 18);
        let r = gf
            .evaluate_until_conjunctions(&init, &n(500), None, &BitBudget::default(), &[trig])
            .unwrap();
        assert!(r.triggered && r.eval.steps == n(105));
    }
}
