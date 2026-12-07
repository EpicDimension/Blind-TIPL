use std::sync::Arc;

use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::{CompactOp, IrHash, L0Topology, RegionIr};
use rustc_hash::FxHashMap;

use crate::d0::guard_flow::PredicateEvalResult;
use crate::d0::MaskKey;
use crate::l0::bounds::try_prove_never_after_horizon;
use crate::l0::dynamic::{try_dynamic_leap_phase, DynamicLeapOutcome};
use crate::l0::grading::try_eval_graded;
use crate::l0::pair::try_eval_synchronized_pair;
use crate::l0::periodic_block::{try_eval_periodic_block, try_eval_quotient_components};
use crate::l0::phase::eval_l0_collaborative;
use crate::l0::plan::{
    any_delta_can_fire_ops, deg2_nonneg_horizon, eval_deg2_i128, probe_fast_deg12, DeltaPlan,
    DormantPlan, FastProbe, L0Plan, L0PlanExt, L0PlanKind, PostPass1,
};
use crate::l0::resources::{eval_l0_component, eval_nat_matrix, eval_pure_d0};
use crate::l0::returns::try_eval_finite_returns;
use crate::literal::{check_state_budget, step_ops_nat};
use crate::pool::evict::{get_or_insert_guard, CacheEntry, EvictKey, GuardKey};
use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

/// Bounded in-memory cache of compiled `Arc<L0Plan>` keyed by `IrHash`,
/// governed by `Pool`'s LRU eviction heap and `max_ram_bytes`.
#[derive(Debug, Default)]
pub struct L0PlanCache {
    pub(super) entries: FxHashMap<IrHash, CacheEntry<Arc<L0Plan>>>,
    pub hits: u64,
    pub misses: u64,
}

impl L0PlanCache {
    #[inline]
    #[must_use]
    pub fn len(&self) -> usize {
        self.entries.len()
    }

    #[inline]
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }
}

#[allow(clippy::too_many_arguments)]
fn apply_fast_jump(
    c: &[[i128; 3]],
    w: usize,
    m: u64,
    ks: Option<u128>,
    state: &mut Vec<Nat>,
    done: &mut Nat,
    rem: &mut Nat,
    sv: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<Option<EvalResult>>, EvalError> {
    let vut = ks.map(|k| Nat::from_u128(k).add_u64(1));
    let rem_m = rem.sub_u64_checked(m).unwrap_or(Nat::ZERO);
    let max_j = match &vut {
        None => rem_m.clone(),
        Some(v) => match v.sub_u64_checked(m) {
            Some(av) if !av.is_zero() => av.min_ref(&rem_m).clone(),
            _ => return Ok(None),
        },
    };
    let mut proven_never = false;
    let jump = if let Some(si) = sv {
        let [a0, a1, a2] = c[si];
        if a0 <= 0 {
            return Ok(None);
        }
        match deg2_nonneg_horizon(a0 - 1, a1, a2) {
            Err(()) => return Ok(None),
            Ok(None) => {
                proven_never = vut.is_none();
                max_j
            }
            Ok(Some(h)) => match Nat::from_u128(h).add_u64(1).sub_u64_checked(m) {
                Some(d) if !d.is_zero() => d.min_ref(&max_j).clone(),
                _ => return Ok(None),
            },
        }
    } else {
        max_j
    };
    if jump.is_zero() {
        return Ok(None);
    }
    let (tk, mut next) = (jump.add_u64(m), Vec::with_capacity(w));
    let tk_u = tk.to_u128();
    for &[a0, a1, a2] in &c[..w] {
        let nat = match tk_u.and_then(|u| eval_deg2_i128(a0, a1, a2, u).filter(|&v| v >= 0)) {
            Some(v) => Nat::from_u128(v as u128),
            None => {
                let d = [
                    SignedInt::from_i128(a0),
                    SignedInt::from_i128(a1),
                    SignedInt::from_i128(a2),
                ];
                let Some(n) = SignedInt::eval_newton(&d, &tk).to_nat() else {
                    return Ok(None);
                };
                n
            }
        };
        budget.check_value_bits(nat.bit_len())?;
        next.push(nat);
    }
    (*state, *done, *rem) = (next, done.add_ref(&tk), rem.sub_checked(&tk).unwrap());
    if sv.is_some_and(|i| state[i].is_zero()) {
        return Ok(Some(Some(EvalResult {
            values: state.clone(),
            steps: done.clone(),
            first_zero: StopResult::Found(done.clone()),
            terminated: true,
        })));
    }
    if sv.is_some() && proven_never && rem.is_zero() {
        return Ok(Some(Some(EvalResult {
            values: state.clone(),
            steps: done.clone(),
            first_zero: StopResult::Never,
            terminated: false,
        })));
    }
    Ok(Some(None))
}

fn combine_tail_checked(
    ops: &[CompactOp],
    w: usize,
    sv: Option<usize>,
    budget: &BitBudget,
    done: &Nat,
    mut tail: EvalResult,
) -> EvalResult {
    tail.steps = done.add_ref(&tail.steps);
    tail.first_zero = match tail.first_zero {
        StopResult::Found(t) => StopResult::Found(done.add_ref(&t)),
        StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(&t)),
        StopResult::Never => StopResult::Never,
    };
    if !tail.terminated {
        if let (Some(s), StopResult::UpTo(_)) = (sv, &tail.first_zero) {
            if try_prove_never_after_horizon(ops, w, &tail.values, s, budget) {
                tail.first_zero = StopResult::Never;
            }
        }
    }
    tail
}

