use core::cmp::Ordering;

use blind_bigint::{BitBudget, Nat, SignedInt as Si};
use blind_ir::{
    classify_l0_topology, find_synchronized_pair, has_finite_prefix_to_covered, prune_dead_at_cut,
    prune_post_pass1, CompactOp, L0Topology,
};

use crate::d0::{GuardFlowPlan, MaskKey};
use crate::l0::bounds::try_prove_never_after_horizon;
use crate::l0::phase::eval_l0_collaborative;
use crate::l0::resources::{eval_pure_d0, op_can_fire, reachable_from_state};
use crate::literal::{check_state_budget, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

const MAX_LP_OPS: usize = 28;
const MAX_LP_VARS: usize = 28;
const MAX_LP_PIVOTS: usize = 256;
const MAX_RAT_BITS: u64 = 256;
const MAX_PEEL_LAYERS: usize = 4;

/// Exact rational number `num / den` (`den > 0`, `gcd(|num|, den) == 1`) with zero floats.
#[derive(Clone, Debug, PartialEq, Eq)]
struct Rat {
    num: Si,
    den: Nat,
}

impl Rat {
    const ZERO: Self = Self {
        num: Si::ZERO,
        den: Nat::ONE,
    };
    const ONE: Self = Self {
        num: Si::ONE,
        den: Nat::ONE,
    };

    #[inline]
    fn from_i64(v: i64) -> Self {
        Self {
            num: Si::from_i64(v),
            den: Nat::ONE,
        }
    }

    #[inline]
    fn is_zero(&self) -> bool {
        self.num.is_zero()
    }

    #[inline]
    fn is_positive(&self) -> bool {
        self.num.is_positive()
    }

    fn normalize(num: Si, den: Nat) -> Self {
        if num.is_zero() {
            return Self::ZERO;
        }
        if den.is_one() {
            return Self { num, den };
        }
        let neg = num.is_negative();
        let abs_n = if neg {
            num.neg_ref().to_nat().unwrap()
        } else {
            num.to_nat().unwrap()
        };
        let g = abs_n.gcd(&den);
        if g.is_one() {
            return Self { num, den };
        }
        let qn = abs_n.div_rem(&g).0;
        let qd = den.div_rem(&g).0;
        let sn = if neg {
            Si::from_nat(&qn).neg_ref()
        } else {
            Si::from_nat(&qn)
        };
        Self { num: sn, den: qd }
    }

    fn add(&self, rhs: &Self) -> Self {
        if self.is_zero() {
            return rhs.clone();
        }
        if rhs.is_zero() {
            return self.clone();
        }
        if self.den == rhs.den {
            return Self::normalize(self.num.add_ref(&rhs.num), self.den.clone());
        }
        let n = self
            .num
            .mul_ref(&Si::from_nat(&rhs.den))
            .add_ref(&rhs.num.mul_ref(&Si::from_nat(&self.den)));
        Self::normalize(n, self.den.mul_ref(&rhs.den))
    }

    fn sub(&self, rhs: &Self) -> Self {
        if rhs.is_zero() {
            return self.clone();
        }
        self.add(&Self {
            num: rhs.num.neg_ref(),
            den: rhs.den.clone(),
        })
    }

    fn mul(&self, rhs: &Self) -> Self {
        if self.is_zero() || rhs.is_zero() {
            return Self::ZERO;
        }
        Self::normalize(self.num.mul_ref(&rhs.num), self.den.mul_ref(&rhs.den))
    }

    fn div(&self, rhs: &Self) -> Self {
        debug_assert!(!rhs.is_zero());
        if self.is_zero() {
            return Self::ZERO;
        }
        let neg = rhs.num.is_negative();
        let rhs_abs = if neg {
            rhs.num.neg_ref().to_nat().unwrap()
        } else {
            rhs.num.to_nat().unwrap()
        };
        let mut n = self.num.mul_ref(&Si::from_nat(&rhs.den));
        if neg {
            n = n.neg_ref();
        }
        Self::normalize(n, self.den.mul_ref(&rhs_abs))
    }

    fn cmp_rat(&self, rhs: &Self) -> Ordering {
        if self.den == rhs.den {
            return self.num.cmp(&rhs.num);
        }
        let lhs_n = self.num.mul_ref(&Si::from_nat(&rhs.den));
        let rhs_n = rhs.num.mul_ref(&Si::from_nat(&self.den));
        lhs_n.cmp(&rhs_n)
    }

    #[inline]
    fn too_large(&self) -> bool {
        self.den.bit_len() > MAX_RAT_BITS
            || self.num.to_nat().map_or_else(
                || self.num.neg_ref().to_nat().unwrap().bit_len(),
                |n| n.bit_len(),
            ) > MAX_RAT_BITS
    }
}

/// Classification of the residual zero-loss face (`kerFace`) after iterative grading peels.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum KerFaceKind {
    /// Zero delta ops remain on the final zero-loss face (pure D0 / guarded D0).
    PureD0,
    /// Residual face is covered by an exact L0 topology solver (`Nonrenewable`/`FiniteSupply`/`ResourceLoop`/`SynchronizedPair`/`PostPass1`).
    CoveredL0,
    /// Residual face has strictly fewer ops/deltas, though still `GeneralL0`.
    ReducedDelta,
}

