use core::cmp::Ordering;
use core::fmt;
use core::hash::{Hash, Hasher};
use core::ops::{Add, Mul};
use num_bigint::BigUint;
use num_integer::Integer;
use num_traits::{One, ToPrimitive, Zero};

use crate::limits::{BitBudget, LimitError};

/// Exact nonnegative integer with Small-Value Optimization (inline `u64`).
///
/// Invariant: any value `<= u64::MAX` MUST be stored as `Nat::Small(u64)`.
#[derive(Clone, Debug)]
pub enum Nat {
    Small(u64),
    Big(Box<BigUint>),
}

impl Nat {
    pub const ZERO: Self = Self::Small(0);
    pub const ONE: Self = Self::Small(1);

    #[inline]
    #[must_use]
    pub const fn from_u64(v: u64) -> Self {
        Self::Small(v)
    }

    #[inline]
    #[must_use]
    pub fn from_u128(v: u128) -> Self {
        if let Ok(s) = u64::try_from(v) {
            Self::Small(s)
        } else {
            Self::Big(Box::new(BigUint::from(v)))
        }
    }

    #[inline]
    #[must_use]
    pub fn from_biguint(b: BigUint) -> Self {
        if let Some(s) = b.to_u64() {
            Self::Small(s)
        } else {
            Self::Big(Box::new(b))
        }
    }

    #[inline]
    #[must_use]
    pub fn is_zero(&self) -> bool {
        matches!(self, Self::Small(0))
    }

    #[inline]
    #[must_use]
    pub fn is_one(&self) -> bool {
        matches!(self, Self::Small(1))
    }

    #[inline]
    #[must_use]
    pub fn to_u64(&self) -> Option<u64> {
        match self {
            Self::Small(v) => Some(*v),
            Self::Big(_) => None,
        }
    }

    #[inline]
    #[must_use]
    pub fn to_u128(&self) -> Option<u128> {
        match self {
            Self::Small(v) => Some(*v as u128),
            Self::Big(b) => b.to_u128(),
        }
    }

    #[inline]
    #[must_use]
    pub fn to_usize(&self) -> Option<usize> {
        self.to_u64().and_then(|v| usize::try_from(v).ok())
    }

    #[inline]
    #[must_use]
    pub fn bit_len(&self) -> u64 {
        match self {
            Self::Small(v) => (64 - v.leading_zeros()) as u64,
            Self::Big(b) => b.bits(),
        }
    }

    /// Extra heap bytes allocated by this `Nat` beyond `size_of::<Nat>()`.
    #[inline]
    #[must_use]
    pub fn heap_bytes(&self) -> usize {
        match self {
            Self::Small(_) => 0,
            Self::Big(b) => {
                let bytes = b.bits().div_ceil(8) as usize;
                bytes.max(8) + core::mem::size_of::<BigUint>()
            }
        }
    }

    #[must_use]
    pub fn to_biguint(&self) -> BigUint {
        match self {
            Self::Small(v) => BigUint::from(*v),
            Self::Big(b) => (**b).clone(),
        }
    }

    #[inline]
    pub fn add_assign_ref(&mut self, rhs: &Self) {
        match (self, rhs) {
            (Self::Small(a), Self::Small(b)) => {
                if let Some(sum) = a.checked_add(*b) {
                    *a = sum;
                } else {
                    let sum = (*a as u128) + (*b as u128);
                    *self_rebind_big(a) = Self::from_u128(sum);
                }
            }
            (lhs, rhs) => {
                *lhs = lhs.add_ref(rhs);
            }
        }
    }

    #[inline]
    #[must_use]
    pub fn add_ref(&self, rhs: &Self) -> Self {
        match (self, rhs) {
            (Self::Small(a), Self::Small(b)) => match a.checked_add(*b) {
                Some(sum) => Self::Small(sum),
                None => Self::from_u128((*a as u128) + (*b as u128)),
            },
            (Self::Small(0), r) => r.clone(),
            (l, Self::Small(0)) => l.clone(),
            (Self::Small(a), Self::Big(b)) => Self::Big(Box::new(&**b + *a)),
            (Self::Big(a), Self::Small(b)) => Self::Big(Box::new(&**a + *b)),
            (Self::Big(a), Self::Big(b)) => Self::Big(Box::new(&**a + &**b)),
        }
    }

