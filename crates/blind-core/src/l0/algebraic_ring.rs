//! Exact zero-float quadratic algebraic ring `Z[z] / (z^2 - p*z + q)`.
//!
//! Budgeted binary powering `(a + b*z)^T mod (z^2 - p*z + q)`, non-monic scaled
//! recurrences `d * a_{n+2} = p * a_{n+1} - q * a_n`, exact integer threshold /
//! `first_zero_until` solving (zero floats, zero heuristic `Never`), and
//! saturating degree-2 FIR ladders.

use blind_bigint::{BitBudget, Nat, SignedInt};

use crate::l0::positive_fir::{ceil_div_nat, SatScalar};
use crate::types::{EvalError, StopResult};

type Res<T> = Result<T, EvalError>;
type Si = SignedInt;

/// Exact absolute value of a `SignedInt` as `Nat`.
#[inline]
#[must_use]
pub fn signed_abs_nat(x: &SignedInt) -> Nat {
    if x.is_negative() {
        x.neg_ref().to_nat().unwrap()
    } else {
        x.to_nat().unwrap()
    }
}

/// Exact bit length of `|x|`.
#[inline]
#[must_use]
pub fn signed_bit_len(x: &SignedInt) -> u64 {
    match x {
        SignedInt::Small(v) => 128u64.saturating_sub(v.unsigned_abs().leading_zeros() as u64),
        SignedInt::Big(_) => signed_abs_nat(x).bit_len(),
    }
}

#[inline]
fn check_si(x: &SignedInt, bgt: &BitBudget) -> Result<SignedInt, EvalError> {
    bgt.check_value_bits(signed_bit_len(x))?;
    Ok(x.clone())
}

#[inline]
fn mul_si(x: &SignedInt, y: &SignedInt, bgt: &BitBudget) -> Result<SignedInt, EvalError> {
    if x.is_zero() || y.is_zero() {
        return Ok(SignedInt::ZERO);
    }
    let est = signed_bit_len(x).saturating_add(signed_bit_len(y));
    bgt.check_value_bits(est.saturating_sub(1))?;
    let p = x.mul_ref(y);
    bgt.check_value_bits(signed_bit_len(&p))?;
    Ok(p)
}

#[inline]
fn add_si(x: &SignedInt, y: &SignedInt, bgt: &BitBudget) -> Result<SignedInt, EvalError> {
    let s = x.add_ref(y);
    bgt.check_value_bits(signed_bit_len(&s))?;
    Ok(s)
}

#[inline]
fn sub_si(x: &SignedInt, y: &SignedInt, bgt: &BitBudget) -> Result<SignedInt, EvalError> {
    let d = x.sub_ref(y);
    bgt.check_value_bits(signed_bit_len(&d))?;
    Ok(d)
}

/// Exact division of `SignedInt` by positive `Nat`, returning `None` if remainder != 0.
#[must_use]
pub fn div_exact_si_by_nat(x: &SignedInt, d: &Nat) -> Option<SignedInt> {
    if d.is_zero() {
        return None;
    }
    let (q, r) = signed_abs_nat(x).div_rem(d);
    if !r.is_zero() {
        return None;
    }
    let s = SignedInt::from_nat(&q);
    Some(if x.is_negative() { s.neg_ref() } else { s })
}

/// Exact sign of `u + v * sqrt(d)` for `d > 0`, using zero floats.
#[must_use]
pub fn sign_u_plus_v_sqrt_d(u: &SignedInt, v: &SignedInt, d: &Nat) -> i8 {
    match (u.is_negative(), v.is_negative(), u.is_zero() && v.is_zero()) {
        (_, _, true) => 0,
        (false, false, false) => 1,
        (true, true, false) => -1,
        _ if !u.is_positive() && !v.is_positive() => -1,
        _ => {
            let (um, vm) = (signed_abs_nat(u), signed_abs_nat(v));
            let (u2, v2d) = (um.mul_ref(&um), vm.mul_ref(&vm).mul_ref(d));
            (if u.is_positive() {
                u2.cmp(&v2d)
            } else {
                v2d.cmp(&u2)
            }) as i8
        }
    }
}

/// Element `a + b * z` in `Z[z] / (z^2 - p*z + q)`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QuadElem {
    pub a: SignedInt,
    pub b: SignedInt,
}

