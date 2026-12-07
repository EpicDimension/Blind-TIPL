use blind_bigint::{BitBudget, Nat};
use blind_ir::{CompactOp, Hasher128};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;
use std::cell::RefCell;

use crate::d0::guard_flow::{GuardFlowPlan, PredicateEvalResult};
use crate::d0::matrix::NatMatrix;
use crate::d0::semigroup_growth::{
    classify_guarded_d0_ops_growth, poly_growth_bits_within_budget, SemigroupGrowth,
};
use crate::d0::support::MaskKey;
use crate::types::{EvalError, EvalResult, StopResult};

const MAX_PERSISTENT_GF_ENTRIES: usize = 16;
const MAX_JUMPS_PER_GF: usize = 64;
const UNMAPPED_DST: u8 = u8::MAX;

/// Callback extracting trigger conjunction masks from a delta cone.
pub type TriggerExtractFn = fn(&[CompactOp], usize) -> Option<SmallVec<[u64; 8]>>;

/// Exact zero-float monomial rigidity summary for a D0 [`NatMatrix`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MonomialRigidity {
    pub width: usize,
    /// `true` iff every row has at most one non-zero entry (`(M x)_r = w_r * x_{src}`).
    pub is_monomial: bool,
    /// `true` iff `is_monomial` and every non-zero entry equals `1`.
    pub is_unit_monomial: bool,
    /// `true` iff every column has sum `<= 1` (each entry in `{0, 1}`, at most one `1` per column).
    pub is_sub_permutation: bool,
    /// For monomial matrices: `row_src[r] = Some((col, weight))` or `None` if row `r` is zero.
    pub row_src: Vec<Option<(usize, Nat)>>,
    /// For monomial matrices: exact step at which row `r` becomes identically zero for all inputs,
    /// or `None` if its backward dependency enters a cycle.
    pub mortal_depth: Vec<Option<usize>>,
}

impl MonomialRigidity {
    /// Analyze a square [`NatMatrix`] for monomial / unit-monomial / sub-permutation rigidity
    /// and exact per-coordinate backward mortality depths.
    #[must_use]
    pub fn analyze_matrix(mat: &NatMatrix) -> Self {
        let n = mat.rows;
        if n == 0 || n != mat.cols {
            return Self {
                width: n,
                is_monomial: false,
                is_unit_monomial: false,
                is_sub_permutation: false,
                row_src: Vec::new(),
                mortal_depth: Vec::new(),
            };
        }
        let mut is_monomial = true;
        let mut is_unit_monomial = true;
        let mut col_nz = vec![0usize; n];
        let mut all_unit = true;
        let mut row_src = vec![None; n];

        for (r, slot) in row_src.iter_mut().enumerate().take(n) {
            let mut found: Option<(usize, Nat)> = None;
            for (c, col_cnt) in col_nz.iter_mut().enumerate().take(n) {
                let v = mat.get(r, c);
                if v.is_zero() {
                    continue;
                }
                *col_cnt += 1;
                if !v.is_one() {
                    all_unit = false;
                }
                if found.is_some() {
                    is_monomial = false;
                    is_unit_monomial = false;
                } else {
                    if !v.is_one() {
                        is_unit_monomial = false;
                    }
                    found = Some((c, v.clone()));
                }
            }
            if is_monomial {
                *slot = found;
            }
        }
        let is_sub_permutation = all_unit && col_nz.iter().all(|&cnt| cnt <= 1);
        if !is_monomial {
            row_src.clear();
            return Self {
                width: n,
                is_monomial: false,
                is_unit_monomial: false,
                is_sub_permutation,
                row_src,
                mortal_depth: Vec::new(),
            };
        }

        // Exact backward chain mortality on the functional graph `r -> src(r)`.
        let mut mortal_depth = vec![None; n];
        let mut state = vec![0u8; n]; // 0=unvisited, 1=visiting, 2=done
        for start in 0..n {
            if state[start] != 0 {
                continue;
            }
            let mut path = Vec::new();
            let mut cur = start;
            let base_depth = loop {
                if state[cur] == 2 {
                    break mortal_depth[cur];
                }
                if state[cur] == 1 {
                    break None; // entered a cycle => immortal
                }
                state[cur] = 1;
                path.push(cur);
                match row_src[cur] {
                    None => break Some(0), // row `cur` becomes 0 after 1 step
                    Some((prev, _)) => cur = prev,
                }
            };
            let mut d_opt = base_depth;
            for &node in path.iter().rev() {
                state[node] = 2;
                if let Some(d) = d_opt {
                    let nd = d + 1;
                    mortal_depth[node] = Some(nd);
                    d_opt = Some(nd);
                }
            }
        }
        Self {
            width: n,
            is_monomial: true,
            is_unit_monomial,
            is_sub_permutation,
            row_src,
            mortal_depth,
        }
    }