impl Pool {
    /// Returns `(cached_entries, hits, misses)` for `L0PlanCache`.
    #[must_use]
    pub fn l0_plan_cache_stats(&self) -> (usize, u64, u64) {
        let c = &self.evict_heap.l0_plans;
        (c.len(), c.hits, c.misses)
    }

    /// Look up or compile & cache a reusable `Arc<L0Plan>` keyed by `ir_hash`.
    pub fn get_or_compile_l0_plan(
        &mut self,
        ir_hash: IrHash,
        ops: &[CompactOp],
        width: usize,
    ) -> Arc<L0Plan> {
        let now = self.tick();
        if let Some(entry) = self.evict_heap.l0_plans.entries.get_mut(&ir_hash) {
            entry.last_used = now;
            let arc = Arc::clone(&entry.value);
            self.evict_heap.l0_plans.hits += 1;
            self.record_touch(now, EvictKey::L0Plan(ir_hash));
            return arc;
        }
        let plan = Arc::new(L0Plan::compile(ops, width));
        let bytes = plan.approx_bytes();
        self.tracked_bytes += bytes;
        self.evict_heap.l0_plans.misses += 1;
        self.evict_heap.l0_plans.entries.insert(
            ir_hash,
            CacheEntry {
                value: Arc::clone(&plan),
                bytes,
                last_used: now,
            },
        );
        self.record_touch(now, EvictKey::L0Plan(ir_hash));
        self.enforce_budget();
        plan
    }

