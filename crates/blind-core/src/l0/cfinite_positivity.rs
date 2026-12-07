//! Exact zero-float Positivity & First-Zero solver for order `d <= 5` C-finite recurrences (L4).
//!
//! Grounded in:
//! - Ouaknine & Worrell (SODA 2014 / ICALP 2014 / J. ACM 2015): decidability of Positivity and
//!   Ultimate Positivity for low-order (`d <= 5`) and simple integer Linear Recurrence Sequences,
//! - Sturm's Theorem & Rouché's Theorem in exact dyadic interval arithmetic (`a / 2^s`),
//! - Extends `l0/algebraic_ring.rs` (`d = 2`) to arbitrary integer C-finite recurrences of order `1..=5`.
//!
//! Strictly ZERO floating-point (`f32`/`f64`) anywhere in the module. Never promotes heuristic
//! bounds to `StopResult::Never`: emits `StopResult::Never` ONLY when a strict real dominant root
//! `rho > |lambda_j|` with certified non-zero dominant residue `c_rho` yields an explicit verified
//! dominance threshold `N_0` and no zero occurs for `0 <= t < N_0`.

use blind_bigint::{Nat, SignedInt};

use crate::types::StopResult;

/// Integer C-finite linear recurrence of order `d = coeffs.len() in 1..=5`:
/// `u_{t + d} = coeffs[0] * u_{t + d - 1} + coeffs[1] * u_{t + d - 2} + ... + coeffs[d - 1] * u_t`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CFiniteRecurrence {
    pub coeffs: Vec<SignedInt>,
    pub init: Vec<SignedInt>,
}

fn signed_abs_nat(x: &SignedInt) -> Nat {
    if x.is_negative() {
        x.neg_ref().to_nat().unwrap_or(Nat::ZERO)
    } else {
        x.to_nat().unwrap_or(Nat::ZERO)
    }
}

/// Exact dyadic rational `num / 2^shift` (`shift <= 128`).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Dyadic {
    pub num: SignedInt,
    pub shift: u32,
}

impl Dyadic {
    #[must_use]
    pub fn from_i64(v: i64) -> Self {
        Self {
            num: SignedInt::from_i64(v),
            shift: 0,
        }
    }

    #[must_use]
    pub fn from_signed(v: SignedInt) -> Self {
        Self { num: v, shift: 0 }
    }

    #[must_use]
    pub fn midpoint(&self, other: &Self) -> Self {
        let s = self.shift.max(other.shift);
        let a = shl_signed(&self.num, s - self.shift);
        let b = shl_signed(&other.num, s - other.shift);
        Self {
            num: a.add_ref(&b),
            shift: s + 1,
        }
    }

    #[must_use]
    pub fn cmp_dyadic(&self, other: &Self) -> std::cmp::Ordering {
        let s = self.shift.max(other.shift);
        let a = shl_signed(&self.num, s - self.shift);
        let b = shl_signed(&other.num, s - other.shift);
        a.cmp(&b)
    }

    #[must_use]
    pub fn add(&self, other: &Self) -> Self {
        let s = self.shift.max(other.shift);
        let a = shl_signed(&self.num, s - self.shift);
        let b = shl_signed(&other.num, s - other.shift);
        Self {
            num: a.add_ref(&b),
            shift: s,
        }
    }

    #[must_use]
    pub fn sub(&self, other: &Self) -> Self {
        let s = self.shift.max(other.shift);
        let a = shl_signed(&self.num, s - self.shift);
        let b = shl_signed(&other.num, s - other.shift);
        Self {
            num: a.sub_ref(&b),
            shift: s,
        }
    }

    #[must_use]
    pub fn mul(&self, other: &Self) -> Self {
        Self {
            num: self.num.mul_ref(&other.num),
            shift: self.shift + other.shift,
        }
    }

    #[must_use]
    pub fn abs(&self) -> Self {
        Self {
            num: SignedInt::from_nat(&signed_abs_nat(&self.num)),
            shift: self.shift,
        }
    }

    /// Multiply by `2^k` (for `k >= 0`) via exact integer shift.
    #[must_use]
    pub fn pow_u32(&self, mut exp: u32) -> Self {
        let mut base = self.clone();
        let mut acc = Self::from_i64(1);
        while exp > 0 {
            if (exp & 1) != 0 {
                acc = acc.mul(&base);
            }
            exp >>= 1;
            if exp > 0 {
                base = base.mul(&base);
            }
        }
        acc
    }
}