    /// Soundly prove `StopResult::Never` for `stop_var` on a monomial matrix when `stop_var`'s
    /// backward orbit is cyclic and every coordinate visited along its backward orbit starts `> 0`.
    #[must_use]
    pub fn proves_never(&self, init: &[Nat], stop_var: usize) -> bool {
        if !self.is_monomial || stop_var >= self.width || self.mortal_depth[stop_var].is_some() {
            return false;
        }
        let mut cur = stop_var;
        let mut seen = vec![false; self.width];
        while !seen[cur] {
            if init[cur].is_zero() {
                return false;
            }
            seen[cur] = true;
            let Some((prev, _)) = self.row_src[cur] else {
                return false;
            };
            cur = prev;
        }
        true
    }
}

/// Exact sufficient check that every D0 op in `ops` has `target_slice().len() <= 1`,
/// guaranteeing column sums `<= 1` (sub-stochastic 0-1 matrices) across arbitrary step counts.
#[inline]
#[must_use]
pub fn is_sum_non_increasing(ops: &[CompactOp]) -> bool {
    ops.iter()
        .all(|op| !op.is_delta() && op.target_slice().len() <= 1)
}

/// Exact sound Support-NFA mortality & inductive positivity report for a guarded D0 program.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MortalityReport {
    pub width: usize,
    /// Over-approximate invariant `M_inv` (`supp(x(t)) ⊆ M_inv` for all `t >= 0`).
    /// Any bit `0` in `may_pos_inv` is proven permanently zero for all `t >= 0`.
    pub may_pos_inv: MaskKey,
    /// Greatest inductive `MustPos` invariant (`must_pos_inv ⊆ supp(x(t))` for all `t >= 0`).
    /// Any bit `1` in `must_pos_inv` is 100% mathematically proven `StopResult::Never`.
    pub must_pos_inv: MaskKey,
    /// Sound global mortality depth `d` if `MayPos` NFA reaches all-zero in `d <= width` steps
    /// (`x(t) == 0` for all `t >= d`).
    pub global_mortal_depth: Option<usize>,
}

fn step_may_nfa_pass(ops: &[CompactOp], may: &mut [bool]) {
    for op in ops {
        if op.is_delta() {
            continue;
        }
        let gs = op.guard_slice();
        if !gs.iter().all(|&g| may[g as usize]) {
            continue;
        }
        let s = op.sources[0] as usize;
        let s_may = may[s];
        if gs.is_empty() {
            may[s] = false;
        }
        if s_may {
            for &t in op.target_slice() {
                may[t as usize] = true;
            }
        }
    }
}