impl QuadElem {
    pub const ZERO: Self = Self::new(SignedInt::ZERO, SignedInt::ZERO);
    pub const ONE: Self = Self::new(SignedInt::ONE, SignedInt::ZERO);
    pub const Z: Self = Self::new(SignedInt::ZERO, SignedInt::ONE);

    #[inline]
    #[must_use]
    pub const fn new(a: SignedInt, b: SignedInt) -> Self {
        Self { a, b }
    }

    #[inline]
    #[must_use]
    pub const fn from_i64(a: i64, b: i64) -> Self {
        Self::new(SignedInt::from_i64(a), SignedInt::from_i64(b))
    }

    #[inline]
    pub fn check_budget(&self, bgt: &BitBudget) -> Result<(), EvalError> {
        bgt.check_value_bits(signed_bit_len(&self.a))?;
        bgt.check_value_bits(signed_bit_len(&self.b))?;
        Ok(())
    }
}

/// Exact quotient ring `Z[z] / (z^2 - p*z + q)` where `z^2 = p*z - q`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct QuadRing {
    pub p: SignedInt,
    pub q: SignedInt,
}

impl QuadRing {
    #[inline]
    #[must_use]
    pub const fn new(p: SignedInt, q: SignedInt) -> Self {
        Self { p, q }
    }

    #[inline]
    #[must_use]
    pub const fn from_i64(p: i64, q: i64) -> Self {
        Self::new(SignedInt::from_i64(p), SignedInt::from_i64(q))
    }

    /// Discriminant `Delta = p^2 - 4*q`.
    #[must_use]
    pub fn discriminant(&self) -> SignedInt {
        let p2 = self.p.mul_ref(&self.p);
        p2.sub_ref(&SignedInt::from_i64(4).mul_ref(&self.q))
    }

    pub fn add_budget(&self, x: &QuadElem, y: &QuadElem, b: &BitBudget) -> Res<QuadElem> {
        Ok(QuadElem::new(
            add_si(&x.a, &y.a, b)?,
            add_si(&x.b, &y.b, b)?,
        ))
    }

    pub fn sub_budget(&self, x: &QuadElem, y: &QuadElem, b: &BitBudget) -> Res<QuadElem> {
        Ok(QuadElem::new(
            sub_si(&x.a, &y.a, b)?,
            sub_si(&x.b, &y.b, b)?,
        ))
    }

    /// Exact product `(a1 + b1*z) * (a2 + b2*z) mod (z^2 - p*z + q)`.
    pub fn mul_budget(&self, x: &QuadElem, y: &QuadElem, b: &BitBudget) -> Res<QuadElem> {
        let (a1a2, b1b2) = (mul_si(&x.a, &y.a, b)?, mul_si(&x.b, &y.b, b)?);
        let a = sub_si(&a1a2, &mul_si(&self.q, &b1b2, b)?, b)?;
        let ab = add_si(&mul_si(&x.a, &y.b, b)?, &mul_si(&x.b, &y.a, b)?, b)?;
        Ok(QuadElem::new(
            a,
            add_si(&ab, &mul_si(&self.p, &b1b2, b)?, b)?,
        ))
    }

    /// Exact square `(a + b*z)^2 mod (z^2 - p*z + q)`.
    pub fn square_budget(&self, x: &QuadElem, b: &BitBudget) -> Res<QuadElem> {
        let (a2, b2) = (mul_si(&x.a, &x.a, b)?, mul_si(&x.b, &x.b, b)?);
        let a = sub_si(&a2, &mul_si(&self.q, &b2, b)?, b)?;
        let rhs = add_si(&add_si(&x.a, &x.a, b)?, &mul_si(&self.p, &x.b, b)?, b)?;
        Ok(QuadElem::new(a, mul_si(&x.b, &rhs, b)?))
    }

    /// Exact binary powering `(a + b*z)^exp mod (z^2 - p*z + q)` under `BitBudget`.
    pub fn pow_budget(&self, base: &QuadElem, exp: &Nat, b: &BitBudget) -> Res<QuadElem> {
        if exp.is_zero() {
            QuadElem::ONE.check_budget(b)?;
            return Ok(QuadElem::ONE);
        }
        base.check_budget(b)?;
        let (bytes, bits) = (exp.to_le_bytes(), exp.bit_len());
        let (mut acc, mut cur) = (QuadElem::ONE, base.clone());
        for bi in 0..bits {
            if ((bytes[(bi / 8) as usize] >> (bi % 8)) & 1) == 1 {
                acc = self.mul_budget(&acc, &cur, b)?;
            }
            if bi + 1 < bits {
                cur = self.square_budget(&cur, b)?;
            }
        }
        Ok(acc)
    }