/// One certified rational grading layer `w in N^W` partitioning `ops` into `drain_ops` and `ker_ops`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GradingLayer {
    pub weights: Vec<Nat>,
    pub drain_ops: Vec<usize>,
    pub ker_ops: Vec<CompactOp>,
    pub all_deltas_drain: bool,
    pub strictly_positive_core: bool,
}

/// Compiled `Clone + Debug` rational grading & `kerFace` peeling plan (storable in `L0PlanCache`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct GradingPlan {
    pub width: usize,
    pub layers: Vec<GradingLayer>,
    pub final_ker_ops: Vec<CompactOp>,
    pub final_kind: KerFaceKind,
}

impl GradingPlan {
    #[must_use]
    pub fn is_fully_covered(&self) -> bool {
        matches!(
            self.final_kind,
            KerFaceKind::PureD0 | KerFaceKind::CoveredL0
        )
    }
}

fn sum_weights(vars: &[u32], weights: &[Nat]) -> Option<Nat> {
    let mut acc = Nat::ZERO;
    for &v in vars {
        let idx = v as usize;
        if idx >= weights.len() {
            return None;
        }
        acc = acc.add_ref(&weights[idx]);
    }
    Some(acc)
}

/// Independently verify an exact integer grading vector `w in N^W` against every op.
#[must_use]
pub fn verify_grading(ops: &[CompactOp], width: usize, weights: &[Nat]) -> Option<GradingLayer> {
    if weights.len() != width || weights.iter().all(Nat::is_zero) {
        return None;
    }
    let mut drain_ops = Vec::new();
    let mut ker_ops = Vec::new();
    let mut consumed = vec![false; width];
    for (pc, &op) in ops.iter().enumerate() {
        for &s in op.src_slice() {
            if (s as usize) < width {
                consumed[s as usize] = true;
            }
        }
        let lhs = sum_weights(op.src_slice(), weights)?;
        let rhs = sum_weights(op.target_slice(), weights)?;
        if lhs < rhs {
            return None;
        }
        if lhs > rhs {
            drain_ops.push(pc);
        } else {
            ker_ops.push(op);
        }
    }
    if drain_ops.is_empty() {
        return None;
    }
    let all_deltas_drain = !ker_ops.iter().any(CompactOp::is_delta);
    let strictly_positive_core = (0..width).all(|v| !consumed[v] || !weights[v].is_zero());
    Some(GradingLayer {
        weights: weights.to_vec(),
        drain_ops,
        ker_ops,
        all_deltas_drain,
        strictly_positive_core,
    })
}

