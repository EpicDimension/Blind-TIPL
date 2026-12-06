pub mod crt;
pub mod guard_flow;
pub mod leaf_matrix;
pub mod matrix;
pub mod power;
pub mod scc;
pub mod support;
pub mod synthesis;

pub use crt::{ComponentOrbitPlan, CrtQueryResult, CrtQueryResult128, MAX_COMP_ORBIT};
pub use guard_flow::{GuardFlowPlan, PredicateEvalResult};
pub use leaf_matrix::{
    compile_leaf_matrix, format_leaf_matrix, parse_leaf_matrix, synthesize_leaf_matrix, LeafMatrix,
    LeafMatrixHash, LeafNode,
};
pub use matrix::{MatrixHash, NatMatrix};
pub use power::{
    apply_cayley_hamilton, should_use_cayley_hamilton, try_apply_unipotent_power,
    CayleyHamiltonPlan, MatrixPowerCache, MatrixPowerPlan, PreparedMatrix, TransientPeelPlan,
    UnipotentPlan,
};
pub use scc::try_apply_scc_power;
pub use support::{MaskKey, SupportGraph, SupportHash, SupportMatrix, SupportNode};
pub use synthesis::{shortest_matrix_word, synthesize_matrix, MatrixSynthesis};