/// Compute sound `MayPos` Support-NFA mortality and greatest inductive `MustPos` invariant
/// for a guarded D0 program `ops` starting from `state`.
///
/// Never uses floats and never promotes heuristics to `Never`.
#[must_use]
pub fn analyze_d0_mortality(ops: &[CompactOp], width: usize, state: &[Nat]) -> MortalityReport {
    let init_bits: SmallVec<[bool; 64]> = (0..width)
        .map(|i| state.get(i).is_some_and(|v| !v.is_zero()))
        .collect();
    if width == 0 || ops.iter().any(CompactOp::is_delta) {
        return MortalityReport {
            width,
            may_pos_inv: MaskKey::from_state(state),
            must_pos_inv: MaskKey::zeros(width),
            global_mortal_depth: None,
        };
    }

    // 1. Global mortality via monotone Support-NFA stepping (bounded to `width + 1` steps).
    let mut may_cur = init_bits.clone();
    let mut global_mortal_depth = if may_cur.iter().all(|&b| !b) {
        Some(0)
    } else {
        None
    };
    if global_mortal_depth.is_none() {
        for step in 1..=width {
            let mut next = may_cur.clone();
            step_may_nfa_pass(ops, &mut next);
            if next.iter().all(|&b| !b) {
                global_mortal_depth = Some(step);
                break;
            }
            if next == may_cur {
                break;
            }
            may_cur = next;
        }
    }

    // 2. Sound post-fixed-point `may_inv`: `init ⊆ may_inv` and `T(may_inv) ⊆ may_inv`.
    let mut may_inv = init_bits.clone();
    for _ in 0..=width {
        let mut next = may_inv.clone();
        step_may_nfa_pass(ops, &mut next);
        let mut grew = false;
        for (dst, &nbit) in may_inv.iter_mut().zip(next.iter()) {
            if nbit && !*dst {
                *dst = true;
                grew = true;
            }
        }
        if !grew {
            break;
        }
    }

    // 3. Greatest inductive `MustPos` invariant `inv ⊆ init` preserved by every guarded pass.
    let mut inv = init_bits;
    for _ in 0..=width {
        let mut must = inv.clone();
        let mut may_cut = may_inv.clone();
        for op in ops {
            let gs = op.guard_slice();
            let g_must = gs.iter().all(|&g| must[g as usize]);
            let g_may = gs.iter().all(|&g| may_cut[g as usize]);
            let s_u32 = op.sources[0];
            let s = s_u32 as usize;
            if g_must {
                let old_must = core::mem::replace(&mut must[s], false);
                let old_may = core::mem::replace(&mut may_cut[s], false);
                for &t in op.target_slice() {
                    let ti = t as usize;
                    if old_must {
                        must[ti] = true;
                    }
                    if old_may {
                        may_cut[ti] = true;
                    }
                }
            } else if g_may {
                if !op.target_slice().contains(&s_u32) {
                    must[s] = false;
                }
                if may_cut[s] {
                    for &t in op.target_slice() {
                        may_cut[t as usize] = true;
                    }
                }
            }
        }
        let mut shrunk = false;
        for (dst, &m) in inv.iter_mut().zip(must.iter()) {
            if *dst && !m {
                *dst = false;
                shrunk = true;
            }
        }
        if !shrunk {
            break;
        }
    }

    let mut may_key = MaskKey::zeros(width);
    let mut must_key = MaskKey::zeros(width);
    for i in 0..width {
        if may_inv[i] {
            may_key.set(i);
        }
        if inv[i] {
            must_key.set(i);
        }
    }
    MortalityReport {
        width,
        may_pos_inv: may_key,
        must_pos_inv: must_key,
        global_mortal_depth,
    }
}

/// Soundly prove `StopResult::Never` for `stop_var` on guarded D0 `ops` from `state`
/// via the greatest inductive `MustPos` invariant.
#[must_use]
pub fn prove_d0_never(ops: &[CompactOp], width: usize, state: &[Nat], stop_var: usize) -> bool {
    if stop_var >= width || state.get(stop_var).is_none_or(Nat::is_zero) {
        return false;
    }
    if ops.iter().any(CompactOp::is_delta) {
        return false;
    }
    analyze_d0_mortality(ops, width, state)
        .must_pos_inv
        .test(stop_var)
}

/// Exact cached jump summary for a sum-non-increasing (`|targets| <= 1`) dormant D0 phase.
///
/// Every input column `c` with `entry_mask` bit `1` maps to at most one output row `dst_of[c]`
/// (or `UNMAPPED_DST` if erased), with weight `1`.
#[derive(Clone, Debug)]
pub struct DormantJumpSummary {
    pub steps: u128,
    pub triggered: bool,
    pub terminated: bool,
    pub injective: bool,
    pub dst_of: SmallVec<[u8; 64]>,
}