/// Find the unique maximal relative-interior rational grading `w in N^W` of the cone
/// `{ w >= 0 : A w >= 0 }` via exact rational simplex with Bland's anti-cycling rule.
#[must_use]
pub fn find_maximal_rational_grading(ops: &[CompactOp], width: usize) -> Option<GradingLayer> {
    let m = ops.len();
    if width == 0 || m == 0 || m > MAX_LP_OPS || width > 64 {
        return None;
    }
    let mut active_map = vec![usize::MAX; width];
    let mut act_vars = Vec::new();
    for op in ops {
        for &v in op.src_slice().iter().chain(op.target_slice()) {
            let idx = v as usize;
            if idx < width && active_map[idx] == usize::MAX {
                active_map[idx] = act_vars.len();
                act_vars.push(idx);
            }
        }
    }
    let n = act_vars.len();
    if n == 0 || n > MAX_LP_VARS {
        return None;
    }

    // Columns: t[0..n], z[0..n], s[0..m], r[0..m], u[0..m], q[0..n]
    // Rows:
    //   0..m       : -A(t + z) + s + r = 0  (basis = r)
    //   m..2m      : s + u = 1              (basis = u)
    //   2m..2m+n   : t + q = 1              (basis = q)
    let num_rows = 2 * m + n;
    let num_cols = 3 * n + 3 * m;
    let (off_z, off_s, off_r, off_u, off_q) = (n, 2 * n, 2 * n + m, 2 * n + 2 * m, 2 * n + 3 * m);

    let mut tab = vec![vec![Rat::ZERO; num_cols]; num_rows];
    let mut rhs = vec![Rat::ZERO; num_rows];
    let mut basis = vec![0usize; num_rows];
    let mut obj = vec![Rat::ZERO; num_cols];

    for (i, op) in ops.iter().enumerate() {
        let mut row_a = vec![0i64; n];
        for &s in op.src_slice() {
            if let Some(&j) = active_map.get(s as usize).filter(|&&j| j != usize::MAX) {
                row_a[j] += 1;
            }
        }
        for &t in op.target_slice() {
            if let Some(&j) = active_map.get(t as usize).filter(|&&j| j != usize::MAX) {
                row_a[j] -= 1;
            }
        }
        for (j, &aij) in row_a.iter().enumerate() {
            if aij != 0 {
                let neg_a = Rat::from_i64(-aij);
                tab[i][j] = neg_a.clone();
                tab[i][off_z + j] = neg_a;
            }
        }
        tab[i][off_s + i] = Rat::ONE;
        tab[i][off_r + i] = Rat::ONE;
        basis[i] = off_r + i;

        tab[m + i][off_s + i] = Rat::ONE;
        tab[m + i][off_u + i] = Rat::ONE;
        rhs[m + i] = Rat::ONE;
        basis[m + i] = off_u + i;
        obj[off_s + i] = Rat::ONE;
    }
    for j in 0..n {
        tab[2 * m + j][j] = Rat::ONE;
        tab[2 * m + j][off_q + j] = Rat::ONE;
        rhs[2 * m + j] = Rat::ONE;
        basis[2 * m + j] = off_q + j;
        obj[j] = Rat::ONE;
    }

    for _ in 0..MAX_LP_PIVOTS {
        // Bland's rule: smallest-index entering column with reduced cost > 0.
        let Some(enter) = obj.iter().position(Rat::is_positive) else {
            break;
        };
        let mut leave: Option<(usize, Rat)> = None;
        for r in 0..num_rows {
            if !tab[r][enter].is_positive() {
                continue;
            }
            let ratio = rhs[r].div(&tab[r][enter]);
            let better = match &leave {
                None => true,
                Some((best_r, best_ratio)) => match ratio.cmp_rat(best_ratio) {
                    Ordering::Less => true,
                    Ordering::Equal => basis[r] < basis[*best_r],
                    Ordering::Greater => false,
                },
            };
            if better {
                leave = Some((r, ratio));
            }
        }
        let (leave_r, _) = leave?;
        let piv = tab[leave_r][enter].clone();
        for cell in &mut tab[leave_r] {
            if !cell.is_zero() {
                *cell = cell.div(&piv);
            }
        }
        rhs[leave_r] = rhs[leave_r].div(&piv);
        if rhs[leave_r].too_large() {
            return None;
        }
        for r in 0..num_rows {
            if r == leave_r || tab[r][enter].is_zero() {
                continue;
            }
            let f = tab[r][enter].clone();
            for c in 0..num_cols {
                if !tab[leave_r][c].is_zero() {
                    let delta = f.mul(&tab[leave_r][c]);
                    tab[r][c] = tab[r][c].sub(&delta);
                    if tab[r][c].too_large() {
                        return None;
                    }
                }
            }
            let dr = f.mul(&rhs[leave_r]);
            rhs[r] = rhs[r].sub(&dr);
        }
        if !obj[enter].is_zero() {
            let f = obj[enter].clone();
            for c in 0..num_cols {
                if !tab[leave_r][c].is_zero() {
                    let delta = f.mul(&tab[leave_r][c]);
                    obj[c] = obj[c].sub(&delta);
                }
            }
        }
        basis[leave_r] = enter;
    }

    // Extract exact rational weights w[j] = t[j] + z[j] and clear denominators.
    let mut col_vals = vec![Rat::ZERO; num_cols];
    for r in 0..num_rows {
        col_vals[basis[r]] = rhs[r].clone();
    }
    let mut w_rat = Vec::with_capacity(n);
    let mut lcm_den = Nat::ONE;
    for j in 0..n {
        let wj = col_vals[j].add(&col_vals[off_z + j]);
        if wj.num.is_negative() {
            return None;
        }
        let g = lcm_den.gcd(&wj.den);
        lcm_den = lcm_den.div_rem(&g).0.mul_ref(&wj.den);
        w_rat.push(wj);
    }
    let mut raw_nat: Vec<Nat> = Vec::with_capacity(n);
    let mut g_all = Nat::ZERO;
    for wj in &w_rat {
        let scaled = wj.num.to_nat()?.mul_ref(&lcm_den.div_rem(&wj.den).0);
        if !scaled.is_zero() {
            g_all = if g_all.is_zero() {
                scaled.clone()
            } else {
                g_all.gcd(&scaled)
            };
        }
        raw_nat.push(scaled);
    }
    if g_all.is_zero() {
        return None;
    }
    let mut weights = vec![Nat::ZERO; width];
    for (j, &orig_v) in act_vars.iter().enumerate() {
        weights[orig_v] = if g_all.is_one() {
            raw_nat[j].clone()
        } else {
            raw_nat[j].div_rem(&g_all).0
        };
    }
    verify_grading(ops, width, &weights)
}