    #[inline]
    #[must_use]
    pub fn add_u64(&self, rhs: u64) -> Self {
        match self {
            Self::Small(a) => match a.checked_add(rhs) {
                Some(sum) => Self::Small(sum),
                None => Self::from_u128((*a as u128) + (rhs as u128)),
            },
            Self::Big(a) => Self::Big(Box::new(&**a + rhs)),
        }
    }

    #[inline]
    #[must_use]
    pub fn sub_checked(&self, rhs: &Self) -> Option<Self> {
        match (self, rhs) {
            (Self::Small(a), Self::Small(b)) => a.checked_sub(*b).map(Self::Small),
            (Self::Small(_), Self::Big(_)) => None,
            (Self::Big(a), Self::Small(b)) => Some(Self::from_biguint(&**a - *b)),
            (Self::Big(a), Self::Big(b)) => {
                if **a < **b {
                    None
                } else {
                    Some(Self::from_biguint(&**a - &**b))
                }
            }
        }
    }

    #[inline]
    #[must_use]
    pub fn sub_u64_checked(&self, rhs: u64) -> Option<Self> {
        match self {
            Self::Small(a) => a.checked_sub(rhs).map(Self::Small),
            Self::Big(a) => Some(Self::from_biguint(&**a - rhs)),
        }
    }

    #[inline]
    #[must_use]
    pub fn mul_ref(&self, rhs: &Self) -> Self {
        match (self, rhs) {
            (Self::Small(0), _) | (_, Self::Small(0)) => Self::ZERO,
            (Self::Small(1), r) => r.clone(),
            (l, Self::Small(1)) => l.clone(),
            (Self::Small(a), Self::Small(b)) => match a.checked_mul(*b) {
                Some(prod) => Self::Small(prod),
                None => Self::from_u128((*a as u128) * (*b as u128)),
            },
            (Self::Small(a), Self::Big(b)) => Self::Big(Box::new(&**b * *a)),
            (Self::Big(a), Self::Small(b)) => Self::Big(Box::new(&**a * *b)),
            (Self::Big(a), Self::Big(b)) => Self::Big(Box::new(&**a * &**b)),
        }
    }

    pub fn checked_mul_budget(&self, rhs: &Self, budget: &BitBudget) -> Result<Self, LimitError> {
        if self.is_zero() || rhs.is_zero() {
            return Ok(Self::ZERO);
        }
        let min_bits = self.bit_len() + rhs.bit_len() - 1;
        budget.check_value_bits(min_bits)?;
        let res = self.mul_ref(rhs);
        budget.check_value_bits(res.bit_len())?;
        Ok(res)
    }

    pub fn pow_u64_budget(&self, mut exp: u64, budget: &BitBudget) -> Result<Self, LimitError> {
        if exp == 0 || self.is_one() {
            return Ok(Self::ONE);
        }
        if self.is_zero() {
            return Ok(Self::ZERO);
        }
        if exp == 1 {
            budget.check_value_bits(self.bit_len())?;
            return Ok(self.clone());
        }
        budget.check_pow_bits(self.bit_len(), exp)?;
        let mut base = self.clone();
        let mut acc = Self::ONE;
        while exp > 0 {
            if exp & 1 == 1 {
                acc = acc.checked_mul_budget(&base, budget)?;
            }
            exp >>= 1;
            if exp > 0 {
                base = base.checked_mul_budget(&base, budget)?;
            }
        }
        Ok(acc)
    }