    fn eval_dormant_cached(
        &mut self,
        dorm: &DormantPlan,
        width: usize,
        state: &[Nat],
        rem: &Nat,
        sv: Option<usize>,
    ) -> Result<PredicateEvalResult, EvalError> {
        let now = self.tick();
        let key = GuardKey::Ir(dorm.d0_sub_hash);
        let gf_misses_before = self.stats.guard_face_misses;
        let prev_gf_sig = self.guard_flow_sig(&key);
        let budget = self.config.bit_budget;
        let res = {
            let entry = get_or_insert_guard(
                &mut self.guard_flows,
                key,
                (&dorm.d0_sub_ops, width, now),
                (&mut self.tracked_bytes, &mut self.stats),
            );
            entry.last_used = now;
            let old_b = entry.bytes;
            let r = if let Some(triggers) = &dorm.triggers {
                entry
                    .value
                    .evaluate_until_conjunctions(state, rem, sv, &budget, triggers)?
            } else {
                let cone = &dorm.delta_cone;
                entry
                    .value
                    .evaluate_until_predicate(state, rem, sv, &budget, |mask| {
                        any_delta_can_fire_ops(cone, width, mask)
                    })?
            };
            entry.bytes = entry.value.approx_bytes();
            self.tracked_bytes = self.tracked_bytes.saturating_sub(old_b) + entry.bytes;
            r
        };
        self.note_guard_flow_mutation(key, gf_misses_before, prev_gf_sig);
        self.record_touch(now, EvictKey::GuardFlow(key));
        self.enforce_budget();
        Ok(res)
    }

    /// Evaluate a flat L0 component with `L0PlanCache` acceleration.
    pub fn eval_l0_cached(
        &mut self,
        region: &RegionIr,
        ops: &[CompactOp],
        initial: &[Nat],
        steps: &Nat,
        sv: Option<usize>,
    ) -> Result<EvalResult, EvalError> {
        let budget = self.config.bit_budget;
        let w = region.width;
        if steps.to_u64().is_some_and(|t| t <= 8) {
            return eval_l0_collaborative(
                ops,
                w,
                initial,
                steps,
                sv,
                &budget,
                self.config.enable_dynamic_induction,
            );
        }
        let plan = self.get_or_compile_l0_plan(region.ir_hash, ops, w);
        if plan.raw_ops.is_empty() {
            return Ok(EvalResult {
                values: initial.to_vec(),
                steps: steps.clone(),
                first_zero: StopResult::Never,
                terminated: false,
            });
        }
        if !plan.all_ops_reachable(initial) {
            return eval_l0_collaborative(
                &plan.raw_ops,
                w,
                initial,
                steps,
                sv,
                &budget,
                self.config.enable_dynamic_induction,
            );
        }
        match &plan.kind {
            L0PlanKind::Empty => Ok(EvalResult {
                values: initial.to_vec(),
                steps: steps.clone(),
                first_zero: StopResult::Never,
                terminated: false,
            }),
            L0PlanKind::PureD0(h) => {
                self.eval_pure_d0_cached(*h, &plan.pruned_ops, w, initial, steps, sv)
            }
            L0PlanKind::GuardedD0(h) => {
                self.eval_guard_flow(*h, &plan.pruned_ops, w, initial, steps, sv)
            }
            L0PlanKind::LinearPass(mat) => {
                if sv.is_none() {
                    let values = self.eval_matrix_power_cached(mat, initial, steps)?;
                    Ok(EvalResult {
                        values,
                        steps: steps.clone(),
                        first_zero: StopResult::Never,
                        terminated: false,
                    })
                } else {
                    eval_nat_matrix(mat, initial, steps, sv, &budget)
                }
            }
            L0PlanKind::Delta(dp) => self.eval_delta_plan(&plan, dp, initial, steps, sv),
        }
    }