    /// Exact `z^n mod (z^2 - p*z + q)` under `BitBudget`.
    #[inline]
    pub fn pow_z_budget(&self, n: &Nat, b: &BitBudget) -> Res<QuadElem> {
        self.pow_budget(&QuadElem::Z, n, b)
    }

    /// Exact pair `(z^count, sum_{k=0}^{count-1} z^k) mod (z^2 - p*z + q)`.
    pub fn pow_z_and_sum_budget(&self, count: &Nat, b: &BitBudget) -> Res<(QuadElem, QuadElem)> {
        if count.is_zero() {
            QuadElem::ONE.check_budget(b)?;
            return Ok((QuadElem::ONE, QuadElem::ZERO));
        }
        let (bytes, bits) = (count.to_le_bytes(), count.bit_len());
        let (mut p_acc, mut s_acc) = (QuadElem::ONE, QuadElem::ZERO);
        let (mut q_cur, mut t_cur) = (QuadElem::Z, QuadElem::ONE);
        for bi in 0..bits {
            if ((bytes[(bi / 8) as usize] >> (bi % 8)) & 1) == 1 {
                let pt = self.mul_budget(&p_acc, &t_cur, b)?;
                s_acc = self.add_budget(&s_acc, &pt, b)?;
                p_acc = self.mul_budget(&p_acc, &q_cur, b)?;
            }
            if bi + 1 < bits {
                let qt = self.mul_budget(&q_cur, &t_cur, b)?;
                t_cur = self.add_budget(&t_cur, &qt, b)?;
                q_cur = self.square_budget(&q_cur, b)?;
            }
        }
        Ok((p_acc, s_acc))
    }

    /// Exact `n`-th term of `a_{k+2} = p*a_{k+1} - q*a_k` with seeds `(a0, a1)`.
    pub fn eval_recurrence(&self, a0: &Si, a1: &Si, n: &Nat, b: &BitBudget) -> Res<Si> {
        if n.is_zero() {
            return check_si(a0, b);
        }
        if n.is_one() {
            return check_si(a1, b);
        }
        let zn = self.pow_z_budget(n, b)?;
        add_si(&mul_si(&zn.a, a0, b)?, &mul_si(&zn.b, a1, b)?, b)
    }

    /// Exact cumulative sum `sum_{k=0}^{count-1} a_k` for `a_{k+2} = p*a_{k+1} - q*a_k`.
    pub fn eval_sum(&self, a0: &Si, a1: &Si, count: &Nat, b: &BitBudget) -> Res<Si> {
        if count.is_zero() {
            return Ok(Si::ZERO);
        }
        let (_, sn) = self.pow_z_and_sum_budget(count, b)?;
        add_si(&mul_si(&sn.a, a0, b)?, &mul_si(&sn.b, a1, b)?, b)
    }

    /// Exact sign of dominant-root coefficient `alpha` when `p > 0` and `Delta > 0`.
    #[must_use]
    pub fn dominant_coeff_sign(&self, a0: &SignedInt, a1: &SignedInt) -> Option<i8> {
        if !self.p.is_positive() {
            return None;
        }
        let d_nat = self.discriminant().to_nat().filter(|d| !d.is_zero())?;
        let u = a1.add_ref(a1).sub_ref(&self.p.mul_ref(a0));
        Some(sign_u_plus_v_sqrt_d(&u, a0, &d_nat))
    }

    /// True iff `Delta > 0`, `p > 0`, and dominant root `r1 > 1`.
    #[must_use]
    pub fn has_dominant_root_gt_one(&self) -> bool {
        let f1 = SignedInt::ONE.sub_ref(&self.p).add_ref(&self.q);
        self.p.is_positive()
            && self.discriminant().is_positive()
            && (f1.is_negative() || self.p > SignedInt::from_i64(2))
    }

