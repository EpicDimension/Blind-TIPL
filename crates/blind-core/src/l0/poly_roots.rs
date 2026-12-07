use blind_bigint::{BitBudget, Nat, SignedInt as Si};

use crate::l0::dynamic::NewtonPoly;
use crate::l0::positive_fir::nat_isqrt;

#[inline]
pub(crate) fn sign_of(v: &Si) -> i8 {
    i8::from(v.is_positive()) - i8::from(v.is_negative())
}

#[inline]
fn eff_degree(c: &[Si]) -> usize {
    c.iter().rposition(|x| !x.is_zero()).unwrap_or(0)
}

#[inline]
fn sub1(n: &Nat) -> Nat {
    n.sub_u64_checked(1).unwrap()
}

#[inline]
fn tn(s: &Si) -> Nat {
    s.to_nat().unwrap()
}

/// Sound exact horizon `Some(k_max)` (or `None` meaning infinite) where `poly.eval(k)`
/// keeps the exact same sign (`>0`, `==0`, `<0`) as `poly.eval(0)` for all `k in 0..=k_max`.
#[must_use]
pub(crate) fn same_sign_horizon(poly: &NewtonPoly, cap: &Nat) -> Option<Nat> {
    let eff = eff_degree(&poly.c);
    if poly.c.is_empty() || eff == 0 {
        return None;
    }
    if poly.c[0].is_zero() {
        let idx = poly
            .c
            .iter()
            .enumerate()
            .skip(1)
            .find(|(_, ci)| !ci.is_zero())?
            .0;
        return Some(Nat::from_u64((idx - 1) as u64).min_ref(cap).clone());
    }
    let pos_c: Vec<Si> = if poly.c[0].is_negative() {
        poly.c[..=eff].iter().map(Si::neg_ref).collect()
    } else {
        poly.c[..=eff].to_vec()
    };
    same_sign_pos(&pos_c, cap)
}

/// Find earliest integer `k in 0..=limit` where `poly.eval(k) == 0` when `poly` stays
/// same-sign before reaching zero.
#[must_use]
pub(crate) fn earliest_zero(poly: &NewtonPoly, limit: &Nat) -> Option<Nat> {
    if poly.c.is_empty() || poly.c[0].is_zero() {
        return Some(Nat::ZERO);
    }
    if limit.is_zero() {
        return None;
    }
    let cand = same_sign_horizon(poly, limit)?.add_u64(1);
    (&cand <= limit && poly.eval(&cand).is_zero()).then_some(cand)
}

fn same_sign_pos(c: &[Si], cap: &Nat) -> Option<Nat> {
    match eff_degree(c) {
        0 => None,
        1 if c[1].is_positive() => None,
        1 => Some(
            sub1(&tn(&c[0]))
                .div_rem(&tn(&c[1].neg_ref()))
                .0
                .min_ref(cap)
                .clone(),
        ),
        2 => solve_quadratic_pos(c, cap),
        _ => solve_high_degree_pos(c, cap),
    }
}

fn clamp_pos_root(mut k: Nat, max_k: &Nat, eval_pos: impl Fn(&Nat) -> bool) -> Nat {
    while !k.is_zero() && !eval_pos(&k) {
        k = sub1(&k);
    }
    while &k < max_k && eval_pos(&k.add_u64(1)) {
        k = k.add_u64(1);
    }
    k
}

fn solve_quadratic_pos(c: &[Si], cap: &Nat) -> Option<Nat> {
    let (c0, c1, c2) = (&c[0], &c[1], &c[2]);
    let (s2, n2, n4) = (Si::from_i64(2), Nat::from_u64(2), Nat::from_u64(4));
    let two_c0 = tn(c0).mul_ref(&n2);
    let eval_pos = |k: &Nat| Si::eval_newton(&c[..3], k).is_positive();

    if c2.is_negative() {
        let (a, b) = (tn(&c2.neg_ref()), c1.mul_ref(&s2).sub_ref(c2));
        let disc = tn(&b.mul_ref(&b)).add_ref(&a.mul_ref(&two_c0).mul_ref(&n4));
        let num = b
            .add_ref(&Si::from_nat(&nat_isqrt(&disc)))
            .to_nat()
            .unwrap_or(Nat::ZERO);
        let k0 = num.div_rem(&a.mul_ref(&n2)).0.min_ref(cap).clone();
        return Some(clamp_pos_root(k0, cap, eval_pos));
    }
    if !c1.is_negative() {
        return None;
    }
    let (a, b_pos) = (tn(c2), tn(&c2.sub_ref(&c1.mul_ref(&s2))));
    let disc = b_pos
        .mul_ref(&b_pos)
        .sub_checked(&a.mul_ref(&two_c0).mul_ref(&n4))?;
    let two_a = a.mul_ref(&n2);
    let k_lo = b_pos.div_rem(&two_a).0;
    if eval_pos(&k_lo) && eval_pos(&k_lo.add_u64(1)) {
        return None;
    }
    let num = b_pos
        .sub_checked(&nat_isqrt(&disc))
        .and_then(|v| v.sub_u64_checked(1))
        .unwrap_or(Nat::ZERO);
    let k0 = num.div_rem(&two_a).0;
    if &k0 >= cap {
        return Some(cap.clone());
    }
    Some(clamp_pos_root(
        k0,
        &cap.min_ref(&k_lo.add_u64(1)).clone(),
        eval_pos,
    ))
}