    fn eval_delta_plan(
        &mut self,
        plan: &L0Plan,
        dp: &DeltaPlan,
        initial: &[Nat],
        steps: &Nat,
        sv: Option<usize>,
    ) -> Result<EvalResult, EvalError> {
        let (budget, dyn_en) = (self.config.bit_budget, self.config.enable_dynamic_induction);
        let (ops, w) = (&plan.pruned_ops, plan.width);
        let (mut state, mut done, mut rem) = (initial.to_vec(), Nat::ZERO, steps.clone());
        let (mut poly_cooldown, mut fast_tried, mut w18_static_tried, mut w18_periodic_tried) =
            (0usize, false, false, false);

        while !rem.is_zero() {
            if !plan.all_ops_reachable(&state) {
                let tail = eval_l0_collaborative(ops, w, &state, &rem, sv, &budget, dyn_en)?;
                return Ok(combine_tail_checked(ops, w, sv, &budget, &done, tail));
            }
            if let Some(pp1) = &dp.post_pass1 {
                step_ops_nat(ops, &mut state);
                check_state_budget(&state, &budget)?;
                done = done.add_u64(1);
                rem = rem.sub_u64_checked(1).unwrap();
                if sv.is_some_and(|i| state[i].is_zero()) {
                    return Ok(EvalResult {
                        values: state,
                        steps: done.clone(),
                        first_zero: StopResult::Found(done),
                        terminated: true,
                    });
                }
                if rem.is_zero() {
                    break;
                }
                let tail = match pp1 {
                    PostPass1::LinearAfterOne(mat) => {
                        eval_nat_matrix(mat, &state, &rem, sv, &budget)?
                    }
                    PostPass1::ReducedOps(t_ops) => {
                        eval_l0_collaborative(t_ops, w, &state, &rem, sv, &budget, dyn_en)?
                    }
                };
                return Ok(combine_tail_checked(ops, w, sv, &budget, &done, tail));
            }
            let entry_mask = MaskKey::from_state(&state);
            if !plan.any_delta_can_fire(&entry_mask) {
                let pred = self.eval_dormant_cached(&dp.dormant, w, &state, &rem, sv)?;
                if pred.eval.terminated || !pred.triggered || pred.eval.steps == rem {
                    return Ok(combine_tail_checked(ops, w, sv, &budget, &done, pred.eval));
                }
                done = done.add_ref(&pred.eval.steps);
                rem = rem.sub_checked(&pred.eval.steps).unwrap();
                state = pred.eval.values;
                (fast_tried, w18_static_tried, w18_periodic_tried) = (false, false, false);
                continue;
            }
            match &dp.topology {
                L0Topology::PureD0 => {
                    let tail = eval_pure_d0(ops, w, &state, &rem, sv, &budget)?;
                    return Ok(combine_tail_checked(ops, w, sv, &budget, &done, tail));
                }
                L0Topology::Nonrenewable
                | L0Topology::FiniteSupply { .. }
                | L0Topology::ResourceLoop { .. } => {
                    let tail = eval_l0_component(ops, w, &state, &rem, sv, &budget, dyn_en)?;
                    return Ok(combine_tail_checked(ops, w, sv, &budget, &done, tail));
                }
                L0Topology::GeneralL0 => {
                    if dp.pair_capable {
                        if let Some(tail) =
                            try_eval_synchronized_pair(ops, w, &state, &rem, sv, &budget, dyn_en)?
                        {
                            return Ok(combine_tail_checked(ops, w, sv, &budget, &done, tail));
                        }
                    }
                    if dp.returns_capable {
                        if let Some(tail) =
                            try_eval_finite_returns(ops, w, &state, &rem, sv, &budget)?
                        {
                            return Ok(combine_tail_checked(ops, w, sv, &budget, &done, tail));
                        }
                    }
                    let try_fast = |st: &mut Vec<Nat>, d: &mut Nat, r: &mut Nat| {
                        let mut c = [[0i128; 3]; 32];
                        match probe_fast_deg12(ops, w, st, d, r, sv, &budget, &mut c)? {
                            FastProbe::Terminated(res) => Ok(Some(Some(res))),
                            FastProbe::Verified { m, ks } => {
                                apply_fast_jump(&c, w, m, ks, st, d, r, sv, &budget)
                            }
                            FastProbe::None => Ok(None),
                        }
                    };
                    if dyn_en && poly_cooldown == 0 && !fast_tried {
                        match try_fast(&mut state, &mut done, &mut rem)? {
                            Some(Some(res)) => return Ok(res),
                            Some(None) => {
                                (poly_cooldown, w18_periodic_tried) = (0, false);
                                continue;
                            }
                            None => fast_tried = true,
                        }
                    }
                    if !w18_static_tried {
                        w18_static_tried = true;
                        if let L0PlanExt::Wave18(w18) = &dp.ext {
                            if w18.periodic.quotient.disjoint_components.len() >= 2 {
                                if let Some(tail) = try_eval_quotient_components(
                                    &w18.periodic.quotient,
                                    &state,
                                    &rem,
                                    sv,
                                    &budget,
                                    dyn_en,
                                )? {
                                    return Ok(combine_tail_checked(
                                        ops, w, sv, &budget, &done, tail,
                                    ));
                                }
                            }
                            if let Some(gplan) = &w18.grading {
                                if let Some(tail) =
                                    try_eval_graded(ops, &state, &rem, sv, &budget, dyn_en, gplan)?
                                {
                                    return Ok(combine_tail_checked(
                                        ops, w, sv, &budget, &done, tail,
                                    ));
                                }
                            }
                        }
                    }
                    if dyn_en && !w18_periodic_tried && rem > Nat::from_u64(16) {
                        w18_periodic_tried = true;
                        if let L0PlanExt::Wave18(w18) = &dp.ext {
                            if let Some(tail) = try_eval_periodic_block(
                                ops,
                                &state,
                                &rem,
                                sv,
                                &budget,
                                dyn_en,
                                &w18.periodic,
                            )? {
                                return Ok(combine_tail_checked(ops, w, sv, &budget, &done, tail));
                            }
                        }
                    }
                    let burst = 8u64.min(rem.to_u64().unwrap_or(8));
                    let mut exit_early = false;
                    for _ in 0..burst {
                        let prev = MaskKey::from_state(&state);
                        step_ops_nat(ops, &mut state);
                        check_state_budget(&state, &budget)?;
                        done = done.add_u64(1);
                        rem = rem.sub_u64_checked(1).unwrap();
                        if sv.is_some_and(|i| state[i].is_zero()) {
                            return Ok(EvalResult {
                                values: state,
                                steps: done.clone(),
                                first_zero: StopResult::Found(done),
                                terminated: true,
                            });
                        }
                        if rem.is_zero() {
                            break;
                        }
                        let m = MaskKey::from_state(&state);
                        if !plan.any_delta_can_fire(&m)
                            || (prev
                                .words
                                .iter()
                                .zip(&m.words)
                                .any(|(&p, &c)| (p & !c) != 0)
                                && !plan.all_ops_reachable(&state))
                        {
                            exit_early = true;
                            break;
                        }
                    }
                    if rem.is_zero() || exit_early {
                        fast_tried = false;
                        continue;
                    }
                    if dyn_en {
                        if poly_cooldown == 0 {
                            match try_fast(&mut state, &mut done, &mut rem)? {
                                Some(Some(res)) => return Ok(res),
                                Some(None) => {
                                    (poly_cooldown, fast_tried) = (0, false);
                                    continue;
                                }
                                None => {}
                            }
                            match try_dynamic_leap_phase(
                                ops,
                                &mut state,
                                &mut done,
                                &mut rem,
                                sv,
                                &budget,
                                |s| !plan.any_delta_can_fire(&MaskKey::from_state(s)),
                            )? {
                                DynamicLeapOutcome::Terminated(res) => return Ok(res),
                                DynamicLeapOutcome::Jumped | DynamicLeapOutcome::Dormant => {
                                    (poly_cooldown, fast_tried) = (0, false);
                                }
                                DynamicLeapOutcome::NoFit => poly_cooldown = 2,
                            }
                        } else {
                            poly_cooldown -= 1;
                        }
                    }
                }
            }
        }
        let fz = match sv {
            Some(i) if try_prove_never_after_horizon(ops, w, &state, i, &budget) => {
                StopResult::Never
            }
            Some(_) => StopResult::UpTo(done.clone()),
            None => StopResult::Never,
        };
        Ok(EvalResult {
            values: state,
            steps: done,
            first_zero: fz,
            terminated: false,
        })
    }
}