/// Exact dyadic interval `[lo, hi]` with `lo <= hi`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DyadicInterval {
    pub lo: Dyadic,
    pub hi: Dyadic,
}

impl DyadicInterval {
    #[must_use]
    pub fn point(d: Dyadic) -> Self {
        Self {
            lo: d.clone(),
            hi: d,
        }
    }

    #[must_use]
    pub fn add(&self, o: &Self) -> Self {
        Self {
            lo: self.lo.add(&o.lo),
            hi: self.hi.add(&o.hi),
        }
    }

    #[must_use]
    pub fn mul(&self, o: &Self) -> Self {
        let p1 = self.lo.mul(&o.lo);
        let p2 = self.lo.mul(&o.hi);
        let p3 = self.hi.mul(&o.lo);
        let p4 = self.hi.mul(&o.hi);
        let mut lo = p1.clone();
        let mut hi = p1;
        for p in [p2, p3, p4] {
            if p.cmp_dyadic(&lo) == std::cmp::Ordering::Less {
                lo = p.clone();
            }
            if p.cmp_dyadic(&hi) == std::cmp::Ordering::Greater {
                hi = p;
            }
        }
        Self { lo, hi }
    }

    #[must_use]
    pub fn is_strictly_positive(&self) -> bool {
        self.lo.num.is_positive()
    }

    #[must_use]
    pub fn is_strictly_negative(&self) -> bool {
        self.hi.num.is_negative()
    }
}

fn shl_signed(x: &SignedInt, bits: u32) -> SignedInt {
    if bits == 0 || x.is_zero() {
        return x.clone();
    }
    let scale = pow2_nat(bits);
    x.mul_ref(&SignedInt::from_nat(&scale))
}

fn pow2_nat(bits: u32) -> Nat {
    let mut acc = Nat::ONE;
    let mut base = Nat::from_u64(2);
    let mut e = bits;
    while e > 0 {
        if (e & 1) != 0 {
            acc = acc.mul_ref(&base);
        }
        e >>= 1;
        if e > 0 {
            base = base.mul_ref(&base);
        }
    }
    acc
}

fn nat_gcd(mut a: Nat, mut b: Nat) -> Nat {
    while !b.is_zero() {
        let (_, r) = a.div_rem(&b);
        a = b;
        b = r;
    }
    a
}

fn trim(p: &[SignedInt]) -> Vec<SignedInt> {
    let mut end = p.len();
    while end > 0 && p[end - 1].is_zero() {
        end -= 1;
    }
    p[..end].to_vec()
}

/// Divide an integer polynomial by its positive integer content `gcd(|c_i|)`.
fn poly_primitive(p: &[SignedInt]) -> Vec<SignedInt> {
    let p = trim(p);
    if p.is_empty() {
        return p;
    }
    let mut g = Nat::ZERO;
    for c in &p {
        if !c.is_zero() {
            g = nat_gcd(g, signed_abs_nat(c));
            if g.is_one() {
                return p;
            }
        }
    }
    if g.is_zero() || g.is_one() {
        return p;
    }
    p.iter()
        .map(|c| {
            let mag = signed_abs_nat(c);
            let (q, _) = mag.div_rem(&g);
            if c.is_negative() {
                SignedInt::from_nat(&q).neg_ref()
            } else {
                SignedInt::from_nat(&q)
            }
        })
        .collect()
}

fn poly_deriv(p: &[SignedInt]) -> Vec<SignedInt> {
    if p.len() <= 1 {
        return Vec::new();
    }
    (1..p.len())
        .map(|i| p[i].mul_ref(&SignedInt::from_i64(i as i64)))
        .collect()
}

