use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::CompactOp;

use crate::literal::{check_state_budget, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

/// Exact polynomial in Newton basis `sum_{i=0..=deg} c[i] * C(k, i)`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct NewtonPoly {
    pub c: Vec<SignedInt>,
}

impl NewtonPoly {
    #[must_use]
    pub fn zero(deg: usize) -> Self {
        Self {
            c: vec![SignedInt::ZERO; deg + 1],
        }
    }

    #[must_use]
    pub fn eval(&self, k: &Nat) -> SignedInt {
        SignedInt::eval_newton(&self.c, k)
    }

    /// Shift `P(k) -> P(k + 1)` in Newton basis: `c'_i = c_i + c_{i+1}`.
    #[must_use]
    pub fn shift_one(&self) -> Self {
        let mut out = self.c.clone();
        for i in 0..out.len().saturating_sub(1) {
            out[i] = out[i].add_ref(&self.c[i + 1]);
        }
        Self { c: out }
    }

    fn combine(&self, rhs: &Self, add: bool) -> Self {
        let len = self.c.len().max(rhs.c.len());
        let c = (0..len)
            .map(|i| {
                let a = self.c.get(i).unwrap_or(&SignedInt::ZERO);
                let b = rhs.c.get(i).unwrap_or(&SignedInt::ZERO);
                if add {
                    a.add_ref(b)
                } else {
                    a.sub_ref(b)
                }
            })
            .collect();
        Self { c }
    }

    #[must_use]
    pub fn add_ref(&self, rhs: &Self) -> Self {
        self.combine(rhs, true)
    }

    #[must_use]
    pub fn sub_ref(&self, rhs: &Self) -> Self {
        self.combine(rhs, false)
    }

    #[must_use]
    pub fn is_identically_zero(&self) -> bool {
        self.c.iter().all(SignedInt::is_zero)
    }

    #[must_use]
    pub fn delta(&self) -> Self {
        if self.c.len() <= 1 {
            return Self::zero(0);
        }
        Self {
            c: self.c[1..].to_vec(),
        }
    }

    /// Sound upper horizon `Some(k_max)` (or `None` meaning infinite) where `self.eval(k)`
    /// keeps the exact same sign (`>0`, `==0`, `<0`) as `self.eval(0)` for all `k in 0..=k_max`.
    #[must_use]
    pub fn same_sign_horizon(&self, cap: &Nat) -> Option<Nat> {
        let v0 = &self.c[0];
        if self.is_identically_zero() {
            return None;
        }
        let nondec = self.c.iter().skip(1).all(|ci| !ci.is_negative());
        let noninc = self.c.iter().skip(1).all(|ci| !ci.is_positive());
        if nondec || noninc {
            if (nondec && v0.is_positive()) || (noninc && v0.is_negative()) {
                return None;
            }
            let dir = if nondec { 1i8 } else { -1i8 };
            if v0.is_zero() {
                return self
                    .c
                    .iter()
                    .enumerate()
                    .skip(1)
                    .find(|(_, ci)| sign_of(ci) == dir)
                    .map(|(idx, _)| Nat::from_u64((idx - 1) as u64));
            }
            return Some(bisect_last_fn(cap, |k| sign_of(&self.eval(k)) == -dir));
        }

        let deriv = self.delta();
        let deriv_cap = deriv
            .same_sign_horizon(cap)
            .map_or_else(|| cap.clone(), |h| h.add_u64(1).min_ref(cap).clone());
        let d0 = deriv.eval(&Nat::ZERO);
        let target_sign = sign_of(v0);
        if d0.is_zero() || target_sign == 0 {
            return Some(Nat::ZERO);
        }
        if (target_sign > 0 && d0.is_positive()) || (target_sign < 0 && d0.is_negative()) {
            return Some(deriv_cap);
        }
        Some(bisect_last_fn(&deriv_cap, |k| {
            sign_of(&self.eval(k)) == target_sign
        }))
    }

    /// Find earliest integer `k in 1..=limit` where `P(k) == 0`, if guaranteed monotonic or concave on `0..=limit`.
    #[must_use]
    pub fn earliest_zero(&self, limit: &Nat) -> Option<Nat> {
        if self.c[0].is_zero() {
            return Some(Nat::ZERO);
        }
        if limit.is_zero() {
            return None;
        }
        let candidate = self.same_sign_horizon(limit)?.add_u64(1);
        (&candidate <= limit && self.eval(&candidate).is_zero()).then_some(candidate)
    }
}