impl DormantJumpSummary {
    fn apply(&self, init: &[Nat], sv: Option<usize>) -> PredicateEvalResult {
        let w = init.len();
        let mut values = vec![Nat::ZERO; w];
        for (c, &dst) in self.dst_of.iter().enumerate() {
            if dst != UNMAPPED_DST && !init[c].is_zero() {
                values[dst as usize].add_assign_owned(&init[c]);
            }
        }
        let steps_nat = Nat::from_u128(self.steps);
        let first_zero = if self.terminated {
            StopResult::Found(steps_nat.clone())
        } else if sv.is_some() {
            StopResult::UpTo(steps_nat.clone())
        } else {
            StopResult::Never
        };
        PredicateEvalResult {
            eval: EvalResult {
                values,
                steps: steps_nat,
                first_zero,
                terminated: self.terminated,
            },
            triggered: self.triggered,
        }
    }
}

fn sum_within_budget(state: &[Nat], budget: &BitBudget) -> bool {
    let Some(limit) = budget.max_value_bits else {
        return true;
    };
    let mut sum = Nat::ZERO;
    for v in state {
        if !v.is_zero() {
            sum.add_assign_owned(v);
            if sum.bit_len() > limit {
                return false;
            }
        }
    }
    true
}

/// Exact general linear jump summary (`M * state`) for polynomial/bounded `GuardFlowD0`
/// phases whose columns may have weight > 1 (certified via Jungers–Protasov–Blondel growth).
#[derive(Clone, Debug)]
pub struct PolyJumpSummary {
    pub steps: u128,
    pub triggered: bool,
    pub terminated: bool,
    pub matrix: NatMatrix,
}

impl PolyJumpSummary {
    pub fn apply(
        &self,
        state: &[Nat],
        sv: Option<usize>,
        budget: &BitBudget,
    ) -> Result<PredicateEvalResult, EvalError> {
        let out = self.matrix.mul_vec(state, budget)?;
        let steps = Nat::from_u128(self.steps);
        let first_zero = if self.terminated {
            StopResult::Found(steps.clone())
        } else if sv.is_some() {
            StopResult::UpTo(steps.clone())
        } else {
            StopResult::Never
        };
        Ok(PredicateEvalResult {
            eval: EvalResult {
                values: out,
                steps,
                first_zero,
                terminated: self.terminated,
            },
            triggered: self.triggered,
        })
    }
}

/// Persistent guarded-D0 phase engine retaining compiled faces, CRT orbits, trigger DNF,
/// and exact self-verified dormant jump summaries (both sub-stochastic and polynomial-growth).
#[derive(Clone, Debug)]
pub struct PersistentGuardFlow {
    pub ops: Vec<CompactOp>,
    pub width: usize,
    pub gf: GuardFlowPlan,
    pub delta_cone: Vec<CompactOp>,
    pub triggers: Option<SmallVec<[u64; 8]>>,
    pub sum_non_increasing: bool,
    pub growth: SemigroupGrowth,
    seen_entries: FxHashMap<(u64, Option<usize>), u32>,
    pub jumps: FxHashMap<(u64, Option<usize>), DormantJumpSummary>,
    pub poly_jumps: FxHashMap<(u64, Option<usize>), PolyJumpSummary>,
    pub jump_hits: u64,
    pub jump_misses: u64,
}

impl PersistentGuardFlow {
    #[must_use]
    pub fn new(
        ops: Vec<CompactOp>,
        width: usize,
        delta_cone: Vec<CompactOp>,
        triggers: Option<SmallVec<[u64; 8]>>,
    ) -> Self {
        let d0_sub: Vec<CompactOp> = ops.iter().copied().filter(|op| !op.is_delta()).collect();
        let sum_non_increasing = width <= 64 && is_sum_non_increasing(&d0_sub);
        let growth = if sum_non_increasing {
            SemigroupGrowth::Bounded
        } else if width <= 32 {
            classify_guarded_d0_ops_growth(&d0_sub, width)
        } else {
            SemigroupGrowth::Exponential
        };
        Self {
            ops,
            width,
            gf: GuardFlowPlan::new(d0_sub, width),
            delta_cone,
            triggers,
            sum_non_increasing,
            growth,
            seen_entries: FxHashMap::default(),
            jumps: FxHashMap::default(),
            poly_jumps: FxHashMap::default(),
            jump_hits: 0,
            jump_misses: 0,
        }
    }