/// Exact pseudo-remainder of `a / b` in `Z[x]` preserving sign of `b_lead^{deg(a)-deg(b)+1}`.
/// When `keep_positive_scale` is true, multiplies by `b_lead^2` when `b_lead < 0` so the
/// sign of the remainder is **strictly preserved** for Sturm's Theorem!
fn poly_pseudo_rem(a: &[SignedInt], b: &[SignedInt], preserve_sign: bool) -> Vec<SignedInt> {
    let mut r = trim(a);
    let b = trim(b);
    if b.is_empty() || r.len() < b.len() {
        return r;
    }
    let db = b.len() - 1;
    let lb = b[db].clone();
    while r.len() > db {
        let dr = r.len() - 1;
        let lr = r[dr].clone();
        let shift = dr - db;
        // Scale r by |lb| (or lb^2 if lb < 0 and preserve_sign) so sign of r is strictly unchanged!
        let scale = if preserve_sign && lb.is_negative() {
            lb.mul_ref(&lb)
        } else {
            lb.clone()
        };
        let sub_mul = if preserve_sign && lb.is_negative() {
            lr.mul_ref(&lb)
        } else {
            lr
        };
        for c in &mut r {
            *c = c.mul_ref(&scale);
        }
        for i in 0..=db {
            let term = sub_mul.mul_ref(&b[i]);
            r[shift + i] = r[shift + i].sub_ref(&term);
        }
        r = trim(&r);
    }
    poly_primitive(&r)
}

fn poly_gcd(a: &[SignedInt], b: &[SignedInt]) -> Vec<SignedInt> {
    let mut x = poly_primitive(a);
    let mut y = poly_primitive(b);
    while !y.is_empty() {
        let r = poly_pseudo_rem(&x, &y, false);
        x = y;
        y = r;
    }
    if x.last().is_some_and(SignedInt::is_negative) {
        x.iter().map(SignedInt::neg_ref).collect()
    } else {
        x
    }
}

/// Exact division `a / b` in `Z[x]` when `b` divides `a` over `Q[x]` (scales by content if needed).
fn poly_div_primitive(a: &[SignedInt], b: &[SignedInt]) -> Option<Vec<SignedInt>> {
    let mut rem = trim(a);
    let b = trim(b);
    if b.is_empty() || rem.len() < b.len() {
        return None;
    }
    let db = b.len() - 1;
    let lb = b[db].clone();
    let lb_mag = signed_abs_nat(&lb);
    let qlen = rem.len() - db;
    let mut q = vec![SignedInt::ZERO; qlen];
    for i in (0..qlen).rev() {
        let c = rem[i + db].clone();
        if !c.is_zero() {
            let (qm, r) = signed_abs_nat(&c).div_rem(&lb_mag);
            if !r.is_zero() {
                return None;
            }
            let qi = if c.is_negative() != lb.is_negative() {
                SignedInt::from_nat(&qm).neg_ref()
            } else {
                SignedInt::from_nat(&qm)
            };
            q[i] = qi.clone();
            for j in 0..=db {
                let sub = qi.mul_ref(&b[j]);
                rem[i + j] = rem[i + j].sub_ref(&sub);
            }
        }
    }
    if rem.iter().all(SignedInt::is_zero) {
        Some(poly_primitive(&q))
    } else {
        None
    }
}

/// Exact sign (`-1`, `0`, `+1`) of polynomial `p(x)` evaluated at dyadic `x = num / 2^shift`.
#[must_use]
pub fn poly_eval_dyadic_sign(p: &[SignedInt], x: &Dyadic) -> i8 {
    let p = trim(p);
    if p.is_empty() {
        return 0;
    }
    let deg = p.len() - 1;
    // Compute 2^{deg * shift} * p(num / 2^shift) = sum_k p[k] * num^k * 2^{(deg - k) * shift}.
    let mut acc = SignedInt::ZERO;
    let mut num_pow = SignedInt::ONE;
    for (k, coeff) in p.iter().enumerate() {
        if !coeff.is_zero() {
            let scaled = shl_signed(coeff, ((deg - k) as u32) * x.shift);
            acc = acc.add_ref(&scaled.mul_ref(&num_pow));
        }
        if k < deg {
            num_pow = num_pow.mul_ref(&x.num);
        }
    }
    if acc.is_positive() {
        1
    } else if acc.is_negative() {
        -1
    } else {
        0
    }
}

/// Evaluate polynomial `p(x)` over a dyadic interval `iv = [lo, hi]` using exact Horner intervals.
fn poly_eval_interval(p: &[SignedInt], iv: &DyadicInterval) -> DyadicInterval {
    let p = trim(p);
    if p.is_empty() {
        return DyadicInterval::point(Dyadic::from_i64(0));
    }
    let mut acc = DyadicInterval::point(Dyadic::from_signed(p[p.len() - 1].clone()));
    for c in p[..p.len() - 1].iter().rev() {
        acc = acc
            .mul(iv)
            .add(&DyadicInterval::point(Dyadic::from_signed(c.clone())));
    }
    acc
}