fn recenter_newton(c: &[Si], offset: &Nat) -> Vec<Si> {
    let deg = eff_degree(c);
    let mut row: Vec<Si> = (0..=deg)
        .map(|r| Si::eval_newton(&c[..=deg], &offset.add_u64(r as u64)))
        .collect();
    let mut out = vec![row[0].clone()];
    for _ in 0..deg {
        row = (0..row.len() - 1)
            .map(|i| row[i + 1].sub_ref(&row[i]))
            .collect();
        out.push(row[0].clone());
    }
    out
}

fn tighten_monotone_upper(c: &[Si], cap: &Nat) -> Nat {
    let (mut hi, c0m1, mut fact) = (cap.clone(), sub1(&tn(&c[0])), 1u64);
    for (i, ci) in c.iter().enumerate().skip(1) {
        let Some(nf) = fact.checked_mul(i as u64) else {
            break;
        };
        fact = nf;
        if ci.is_zero() {
            continue;
        }
        let q = c0m1
            .mul_ref(&Nat::from_u64(fact))
            .div_rem(&tn(&ci.neg_ref()))
            .0;
        let cand = match i {
            1 => q.add_u64(1),
            2 if q.bit_len() / 2 <= hi.bit_len() => nat_isqrt(&q).add_u64(2),
            2 => continue,
            _ if q.is_zero() => Nat::from_u64(i as u64),
            _ => {
                let e = q.bit_len().div_ceil(i as u64);
                if e >= hi.bit_len() {
                    continue;
                }
                Nat::from_u64(2)
                    .pow_u64_budget(e, &BitBudget::unbounded())
                    .unwrap()
                    .add_u64((i - 1) as u64)
            }
        };
        if cand < hi {
            hi = cand;
        }
    }
    hi
}

fn solve_monotone_pos(c: &[Si], hi_cap: &Nat, tightened: bool) -> Nat {
    if hi_cap.is_zero() {
        return Nat::ZERO;
    }
    let (mut lo, mut hi, mut y_hi) = if tightened {
        let y = Si::eval_newton(c, hi_cap);
        if y.is_positive() {
            return hi_cap.clone();
        }
        (Nat::ZERO, hi_cap.clone(), y)
    } else {
        let (mut l, mut probe) = (Nat::ZERO, Nat::ONE);
        let (h, y) = loop {
            let p = probe.min_ref(hi_cap).clone();
            let yp = Si::eval_newton(c, &p);
            if !yp.is_positive() {
                break (p, yp);
            }
            l = p.clone();
            if &p == hi_cap {
                return hi_cap.clone();
            }
            probe = p.mul_ref(&Nat::from_u64(2));
        };
        (l, h, y)
    };

    for _ in 0..24 {
        if lo.add_u64(1) >= hi {
            break;
        }
        let hi_m1 = sub1(&hi);
        let y_prev = Si::eval_newton(c, &hi_m1);
        if y_prev.is_positive() {
            return hi_m1;
        }
        let slope = y_prev.sub_ref(&y_hi);
        if !slope.is_positive() {
            break;
        }
        let jump = tn(&y_hi.neg_ref()).div_rem(&tn(&slope)).0.max(Nat::ONE);
        let Some(cand) = hi.sub_checked(&jump).filter(|x| x > &lo) else {
            break;
        };
        let y_cand = Si::eval_newton(c, &cand);
        if y_cand.is_positive() {
            lo = cand;
            break;
        }
        (hi, y_hi) = (cand, y_cand);
    }
    while lo.add_u64(1) < hi {
        let mid = lo.add_ref(&hi).div_rem_u64(2).0;
        if Si::eval_newton(c, &mid).is_positive() {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    lo
}

fn solve_high_degree_pos(c: &[Si], cap: &Nat) -> Option<Nat> {
    let (mut offset, mut rem_cap, mut cur) = (Nat::ZERO, cap.clone(), c.to_vec());
    for _ in 0..(2 * c.len() + 2) {
        let eff = eff_degree(&cur);
        if eff <= 2 {
            return same_sign_pos(&cur[..=eff], &rem_cap).map(|h| offset.add_ref(&h));
        }
        if cur[1..=eff].iter().all(|ci| !ci.is_negative()) {
            return None;
        }
        if cur[1..=eff].iter().all(|ci| !ci.is_positive()) {
            let hi = tighten_monotone_upper(&cur[..=eff], &rem_cap);
            return Some(offset.add_ref(&solve_monotone_pos(&cur[..=eff], &hi, true)));
        }
        if cur[1].is_zero() {
            if rem_cap.is_zero() {
                return Some(offset);
            }
            (0..eff).for_each(|i| cur[i] = cur[i].add_ref(&cur[i + 1]));
            (offset, rem_cap) = (offset.add_u64(1), sub1(&rem_cap));
            continue;
        }
        let deriv_h = same_sign_horizon(
            &NewtonPoly {
                c: cur[1..=eff].to_vec(),
            },
            &rem_cap,
        );
        let turn = if cur[1].is_positive() {
            deriv_h?.add_u64(1)
        } else {
            let Some(hd) = deriv_h else {
                return Some(offset.add_ref(&solve_monotone_pos(&cur[..=eff], &rem_cap, false)));
            };
            let t = hd.add_u64(1).min_ref(&rem_cap).clone();
            if !Si::eval_newton(&cur[..=eff], &t).is_positive() {
                return Some(offset.add_ref(&solve_monotone_pos(&cur[..=eff], &t, true)));
            }
            t
        };
        if turn >= rem_cap {
            return Some(offset.add_ref(&rem_cap));
        }
        (offset, rem_cap, cur) = (
            offset.add_ref(&turn),
            rem_cap.sub_checked(&turn).unwrap(),
            recenter_newton(&cur[..=eff], &turn),
        );
    }
    Some(offset)
}