    /// Evaluate dormant D0 steps until a delta can fire, `sv` hits zero, or `rem` completes.
    pub fn evaluate_dormant(
        &mut self,
        state: &[Nat],
        rem: &Nat,
        sv: Option<usize>,
        budget: &BitBudget,
        any_delta_fn: fn(&[CompactOp], usize, &MaskKey) -> bool,
    ) -> Result<PredicateEvalResult, EvalError> {
        let entry_w0 = if self.width <= 64 {
            MaskKey::from_state(state).words[0]
        } else {
            0
        };
        if self.sum_non_increasing {
            if let Some(summary) = self.jumps.get(&(entry_w0, sv)) {
                let rem_ok = rem.to_u128().is_none_or(|r| r >= summary.steps);
                if rem_ok && (summary.injective || sum_within_budget(state, budget)) {
                    self.jump_hits += 1;
                    return Ok(summary.apply(state, sv));
                }
            }
        } else if let Some(deg) = self.growth.poly_degree() {
            if let Some(summary) = self.poly_jumps.get(&(entry_w0, sv)) {
                let rem_ok = rem.to_u128().is_none_or(|r| r >= summary.steps);
                let steps_nat = Nat::from_u128(summary.steps);
                if rem_ok
                    && poly_growth_bits_within_budget(deg, self.width, &steps_nat, state, budget)
                {
                    if let Ok(applied) = summary.apply(state, sv, budget) {
                        self.jump_hits += 1;
                        return Ok(applied);
                    }
                }
            }
        }
        self.jump_misses += 1;

        let res = if let Some(ref trigs) = self.triggers {
            self.gf
                .evaluate_until_conjunctions(state, rem, sv, budget, trigs)?
        } else {
            let (cone, w) = (&self.delta_cone, self.width);
            self.gf
                .evaluate_until_predicate(state, rem, sv, budget, |m| any_delta_fn(cone, w, m))?
        };

        if (self.sum_non_increasing || self.growth.is_at_most_polynomial())
            && (res.triggered || res.eval.terminated)
            && self.jumps.len() + self.poly_jumps.len() < MAX_JUMPS_PER_GF
        {
            if let Some(k) = res.eval.steps.to_u128().filter(|&k| k >= 32) {
                let key = (entry_w0, sv);
                let seen = self.seen_entries.entry(key).or_insert(0);
                *seen = seen.saturating_add(1);
                if *seen == 2
                    && !self.jumps.contains_key(&key)
                    && !self.poly_jumps.contains_key(&key)
                {
                    if self.sum_non_increasing {
                        if let Some(summary) =
                            self.probe_sub_stochastic_jump(entry_w0, k, sv, &res, any_delta_fn)
                        {
                            self.jumps.insert(key, summary);
                        }
                    } else if self.width <= 16 {
                        if let Some(summary) =
                            self.probe_poly_jump(entry_w0, k, sv, state, &res, budget, any_delta_fn)
                        {
                            self.poly_jumps.insert(key, summary);
                        }
                    }
                }
            }
        }
        Ok(res)
    }