    pub fn pow_nat_budget(&self, exp: &Self, budget: &BitBudget) -> Result<Self, LimitError> {
        if exp.is_zero() || self.is_one() {
            return Ok(Self::ONE);
        }
        if self.is_zero() {
            return Ok(Self::ZERO);
        }
        let Some(e) = exp.to_u64() else {
            // Base >= 2 and exp >= 2^64 exceeds any feasible bit budget unless budget is unbounded.
            if let Some(limit) = budget.max_value_bits {
                return Err(LimitError::ValueBitsExceeded {
                    bits: u64::MAX,
                    limit,
                });
            }
            panic!("exponent >= 2^64 cannot fit in addressable memory");
        };
        self.pow_u64_budget(e, budget)
    }

    #[inline]
    #[must_use]
    pub fn div_rem_u64(&self, divisor: u64) -> (Self, u64) {
        assert!(divisor > 0, "division by zero");
        match self {
            Self::Small(a) => (Self::Small(a / divisor), a % divisor),
            Self::Big(b) => {
                let d = BigUint::from(divisor);
                let (q, r) = b.div_rem(&d);
                (Self::from_biguint(q), r.to_u64().unwrap_or(0))
            }
        }
    }

    #[inline]
    #[must_use]
    pub fn div_rem(&self, divisor: &Self) -> (Self, Self) {
        assert!(!divisor.is_zero(), "division by zero");
        match (self, divisor) {
            (Self::Small(a), Self::Small(b)) => (Self::Small(a / b), Self::Small(a % b)),
            (Self::Small(_), Self::Big(_)) => (Self::ZERO, self.clone()),
            (Self::Big(a), Self::Small(b)) => {
                let (q, r) = a.div_rem(&BigUint::from(*b));
                (Self::from_biguint(q), Self::from_biguint(r))
            }
            (Self::Big(a), Self::Big(b)) => {
                let (q, r) = a.div_rem(b);
                (Self::from_biguint(q), Self::from_biguint(r))
            }
        }
    }

    #[inline]
    #[must_use]
    pub fn gcd(&self, other: &Self) -> Self {
        match (self, other) {
            (Self::Small(a), Self::Small(b)) => Self::Small(gcd_u64(*a, *b)),
            _ => Self::from_biguint(self.to_biguint().gcd(&other.to_biguint())),
        }
    }

    #[inline]
    #[must_use]
    pub fn min_ref<'a>(&'a self, other: &'a Self) -> &'a Self {
        if self <= other {
            self
        } else {
            other
        }
    }

    #[must_use]
    pub fn from_le_bytes(bytes: &[u8]) -> Self {
        if bytes.len() <= 8 {
            let mut buf = [0u8; 8];
            buf[..bytes.len()].copy_from_slice(bytes);
            Self::Small(u64::from_le_bytes(buf))
        } else {
            Self::from_biguint(BigUint::from_bytes_le(bytes))
        }
    }

    #[must_use]
    pub fn to_le_bytes(&self) -> Vec<u8> {
        match self {
            Self::Small(0) => Vec::new(),
            Self::Small(v) => {
                let bytes = v.to_le_bytes();
                let len = 8 - (v.leading_zeros() as usize / 8);
                bytes[..len].to_vec()
            }
            Self::Big(b) => b.to_bytes_le(),
        }
    }

    pub fn from_decimal_str(s: &str) -> Result<Self, String> {
        if s.is_empty() || !s.bytes().all(|b| b.is_ascii_digit()) {
            return Err(format!("invalid nonnegative decimal integer: {s:?}"));
        }
        if let Ok(v) = s.parse::<u64>() {
            return Ok(Self::Small(v));
        }
        let b = BigUint::parse_bytes(s.as_bytes(), 10)
            .ok_or_else(|| format!("invalid decimal integer: {s:?}"))?;
        Ok(Self::from_biguint(b))
    }

    #[must_use]
    pub fn to_decimal_string(&self) -> String {
        match self {
            Self::Small(v) => v.to_string(),
            Self::Big(b) => b.to_str_radix(10),
        }
    }
}

#[inline]
const fn gcd_u64(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        let r = a % b;
        a = b;
        b = r;
    }
    a
}