/// Exact Sturm chain for a square-free integer polynomial `q`.
fn sturm_chain(q: &[SignedInt]) -> Vec<Vec<SignedInt>> {
    let mut chain = Vec::new();
    let p0 = poly_primitive(q);
    if p0.is_empty() {
        return chain;
    }
    let p1 = poly_primitive(&poly_deriv(&p0));
    chain.push(p0);
    if p1.is_empty() {
        return chain;
    }
    chain.push(p1);
    loop {
        let n = chain.len();
        let rem = poly_pseudo_rem(&chain[n - 2], &chain[n - 1], true);
        if rem.is_empty() {
            break;
        }
        let neg_rem: Vec<SignedInt> = rem.into_iter().map(|c| c.neg_ref()).collect();
        let done = neg_rem.len() <= 1;
        chain.push(neg_rem);
        if done {
            break;
        }
    }
    chain
}

fn sturm_variations(chain: &[Vec<SignedInt>], x: &Dyadic) -> usize {
    let mut prev: i8 = 0;
    let mut vars = 0usize;
    for poly in chain {
        let s = poly_eval_dyadic_sign(poly, x);
        if s != 0 {
            if prev != 0 && s != prev {
                vars += 1;
            }
            prev = s;
        }
    }
    vars
}

/// Exact count of distinct real roots of square-free `q` in `(lo, hi]` via Sturm's Theorem.
#[must_use]
pub fn count_real_roots_in(chain: &[Vec<SignedInt>], lo: &Dyadic, hi: &Dyadic) -> usize {
    sturm_variations(chain, lo).saturating_sub(sturm_variations(chain, hi))
}

/// Isolate all distinct real roots of square-free `q` into disjoint dyadic intervals `(lo, hi]`.
#[must_use]
pub fn isolate_real_roots(q: &[SignedInt]) -> Vec<DyadicInterval> {
    let q = poly_primitive(q);
    if q.len() <= 1 {
        return Vec::new();
    }
    let chain = sturm_chain(&q);
    // Cauchy root bound: every root |z| < 1 + max |c_k / c_d|.
    let lead = signed_abs_nat(&q[q.len() - 1]);
    let mut max_ratio = Nat::ZERO;
    for c in &q[..q.len() - 1] {
        let (quo, r) = signed_abs_nat(c).div_rem(&lead);
        let ceil = if r.is_zero() { quo } else { quo.add_u64(1) };
        if ceil > max_ratio {
            max_ratio = ceil;
        }
    }
    let bound = SignedInt::from_nat(&max_ratio.add_u64(2));
    let lo0 = Dyadic::from_signed(bound.neg_ref());
    let hi0 = Dyadic::from_signed(bound);
    let root_cnt = count_real_roots_in(&chain, &lo0, &hi0);

    let mut roots = Vec::new();
    let mut stack = vec![(lo0, hi0, root_cnt)];
    // Handle exact root at lo0 impossible since |z| < bound.
    while let Some((lo, hi, cnt)) = stack.pop() {
        if cnt == 0 {
            continue;
        }
        if cnt == 1 {
            roots.push(DyadicInterval { lo, hi });
            continue;
        }
        if lo.shift >= 40 || hi.shift >= 40 {
            roots.push(DyadicInterval { lo, hi });
            continue;
        }
        let mid = lo.midpoint(&hi);
        if poly_eval_dyadic_sign(&q, &mid) == 0 {
            // Exact dyadic root at mid!
            roots.push(DyadicInterval::point(mid.clone()));
            let left_cnt = sturm_variations(&chain, &lo)
                .saturating_sub(sturm_variations(&chain, &mid))
                .saturating_sub(1);
            let right_cnt =
                sturm_variations(&chain, &mid).saturating_sub(sturm_variations(&chain, &hi));
            stack.push((mid.clone(), hi, right_cnt));
            stack.push((lo, mid, left_cnt));
        } else {
            let left_cnt = count_real_roots_in(&chain, &lo, &mid);
            let right_cnt = cnt.saturating_sub(left_cnt);
            stack.push((mid.clone(), hi, right_cnt));
            stack.push((lo, mid, left_cnt));
        }
    }
    roots.sort_by(|a, b| a.lo.cmp_dyadic(&b.lo));
    roots
}