    /// Exact smallest `n` (`<= limit` if given) with `a_n >= threshold`, using zero floats.
    pub fn first_ge(
        &self,
        a0: &SignedInt,
        a1: &SignedInt,
        tau: &SignedInt,
        limit: Option<&Nat>,
        b: &BitBudget,
    ) -> Result<Option<Nat>, EvalError> {
        if a0 >= tau {
            return Ok(Some(Nat::ZERO));
        }
        if limit.is_some_and(Nat::is_zero) {
            return Ok(None);
        }
        if a1 >= tau {
            return Ok(Some(Nat::ONE));
        }
        if self.p == SignedInt::from_i64(2) && self.q == SignedInt::ONE {
            let diff = a1.sub_ref(a0);
            if !diff.is_positive() {
                return Ok(None);
            }
            let need = tau.sub_ref(a0).to_nat().unwrap();
            let k = ceil_div_nat(&need, &diff.to_nat().unwrap());
            return Ok(limit.is_none_or(|l| &k <= l).then_some(k));
        }
        let pos_fir = self.p >= SignedInt::ONE
            && !self.q.is_positive()
            && !a0.is_negative()
            && !a1.is_negative();
        if pos_fir {
            let grows = if self.q.is_zero() {
                self.p > SignedInt::ONE && a1.is_positive()
            } else {
                a0.is_positive() || a1.is_positive()
            };
            return if grows {
                self.bisect_ge(a0, a1, tau, limit, b)
            } else {
                Ok(None)
            };
        }
        if self.q.is_positive()
            && self.has_dominant_root_gt_one()
            && self.dominant_coeff_sign(a0, a1) == Some(1)
        {
            return self.bisect_ge(a0, a1, tau, limit, b);
        }
        if let Some(lim) = limit.and_then(Nat::to_usize).filter(|&l| l <= 256) {
            let (mut x0, mut x1) = (a0.clone(), a1.clone());
            for n in 2..=lim {
                let x2 = sub_si(&mul_si(&self.p, &x1, b)?, &mul_si(&self.q, &x0, b)?, b)?;
                if &x2 >= tau {
                    return Ok(Some(Nat::from_u64(n as u64)));
                }
                (x0, x1) = (x1, x2);
            }
        }
        Ok(None)
    }

    fn bisect_ge(
        &self,
        a0: &SignedInt,
        a1: &SignedInt,
        tau: &SignedInt,
        limit: Option<&Nat>,
        b: &BitBudget,
    ) -> Result<Option<Nat>, EvalError> {
        let clamp = |x: Nat| limit.map_or(x.clone(), |l| x.min_ref(l).clone());
        let (mut lo, mut hi) = (Nat::ONE, clamp(Nat::from_u64(2)));
        while &self.eval_recurrence(a0, a1, &hi, b)? < tau {
            if limit.is_some_and(|l| &hi >= l) {
                return Ok(None);
            }
            (lo, hi) = (hi.add_u64(1), clamp(hi.mul_ref(&Nat::from_u64(2))));
        }
        while lo < hi {
            let mid = lo.add_ref(&hi).div_rem_u64(2).0;
            if &self.eval_recurrence(a0, a1, &mid, b)? >= tau {
                hi = mid;
            } else {
                lo = mid.add_u64(1);
            }
        }
        Ok(Some(lo))
    }

    /// Exact `first_zero_until` (`a_n <= 0`) on `0..=limit` (zero heuristic `Never`).
    pub fn first_le_zero(
        &self,
        a0: &SignedInt,
        a1: &SignedInt,
        limit: &Nat,
        b: &BitBudget,
    ) -> Result<StopResult, EvalError> {
        self.first_zero_core(a0, a1, limit, true, b)
    }

    /// Exact `first_zero_until` (`a_n == 0`) on `0..=limit` (zero heuristic `Never`).
    pub fn first_eq_zero(
        &self,
        a0: &SignedInt,
        a1: &SignedInt,
        limit: &Nat,
        b: &BitBudget,
    ) -> Result<StopResult, EvalError> {
        self.first_zero_core(a0, a1, limit, false, b)
    }

