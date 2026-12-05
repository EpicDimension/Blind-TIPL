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

    #[must_use]
    pub fn add_ref(&self, rhs: &Self) -> Self {
        let len = self.c.len().max(rhs.c.len());
        let mut c = vec![SignedInt::ZERO; len];
        for (i, slot) in c.iter_mut().enumerate() {
            let a = self.c.get(i).unwrap_or(&SignedInt::ZERO);
            let b = rhs.c.get(i).unwrap_or(&SignedInt::ZERO);
            *slot = a.add_ref(b);
        }
        Self { c }
    }

    #[must_use]
    pub fn sub_ref(&self, rhs: &Self) -> Self {
        let len = self.c.len().max(rhs.c.len());
        let mut c = vec![SignedInt::ZERO; len];
        for (i, slot) in c.iter_mut().enumerate() {
            let a = self.c.get(i).unwrap_or(&SignedInt::ZERO);
            let b = rhs.c.get(i).unwrap_or(&SignedInt::ZERO);
            *slot = a.sub_ref(b);
        }
        Self { c }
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

    /// Return a sound upper horizon `Some(k_max)` (or `None` meaning infinite) such that
    /// for all integers `k in 0..=k_max`, `self.eval(k)` has the EXACT SAME sign (>0, ==0, <0)
    /// as `self.eval(0)` (when `strict == true`), or `>= 0` / `< 0` when `strict == false`.
    /// Never overestimates!
    #[must_use]
    pub fn same_sign_horizon(&self, cap: &Nat) -> Option<Nat> {
        let v0 = &self.c[0];
        if self.is_identically_zero() {
            return None; // always 0
        }
        // Check monotonic / constant cases in Newton basis:
        // Since C(k, i) >= 0 and is nondecreasing in k for i >= 1:
        if self.c.iter().skip(1).all(|ci| !ci.is_negative()) {
            // Monotonically nondecreasing from v0!
            if v0.is_positive() {
                return None; // Always > 0!
            }
            if v0.is_zero() {
                // Becomes > 0 at the smallest i >= 1 with c[i] > 0, i.e., at k = i.
                if let Some((idx, _)) = self
                    .c
                    .iter()
                    .enumerate()
                    .skip(1)
                    .find(|(_, ci)| ci.is_positive())
                {
                    return Some(Nat::from_u64((idx - 1) as u64));
                }
                return None;
            }
            // v0 < 0 and nondecreasing: find largest k with P(k) < 0.
            return bisect_last_with(self, cap, |val| val.is_negative());
        }

        if self.c.iter().skip(1).all(|ci| !ci.is_positive()) {
            // Monotonically nonincreasing from v0!
            if v0.is_negative() {
                return None; // Always < 0!
            }
            if v0.is_zero() {
                if let Some((idx, _)) = self
                    .c
                    .iter()
                    .enumerate()
                    .skip(1)
                    .find(|(_, ci)| ci.is_negative())
                {
                    return Some(Nat::from_u64((idx - 1) as u64));
                }
                return None;
            }
            // v0 > 0 and nonincreasing: find largest k with P(k) > 0.
            return bisect_last_with(self, cap, |val| val.is_positive());
        }

        // Mixed signs: recursively find horizon `h_deriv` on which `delta = P(k+1) - P(k)`
        // keeps constant sign! On `0..=h_deriv`, `P` is guaranteed monotonic, so we check `P` there!
        let deriv = self.delta();
        let deriv_cap = match deriv.same_sign_horizon(cap) {
            Some(h) => h.add_u64(1).min_ref(cap).clone(),
            None => cap.clone(),
        };
        let d0 = deriv.eval(&Nat::ZERO);
        if d0.is_zero() {
            // First step doesn't change sign of P; recursively or conservatively return 0.
            return Some(Nat::ZERO);
        }
        let target_sign = if v0.is_positive() {
            1i8
        } else if v0.is_negative() {
            -1i8
        } else {
            0i8
        };
        if target_sign == 0 {
            return Some(Nat::ZERO);
        }
        // On 0..=deriv_cap, P is monotonic in direction of d0.
        if (target_sign > 0 && d0.is_positive()) || (target_sign < 0 && d0.is_negative()) {
            // Moving away from 0 on 0..=deriv_cap!
            return Some(deriv_cap);
        }
        bisect_last_with(self, &deriv_cap, |val| {
            if target_sign > 0 {
                val.is_positive()
            } else {
                val.is_negative()
            }
        })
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
        // Only called inside a verified phase where P(k) >= 0 on 0..=limit (or <= 0)!
        // If P(k) > 0 for all k < k_zero and P(limit) == 0 or P is nonincreasing:
        if let Some(h) = self.same_sign_horizon(limit) {
            let candidate = h.add_u64(1);
            if &candidate <= limit && self.eval(&candidate).is_zero() {
                return Some(candidate);
            }
        }
        None
    }
}