pub(crate) fn is_ker_face_covered(ops: &[CompactOp], width: usize) -> KerFaceKind {
    if ops.is_empty() || !ops.iter().any(CompactOp::is_delta) {
        return KerFaceKind::PureD0;
    }
    let pruned = prune_dead_at_cut(ops, width);
    if pruned.is_empty() || !pruned.iter().any(CompactOp::is_delta) {
        return KerFaceKind::PureD0;
    }
    if !matches!(classify_l0_topology(&pruned, width), L0Topology::GeneralL0) {
        return KerFaceKind::CoveredL0;
    }
    if find_synchronized_pair(&pruned, width).is_some()
        || has_finite_prefix_to_covered(&pruned, width)
    {
        return KerFaceKind::CoveredL0;
    }
    if let Some(tail) = prune_post_pass1(&pruned, width) {
        if !matches!(classify_l0_topology(&tail, width), L0Topology::GeneralL0)
            || find_synchronized_pair(&tail, width).is_some()
        {
            return KerFaceKind::CoveredL0;
        }
    }
    KerFaceKind::ReducedDelta
}

/// Compile an iterative exact rational grading & `kerFace` peeling plan for `ops`.
#[must_use]
pub fn compile_grading_plan(ops: &[CompactOp], width: usize) -> Option<GradingPlan> {
    if ops.is_empty() || width == 0 || !ops.iter().any(CompactOp::is_delta) {
        return None;
    }
    let mut cur = ops.to_vec();
    let mut layers = Vec::new();
    for _ in 0..MAX_PEEL_LAYERS {
        let Some(layer) = find_maximal_rational_grading(&cur, width) else {
            break;
        };
        let next_ker = prune_dead_at_cut(&layer.ker_ops, width);
        let done = next_ker.is_empty()
            || !next_ker.iter().any(CompactOp::is_delta)
            || next_ker.len() >= cur.len();
        layers.push(layer);
        cur = next_ker;
        if done || is_ker_face_covered(&cur, width) != KerFaceKind::ReducedDelta {
            break;
        }
    }
    if layers.is_empty() {
        return None;
    }
    let final_kind = is_ker_face_covered(&cur, width);
    Some(GradingPlan {
        width,
        layers,
        final_ker_ops: cur,
        final_kind,
    })
}