    fn first_zero_core(
        &self,
        a0: &SignedInt,
        a1: &SignedInt,
        limit: &Nat,
        le_zero: bool,
        b: &BitBudget,
    ) -> Result<StopResult, EvalError> {
        let hit = |v: &SignedInt| {
            if le_zero {
                !v.is_positive()
            } else {
                v.is_zero()
            }
        };
        let at_k = |k: u64| {
            let kn = Nat::from_u64(k);
            if limit >= &kn {
                StopResult::Found(kn)
            } else {
                StopResult::UpTo(limit.clone())
            }
        };
        if hit(a0) {
            return Ok(StopResult::Found(Nat::ZERO));
        }
        if self.q.is_zero() {
            return Ok(if hit(a1) {
                at_k(1)
            } else if self.p.is_zero() || (le_zero && self.p.is_negative()) {
                at_k(2)
            } else {
                StopResult::Never
            });
        }
        if self.discriminant().is_zero() {
            let r = self.p.div_exact(2).unwrap();
            if r.is_zero() {
                return Ok(if hit(a1) { at_k(1) } else { at_k(2) });
            }
            if r.is_positive() {
                let d = a1.sub_ref(&r.mul_ref(a0));
                if !d.is_negative() {
                    return Ok(StopResult::Never);
                }
                let num = r.mul_ref(a0).to_nat().unwrap();
                let den = d.neg_ref().to_nat().unwrap();
                let (k, exact) = if le_zero {
                    (ceil_div_nat(&num, &den), true)
                } else {
                    let (q, rem) = num.div_rem(&den);
                    (q, rem.is_zero())
                };
                return Ok(if !exact {
                    StopResult::Never
                } else if &k <= limit {
                    StopResult::Found(k)
                } else {
                    StopResult::UpTo(limit.clone())
                });
            }
        }
        if let Some(sgn) = self.dominant_coeff_sign(a0, a1) {
            if sgn > 0 {
                return if a1.is_positive() {
                    Ok(StopResult::Never)
                } else if hit(a1) {
                    Ok(at_k(1))
                } else {
                    self.search_parity(a0, a1, 1, limit, false, true, b)
                };
            }
            if sgn == 0 {
                return Ok(if hit(a1) { at_k(1) } else { StopResult::Never });
            }
            let ev = self.search_parity(a0, a1, 0, limit, le_zero, false, b)?;
            let od = if hit(a1) {
                at_k(1)
            } else if !a1.is_positive() {
                StopResult::Never
            } else {
                self.search_parity(a0, a1, 1, limit, le_zero, false, b)?
            };
            return Ok(match (ev, od) {
                (StopResult::Found(x), StopResult::Found(y)) => StopResult::Found(x.min(y)),
                (StopResult::Found(x), _) | (_, StopResult::Found(x)) => StopResult::Found(x),
                (StopResult::Never, StopResult::Never) => StopResult::Never,
                _ => StopResult::UpTo(limit.clone()),
            });
        }
        let cap = limit.to_usize().unwrap_or(256).min(256);
        let (mut x0, mut x1) = (a0.clone(), a1.clone());
        if cap >= 1 && hit(&x1) {
            return Ok(StopResult::Found(Nat::ONE));
        }
        for n in 2..=cap {
            let x2 = sub_si(&mul_si(&self.p, &x1, b)?, &mul_si(&self.q, &x0, b)?, b)?;
            if hit(&x2) {
                return Ok(StopResult::Found(Nat::from_u64(n as u64)));
            }
            (x0, x1) = (x1, x2);
        }
        Ok(StopResult::UpTo(Nat::from_u64(cap as u64)))
    }

    #[allow(clippy::too_many_arguments)]
    fn search_parity(
        &self,
        a0: &SignedInt,
        a1: &SignedInt,
        parity: u64,
        limit: &Nat,
        le_zero: bool,
        rising: bool,
        b: &BitBudget,
    ) -> Result<StopResult, EvalError> {
        let Some(lim_s) = limit.sub_u64_checked(parity) else {
            return Ok(StopResult::UpTo(limit.clone()));
        };
        let max_m = lim_s.div_rem_u64(2).0;
        if max_m.is_zero() {
            return Ok(StopResult::UpTo(limit.clone()));
        }
        let crossed = |v: &SignedInt| {
            if rising {
                !v.is_negative()
            } else {
                !v.is_positive()
            }
        };
        let eval_m = |m: &Nat| {
            let n = m.mul_ref(&Nat::from_u64(2)).add_u64(parity);
            self.eval_recurrence(a0, a1, &n, b)
        };
        let (mut lo, mut hi) = (Nat::ONE, Nat::ONE);
        while !crossed(&eval_m(&hi)?) {
            if hi >= max_m {
                return Ok(StopResult::UpTo(limit.clone()));
            }
            lo = hi.add_u64(1);
            hi = hi.mul_ref(&Nat::from_u64(2)).min(max_m.clone());
        }
        while lo < hi {
            let mid = lo.add_ref(&hi).div_rem_u64(2).0;
            if crossed(&eval_m(&mid)?) {
                hi = mid;
            } else {
                lo = mid.add_u64(1);
            }
        }
        let n = lo.mul_ref(&Nat::from_u64(2)).add_u64(parity);
        Ok(if le_zero || eval_m(&lo)?.is_zero() {
            StopResult::Found(n)
        } else {
            StopResult::Never
        })
    }
}

