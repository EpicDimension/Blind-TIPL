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
}
