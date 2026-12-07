pub mod limits;
pub mod nat;
pub mod signed;

pub use limits::{BitBudget, LimitError};
pub use nat::Nat;
pub use signed::SignedInt;

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn small_big_normalization_and_arithmetic() {
        let max = Nat::from_u64(u64::MAX);
        assert_eq!(max.to_u64(), Some(u64::MAX));
        assert_eq!(max.heap_bytes(), 0);

        let one_more = max.add_u64(1);
        assert_eq!(one_more.to_u64(), None);
        assert_eq!(one_more.to_u128(), Some(u64::MAX as u128 + 1));

        let back = one_more.sub_u64_checked(1).unwrap();
        assert_eq!(back, max);
        assert_eq!(back.to_u64(), Some(u64::MAX));
        assert_eq!(back.heap_bytes(), 0);
    }

    #[test]
    fn decimal_and_le_roundtrip() {
        let cases = [
            "0",
            "1",
            "18446744073709551615",
            "18446744073709551616",
            "340282366920938463463374607431768211456",
        ];
        for s in cases {
            let n = Nat::from_decimal_str(s).unwrap();
            assert_eq!(n.to_decimal_string(), s);
            let bytes = n.to_le_bytes();
            let decoded = Nat::from_le_bytes(&bytes);
            assert_eq!(decoded, n);
        }
    }

    #[test]
    fn pow_respects_budget_before_allocating() {
        let budget = BitBudget {
            max_value_bits: Some(1024),
            ..BitBudget::default()
        };
        let two = Nat::from_u64(2);
        let ok = two.pow_u64_budget(1023, &budget).unwrap();
        assert_eq!(ok.bit_len(), 1024);

        let err = two.pow_u64_budget(1024, &budget).unwrap_err();
        assert!(matches!(err, LimitError::ValueBitsExceeded { .. }));

        let huge_err = Nat::from_u64(3)
            .pow_u64_budget(10_000_000_000, &budget)
            .unwrap_err();
        assert!(matches!(huge_err, LimitError::ValueBitsExceeded { .. }));
    }

    #[test]
    fn newton_polynomial_exact() {
        // Triangular numbers T(k) = k*(k+1)/2 = 0 + 1*C(k,1) + 1*C(k,2)
        let diffs = [
            SignedInt::from_i64(0),
            SignedInt::from_i64(1),
            SignedInt::from_i64(1),
        ];
        for k in 0u64..20 {
            let val = SignedInt::eval_newton(&diffs, &Nat::from_u64(k));
            assert_eq!(val, SignedInt::from_i64((k * (k + 1) / 2) as i64));
        }
    }

    #[test]
    fn div_rem_u64_and_in_place_boundaries() {
        let budget = BitBudget::default();
        let big512 = Nat::from_u64(2)
            .pow_u64_budget(512, &budget)
            .unwrap()
            .add_u64(0xDEAD_BEEF_CAFE_BABE);
        let nums = [
            Nat::ZERO,
            Nat::ONE,
            Nat::from_u64(u32::MAX as u64),
            Nat::from_u64(u64::MAX),
            Nat::from_u128(u64::MAX as u128 + 1),
            Nat::from_u128(u128::MAX),
            big512,
        ];
        let divs = [
            1u64,
            2,
            3,
            7,
            11,
            64,
            1u64 << 32,
            u32::MAX as u64,
            (u32::MAX as u64) + 1,
            (u32::MAX as u64) + 15,
            1u64 << 63,
            u64::MAX - 58,
            u64::MAX,
        ];
        for n in &nums {
            for &d in &divs {
                let (q, r) = n.div_rem_u64(d);
                assert!(r < d);
                // Reconstruct: q * d + r == n
                let check = q.mul_ref(&Nat::from_u64(d)).add_u64(r);
                assert_eq!(check, *n, "div_rem_u64 failed for d={d}");
                // Normalization invariant: q <= u64::MAX MUST be Small
                if q <= Nat::from_u64(u64::MAX) {
                    assert!(q.to_u64().is_some(), "Big not demoted to Small");
                }
                // div_rem(&Nat::Small(d)) matches
                let (q2, r2) = n.div_rem(&Nat::from_u64(d));
                assert_eq!((&q2, &r2), (&q, &Nat::from_u64(r)));
                // In-place div_rem_u64_assign matches
                let mut n_mut = n.clone();
                let r3 = n_mut.div_rem_u64_assign(d);
                assert_eq!((&n_mut, r3), (&q, r));
                if n_mut <= Nat::from_u64(u64::MAX) {
                    assert!(n_mut.to_u64().is_some());
                }
                // In-place div_u64_assign matches
                let mut n_mut2 = n.clone();
                n_mut2.div_u64_assign(d);
                assert_eq!(n_mut2, q);
            }
        }
    }

    #[test]
    fn in_place_add_sub_mul_and_fused_mul_add_boundaries() {
        let vals = [
            Nat::ZERO,
            Nat::ONE,
            Nat::from_u64(2),
            Nat::from_u64(u64::MAX - 1),
            Nat::from_u64(u64::MAX),
            Nat::from_u128(u64::MAX as u128 + 1),
            Nat::from_u128(u128::MAX),
        ];
        for a in &vals {
            for b in &vals {
                let exp_add = a.add_ref(b);
                let mut x1 = a.clone();
                x1.add_assign_owned(b);
                assert_eq!(x1, exp_add);
                let mut x2 = a.clone();
                x2.add_assign_ref(b);
                assert_eq!(x2, exp_add);
                let mut x3 = a.clone();
                x3.add_assign_val(b.clone());
                assert_eq!(x3, exp_add);

                let exp_mul = a.mul_ref(b);
                let mut m1 = a.clone();
                m1.mul_assign_ref(b);
                assert_eq!(m1, exp_mul);

                if a >= b {
                    let exp_sub = a.sub_checked(b).unwrap();
                    let mut s1 = a.clone();
                    s1.sub_assign_ref(b);
                    assert_eq!(s1, exp_sub);
                    if s1 <= Nat::from_u64(u64::MAX) {
                        assert!(s1.to_u64().is_some());
                    }
                }
            }
            for f in [0u64, 1, 2, 3, 7, u64::MAX] {
                for base in &vals {
                    let exp = a.add_ref(&base.mul_ref(&Nat::from_u64(f)));
                    let mut got = a.clone();
                    got.add_mul_u64_assign(base, f);
                    assert_eq!(got, exp, "add_mul_u64_assign mismatch f={f}");
                    if got <= Nat::from_u64(u64::MAX) {
                        assert!(got.to_u64().is_some());
                    }
                }
            }
        }
        // Explicitly test Big -> Small demotion on sub_u64_assign
        let mut edge = Nat::from_u128(u64::MAX as u128 + 5);
        edge.sub_u64_assign(5);
        assert_eq!(edge.to_u64(), Some(u64::MAX));
    }
}