/// Non-monic scaled degree-2 recurrence `d * a_{n+2} = p * a_{n+1} - q * a_n` (`d >= 1`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ScaledQuadRecurrence {
    pub d: Nat,
    pub p: SignedInt,
    pub q: SignedInt,
    pub a0: SignedInt,
    pub a1: SignedInt,
}

impl ScaledQuadRecurrence {
    #[must_use]
    pub const fn new(d: Nat, p: SignedInt, q: SignedInt, a0: SignedInt, a1: SignedInt) -> Self {
        Self { d, p, q, a0, a1 }
    }

    #[must_use]
    pub fn lifted_ring(&self) -> QuadRing {
        let dq = SignedInt::from_nat(&self.d).mul_ref(&self.q);
        QuadRing::new(self.p.clone(), dq)
    }

    /// Exact rational `(num, den) = (b_n, d^n)` such that `a_n = num / den`.
    pub fn eval_rational(&self, n: &Nat, b: &BitBudget) -> Result<(SignedInt, Nat), EvalError> {
        if self.d.is_zero() {
            return Err(EvalError::InvalidInput("denominator d must be >= 1".into()));
        }
        let b1 = mul_si(&SignedInt::from_nat(&self.d), &self.a1, b)?;
        let num = self.lifted_ring().eval_recurrence(&self.a0, &b1, n, b)?;
        Ok((num, self.d.pow_nat_budget(n, b)?))
    }

    /// Exact integer value `a_n` iff `d^n` divides `b_n`, else `Ok(None)`.
    pub fn eval_exact_int(&self, n: &Nat, b: &BitBudget) -> Result<Option<SignedInt>, EvalError> {
        let (num, den) = self.eval_rational(n, b)?;
        Ok(div_exact_si_by_nat(&num, &den))
    }
}

fn qmul<T: SatScalar>(x: &[T; 2], y: &[T; 2], a1: &T, a2: &T, cap: &T) -> [T; 2] {
    let (c0, c2) = (x[0].mul_cap(&y[0], cap), x[1].mul_cap(&y[1], cap));
    let c1 = x[0]
        .mul_cap(&y[1], cap)
        .add_cap(&x[1].mul_cap(&y[0], cap), cap);
    [
        c0.add_cap(&c2.mul_cap(a2, cap), cap),
        c1.add_cap(&c2.mul_cap(a1, cap), cap),
    ]
}

fn deg2_sum_impl<T: SatScalar>(a1: &Nat, a2: &Nat, s0: &Nat, s1: &Nat, n: &Nat, cap: &T) -> Nat {
    let (a1, a2) = (T::from_nat_cap(a1, cap), T::from_nat_cap(a2, cap));
    let (s0, s1) = (T::from_nat_cap(s0, cap), T::from_nat_cap(s1, cap));
    let one = T::from_u64_cap(1, cap);
    let (mut p, mut s) = ([one.clone(), T::ZERO], [T::ZERO, T::ZERO]);
    let (mut q, mut t) = ([T::ZERO, one.clone()], [one, T::ZERO]);
    let (bytes, bits) = (n.to_le_bytes(), n.bit_len());
    for bi in 0..bits {
        if ((bytes[(bi / 8) as usize] >> (bi % 8)) & 1) == 1 {
            let pt = qmul(&p, &t, &a1, &a2, cap);
            (s, p) = (
                [s[0].add_cap(&pt[0], cap), s[1].add_cap(&pt[1], cap)],
                qmul(&p, &q, &a1, &a2, cap),
            );
        }
        if bi + 1 < bits {
            let qt = qmul(&q, &t, &a1, &a2, cap);
            (t, q) = (
                [t[0].add_cap(&qt[0], cap), t[1].add_cap(&qt[1], cap)],
                qmul(&q, &q, &a1, &a2, cap),
            );
        }
    }
    s[0].mul_cap(&s0, cap)
        .add_cap(&s[1].mul_cap(&s1, cap), cap)
        .to_nat()
}