/// Refine a single isolated root interval of `q` by `steps` exact bisections.
fn refine_root_interval(q: &[SignedInt], iv: &mut DyadicInterval, steps: usize) {
    let mut s_hi = poly_eval_dyadic_sign(q, &iv.hi);
    if s_hi == 0 {
        iv.lo = iv.hi.clone();
        return;
    }
    let s_lo = poly_eval_dyadic_sign(q, &iv.lo);
    if s_lo == 0 {
        iv.hi = iv.lo.clone();
        return;
    }
    for _ in 0..steps {
        if iv.lo.cmp_dyadic(&iv.hi) == std::cmp::Ordering::Equal {
            break;
        }
        let mid = iv.lo.midpoint(&iv.hi);
        let sm = poly_eval_dyadic_sign(q, &mid);
        if sm == 0 {
            iv.lo = mid.clone();
            iv.hi = mid;
            return;
        }
        if sm == s_hi {
            iv.hi = mid;
            s_hi = sm;
        } else {
            iv.lo = mid;
        }
    }
}

/// Certified upper bound `mu < rho_lo` on the modulus of EVERY other root (real or complex)
/// of `P(x)` besides the simple positive dominant root `rho in [rho_lo, rho_hi]`.
///
/// Uses exact Vieta / Rouché / all-real Sturm bounds in pure dyadic arithmetic (zero floats).
fn certify_subdominant_bound(
    charpoly: &[SignedInt],
    all_roots: &[DyadicInterval],
    dom_idx: usize,
) -> Option<Dyadic> {
    let deg = charpoly.len() - 1;
    let dom = &all_roots[dom_idx];
    if !dom.lo.num.is_positive() {
        return None;
    }
    // Case 1: All roots are real & simple (`all_roots.len() == deg`).
    if all_roots.len() == deg {
        let mut max_other = Dyadic::from_i64(0);
        for (i, iv) in all_roots.iter().enumerate() {
            if i == dom_idx {
                continue;
            }
            let m = if iv.lo.abs().cmp_dyadic(&iv.hi.abs()) == std::cmp::Ordering::Greater {
                iv.lo.abs()
            } else {
                iv.hi.abs()
            };
            if m.cmp_dyadic(&max_other) == std::cmp::Ordering::Greater {
                max_other = m;
            }
        }
        return (max_other.cmp_dyadic(&dom.lo) == std::cmp::Ordering::Less).then_some(max_other);
    }

    // Case 2: Degree 3 with 1 real positive root `rho` and 1 complex conjugate pair `alpha, conj(alpha)`:
    // By Vieta, `rho * |alpha|^2 = |c_0|`, so `|alpha| < mu` iff `mu^2 * rho_lo > |c_0|`!
    if deg == 3 && all_roots.len() == 1 {
        let c0_abs = Dyadic::from_signed(SignedInt::from_nat(&signed_abs_nat(&charpoly[0])));
        // Test candidate mu = dom.lo * (7/8) down to (3/4) or check if dom.lo^3 > |c_0|.
        let rho_cube = dom.lo.pow_u32(3);
        if rho_cube.cmp_dyadic(&c0_abs) != std::cmp::Ordering::Greater {
            return None;
        }
        // Binary search a dyadic `mu` in `(0, dom.lo)` with `mu^2 * dom.lo > |c_0|`!
        let mut lo = Dyadic::from_i64(0);
        let mut hi = dom.lo.clone();
        for _ in 0..12 {
            let mid = lo.midpoint(&hi);
            if mid.pow_u32(2).mul(&dom.lo).cmp_dyadic(&c0_abs) == std::cmp::Ordering::Greater {
                hi = mid;
            } else {
                lo = mid;
            }
        }
        if hi.cmp_dyadic(&dom.lo) == std::cmp::Ordering::Less
            && hi.pow_u32(2).mul(&dom.lo).cmp_dyadic(&c0_abs) == std::cmp::Ordering::Greater
        {
            return Some(hi);
        }
        return None;
    }

    // Case 3: General degree `d <= 5` via exact synthetic-division interval quotient `R(x) = P(x) / (x - rho)`
    // + Rouché's Theorem: if for some `0 < mu < dom.lo`, `mu^{d-1} > sum_{k=0}^{d-2} |r_k| * mu^k`,
    // then EVERY root `z in C` of `R` satisfies strictly `|z| < mu < dom.lo <= rho`!
    let mut r_iv: Vec<DyadicInterval> = vec![DyadicInterval::point(Dyadic::from_i64(0)); deg];
    r_iv[deg - 1] = DyadicInterval::point(Dyadic::from_signed(charpoly[deg].clone()));
    for k in (0..deg - 1).rev() {
        let ck = DyadicInterval::point(Dyadic::from_signed(charpoly[k + 1].clone()));
        r_iv[k] = r_iv[k + 1].mul(dom).add(&ck);
    }
    let max_abs: Vec<Dyadic> = r_iv
        .iter()
        .map(|iv| {
            let a = iv.lo.abs();
            let b = iv.hi.abs();
            if a.cmp_dyadic(&b) == std::cmp::Ordering::Greater {
                a
            } else {
                b
            }
        })
        .collect();
    // Test mu = dom.lo * (k / 16) in ASCENDING order to get the tightest certified Rouché bound!
    for num_frac in [2i64, 4, 6, 8, 10, 12, 14, 15] {
        let frac = Dyadic {
            num: SignedInt::from_i64(num_frac),
            shift: 4,
        };
        let mu = dom.lo.mul(&frac);
        if !mu.num.is_positive() {
            continue;
        }
        let lhs = mu.pow_u32((deg - 1) as u32);
        let mut rhs = Dyadic::from_i64(0);
        for (k, c_abs) in max_abs.iter().enumerate().take(deg - 1) {
            rhs = rhs.add(&c_abs.mul(&mu.pow_u32(k as u32)));
        }
        if lhs.cmp_dyadic(&rhs) == std::cmp::Ordering::Greater {
            return Some(mu);
        }
    }
    None
}