fn bisect_last_fn<F>(cap: &Nat, pred: F) -> Nat
where
    F: Fn(&Nat) -> bool,
{
    if !pred(&Nat::ZERO) {
        return Nat::ZERO;
    }
    let mut low = Nat::ZERO;
    let mut high = cap.clone();
    let mut probe = Nat::ONE;
    while &probe <= cap {
        if pred(&probe) {
            low = probe.clone();
            if &probe == cap {
                return cap.clone();
            }
            probe = probe.mul_ref(&Nat::from_u64(2)).min_ref(cap).clone();
        } else {
            high = probe;
            break;
        }
    }
    while low.add_u64(1) < high {
        let (mid, _) = low.add_ref(&high).div_rem_u64(2);
        if pred(&mid) {
            low = mid;
        } else {
            high = mid;
        }
    }
    low
}

struct DynCtx<'a> {
    ops: &'a [CompactOp],
    width: usize,
    stop_variable: Option<usize>,
    budget: &'a BitBudget,
}

struct DynCursor {
    state: Vec<Nat>,
    done: Nat,
    rem: Nat,
}

impl DynCursor {
    fn step_one(&mut self, ctx: &DynCtx<'_>) -> Result<Option<EvalResult>, EvalError> {
        step_ops_nat(ctx.ops, &mut self.state);
        check_state_budget(&self.state, ctx.budget)?;
        self.done = self.done.add_u64(1);
        self.rem = self.rem.sub_u64_checked(1).unwrap();
        Ok(self.check_stop(ctx))
    }

    fn check_stop(&self, ctx: &DynCtx<'_>) -> Option<EvalResult> {
        ctx.stop_variable
            .filter(|&sv| self.state[sv].is_zero())
            .map(|_| EvalResult {
                values: self.state.clone(),
                steps: self.done.clone(),
                first_zero: StopResult::Found(self.done.clone()),
                terminated: true,
            })
    }

    fn step_literal(
        &mut self,
        ctx: &DynCtx<'_>,
        count: u64,
    ) -> Result<Option<EvalResult>, EvalError> {
        for _ in 0..count {
            if self.rem.is_zero() {
                break;
            }
            if let Some(res) = self.step_one(ctx)? {
                return Ok(Some(res));
            }
        }
        Ok(None)
    }

    fn extend_samples(
        &mut self,
        ctx: &DynCtx<'_>,
        samples: &mut Vec<Vec<Nat>>,
        target_len: usize,
    ) -> Result<Option<EvalResult>, EvalError> {
        self.state = samples.last().unwrap().clone();
        while samples.len() < target_len && !self.rem.is_zero() {
            let stop = self.step_one(ctx)?;
            samples.push(self.state.clone());
            if let Some(res) = stop {
                return Ok(Some(res));
            }
        }
        Ok(None)
    }
}