fn deg2_first_sum_impl<T: SatScalar>(
    a1: &Nat,
    a2: &Nat,
    s0: &Nat,
    s1: &Nat,
    fuel: &T,
    limit: Option<&Nat>,
) -> Option<Nat> {
    let (a1, a2) = (T::from_nat_cap(a1, fuel), T::from_nat_cap(a2, fuel));
    let (s0, s1) = (T::from_nat_cap(s0, fuel), T::from_nat_cap(s1, fuel));
    let dot = |v: &[T; 2]| {
        v[0].mul_cap(&s0, fuel)
            .add_cap(&v[1].mul_cap(&s1, fuel), fuel)
    };
    let one = T::from_u64_cap(1, fuel);
    let within = |n: &Nat| limit.is_none_or(|l| n <= l);
    let mut ladder = vec![([T::ZERO, one.clone()], [one.clone(), T::ZERO])];
    let mut spans = vec![Nat::ONE];
    while dot(&ladder.last().unwrap().1) < *fuel && limit.is_none_or(|l| spans.last().unwrap() < l)
    {
        let (q, t) = ladder.last().unwrap();
        let qt = qmul(q, t, &a1, &a2, fuel);
        ladder.push((
            qmul(q, q, &a1, &a2, fuel),
            [t[0].add_cap(&qt[0], fuel), t[1].add_cap(&qt[1], fuel)],
        ));
        spans.push(spans.last().unwrap().mul_ref(&Nat::from_u64(2)));
    }
    if dot(&ladder.last().unwrap().1) < *fuel {
        return None;
    }
    let (mut cur_p, mut cur_s, mut acc) = ([one, T::ZERO], [T::ZERO, T::ZERO], Nat::ZERO);
    for i in (0..ladder.len()).rev() {
        let cand_n = acc.add_ref(&spans[i]);
        if !within(&cand_n) {
            continue;
        }
        let (ref qi, ref ti) = ladder[i];
        let pt = qmul(&cur_p, ti, &a1, &a2, fuel);
        let cand_s = [
            cur_s[0].add_cap(&pt[0], fuel),
            cur_s[1].add_cap(&pt[1], fuel),
        ];
        if dot(&cand_s) < *fuel {
            (acc, cur_s, cur_p) = (cand_n, cand_s, qmul(&cur_p, qi, &a1, &a2, fuel));
        }
    }
    let ans = acc.add_u64(1);
    within(&ans).then_some(ans)
}

/// Exact capped cumulative sum `min(cap, sum_{t=0}^{count-1} y_t)` for positive degree-2 FIR.
#[must_use]
pub fn positive_deg2_sum_capped(
    a1: &Nat,
    a2: &Nat,
    s0: &Nat,
    s1: &Nat,
    count: &Nat,
    cap: &Nat,
) -> Nat {
    if count.is_zero() || cap.is_zero() {
        return Nat::ZERO;
    }
    cap.to_u64().map_or_else(
        || deg2_sum_impl(a1, a2, s0, s1, count, cap),
        |cu| deg2_sum_impl(a1, a2, s0, s1, count, &cu),
    )
}

/// Exact single-pass ladder descent for smallest `k >= 1` (`<= limit`) with `sum y_t >= fuel`.
#[must_use]
pub fn positive_deg2_first_sum_ge(
    a1: &Nat,
    a2: &Nat,
    s0: &Nat,
    s1: &Nat,
    fuel: &Nat,
    limit: Option<&Nat>,
) -> Option<Nat> {
    if fuel.is_zero() || limit.is_some_and(Nat::is_zero) || (s0.is_zero() && s1.is_zero()) {
        return None;
    }
    if s0 >= fuel {
        return Some(Nat::ONE);
    }
    if limit.is_some_and(Nat::is_one)
        || (a2.is_zero() && (a1.is_zero() || s1.is_zero()) && &s0.add_ref(s1) < fuel)
    {
        return None;
    }
    if &s0.add_ref(s1) >= fuel {
        return Some(Nat::from_u64(2));
    }
    fuel.to_u64().map_or_else(
        || deg2_first_sum_impl(a1, a2, s0, s1, fuel, limit),
        |fu| deg2_first_sum_impl(a1, a2, s0, s1, &fu, limit),
    )
}
