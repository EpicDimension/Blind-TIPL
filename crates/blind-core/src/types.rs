use blind_bigint::{BitBudget, LimitError, Nat};
use blind_codec::CodecError;
use core::fmt;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum StopResult {
    Found(Nat),
    UpTo(Nat),
    Never,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EvalResult {
    pub values: Vec<Nat>,
    pub steps: Nat,
    pub first_zero: StopResult,
    pub terminated: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum EvalError {
    Budget(LimitError),
    Codec(CodecError),
    InvalidInput(String),
}

impl From<LimitError> for EvalError {
    fn from(e: LimitError) -> Self {
        Self::Budget(e)
    }
}

impl From<CodecError> for EvalError {
    fn from(e: CodecError) -> Self {
        Self::Codec(e)
    }
}

impl fmt::Display for EvalError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Budget(e) => write!(f, "{e}"),
            Self::Codec(e) => write!(f, "{e}"),
            Self::InvalidInput(m) => write!(f, "invalid input: {m}"),
        }
    }
}

impl std::error::Error for EvalError {}

#[derive(Debug, Clone, Copy)]
pub struct PoolConfig {
    pub bit_budget: BitBudget,
    pub max_ram_bytes: usize,
    pub enable_dynamic_induction: bool,
    pub enable_hierarchy_induction: bool,
}

impl Default for PoolConfig {
    fn default() -> Self {
        Self {
            bit_budget: BitBudget::default(),
            max_ram_bytes: 256 * 1024 * 1024, // 256 MiB default RAM ceiling
            enable_dynamic_induction: true,
            enable_hierarchy_induction: true,
        }
    }
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct PoolStats {
    pub tracked_bytes: usize,
    pub max_ram_bytes: usize,
    pub ir_entries: usize,
    pub matrix_entries: usize,
    pub support_entries: usize,
    pub guard_face_entries: usize,
    pub summary_entries: usize,
    pub ir_hits: u64,
    pub ir_misses: u64,
    pub matrix_hits: u64,
    pub matrix_misses: u64,
    pub support_hits: u64,
    pub support_misses: u64,
    pub guard_face_hits: u64,
    pub guard_face_misses: u64,
    pub summary_hits: u64,
    pub summary_misses: u64,
    pub evictions: u64,
    pub disk_loads: u64,
    pub disk_saves: u64,
}