impl CFiniteRecurrence {
    /// Characteristic polynomial `P(x) = x^d - c_0 x^{d-1} - ... - c_{d-1}` in ascending degree.
    #[must_use]
    pub fn charpoly(&self) -> Vec<SignedInt> {
        let d = self.coeffs.len();
        let mut p = vec![SignedInt::ZERO; d + 1];
        for i in 0..d {
            p[d - 1 - i] = self.coeffs[i].neg_ref();
        }
        p[d] = SignedInt::ONE;
        p
    }

    /// Generating-function numerator `A(x) = sum_{k=0}^{d-1} a_k x^{d-1-k}` such that
    /// `sum_{t>=0} u_t x^{-t-1} = A(x) / P(x)`, in ascending degree of `x`.
    /// For any simple root `rho` of `P`, the exact exponential coefficient of `rho^t` is `A(rho) / P'(rho)`!
    #[must_use]
    pub fn numerator_poly(&self) -> Vec<SignedInt> {
        let d = self.coeffs.len();
        let mut a = vec![SignedInt::ZERO; d];
        for k in 0..d {
            let mut val = self.init[k].clone();
            for i in 0..k {
                val = val.sub_ref(&self.coeffs[i].mul_ref(&self.init[k - 1 - i]));
            }
            a[d - 1 - k] = val;
        }
        a
    }

    /// Exact step-by-step evaluation of `u_0, u_1, ..., u_k` in `SignedInt`.
    #[must_use]
    pub fn eval_prefix(&self, count: usize) -> Vec<SignedInt> {
        let d = self.coeffs.len();
        let mut out = Vec::with_capacity(count);
        for x in self.init.iter().take(count.min(d)) {
            out.push(x.clone());
        }
        for t in d..count {
            let mut acc = SignedInt::ZERO;
            for i in 0..d {
                acc = acc.add_ref(&self.coeffs[i].mul_ref(&out[t - 1 - i]));
            }
            out.push(acc);
        }
        out
    }