    #[allow(clippy::too_many_arguments)]
    fn probe_poly_jump(
        &mut self,
        entry_w0: u64,
        k: u128,
        sv: Option<usize>,
        sample_state: &[Nat],
        expected: &PredicateEvalResult,
        budget: &BitBudget,
        any_delta_fn: fn(&[CompactOp], usize, &MaskKey) -> bool,
    ) -> Option<PolyJumpSummary> {
        // Because GuardedD0 face transitions depend ONLY on Boolean support `entry_w0`,
        // evaluating `base = [1 if bit else 0]` and `base + e_j` for each active column `j`
        // extracts the exact k-step linear operator `M` via `col(j) = f(base + e_j) - f(base)`.
        let w = self.width;
        let k_nat = Nat::from_u128(k);
        let base: Vec<Nat> = (0..w)
            .map(|c| {
                if ((entry_w0 >> c) & 1) != 0 {
                    Nat::ONE
                } else {
                    Nat::ZERO
                }
            })
            .collect();
        let eval_one = |gf: &mut GuardFlowPlan, inp: &[Nat]| -> Option<PredicateEvalResult> {
            if let Some(ref trigs) = self.triggers {
                gf.evaluate_until_conjunctions(inp, &k_nat, sv, budget, trigs)
                    .ok()
            } else {
                let cone = &self.delta_cone;
                gf.evaluate_until_predicate(inp, &k_nat, sv, budget, |m| any_delta_fn(cone, w, m))
                    .ok()
            }
        };
        let base_res = eval_one(&mut self.gf, &base)?;
        if base_res.eval.steps != k_nat
            || base_res.triggered != expected.triggered
            || base_res.eval.terminated != expected.eval.terminated
        {
            return None;
        }
        let mut dense = vec![Nat::ZERO; w * w];
        for c in 0..w {
            if ((entry_w0 >> c) & 1) == 0 {
                continue;
            }
            let mut probe = base.clone();
            probe[c] = Nat::from_u64(2);
            let pres = eval_one(&mut self.gf, &probe)?;
            if pres.eval.steps != k_nat
                || pres.triggered != expected.triggered
                || pres.eval.terminated != expected.eval.terminated
            {
                return None;
            }
            for r in 0..w {
                let diff = pres.eval.values[r].sub_checked(&base_res.eval.values[r])?;
                dense[r * w + c] = diff;
            }
        }
        let matrix = NatMatrix::from_dense(w, w, dense);
        let check = matrix.mul_vec(sample_state, budget).ok()?;
        if check != expected.eval.values {
            return None;
        }
        Some(PolyJumpSummary {
            steps: k,
            triggered: expected.triggered,
            terminated: expected.eval.terminated,
            matrix,
        })
    }

    fn probe_sub_stochastic_jump(
        &mut self,
        entry_w0: u64,
        k: u128,
        sv: Option<usize>,
        expected: &PredicateEvalResult,
        any_delta_fn: fn(&[CompactOp], usize, &MaskKey) -> bool,
    ) -> Option<DormantJumpSummary> {
        let w = self.width;
        let mut active_cols: SmallVec<[usize; 64]> = SmallVec::new();
        let mut probe = vec![Nat::ZERO; w];
        for (c, slot) in probe.iter_mut().enumerate() {
            if ((entry_w0 >> c) & 1) != 0 {
                let bit_idx = active_cols.len();
                if bit_idx >= 64 {
                    return None;
                }
                *slot = Nat::from_u64(1u64 << bit_idx);
                active_cols.push(c);
            }
        }
        let k_nat = Nat::from_u128(k);
        let probe_budget = BitBudget {
            max_value_bits: Some(128),
            ..BitBudget::default()
        };
        let probe_res = if let Some(ref trigs) = self.triggers {
            self.gf
                .evaluate_until_conjunctions(&probe, &k_nat, sv, &probe_budget, trigs)
                .ok()?
        } else {
            let cone = &self.delta_cone;
            self.gf
                .evaluate_until_predicate(&probe, &k_nat, sv, &probe_budget, |m| {
                    any_delta_fn(cone, w, m)
                })
                .ok()?
        };
        if probe_res.eval.steps != k_nat
            || probe_res.triggered != expected.triggered
            || probe_res.eval.terminated != expected.eval.terminated
        {
            return None;
        }
        let mut dst_of: SmallVec<[u8; 64]> = smallvec::smallvec![UNMAPPED_DST; w];
        let mut seen_bits = 0u64;
        let mut injective = true;
        for (r, val) in probe_res.eval.values.iter().enumerate() {
            let mut bits = val.to_u64()?;
            if bits == 0 {
                continue;
            }
            if (bits & seen_bits) != 0 {
                return None; // column weight > 1; reject!
            }
            seen_bits |= bits;
            if bits.count_ones() > 1 {
                injective = false;
            }
            while bits != 0 {
                let j = bits.trailing_zeros() as usize;
                bits &= bits - 1;
                if j >= active_cols.len() {
                    return None;
                }
                dst_of[active_cols[j]] = r as u8;
            }
        }
        Some(DormantJumpSummary {
            steps: k,
            triggered: expected.triggered,
            terminated: expected.eval.terminated,
            injective,
            dst_of,
        })
    }

    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        core::mem::size_of::<Self>()
            + self.gf.approx_bytes()
            + self.ops.capacity() * 32
            + self.delta_cone.capacity() * 32
            + self.jumps.len() * 112
    }
}