fn any_drain_can_fire_in_pass(
    ops: &[CompactOp],
    drain_mask: &[bool],
    width: usize,
    entry_mask: &MaskKey,
) -> bool {
    let mut live = vec![false; width];
    for (v, slot) in live.iter_mut().enumerate() {
        *slot = entry_mask.test(v);
    }
    for (pc, op) in ops.iter().enumerate() {
        let can_fire = op.src_slice().iter().all(|&s| live[s as usize])
            && op.guard_slice().iter().all(|&g| live[g as usize]);
        if drain_mask[pc] && can_fire {
            return true;
        }
        if can_fire {
            if !op.is_delta() {
                live[op.sources[0] as usize] = false;
            }
            for &t in op.target_slice() {
                live[t as usize] = true;
            }
        }
    }
    false
}

fn eval_potential(weights: &[Nat], state: &[Nat]) -> Nat {
    let mut acc = Nat::ZERO;
    for (w, x) in weights.iter().zip(state) {
        if !w.is_zero() && !x.is_zero() {
            acc = acc.add_ref(&w.mul_ref(x));
        }
    }
    acc
}

fn combine_done(done: &Nat, mut tail: EvalResult) -> EvalResult {
    tail.steps = done.add_ref(&tail.steps);
    tail.first_zero = match tail.first_zero {
        StopResult::Found(t) => StopResult::Found(done.add_ref(&t)),
        StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(&t)),
        StopResult::Never => StopResult::Never,
    };
    tail
}