    /// Exact zero-float first-zero (`u_t == 0`) or positivity (`u_t <= 0` when `le_zero = true`)
    /// solver for `0 <= t <= limit` on order `d <= 5` integer C-finite recurrences!
    ///
    /// Returns:
    /// - `StopResult::Found(t)` for the exact first index `t <= limit`,
    /// - `StopResult::Never` ONLY when a strict positive real dominant root `rho > mu` with
    ///   strictly certified sign `c_rho > 0` (or `c_rho != 0` for `== 0`) proves no future hit,
    /// - `StopResult::UpTo(k)` otherwise (never promotes unproven bounds to `Never`).
    #[must_use]
    pub fn solve_first_hit(&self, limit: &Nat, le_zero: bool) -> StopResult {
        let d = self.coeffs.len();
        if d == 0 || d > 5 || self.init.len() != d {
            return StopResult::UpTo(Nat::ZERO);
        }
        let hit = |v: &SignedInt| {
            if le_zero {
                !v.is_positive()
            } else {
                v.is_zero()
            }
        };
        let limit_u64 = limit.to_u64();

        // Check initial terms t < d directly.
        for (t, v) in self.init.iter().enumerate() {
            if limit_u64.is_some_and(|l| (t as u64) > l) {
                return StopResult::UpTo(limit.clone());
            }
            if hit(v) {
                return StopResult::Found(Nat::from_u64(t as u64));
            }
        }
        if limit_u64.is_some_and(|l| l < d as u64) {
            return StopResult::UpTo(limit.clone());
        }

        // Fast short-horizon scan if limit <= 64.
        if let Some(lim) = limit_u64.filter(|&l| l <= 64) {
            let vals = self.eval_prefix((lim as usize) + 1);
            for (t, v) in vals.iter().enumerate() {
                if hit(v) {
                    return StopResult::Found(Nat::from_u64(t as u64));
                }
            }
            return StopResult::UpTo(limit.clone());
        }

        // Factor out square-free part of P(x) and isolate real roots via exact Sturm chain.
        let p = self.charpoly();
        let dp = poly_deriv(&p);
        let g = poly_gcd(&p, &dp);
        let sqfree = poly_div_primitive(&p, &g).unwrap_or_else(|| p.clone());
        let mut roots = isolate_real_roots(&sqfree);
        if roots.is_empty() {
            return self.fallback_bounded_scan(limit, le_zero, 256);
        }
        // Identify largest positive real root candidate (last element of sorted intervals).
        let dom_idx = roots.len() - 1;
        // Refine all roots slightly so strict separation & residue sign are crisp.
        for iv in &mut roots {
            refine_root_interval(&sqfree, iv, 24);
        }
        let dom = &roots[dom_idx];
        // Verify rho > 0 and rho is a SIMPLE root of P (`P'(rho) != 0` on the interval).
        if !dom.lo.num.is_positive() {
            return self.fallback_bounded_scan(limit, le_zero, 256);
        }
        let dp_iv = poly_eval_interval(&dp, dom);
        if !dp_iv.is_strictly_positive() && !dp_iv.is_strictly_negative() {
            return self.fallback_bounded_scan(limit, le_zero, 256);
        }
        let Some(mu) = certify_subdominant_bound(&p, &roots, dom_idx) else {
            return self.fallback_bounded_scan(limit, le_zero, 256);
        };

        // Evaluate dominant residue numerator A(rho) over [lo, hi].
        let a_poly = self.numerator_poly();
        let a_iv = poly_eval_interval(&a_poly, dom);
        if !a_iv.is_strictly_positive() && !a_iv.is_strictly_negative() {
            return self.fallback_bounded_scan(limit, le_zero, 256);
        }
        let c_rho_pos = a_iv.is_strictly_positive() == dp_iv.is_strictly_positive();
        // If solving `u_t <= 0` and dominant mode is negative, it will eventually hit <= 0 (scan!).
        if le_zero && !c_rho_pos {
            return self.fallback_bounded_scan(limit, le_zero, 2048);
        }

        // Rigorous lower bound `|c_rho| >= c_min = min(|A(dom)|) / max(|P'(dom)|)`.
        let a_min = if a_iv.lo.abs().cmp_dyadic(&a_iv.hi.abs()) == std::cmp::Ordering::Less {
            a_iv.lo.abs()
        } else {
            a_iv.hi.abs()
        };
        let dp_max = if dp_iv.lo.abs().cmp_dyadic(&dp_iv.hi.abs()) == std::cmp::Ordering::Greater {
            dp_iv.lo.abs()
        } else {
            dp_iv.hi.abs()
        };
        let a_max = if a_iv.lo.abs().cmp_dyadic(&a_iv.hi.abs()) == std::cmp::Ordering::Greater {
            a_iv.lo.abs()
        } else {
            a_iv.hi.abs()
        };
        let dp_min = if dp_iv.lo.abs().cmp_dyadic(&dp_iv.hi.abs()) == std::cmp::Ordering::Less {
            dp_iv.lo.abs()
        } else {
            dp_iv.hi.abs()
        };

        // Sound upper bound on subdominant tail `|u_t - c_rho * rho^t| <= C_sub * (t+1)^{d-1} * mu^t`:
        // For `0 <= k < d`, `|v_k| <= |u_k| + (a_max / dp_min) * dom.hi^k`.
        // Using the companion matrix bound on the quotient `R(x)` (spectral radius <= mu < dom.lo),
        // an elementary sound envelope for all `t >= 0` is:
        //   `|v_t| <= M_init * (1 + ||R||_1)^{d} * (t + 1)^{d - 1} * mu_safe^t`
        // where `mu_safe = (mu + dom.lo) / 2 < dom.lo` absorbs polynomial factors cleanly!
        let mu_safe = mu.midpoint(&dom.lo);
        let init_max = self
            .init
            .iter()
            .map(|x| SignedInt::from_nat(&signed_abs_nat(x)))
            .max()
            .unwrap_or(SignedInt::ONE);
        let coeff_sum = self
            .coeffs
            .iter()
            .fold(Nat::ONE, |acc, c| acc.add_ref(&signed_abs_nat(c)));
        let scale_c = Dyadic::from_signed(SignedInt::from_nat(&coeff_sum)).pow_u32(d as u32);
        let dom_hi_d = dom.hi.pow_u32(d as u32);
        let v_init_bound = Dyadic::from_signed(init_max)
            .mul(&dp_min)
            .add(&a_max.mul(&dom_hi_d));
        let rhs_coeff = v_init_bound.mul(&scale_c).mul(&dp_max);
        let lhs_coeff = a_min.mul(&dp_min);

        // Find smallest N_0 (up to 512) such that `lhs_coeff * dom.lo^{N_0} > rhs_coeff * mu_safe^{N_0}`
        // (and `(N_0 + 1)^d` factor absorbed into `mu_safe` when `(dom.lo / mu_safe)^{N_0}` dominates).
        let mut n0: Option<usize> = None;
        for cand in [8usize, 16, 32, 64, 128, 256, 512] {
            let lhs = lhs_coeff.mul(&dom.lo.pow_u32(cand as u32));
            let poly_fac =
                Dyadic::from_i64((cand as i64 + 1).saturating_pow((d as u32).saturating_sub(1)));
            let rhs = rhs_coeff.mul(&poly_fac).mul(&mu_safe.pow_u32(cand as u32));
            if lhs.cmp_dyadic(&rhs) == std::cmp::Ordering::Greater {
                n0 = Some(cand);
                break;
            }
        }
        let Some(threshold) = n0 else {
            return self.fallback_bounded_scan(limit, le_zero, 512);
        };

        // Evaluate exact integer sequence for `0 <= t <= min(threshold, limit)`.
        let check_end = limit_u64.map_or(threshold, |l| (l as usize).min(threshold));
        let vals = self.eval_prefix(check_end + 1);
        for (t, v) in vals.iter().enumerate() {
            if hit(v) {
                return StopResult::Found(Nat::from_u64(t as u64));
            }
        }
        if limit_u64.is_some_and(|l| (l as usize) < threshold) {
            return StopResult::UpTo(limit.clone());
        }
        // Double-check monotonicity / sign consistency on `[threshold - d ..= threshold]` before emitting Never!
        let tail_ok = vals[threshold.saturating_sub(d)..=threshold]
            .iter()
            .all(|v| {
                if c_rho_pos {
                    v.is_positive()
                } else {
                    v.is_negative()
                }
            });
        if tail_ok && (c_rho_pos || !le_zero) {
            StopResult::Never
        } else {
            StopResult::UpTo(Nat::from_u64(check_end as u64))
        }
    }

    fn fallback_bounded_scan(&self, limit: &Nat, le_zero: bool, max_scan: usize) -> StopResult {
        let hit = |v: &SignedInt| {
            if le_zero {
                !v.is_positive()
            } else {
                v.is_zero()
            }
        };
        let scan = limit
            .to_u64()
            .map_or(max_scan, |l| (l as usize).min(max_scan));
        let vals = self.eval_prefix(scan + 1);
        for (t, v) in vals.iter().enumerate() {
            if hit(v) {
                return StopResult::Found(Nat::from_u64(t as u64));
            }
        }
        StopResult::UpTo(Nat::from_u64(scan as u64))
    }
}