fn bisect_last_with<F>(poly: &NewtonPoly, cap: &Nat, pred: F) -> Option<Nat>
where
    F: Fn(&SignedInt) -> bool,
{
    if !pred(&poly.eval(&Nat::ZERO)) {
        return Some(Nat::ZERO);
    }
    // Exponential probe from 1
    let mut low = Nat::ZERO;
    let mut high = cap.clone();
    let mut probe = Nat::ONE;
    while &probe <= cap {
        if pred(&poly.eval(&probe)) {
            low = probe.clone();
            if &probe == cap {
                return Some(cap.clone());
            }
            probe = probe.mul_ref(&Nat::from_u64(2)).min_ref(cap).clone();
        } else {
            high = probe;
            break;
        }
    }
    while low.add_u64(1) < high {
        let (mid, _) = low.add_ref(&high).div_rem_u64(2);
        if pred(&poly.eval(&mid)) {
            low = mid;
        } else {
            high = mid;
        }
    }
    Some(low)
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
    let mut state = initial.to_vec();
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();
    let mut stalled_iters = 0usize;

    while !rem.is_zero() {
        // If rem is small or we failed induction recently, run a literal burst first.
        let burst = if stalled_iters > 0 {
            16u64.min(rem.to_u64().unwrap_or(16))
        } else {
            0
        };
        if burst > 0 {
            for _ in 0..burst {
                step_ops_nat(ops, &mut state);
                check_state_budget(&state, budget)?;
                done = done.add_u64(1);
                rem = rem.sub_u64_checked(1).unwrap();
                if let Some(sv) = stop_variable {
                    if state[sv].is_zero() {
                        return Ok(EvalResult {
                            values: state,
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        });
                    }
                }
            }
            stalled_iters = 0;
            continue;
        }

        if rem.to_u64().is_some_and(|t| t < 8) {
            while !rem.is_zero() {
                step_ops_nat(ops, &mut state);
                check_state_budget(&state, budget)?;
                done = done.add_u64(1);
                rem = rem.sub_u64_checked(1).unwrap();
                if let Some(sv) = stop_variable {
                    if state[sv].is_zero() {
                        return Ok(EvalResult {
                            values: state,
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        });
                    }
                }
            }
            break;
        }

        // Sample up to 6 passes (degrees 1..=4) starting from current `state`.
        let mut samples = vec![state.clone()];
        let mut jumped = false;

        for deg in 1usize..=4 {
            // Ensure `deg + 2` samples (`0..=deg+1`).
            while samples.len() < deg + 2 && !rem.is_zero() {
                let mut next = samples.last().unwrap().clone();
                step_ops_nat(ops, &mut next);
                check_state_budget(&next, budget)?;
                done = done.add_u64(1);
                rem = rem.sub_u64_checked(1).unwrap();
                samples.push(next);
                if let Some(sv) = stop_variable {
                    if samples.last().unwrap()[sv].is_zero() {
                        return Ok(EvalResult {
                            values: samples.pop().unwrap(),
                            steps: done.clone(),
                            first_zero: StopResult::Found(done),
                            terminated: true,
                        });
                    }
                }
            }
            if samples.len() < deg + 2 {
                state = samples.pop().unwrap();
                break;
            }

            if let Some(polys) = fit_newton_if_exact(&samples, width, deg) {
                let m = (samples.len() - 1) as u64;
                let total_cap = rem.add_u64(m);
                if let Some(k_safe) = verify_symbolic_l0_pass(ops, &polys, &total_cap) {
                    // Valid for k in 0..=k_safe+1; from sample m, we can jump up to k_safe + 1 - m.
                    let valid_up_to = k_safe.add_u64(1);
                    if valid_up_to > Nat::from_u64(m) {
                        let max_jump = valid_up_to
                            .sub_u64_checked(m)
                            .unwrap()
                            .min_ref(&rem)
                            .clone();
                        let actual_jump = if let Some(sv) = stop_variable {
                            if let Some(hp) = polys[sv].same_sign_horizon(&valid_up_to) {
                                // Guaranteed P[sv](k) > 0 for all k in 0..=hp.
                                // Jumping to hp + 1 can never skip a zero!
                                let safe_stop_k = hp.add_u64(1);
                                if safe_stop_k > Nat::from_u64(m) {
                                    safe_stop_k
                                        .sub_u64_checked(m)
                                        .unwrap()
                                        .min_ref(&max_jump)
                                        .clone()
                                } else {
                                    Nat::ZERO
                                }
                            } else {
                                max_jump
                            }
                        } else {
                            max_jump
                        };

                        if !actual_jump.is_zero() {
                            let target_k = actual_jump.add_u64(m);
                            let mut next_state = Vec::with_capacity(width);
                            for p in &polys {
                                let nat = p
                                    .eval(&target_k)
                                    .to_nat()
                                    .expect("verified polynomial state nonnegative");
                                budget.check_value_bits(nat.bit_len())?;
                                next_state.push(nat);
                            }
                            state = next_state;
                            done = done.add_ref(&actual_jump);
                            rem = rem.sub_checked(&actual_jump).unwrap();
                            jumped = true;

                            if let Some(sv) = stop_variable {
                                if state[sv].is_zero() {
                                    return Ok(EvalResult {
                                        values: state,
                                        steps: done.clone(),
                                        first_zero: StopResult::Found(done),
                                        terminated: true,
                                    });
                                }
                            }
                            // If valid forever (None) and rem == 0, still check if stop_var is never zero!
                            break;
                        }
                    }
                }
            }
        }

        if !jumped {
            state = samples.pop().unwrap();
            stalled_iters += 1;
        }
    }

    Ok(EvalResult {
        values: state,
        steps: done.clone(),
        first_zero: if stop_variable.is_some() {
            StopResult::UpTo(done)
        } else {
            StopResult::Never
        },
        terminated: false,
    })
}

