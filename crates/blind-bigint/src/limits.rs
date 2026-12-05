use core::fmt;

/// Preventive resource limits checked BEFORE allocating giant bigints or matrices.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BitBudget {
    pub max_value_bits: Option<u64>,
    pub max_matrix_cells: usize,
    pub max_matrix_bits: u64,
}

impl Default for BitBudget {
    fn default() -> Self {
        Self {
            max_value_bits: Some(1 << 20), // 1 Mbit per value by default
            max_matrix_cells: 1 << 20,
            max_matrix_bits: 1 << 28, // 256 Mbit aggregate matrix bound
        }
    }
}

impl BitBudget {
    #[must_use]
    pub const fn unbounded() -> Self {
        Self {
            max_value_bits: None,
            max_matrix_cells: usize::MAX,
            max_matrix_bits: u64::MAX,
        }
    }

    #[inline]
    pub fn check_value_bits(&self, bits: u64) -> Result<(), LimitError> {
        if let Some(limit) = self.max_value_bits {
            if bits > limit {
                return Err(LimitError::ValueBitsExceeded { bits, limit });
            }
        }
        Ok(())
    }

    #[inline]
    pub fn check_pow_bits(&self, base_bits: u64, exp: u64) -> Result<(), LimitError> {
        if base_bits <= 1 || exp <= 1 {
            return Ok(());
        }
        if let Some(limit) = self.max_value_bits {
            // Lower bound on bit-length of x^exp where bit_len(x) = base_bits >= 2:
            // x >= 2^(base_bits - 1) => x^exp >= 2^((base_bits - 1) * exp)
            let min_bits = (base_bits - 1).saturating_mul(exp).saturating_add(1);
            if min_bits > limit {
                return Err(LimitError::ValueBitsExceeded {
                    bits: min_bits,
                    limit,
                });
            }
        }
        Ok(())
    }

    #[inline]
    pub fn check_matrix_dims(&self, rows: usize, cols: usize) -> Result<usize, LimitError> {
        let cells = rows
            .checked_mul(cols)
            .ok_or(LimitError::MatrixCellsExceeded {
                cells: usize::MAX,
                limit: self.max_matrix_cells,
            })?;
        if cells > self.max_matrix_cells {
            return Err(LimitError::MatrixCellsExceeded {
                cells,
                limit: self.max_matrix_cells,
            });
        }
        Ok(cells)
    }

    #[inline]
    pub fn check_matrix_bits(&self, total_bits: u64) -> Result<(), LimitError> {
        if total_bits > self.max_matrix_bits {
            return Err(LimitError::MatrixBitsExceeded {
                bits: total_bits,
                limit: self.max_matrix_bits,
            });
        }
        Ok(())
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum LimitError {
    ValueBitsExceeded { bits: u64, limit: u64 },
    MatrixCellsExceeded { cells: usize, limit: usize },
    MatrixBitsExceeded { bits: u64, limit: u64 },
    MemoryBudgetExceeded { needed: usize, limit: usize },
}

impl fmt::Display for LimitError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::ValueBitsExceeded { bits, limit } => {
                write!(f, "integer bit limit exceeded ({bits} > {limit})")
            }
            Self::MatrixCellsExceeded { cells, limit } => {
                write!(f, "matrix cell limit exceeded ({cells} > {limit})")
            }
            Self::MatrixBitsExceeded { bits, limit } => {
                write!(f, "matrix aggregate bit limit exceeded ({bits} > {limit})")
            }
            Self::MemoryBudgetExceeded { needed, limit } => {
                write!(f, "RAM budget exceeded ({needed} > {limit})")
            }
        }
    }
}

impl std::error::Error for LimitError {}