/// Dynamic finite-difference inductive accelerator for any flat L0 component.
pub fn eval_l0_dynamic(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<EvalResult, EvalError> {
    let ctx = DynCtx {
        ops,
        width,
        stop_variable,
        budget,
    };
    let mut cur = DynCursor {
        state: initial.to_vec(),
        done: Nat::ZERO,
        rem: steps.clone(),
    };
    let mut stalled_iters = 0usize;

    while !cur.rem.is_zero() {
        if stalled_iters > 0 {
            let burst = 16u64.min(cur.rem.to_u64().unwrap_or(16));
            if let Some(res) = cur.step_literal(&ctx, burst)? {
                return Ok(res);
            }
            stalled_iters = 0;
            continue;
        }
        if let Some(t) = cur.rem.to_u64().filter(|&t| t < 8) {
            if let Some(res) = cur.step_literal(&ctx, t)? {
                return Ok(res);
            }
            break;
        }

        let mut samples = vec![cur.state.clone()];
        let mut jumped = false;
        let mut proven_never = false;

        // Phase 1: Period-1 polynomial induction (deg 1..=4) + affine-geometric (at 3 and 4 samples).
        for deg in 1usize..=4 {
            if let Some(found) = cur.extend_samples(&ctx, &mut samples, deg + 2)? {
                return Ok(found);
            }
            if samples.len() < deg + 2 {
                cur.state = samples.pop().unwrap();
                break;
            }
            if let Some(out) = try_jump_newton_period(&ctx, &samples, 1, deg, &mut cur)? {
                jumped = true;
                proven_never = out == JumpOutcome::ProvenNever;
                break;
            }
            if deg == 1 && try_jump_geo_affine(&ctx, &samples, &mut cur, &mut proven_never)? {
                jumped = true;
                break;
            }
        }

        // Phase 2: Period-p (p = 2, 3) polynomial induction (deg 1..=3).
        if !jumped && !cur.rem.is_zero() {
            'period_loop: for period in [2usize, 3usize] {
                for deg in 1usize..=3 {
                    let needed = period * (deg + 1) + 1;
                    if let Some(found) = cur.extend_samples(&ctx, &mut samples, needed)? {
                        return Ok(found);
                    }
                    if samples.len() < needed {
                        cur.state = samples.pop().unwrap();
                        break 'period_loop;
                    }
                    let offset = samples.len() - needed;
                    if let Some(out) =
                        try_jump_newton_period(&ctx, &samples[offset..], period, deg, &mut cur)?
                    {
                        jumped = true;
                        proven_never = out == JumpOutcome::ProvenNever;
                        break 'period_loop;
                    }
                }
            }
        }

        if let Some(res) = cur.check_stop(&ctx).filter(|_| jumped) {
            return Ok(res);
        }
        if stop_variable.is_some() && proven_never && cur.rem.is_zero() {
            return Ok(EvalResult {
                values: cur.state,
                steps: cur.done,
                first_zero: StopResult::Never,
                terminated: false,
            });
        }
        if !jumped && !cur.rem.is_zero() {
            cur.state = samples.pop().unwrap();
            stalled_iters += 1;
        }
    }

    Ok(EvalResult {
        values: cur.state,
        steps: cur.done.clone(),
        first_zero: if stop_variable.is_some() {
            StopResult::UpTo(cur.done)
        } else {
            StopResult::Never
        },
        terminated: false,
    })
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum JumpOutcome {
    Jumped,
    ProvenNever,
}

fn try_jump_newton_period(
    ctx: &DynCtx<'_>,
    samples: &[Vec<Nat>],
    period: usize,
    deg: usize,
    cur: &mut DynCursor,
) -> Result<Option<JumpOutcome>, EvalError> {
    let Some(polys) = fit_newton_strided(samples, ctx.width, deg, period) else {
        return Ok(None);
    };
    let m_cycles = (deg + 1) as u64;
    let (rem_cycles, _) = cur.rem.div_rem_u64(period as u64);
    let mut sym = polys.clone();
    let mut k_safe = rem_cycles.add_u64(m_cycles);
    let mut valid_forever = true;
    let mut sub_phases = Vec::with_capacity(period);
    for _ in 0..period {
        sub_phases.push(sym.clone());
        if !step_symbolic_pass(ctx.ops, &mut sym, &(), &mut k_safe, &mut valid_forever) {
            return Ok(None);
        }
    }
    if !polys
        .iter()
        .zip(sym.iter())
        .all(|(b, a)| &b.shift_one() == a)
    {
        return Ok(None);
    }
    let Some((actual_jump_cycles, sv_never)) = resolve_jump_cycles(
        &sub_phases,
        &(),
        &k_safe,
        valid_forever,
        m_cycles,
        &rem_cycles,
        ctx.stop_variable,
    ) else {
        return Ok(None);
    };

    let target_k = actual_jump_cycles.add_u64(m_cycles);
    let mut next_state = Vec::with_capacity(ctx.width);
    for p in &polys {
        let nat = p
            .eval(&target_k)
            .to_nat()
            .expect("verified polynomial state nonnegative");
        ctx.budget.check_value_bits(nat.bit_len())?;
        next_state.push(nat);
    }
    let jump_steps = actual_jump_cycles.mul_ref(&Nat::from_u64(period as u64));
    cur.state = next_state;
    cur.done = cur.done.add_ref(&jump_steps);
    cur.rem = cur.rem.sub_checked(&jump_steps).unwrap();

    if sv_never && ctx.stop_variable.is_some() {
        while !cur.rem.is_zero() {
            cur.step_one(ctx)?;
        }
        return Ok(Some(JumpOutcome::ProvenNever));
    }
    Ok(Some(JumpOutcome::Jumped))
}

/// Fit Newton polynomials of exact degree `deg` from `deg + 2` consecutive samples; returns `Some` iff
/// `(deg + 1)`-th forward difference vanishes identically across all coordinates.
pub fn fit_newton_if_exact(
    samples: &[Vec<Nat>],
    width: usize,
    deg: usize,
) -> Option<Vec<NewtonPoly>> {
    fit_newton_strided(samples, width, deg, 1)
}

fn fit_newton_strided(
    samples: &[Vec<Nat>],
    width: usize,
    deg: usize,
    stride: usize,
) -> Option<Vec<NewtonPoly>> {
    debug_assert_eq!(samples.len(), stride * (deg + 1) + 1);
    let n_pts = deg + 2;
    let mut polys = vec![NewtonPoly::zero(deg); width];
    for v in 0..width {
        let mut row: Vec<SignedInt> = (0..n_pts)
            .map(|i| SignedInt::from_nat(&samples[i * stride][v]))
            .collect();
        polys[v].c[0] = row[0].clone();
        for c_slot in polys[v].c.iter_mut().take(deg + 1).skip(1) {
            let mut next_row = Vec::with_capacity(row.len() - 1);
            for i in 0..row.len() - 1 {
                next_row.push(row[i + 1].sub_ref(&row[i]));
            }
            *c_slot = next_row[0].clone();
            row = next_row;
        }
        if !row[1].sub_ref(&row[0]).is_zero() {
            return None;
        }
    }
    Some(polys)
}

trait SymVal: Clone {
    type Ctx;
    fn zero_like(&self) -> Self;
    fn add_val(&self, rhs: &Self) -> Self;
    fn sub_val(&self, rhs: &Self) -> Self;
    fn val_at_zero(&self) -> SignedInt;
    fn sign_horizon(&self, ctx: &Self::Ctx, cap: &Nat) -> Option<Nat>;
}

impl SymVal for NewtonPoly {
    type Ctx = ();
    fn zero_like(&self) -> Self {
        Self::zero(self.c.len() - 1)
    }
    fn add_val(&self, rhs: &Self) -> Self {
        self.add_ref(rhs)
    }
    fn sub_val(&self, rhs: &Self) -> Self {
        self.sub_ref(rhs)
    }
    fn val_at_zero(&self) -> SignedInt {
        self.c[0].clone()
    }
    fn sign_horizon(&self, _ctx: &(), cap: &Nat) -> Option<Nat> {
        self.same_sign_horizon(cap)
    }
}

fn step_symbolic_pass<T: SymVal>(
    ops: &[CompactOp],
    cur: &mut [T],
    ctx: &T::Ctx,
    k_safe: &mut Nat,
    valid_forever: &mut bool,
) -> bool {
    for op in ops {
        let mut any_guard_always_zero = false;
        for &g in op.guard_slice() {
            let v0 = cur[g as usize].val_at_zero();
            if v0.is_negative() {
                return false;
            }
            if let Some(h) = cur[g as usize].sign_horizon(ctx, k_safe) {
                *valid_forever = false;
                *k_safe = k_safe.min_ref(&h).clone();
            }
            if v0.is_zero() {
                any_guard_always_zero = true;
            }
        }
        if any_guard_always_zero {
            continue;
        }
        if !op.is_delta() {
            let s = op.sources[0] as usize;
            let amt = cur[s].clone();
            cur[s] = amt.zero_like();
            for &d in op.target_slice() {
                cur[d as usize] = cur[d as usize].add_val(&amt);
            }
        } else {
            let s0 = op.sources[0] as usize;
            let s1 = op.sources[1] as usize;
            let diff = cur[s0].sub_val(&cur[s1]);
            if let Some(h) = diff.sign_horizon(ctx, k_safe) {
                *valid_forever = false;
                *k_safe = k_safe.min_ref(&h).clone();
            }
            let d0 = diff.val_at_zero();
            let min_v = if d0.is_negative() || d0.is_zero() {
                cur[s0].clone()
            } else {
                cur[s1].clone()
            };
            cur[s0] = cur[s0].sub_val(&min_v);
            cur[s1] = cur[s1].sub_val(&min_v);
            for &d in op.target_slice() {
                cur[d as usize] = cur[d as usize].add_val(&min_v);
            }
        }
    }
    true
}

/// Exact affine-geometric symbolic expression `(r_coeff * r^k + k_coeff * k + const_coeff) / denom`.
#[derive(Clone, Debug, PartialEq, Eq)]
struct GeoExpr {
    r_coeff: SignedInt,
    k_coeff: SignedInt,
    const_coeff: SignedInt,
}

impl SymVal for GeoExpr {
    type Ctx = Nat;
    fn zero_like(&self) -> Self {
        Self::new(SignedInt::ZERO, SignedInt::ZERO, SignedInt::ZERO)
    }
    fn add_val(&self, rhs: &Self) -> Self {
        self.combine(rhs, true)
    }
    fn sub_val(&self, rhs: &Self) -> Self {
        self.combine(rhs, false)
    }
    fn val_at_zero(&self) -> SignedInt {
        self.r_coeff.add_ref(&self.const_coeff)
    }
    fn sign_horizon(&self, r: &Nat, cap: &Nat) -> Option<Nat> {
        self.same_sign_horizon(r, cap)
    }
}

impl GeoExpr {
    fn new(r_coeff: SignedInt, k_coeff: SignedInt, const_coeff: SignedInt) -> Self {
        Self {
            r_coeff,
            k_coeff,
            const_coeff,
        }
    }

    fn combine(&self, rhs: &Self, add: bool) -> Self {
        let op = |a: &SignedInt, b: &SignedInt| if add { a.add_ref(b) } else { a.sub_ref(b) };
        Self::new(
            op(&self.r_coeff, &rhs.r_coeff),
            op(&self.k_coeff, &rhs.k_coeff),
            op(&self.const_coeff, &rhs.const_coeff),
        )
    }

    fn shift_one(&self, r_s: &SignedInt) -> Self {
        Self::new(
            self.r_coeff.mul_ref(r_s),
            self.k_coeff.clone(),
            self.const_coeff.add_ref(&self.k_coeff),
        )
    }

    fn eval_scaled(&self, rk: &Nat, k: &Nat) -> SignedInt {
        let mut acc = self.const_coeff.clone();
        if !self.r_coeff.is_zero() {
            acc = acc.add_ref(&self.r_coeff.mul_ref(&SignedInt::from_nat(rk)));
        }
        if !self.k_coeff.is_zero() {
            acc = acc.add_ref(&self.k_coeff.mul_ref(&SignedInt::from_nat(k)));
        }
        acc
    }

    fn eval_sign_at(&self, r: &Nat, k: &Nat) -> i8 {
        if self.r_coeff.is_zero() {
            return sign_of(&self.eval_scaled(&Nat::ONE, k));
        }
        let max_bits = self
            .k_coeff
            .to_bigint()
            .bits()
            .max(self.const_coeff.to_bigint().bits())
            .max(64);
        if k.to_u64().is_none_or(|ku| ku >= 2 * max_bits + 16) {
            return sign_of(&self.r_coeff);
        }
        let Ok(rk) = r.pow_nat_budget(k, &BitBudget::unbounded()) else {
            return sign_of(&self.r_coeff);
        };
        sign_of(&self.eval_scaled(&rk, k))
    }

    fn same_sign_horizon(&self, r: &Nat, cap: &Nat) -> Option<Nat> {
        let v0 = self.val_at_zero();
        if self.r_coeff.is_zero() {
            return NewtonPoly {
                c: vec![v0, self.k_coeff.clone()],
            }
            .same_sign_horizon(cap);
        }

        let d_r = self
            .r_coeff
            .mul_ref(&SignedInt::from_nat(r).sub_ref(&SignedInt::ONE));
        let dr_pos = d_r.is_positive();
        let target_sign = sign_of(&v0);
        let check_mono = |mono_cap: &Nat| -> Option<Nat> {
            (target_sign != 0)
                .then(|| bisect_last_fn(mono_cap, |k| self.eval_sign_at(r, k) == target_sign))
                .or(Some(Nat::ZERO))
        };

        let same_side =
            (dr_pos && !self.k_coeff.is_negative()) || (!dr_pos && !self.k_coeff.is_positive());
        let d0 = d_r.add_ref(&self.k_coeff);
        if same_side || (dr_pos && !d0.is_negative()) || (!dr_pos && !d0.is_positive()) {
            if (dr_pos && target_sign > 0) || (!dr_pos && target_sign < 0) {
                return None;
            }
            return check_mono(cap);
        }
        if target_sign == 0 {
            return Some(Nat::ZERO);
        }
        let (mut pow_r, mut k_turn) = (Nat::ONE, Nat::ZERO);
        while &k_turn < cap {
            let next_pow = pow_r.mul_ref(r);
            let delta = d_r
                .mul_ref(&SignedInt::from_nat(&next_pow))
                .add_ref(&self.k_coeff);
            if (dr_pos && !delta.is_negative()) || (!dr_pos && !delta.is_positive()) {
                break;
            }
            pow_r = next_pow;
            k_turn = k_turn.add_u64(1);
        }
        let mono_cap = k_turn.add_u64(1).min_ref(cap).clone();
        if (dr_pos && target_sign < 0) || (!dr_pos && target_sign > 0) {
            return Some(mono_cap);
        }
        check_mono(&mono_cap)
    }
}

fn sign_of(v: &SignedInt) -> i8 {
    i8::from(v.is_positive()) - i8::from(v.is_negative())
}

fn exact_int_ratio_ge2(num: &SignedInt, den: &SignedInt) -> Option<Nat> {
    if den.is_zero() || num == den {
        return None;
    }
    let (n, d) = if den.is_positive() {
        (num.to_nat()?, den.to_nat()?)
    } else {
        (num.neg_ref().to_nat()?, den.neg_ref().to_nat()?)
    };
    let (q, rem) = n.div_rem(&d);
    (rem.is_zero() && q >= Nat::from_u64(2)).then_some(q)
}

fn fit_geo_affine(samples: &[Vec<Nat>], width: usize) -> Option<(Nat, SignedInt, Vec<GeoExpr>)> {
    let sl = &samples[samples.len() - 3..];
    let diff = |s: usize, v: usize| {
        SignedInt::from_nat(&sl[s + 1][v]).sub_ref(&SignedInt::from_nat(&sl[s][v]))
    };
    let r = (0..width).find_map(|v| exact_int_ratio_ge2(&diff(1, v), &diff(0, v)))?;
    let r_s = SignedInt::from_nat(&r);
    let denom = r_s.sub_ref(&SignedInt::ONE);
    let mut exprs = Vec::with_capacity(width);
    for (v, s0) in sl[0].iter().enumerate().take(width) {
        let y0 = SignedInt::from_nat(s0);
        let (d0, d1) = (diff(0, v), diff(1, v));
        let expr = if d0.is_zero() && d1.is_zero() {
            GeoExpr::new(SignedInt::ZERO, SignedInt::ZERO, y0.mul_ref(&denom))
        } else if d1 == d0 {
            GeoExpr::new(SignedInt::ZERO, d0.mul_ref(&denom), y0.mul_ref(&denom))
        } else if d1 == r_s.mul_ref(&d0) {
            GeoExpr::new(d0.clone(), SignedInt::ZERO, y0.mul_ref(&denom).sub_ref(&d0))
        } else {
            return None;
        };
        exprs.push(expr);
    }
    Some((r, denom, exprs))
}

fn resolve_jump_cycles<T: SymVal>(
    phases: &[Vec<T>],
    ctx: &T::Ctx,
    k_safe: &Nat,
    valid_forever: bool,
    m_cycles: u64,
    rem_cycles: &Nat,
    stop_variable: Option<usize>,
) -> Option<(Nat, bool)> {
    let valid_up_to = k_safe.add_u64(1);
    if valid_up_to <= Nat::from_u64(m_cycles) {
        return None;
    }
    let max_jump = valid_up_to
        .sub_u64_checked(m_cycles)
        .unwrap()
        .min_ref(rem_cycles)
        .clone();
    let Some(sv) = stop_variable else {
        return (!max_jump.is_zero()).then_some((max_jump, false));
    };
    let mut sv_never = valid_forever;
    let mut safe_stop_k = valid_up_to.clone();
    for (j, phase) in phases.iter().enumerate() {
        let limit = if j == 0 { &valid_up_to } else { k_safe };
        match phase[sv].sign_horizon(ctx, limit) {
            Some(hp) => {
                sv_never = false;
                safe_stop_k = safe_stop_k.min_ref(&hp.add_u64(1)).clone();
            }
            None if !phase[sv].val_at_zero().is_positive() => {
                sv_never = false;
                safe_stop_k = Nat::ZERO;
            }
            None => {}
        }
    }
    if safe_stop_k <= Nat::from_u64(m_cycles) {
        return None;
    }
    let actual = safe_stop_k
        .sub_u64_checked(m_cycles)
        .unwrap()
        .min_ref(&max_jump)
        .clone();
    (!actual.is_zero()).then_some((actual, sv_never))
}

fn try_jump_geo_affine(
    ctx: &DynCtx<'_>,
    samples: &[Vec<Nat>],
    cur_state: &mut DynCursor,
    proven_never: &mut bool,
) -> Result<bool, EvalError> {
    let Some((r, denom, exprs)) = fit_geo_affine(samples, ctx.width) else {
        return Ok(false);
    };
    let m = 2u64;
    let mut cur = exprs.clone();
    let mut k_safe = cur_state.rem.add_u64(m);
    let mut valid_forever = true;
    if !step_symbolic_pass(ctx.ops, &mut cur, &r, &mut k_safe, &mut valid_forever) {
        return Ok(false);
    }
    let r_s = SignedInt::from_nat(&r);
    if !exprs
        .iter()
        .zip(cur.iter())
        .all(|(b, a)| &b.shift_one(&r_s) == a)
    {
        return Ok(false);
    }
    let Some((actual_jump, sv_never)) = resolve_jump_cycles(
        core::slice::from_ref(&exprs),
        &r,
        &k_safe,
        valid_forever,
        m,
        &cur_state.rem,
        ctx.stop_variable,
    ) else {
        return Ok(false);
    };

    let has_geo_var = exprs.iter().any(|e| !e.r_coeff.is_zero());
    let bit_cap = ctx
        .budget
        .max_value_bits
        .unwrap_or(1 << 20)
        .saturating_add(128);
    let capped_jump = if has_geo_var {
        Nat::from_u64(bit_cap).min_ref(&actual_jump).clone()
    } else {
        actual_jump
    };
    let mut padded = *ctx.budget;
    padded.max_value_bits = padded.max_value_bits.map(|l| l.saturating_add(128));

    let eval_at = |jump: &Nat| -> Result<Vec<Nat>, EvalError> {
        let target_k = jump.add_u64(m);
        let rk = if has_geo_var {
            r.pow_nat_budget(&target_k, &padded)?
        } else {
            Nat::ONE
        };
        exprs
            .iter()
            .map(|e| {
                let nat = e
                    .eval_scaled(&rk, &target_k)
                    .div_floor(&denom)
                    .to_nat()
                    .ok_or_else(|| EvalError::InvalidInput("negative GeoExpr state".into()))?;
                ctx.budget.check_value_bits(nat.bit_len())?;
                Ok(nat)
            })
            .collect()
    };

    let (chosen_jump, next_state) = match eval_at(&capped_jump) {
        Ok(st) => (capped_jump, st),
        Err(EvalError::Budget(_)) => {
            let (mut lo, mut hi, mut best) = (Nat::ZERO, capped_jump, None);
            while lo.add_u64(1) < hi {
                let (mid, _) = lo.add_ref(&hi).div_rem_u64(2);
                match eval_at(&mid) {
                    Ok(st) => {
                        lo = mid;
                        best = Some(st);
                    }
                    Err(EvalError::Budget(_)) => hi = mid,
                    Err(e) => return Err(e),
                }
            }
            match best {
                Some(st) if !lo.is_zero() => (lo, st),
                _ => return Ok(false),
            }
        }
        Err(e) => return Err(e),
    };

    cur_state.state = next_state;
    cur_state.done = cur_state.done.add_ref(&chosen_jump);
    cur_state.rem = cur_state.rem.sub_checked(&chosen_jump).unwrap();
    if sv_never && cur_state.rem.is_zero() {
        *proven_never = true;
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::literal::eval_region_literal;
    use blind_ir::region_from_flat_ops;

    fn op(s: &[u32], g: &[u32], t: &[u32]) -> CompactOp {
        CompactOp::from_slices(s, g, t)
    }

    fn nats(xs: &[u64]) -> Vec<Nat> {
        xs.iter().copied().map(Nat::from_u64).collect()
    }

    fn run(
        ops: &[CompactOp],
        w: usize,
        init: &[Nat],
        t: u64,
        sv: Option<usize>,
        b: &BitBudget,
    ) -> Result<EvalResult, EvalError> {
        eval_l0_dynamic(ops, w, init, &Nat::from_u64(t), sv, b)
    }

    fn assert_lit(ops: &[CompactOp], w: usize, init: &[u64], t: u64, sv: Option<usize>) {
        let region = region_from_flat_ops(ops.to_vec(), w);
        let (init_nat, b) = (nats(init), BitBudget::default());
        let fast = run(ops, w, &init_nat, t, sv, &b).unwrap();
        let lit = eval_region_literal(&region, &init_nat, &Nat::from_u64(t), sv, &b).unwrap();
        assert_eq!(
            (fast.values, fast.steps, fast.terminated),
            (lit.values, lit.steps, lit.terminated)
        );
    }

    #[test]
    fn valid_forever_proves_stop_result_never() {
        let ops = [
            op(&[0, 1], &[], &[2, 3]),
            op(&[2], &[], &[0, 1]),
            op(&[3], &[], &[4]),
        ];
        let res = run(
            &ops,
            5,
            &nats(&[10, 3, 0, 0, 0]),
            1_000_000,
            Some(0),
            &BitBudget::default(),
        )
        .unwrap();
        assert_eq!(res.first_zero, StopResult::Never);
        assert!(!res.terminated);
        assert_eq!(res.values[4], Nat::from_u64(3_000_000));
    }

    #[test]
    fn period_2_flip_flop_quadratic_and_midcycle_stop() {
        let ops = [
            op(&[0], &[], &[2]),
            op(&[1], &[], &[0]),
            op(&[2], &[], &[1]),
            op(&[3, 0], &[], &[4]),
            op(&[4], &[], &[0]),
            op(&[6], &[], &[1, 7]),
            op(&[7], &[], &[6]),
        ];
        for t in [15u64, 16, 40] {
            assert_lit(&ops, 8, &[1, 10, 0, 200, 0, 0, 1, 0], t, None);
            assert_lit(&ops, 8, &[1, 10, 0, 200, 0, 0, 1, 0], t, Some(3));
        }
        let res = run(
            &ops,
            8,
            &nats(&[1, 2, 0, 500_000, 0, 0, 1, 0]),
            1_000_000,
            Some(3),
            &BitBudget::default(),
        )
        .unwrap();
        assert!(res.terminated && res.values[3].is_zero());
    }

    #[test]
    fn affine_geometric_doubling_matches_literal_and_budget() {
        let ops = [
            op(&[0, 1], &[], &[2]),
            op(&[2], &[], &[0, 3]),
            op(&[3], &[], &[1, 1]),
        ];
        assert_lit(&ops, 4, &[1000, 1, 0, 0], 15, Some(0));
        assert_lit(&ops, 4, &[1000, 1, 0, 0], 15, None);
        let big_v0 = Nat::from_u64(10)
            .pow_u64_budget(30, &BitBudget::default())
            .unwrap();
        let res = run(
            &ops,
            4,
            &[big_v0, Nat::ONE, Nat::ZERO, Nat::ZERO],
            50,
            Some(0),
            &BitBudget::default(),
        )
        .unwrap();
        assert_eq!(res.first_zero, StopResult::UpTo(Nat::from_u64(50)));
        assert_eq!(res.values[1], Nat::from_u64(1u64 << 50));
        let tiny = BitBudget {
            max_value_bits: Some(64),
            ..BitBudget::default()
        };
        assert!(matches!(
            run(&ops, 4, &nats(&[1u64 << 60, 1, 0, 0]), 500, None, &tiny),
            Err(EvalError::Budget(_))
        ));
    }
}