fn hash_ops_width(ops: &[CompactOp], width: usize) -> [u8; 16] {
    let mut h = Hasher128::new();
    h.write_u64(width as u64);
    h.write_u64(ops.len() as u64);
    for op in ops {
        h.write_u8(op.nsrc);
        h.write_u8(op.nguard);
        h.write_u8(op.ntarget);
        op.src_slice().iter().for_each(|&s| h.write_u32(s));
        op.guard_slice().iter().for_each(|&g| h.write_u32(g));
        op.target_slice().iter().for_each(|&t| h.write_u32(t));
    }
    h.finish().0
}

#[derive(Default)]
struct PersistentCache {
    clock: u64,
    entries: FxHashMap<([u8; 16], usize), (u64, PersistentGuardFlow)>,
}

impl PersistentCache {
    fn get_or_build(
        &mut self,
        ops: &[CompactOp],
        width: usize,
        build: impl FnOnce() -> (Vec<CompactOp>, Option<SmallVec<[u64; 8]>>),
    ) -> &mut PersistentGuardFlow {
        self.clock = self.clock.wrapping_add(1);
        let now = self.clock;
        let key = (hash_ops_width(ops, width), width);
        let hit = self
            .entries
            .get(&key)
            .is_some_and(|(_, pgf)| pgf.ops == ops && pgf.width == width);
        if hit {
            let entry = self.entries.get_mut(&key).unwrap();
            entry.0 = now;
            return &mut entry.1;
        }
        if self.entries.len() >= MAX_PERSISTENT_GF_ENTRIES {
            if let Some(oldest_key) = self
                .entries
                .iter()
                .min_by_key(|(_, (ts, _))| *ts)
                .map(|(k, _)| *k)
            {
                self.entries.remove(&oldest_key);
            }
        }
        let (cone, trigs) = build();
        let pgf = PersistentGuardFlow::new(ops.to_vec(), width, cone, trigs);
        self.entries.insert(key, (now, pgf));
        &mut self.entries.get_mut(&key).unwrap().1
    }
}

thread_local! {
    static DORMANT_GF_CACHE: RefCell<PersistentCache> = RefCell::new(PersistentCache::default());
}

/// Evaluate a dormant-delta D0 phase using the bounded persistent [`GuardFlowPlan`] cache,
/// retaining compiled faces, CRT orbit plans, trigger DNF, and exact jump summaries across calls.
#[allow(clippy::too_many_arguments)]
pub fn eval_dormant_d0_persistent(
    current_ops: &[CompactOp],
    width: usize,
    state: &[Nat],
    rem: &Nat,
    sv: Option<usize>,
    budget: &BitBudget,
    build_cone: fn(&[CompactOp], usize) -> Vec<CompactOp>,
    extract_trigs: TriggerExtractFn,
    any_delta_fn: fn(&[CompactOp], usize, &MaskKey) -> bool,
) -> Result<PredicateEvalResult, EvalError> {
    DORMANT_GF_CACHE.with(|cell| {
        let mut cache = cell.borrow_mut();
        let pgf = cache.get_or_build(current_ops, width, || {
            let cone = build_cone(current_ops, width);
            let trigs = extract_trigs(&cone, width);
            (cone, trigs)
        });
        pgf.evaluate_dormant(state, rem, sv, budget, any_delta_fn)
    })
}

/// Persistent dormant-delta D0 evaluation using precomputed trigger cone and DNF from `L0Plan`.
#[allow(clippy::too_many_arguments)]
pub fn eval_dormant_d0_persistent_precomputed(
    current_ops: &[CompactOp],
    width: usize,
    state: &[Nat],
    rem: &Nat,
    sv: Option<usize>,
    budget: &BitBudget,
    delta_cone: &[CompactOp],
    triggers: Option<&SmallVec<[u64; 8]>>,
    any_delta_fn: fn(&[CompactOp], usize, &MaskKey) -> bool,
) -> Result<PredicateEvalResult, EvalError> {
    DORMANT_GF_CACHE.with(|cell| {
        let mut cache = cell.borrow_mut();
        let pgf = cache.get_or_build(current_ops, width, || {
            (delta_cone.to_vec(), triggers.cloned())
        });
        pgf.evaluate_dormant(state, rem, sv, budget, any_delta_fn)
    })
}