/// Fit Newton polynomials of exact degree `deg` from `deg + 2` samples; returns `Some` iff
/// `(deg + 1)`-th forward difference vanishes identically across all coordinates.
pub fn fit_newton_if_exact(
    samples: &[Vec<Nat>],
    width: usize,
    deg: usize,
) -> Option<Vec<NewtonPoly>> {
    debug_assert_eq!(samples.len(), deg + 2);
    let mut polys = vec![NewtonPoly::zero(deg); width];
    for v in 0..width {
        let mut row: Vec<SignedInt> = samples.iter().map(|s| SignedInt::from_nat(&s[v])).collect();
        polys[v].c[0] = row[0].clone();
        for c_slot in polys[v].c.iter_mut().take(deg + 1).skip(1) {
            let mut next_row = Vec::with_capacity(row.len() - 1);
            for i in 0..row.len() - 1 {
                next_row.push(row[i + 1].sub_ref(&row[i]));
            }
            *c_slot = next_row[0].clone();
            row = next_row;
        }
        // Check (deg + 1)-th difference == 0:
        if !row[1].sub_ref(&row[0]).is_zero() {
            return None;
        }
    }
    Some(polys)
}

/// Symbolically run 1 pass of `ops` over `polys`.
/// Returns `Some(k_safe)` (meaning pass `k` is valid for all `k in 0..=k_safe`) iff:
/// - every guard and delta comparison has a consistent sign on `0..=k_safe`, AND
/// - the output polynomial equals `polys[v].shift_one()` identically for all `v`!
fn verify_symbolic_l0_pass(ops: &[CompactOp], polys: &[NewtonPoly], cap: &Nat) -> Option<Nat> {
    let mut cur: Vec<NewtonPoly> = polys.to_vec();
    let mut k_safe = cap.clone();

    for op in ops {
        let mut any_guard_always_zero = false;
        for &g in op.guard_slice() {
            let v0 = &cur[g as usize].c[0];
            if v0.is_negative() {
                return None;
            }
            if let Some(h) = cur[g as usize].same_sign_horizon(&k_safe) {
                k_safe = k_safe.min_ref(&h).clone();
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
            cur[s] = NewtonPoly::zero(amt.c.len() - 1);
            for &d in op.target_slice() {
                cur[d as usize] = cur[d as usize].add_ref(&amt);
            }
        } else {
            let s0 = op.sources[0] as usize;
            let s1 = op.sources[1] as usize;
            let diff = cur[s0].sub_ref(&cur[s1]);
            if let Some(h) = diff.same_sign_horizon(&k_safe) {
                k_safe = k_safe.min_ref(&h).clone();
            }
            let min_poly = if diff.c[0].is_negative() || diff.c[0].is_zero() {
                cur[s0].clone()
            } else {
                cur[s1].clone()
            };
            cur[s0] = cur[s0].sub_ref(&min_poly);
            cur[s1] = cur[s1].sub_ref(&min_poly);
            for &d in op.target_slice() {
                cur[d as usize] = cur[d as usize].add_ref(&min_poly);
            }
        }
    }

    // Inductive check: resulting symbolic state must equal `P(k + 1)` identically!
    for (before, after) in polys.iter().zip(cur.iter()) {
        if &before.shift_one() != after {
            return None;
        }
    }
    Some(k_safe)
}
