use blind_bigint::{BitBudget, Nat};
use blind_ir::{classify_l0_topology, L0Topology, RegionIr};
use std::sync::Arc;

use crate::d0::{MaskKey, MatrixHash, NatMatrix, SupportGraph, SupportHash};
use crate::types::{EvalError, StopResult};

/// Cached structural & algebraic summary of a child `RegionIr` keyed by `IrHash`.
#[derive(Clone, Debug)]
pub enum ChildSummary {
    /// Pure unguarded D0 child: `x' = M * x` for every pass.
    PureD0 {
        mat_hash: MatrixHash,
        support_hash: SupportHash,
        /// True when `(M - I)^2 == 0`, so `M^k = I + k * (M - I)` for all `k`.
        is_unipotent_order2: bool,
    },
    /// General child (has guards, deltas, or nested calls): delegates with `ChildSummary` + L0/hierarchy engine.
    General { topology: Option<L0Topology> },
}

impl ChildSummary {
    #[must_use]
    pub fn approx_bytes(&self) -> usize {
        core::mem::size_of::<Self>()
    }
}

/// Inspect a `RegionIr` and build its reusable `ChildSummary` (and register its matrix/support if PureD0).
pub fn build_child_summary<F>(region: &RegionIr, mut intern_matrix: F) -> ChildSummary
where
    F: FnMut(NatMatrix) -> (MatrixHash, SupportHash, Arc<NatMatrix>),
{
    if let Some(ops) = region.flat_ops() {
        let topo = classify_l0_topology(ops, region.width);
        if matches!(topo, L0Topology::PureD0) && !region.has_guards {
            let mat = NatMatrix::from_d0_ops(ops, region.width);
            let is_uni2 = is_unipotent_order_two(&mat);
            let (mat_hash, support_hash, _) = intern_matrix(mat);
            return ChildSummary::PureD0 {
                mat_hash,
                support_hash,
                is_unipotent_order2: is_uni2,
            };
        }
        return ChildSummary::General {
            topology: Some(topo),
        };
    }
    ChildSummary::General { topology: None }
}

/// Check if `(M - I)^2 == 0` (meaning `M^k = I + k*(M - I)` cleanly, e.g. pure adders/transfers).
#[must_use]
pub fn is_unipotent_order_two(m: &NatMatrix) -> bool {
    let n = m.rows;
    if n != m.cols {
        return false;
    }
    // Compute N = M - I in SignedInt? Even simpler: check N^2 == 0 directly with i128!
    // Wait: if coefficients are large, fallback to false safely (only needed as fast check).
    let mut nmat = vec![0i128; n * n];
    for r in 0..n {
        for c in 0..n {
            let Some(v) = m.get(r, c).to_u64() else {
                return false;
            };
            let iv = v as i128;
            nmat[r * n + c] = if r == c { iv - 1 } else { iv };
        }
    }
    for r in 0..n {
        for c in 0..n {
            let mut sum = 0i128;
            for k in 0..n {
                let Some(prod) = nmat[r * n + k].checked_mul(nmat[k * n + c]) else {
                    return false;
                };
                sum = match sum.checked_add(prod) {
                    Some(s) => s,
                    None => return false,
                };
            }
            if sum != 0 {
                return false;
            }
        }
    }
    true
}

/// Fast execution of `PureD0` child inside a `CALL(timer, guard_opt, counter_opt, child)`.
pub fn eval_pure_d0_call(
    mat: &NatMatrix,
    sgraph: &mut SupportGraph,
    sub_state: &mut Vec<Nat>,
    budget_passes: &Nat,
    guard_local: Option<usize>,
    bit_budget: &BitBudget,
) -> Result<Nat, EvalError> {
    if budget_passes.is_zero() {
        return Ok(Nat::ZERO);
    }
    let executed = if let Some(gl) = guard_local {
        let start_mask = MaskKey::from_state(sub_state);
        match sgraph.first_zero(&start_mask, gl) {
            StopResult::Found(k_zero) if &k_zero <= budget_passes => k_zero,
            _ => budget_passes.clone(),
        }
    } else {
        budget_passes.clone()
    };
    if !executed.is_zero() {
        *sub_state = mat.apply_power(sub_state, &executed, bit_budget)?;
    }
    Ok(executed)
}