// Helper for Small->Big promotion inside add_assign_ref without borrow-checker friction.
#[inline]
fn self_rebind_big(_: &mut u64) -> &mut Nat {
    unreachable!()
}

impl Nat {
    #[inline]
    pub fn add_assign_owned(&mut self, rhs: &Self) {
        if let (Self::Small(a), Self::Small(b)) = (&mut *self, rhs) {
            if let Some(sum) = a.checked_add(*b) {
                *a = sum;
                return;
            }
            let sum = (*a as u128) + (*b as u128);
            *self = Self::from_u128(sum);
            return;
        }
        *self = self.add_ref(rhs);
    }

    #[inline]
    pub fn sub_assign_ref(&mut self, rhs: &Self) {
        if let (Self::Small(a), Self::Small(b)) = (&mut *self, rhs) {
            *a = a.checked_sub(*b).expect("Nat underflow");
            return;
        }
        *self = self.sub_checked(rhs).expect("Nat underflow");
    }
}

impl Default for Nat {
    fn default() -> Self {
        Self::ZERO
    }
}

impl PartialEq for Nat {
    #[inline]
    fn eq(&self, other: &Self) -> bool {
        match (self, other) {
            (Self::Small(a), Self::Small(b)) => a == b,
            (Self::Big(a), Self::Big(b)) => a == b,
            _ => false, // Normalized invariant guarantees Small and Big are disjoint.
        }
    }
}

impl Eq for Nat {}

impl PartialOrd for Nat {
    #[inline]
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for Nat {
    #[inline]
    fn cmp(&self, other: &Self) -> Ordering {
        match (self, other) {
            (Self::Small(a), Self::Small(b)) => a.cmp(b),
            (Self::Small(_), Self::Big(_)) => Ordering::Less,
            (Self::Big(_), Self::Small(_)) => Ordering::Greater,
            (Self::Big(a), Self::Big(b)) => a.cmp(b),
        }
    }
}

impl Hash for Nat {
    #[inline]
    fn hash<H: Hasher>(&self, state: &mut H) {
        match self {
            Self::Small(v) => {
                0u8.hash(state);
                v.hash(state);
            }
            Self::Big(b) => {
                1u8.hash(state);
                b.hash(state);
            }
        }
    }
}

impl fmt::Display for Nat {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Small(v) => write!(f, "{v}"),
            Self::Big(b) => write!(f, "{b}"),
        }
    }
}

impl From<u64> for Nat {
    #[inline]
    fn from(v: u64) -> Self {
        Self::Small(v)
    }
}

impl From<u32> for Nat {
    #[inline]
    fn from(v: u32) -> Self {
        Self::Small(v as u64)
    }
}

impl From<usize> for Nat {
    #[inline]
    fn from(v: usize) -> Self {
        Self::Small(v as u64)
    }
}

impl From<u128> for Nat {
    #[inline]
    fn from(v: u128) -> Self {
        Self::from_u128(v)
    }
}

impl Add for Nat {
    type Output = Self;
    #[inline]
    fn add(self, rhs: Self) -> Self {
        self.add_ref(&rhs)
    }
}

impl Add<&Nat> for &Nat {
    type Output = Nat;
    #[inline]
    fn add(self, rhs: &Nat) -> Nat {
        self.add_ref(rhs)
    }
}

impl Mul for Nat {
    type Output = Self;
    #[inline]
    fn mul(self, rhs: Self) -> Self {
        self.mul_ref(&rhs)
    }
}

impl Mul<&Nat> for &Nat {
    type Output = Nat;
    #[inline]
    fn mul(self, rhs: &Nat) -> Nat {
        self.mul_ref(rhs)
    }
}

impl Zero for Nat {
    fn zero() -> Self {
        Self::ZERO
    }
    fn is_zero(&self) -> bool {
        Nat::is_zero(self)
    }
}

impl One for Nat {
    fn one() -> Self {
        Self::ONE
    }
}