/// Soundly evaluate `ops` using a certified `GradingPlan` when `drain_ops` drops out quickly
/// into a fixed point, permanently dormant `kerFace`, or pure-D0 `kerFace` with `GuardFlowPlan`.
/// Returns `Ok(None)` cleanly if draining stays active beyond a small probe so other solvers run.
pub fn try_eval_graded(
    ops: &[CompactOp],
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
    plan: &GradingPlan,
) -> Result<Option<EvalResult>, EvalError> {
    let width = plan.width;
    let Some(layer) = plan.layers.first() else {
        return Ok(None);
    };
    if steps.is_zero() || layer.drain_ops.is_empty() {
        return Ok(None);
    }
    let mut drain_mask = vec![false; ops.len()];
    for &pc in &layer.drain_ops {
        if pc < drain_mask.len() {
            drain_mask[pc] = true;
        }
    }

    let (mut state, mut done, mut rem) = (initial.to_vec(), Nat::ZERO, steps.clone());
    let mut phi = eval_potential(&layer.weights, &state);
    let mut cached_gf: Option<GuardFlowPlan> = None;
    let probe_limit = 16usize;
    let mut active_steps = 0usize;

    while !rem.is_zero() {
        // 1. If ker_ops is pure D0 and no draining op can fire this pass, jump across dormancy.
        if layer.all_deltas_drain {
            let entry = MaskKey::from_state(&state);
            if !any_drain_can_fire_in_pass(ops, &drain_mask, width, &entry) {
                if layer.ker_ops.is_empty() {
                    return Ok(Some(EvalResult {
                        values: state,
                        steps: done.add_ref(&rem),
                        first_zero: StopResult::Never,
                        terminated: false,
                    }));
                }
                let gf = cached_gf
                    .get_or_insert_with(|| GuardFlowPlan::new(layer.ker_ops.clone(), width));
                let pred_res =
                    gf.evaluate_until_predicate(&state, &rem, stop_variable, budget, |mask| {
                        any_drain_can_fire_in_pass(ops, &drain_mask, width, mask)
                    })?;
                if pred_res.eval.terminated || !pred_res.triggered || pred_res.eval.steps == rem {
                    return Ok(Some(combine_done(&done, pred_res.eval)));
                }
                done = done.add_ref(&pred_res.eval.steps);
                rem = rem.sub_checked(&pred_res.eval.steps).unwrap();
                state = pred_res.eval.values;
                phi = eval_potential(&layer.weights, &state);
                active_steps = 0;
            }
        }

        if active_steps >= probe_limit {
            return Ok(None);
        }

        // 2. Execute one exact pass and check if `drain_ops` stayed silent (Phi unchanged).
        let prev_state = state.clone();
        step_ops_nat(ops, &mut state);
        check_state_budget(&state, budget)?;
        done = done.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();
        active_steps += 1;

        if let Some(sv) = stop_variable {
            if state[sv].is_zero() {
                return Ok(Some(EvalResult {
                    values: state,
                    steps: done.clone(),
                    first_zero: StopResult::Found(done),
                    terminated: true,
                }));
            }
        }
        if rem.is_zero() {
            let fz = match stop_variable {
                Some(sv) if try_prove_never_after_horizon(ops, width, &state, sv, budget) => {
                    StopResult::Never
                }
                Some(_) => StopResult::UpTo(done.clone()),
                None => StopResult::Never,
            };
            return Ok(Some(EvalResult {
                values: state,
                steps: done,
                first_zero: fz,
                terminated: false,
            }));
        }

        // Cert 1: Exact 1-step fixed point (`state == prev_state`).
        if state == prev_state {
            return Ok(Some(EvalResult {
                values: state,
                steps: done.add_ref(&rem),
                first_zero: StopResult::Never,
                terminated: false,
            }));
        }

        let next_phi = eval_potential(&layer.weights, &state);
        if next_phi == phi {
            // Cert 2: `drain_ops` had zero flow this pass; check if `ker_ops` can EVER wake any draining op.
            let reach = reachable_from_state(&layer.ker_ops, &state);
            let drain_permanently_dead = layer
                .drain_ops
                .iter()
                .all(|&pc| !op_can_fire(&ops[pc], &reach));
            if drain_permanently_dead {
                let tail = if layer.ker_ops.is_empty() {
                    EvalResult {
                        values: state,
                        steps: rem,
                        first_zero: StopResult::Never,
                        terminated: false,
                    }
                } else if layer.all_deltas_drain {
                    eval_pure_d0(&layer.ker_ops, width, &state, &rem, stop_variable, budget)?
                } else {
                    eval_l0_collaborative(
                        &layer.ker_ops,
                        width,
                        &state,
                        &rem,
                        stop_variable,
                        budget,
                        enable_dynamic,
                    )?
                };
                return Ok(Some(combine_done(&done, tail)));
            }
            // Wait: if `ker_ops` is pure D0, next iteration hits step 1 (GuardFlowPlan dormancy jump)!
            if !layer.all_deltas_drain {
                // Hand back to `phase.rs` so dynamic/periodic block induction leaps across `ker_ops`!
                return Ok(None);
            }
        }
        phi = next_phi;
    }
    Ok(None)
}
