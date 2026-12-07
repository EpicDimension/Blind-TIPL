//! `LeafMatrix v2` — Edge-Factored Matrix Decision Diagram (`EFMDD`) for wide `GuardedD0` (L5).
//!
//! Grounded in:
//! - Lai, Pedram & Vrudhula (`EVBDD`, IEEE TCAD 1996),
//! - Babar & Miner (`MEDDLY`, QEST 2010),
//! - Vinkhuijzen et al. (`LIMDD`, *Quantum* 2023).
//!
//! Strictly preserves `LeafMatrix` v1 (`leaf_matrix.rs` / `leaf_algebra.rs`) and `LeafMatrixHash`
//! bit-identical for `rel <= 8`. For wide guarded D0 programs (`k = 11..=64` independent or
//! chained additive guards where MTBDD v1 hits `2^k` leaves and aborts at `MAX_BDD_NODES = 2048`),
//! `EdgeDd` factors elementary sparse row-transfer operators onto diagram edges, compiling `k`
//! independent additive guards into `O(k)` nodes and `1` single terminal (`Identity`).

use blind_bigint::{BitBudget, Nat};
use blind_ir::{CompactOp, Hasher128};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::d0::matrix::NatMatrix;
use crate::d0::support::MaskKey;
use crate::literal::check_state_budget;
use crate::types::EvalError;

/// Maximum internal nodes permitted in an `EdgeDd`.
pub const MAX_EDGE_DD_NODES: usize = 4096;
/// Terminal node index representing the identity matrix `I`.
pub const EDGE_DD_TERMINAL: u32 = 0;

/// Content-addressed 128-bit canonical hash of an `EdgeDd` (distinct namespace from `LeafMatrixHash`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct EdgeDdHash(pub [u8; 16]);

/// Elementary D0 transfer operator carried on an `EdgeDd` edge.
///
/// Represents an ordered sequence of unguarded D0 row-transfer ops `(src -> targets)` applied
/// sequentially (`op[0]`, then `op[1]`, ...). Empty slice = identity operator `I`.
#[derive(Debug, Clone, PartialEq, Eq, Hash, Default)]
pub struct EdgeOp {
    pub ops: SmallVec<[CompactOp; 2]>,
}

impl EdgeOp {
    #[must_use]
    pub fn identity() -> Self {
        Self {
            ops: SmallVec::new(),
        }
    }

    #[must_use]
    pub fn single(op: CompactOp) -> Self {
        let mut ops = SmallVec::new();
        ops.push(CompactOp::from_slices(
            op.src_slice(),
            &[],
            op.target_slice(),
        ));
        Self { ops }
    }

    #[inline]
    #[must_use]
    pub fn is_identity(&self) -> bool {
        self.ops.is_empty()
    }

    /// Compose `self` followed by `after` (`apply(self)`, then `apply(after)`).
    #[must_use]
    pub fn then(&self, after: &Self) -> Self {
        if self.is_identity() {
            return after.clone();
        }
        if after.is_identity() {
            return self.clone();
        }
        let mut ops = SmallVec::with_capacity(self.ops.len() + after.ops.len());
        ops.extend_from_slice(&self.ops);
        ops.extend_from_slice(&after.ops);
        Self { ops }
    }

    /// Apply this edge operator in-place to a `Nat` state vector.
    pub fn apply_state_in_place(&self, state: &mut [Nat]) {
        for op in &self.ops {
            let s = op.sources[0] as usize;
            let amt = std::mem::take(&mut state[s]);
            if !amt.is_zero() {
                for &t in op.target_slice() {
                    state[t as usize].add_assign_ref(&amt);
                }
            }
        }
    }

    /// Apply this edge operator in-place to a Boolean support mask (`width <= 128`).
    pub fn apply_mask_in_place(&self, mask: &mut MaskKey) {
        for op in &self.ops {
            let s = op.sources[0] as usize;
            if mask.test(s) {
                let word_idx = s / 64;
                if word_idx < mask.words.len() {
                    mask.words[word_idx] &= !(1u64 << (s % 64));
                }
                for &t in op.target_slice() {
                    mask.set(t as usize);
                }
            }
        }
    }

    /// Apply this edge operator in-place to dense matrix rows (`rows[r * w + c]`).
    fn apply_matrix_rows(&self, dense: &mut [Nat], width: usize) {
        for op in &self.ops {
            let s = op.sources[0] as usize;
            let src_row: Vec<Nat> = (0..width)
                .map(|c| std::mem::take(&mut dense[s * width + c]))
                .collect();
            for &t in op.target_slice() {
                let ti = t as usize;
                for (c, v) in src_row.iter().enumerate() {
                    if !v.is_zero() {
                        dense[ti * width + c].add_assign_ref(v);
                    }
                }
            }
        }
    }
}

/// Directed edge in an `EdgeDd`: applies `op` BEFORE descending to `target`.
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub struct EdgeRef {
    pub op: EdgeOp,
    pub target: u32,
}

/// Internal node of an `EdgeDd`.
///
/// Canonical invariant (`EVBDD` / `LIMDD`):
/// - `lo.op` is ALWAYS `EdgeOp::identity()` whenever `lo.op` and `hi.op` share a common prefix,
///   factoring common work upward onto incoming edges.
/// - `lo != hi` (no redundant decision nodes).
#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum EdgeNode {
    /// Single terminal node (index 0): represents the identity transformation `I`.
    Terminal,
    /// Decision on initial Boolean support of `var` (`state[var] == 0 => lo`, `> 0 => hi`).
    Branch { var: u32, lo: EdgeRef, hi: EdgeRef },
}

/// Edge-Factored Matrix Decision Diagram (`EFMDD`) representing a guarded D0 pass over `N^W`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EdgeDd {
    pub width: usize,
    pub nodes: Vec<EdgeNode>,
    pub root: EdgeRef,
    pub hash: EdgeDdHash,
}

impl EdgeDd {
    /// Number of nodes (including the single `Terminal` node).
    #[inline]
    #[must_use]
    pub fn node_count(&self) -> usize {
        self.nodes.len()
    }

    /// Evaluate one pass on `initial` in `O(path_len)` elementary ops without materializing `W x W` matrices.
    pub fn apply_state(&self, initial: &[Nat], budget: &BitBudget) -> Result<Vec<Nat>, EvalError> {
        let mask = MaskKey::from_state(initial);
        let mut state = initial.to_vec();
        let mut cur = &self.root;
        loop {
            cur.op.apply_state_in_place(&mut state);
            match &self.nodes[cur.target as usize] {
                EdgeNode::Terminal => break,
                EdgeNode::Branch { var, lo, hi } => {
                    cur = if mask.test(*var as usize) { hi } else { lo };
                }
            }
        }
        check_state_budget(&state, budget)?;
        Ok(state)
    }

    /// Propagate Boolean support mask in `O(path_len)`.
    #[must_use]
    pub fn eval_support(&self, initial_mask: &MaskKey) -> MaskKey {
        let mut cur_mask = initial_mask.clone();
        let mut cur = &self.root;
        loop {
            cur.op.apply_mask_in_place(&mut cur_mask);
            match &self.nodes[cur.target as usize] {
                EdgeNode::Terminal => break,
                EdgeNode::Branch { var, lo, hi } => {
                    cur = if initial_mask.test(*var as usize) {
                        hi
                    } else {
                        lo
                    };
                }
            }
        }
        cur_mask
    }

    /// Materialize the exact `NatMatrix` for a specific initial support `mask` in `O(path_len * W)`.
    #[must_use]
    pub fn eval_matrix(&self, initial_mask: &MaskKey) -> NatMatrix {
        let w = self.width;
        let mut dense = vec![Nat::ZERO; w * w];
        for i in 0..w {
            dense[i * w + i] = Nat::ONE;
        }
        let mut cur = &self.root;
        loop {
            cur.op.apply_matrix_rows(&mut dense, w);
            match &self.nodes[cur.target as usize] {
                EdgeNode::Terminal => break,
                EdgeNode::Branch { var, lo, hi } => {
                    cur = if initial_mask.test(*var as usize) {
                        hi
                    } else {
                        lo
                    };
                }
            }
        }
        NatMatrix::from_dense(w, w, dense)
    }
}

struct EdgeDdBuilder {
    width: usize,
    nodes: Vec<EdgeNode>,
    unique: FxHashMap<(u32, EdgeRef, EdgeRef), u32>,
    max_nodes: usize,
}

impl EdgeDdBuilder {
    fn new(width: usize, max_nodes: usize) -> Self {
        Self {
            width,
            nodes: vec![EdgeNode::Terminal],
            unique: FxHashMap::default(),
            max_nodes: max_nodes.max(2),
        }
    }

    /// Canonical EVBDD/LIMDD node constructor:
    /// - Factors the longest common prefix of `lo.op` and `hi.op` onto the returned `EdgeRef`.
    /// - Collapses `lo == hi` directly to `lo`.
    /// - Deduplicates structurally identical nodes via `unique`.
    fn mk(&mut self, var: u32, mut lo: EdgeRef, mut hi: EdgeRef) -> Option<EdgeRef> {
        // Factor longest common prefix of `lo.op` and `hi.op` upward.
        let common = lo
            .op
            .ops
            .iter()
            .zip(hi.op.ops.iter())
            .take_while(|(a, b)| a == b)
            .count();
        let mut prefix = EdgeOp::identity();
        if common > 0 {
            prefix.ops.extend_from_slice(&lo.op.ops[..common]);
            lo.op = EdgeOp {
                ops: SmallVec::from_slice(&lo.op.ops[common..]),
            };
            hi.op = EdgeOp {
                ops: SmallVec::from_slice(&hi.op.ops[common..]),
            };
        }
        if lo == hi {
            return Some(EdgeRef {
                op: prefix.then(&lo.op),
                target: lo.target,
            });
        }
        let key = (var, lo.clone(), hi.clone());
        let id = if let Some(&existing) = self.unique.get(&key) {
            existing
        } else {
            if self.nodes.len() >= self.max_nodes {
                return None;
            }
            let id = self.nodes.len() as u32;
            self.nodes.push(EdgeNode::Branch { var, lo, hi });
            self.unique.insert(key, id);
            id
        };
        Some(EdgeRef {
            op: prefix,
            target: id,
        })
    }

    fn finish(self, root: EdgeRef) -> EdgeDd {
        let mut h = Hasher128::new();
        h.write_bytes(b"blind-edge-dd-v2");
        h.write_u64(self.width as u64);
        h.write_u64(self.nodes.len() as u64);
        hash_edge_ref(&mut h, &root);
        for node in &self.nodes {
            match node {
                EdgeNode::Terminal => h.write_u8(0),
                EdgeNode::Branch { var, lo, hi } => {
                    h.write_u8(1);
                    h.write_u32(*var);
                    hash_edge_ref(&mut h, lo);
                    hash_edge_ref(&mut h, hi);
                }
            }
        }
        EdgeDd {
            width: self.width,
            nodes: self.nodes,
            root,
            hash: EdgeDdHash(h.finish().0),
        }
    }
}

fn hash_edge_ref(h: &mut Hasher128, e: &EdgeRef) {
    h.write_u32(e.target);
    h.write_u64(e.op.ops.len() as u64);
    for op in &e.op.ops {
        h.write_u8(op.nsrc);
        h.write_u8(op.ntarget);
        for &v in op.src_slice() {
            h.write_u32(v);
        }
        for &v in op.target_slice() {
            h.write_u32(v);
        }
    }
}

/// Compile a flat `GuardedD0` program into a canonical Edge-Factored Matrix Decision Diagram (`EdgeDd`).
///
/// Supports two exact modes:
/// 1. **Linear-size `O(L)` compilation** whenever every guard variable `g` is unmodified before
///    the instruction that reads it (covers all `k <= 64` independent or layered additive guards!).
/// 2. **Exact dynamic-guard compilation** (tracking Boolean support expressions through prior
///    mutations) when guards are written before being tested, subject to `max_nodes`.
///
/// Returns `None` if `ops` contains deltas or exceeds `max_nodes`.
#[must_use]
pub fn compile_edge_dd(
    ops: &[CompactOp],
    width: usize,
    max_nodes: Option<usize>,
) -> Option<EdgeDd> {
    if width == 0 || ops.iter().any(CompactOp::is_delta) {
        return None;
    }
    let cap = max_nodes.unwrap_or(MAX_EDGE_DD_NODES);
    let mut b = EdgeDdBuilder::new(width, cap);

    // Check whether every guard variable tested at step `i` is unmodified by ops `0..i`.
    let mut written_before = vec![false; width];
    let mut all_guards_initial = true;
    for op in ops {
        if op.guard_slice().iter().any(|&g| written_before[g as usize]) {
            all_guards_initial = false;
            break;
        }
        written_before[op.sources[0] as usize] = true;
        for &t in op.target_slice() {
            written_before[t as usize] = true;
        }
    }

    if all_guards_initial {
        // Reverse single-pass exact O(L) EFMDD compilation!
        // Each guarded op adds at most `nguard` (1 or 2) nodes and NEVER explodes into 2^k leaves!
        let mut cur = EdgeRef {
            op: EdgeOp::identity(),
            target: EDGE_DD_TERMINAL,
        };
        for op in ops.iter().rev() {
            let step_op = EdgeOp::single(*op);
            match op.nguard {
                0 => {
                    cur = EdgeRef {
                        op: step_op.then(&cur.op),
                        target: cur.target,
                    };
                }
                1 => {
                    let g0 = op.guards[0];
                    let lo = cur.clone();
                    let hi = EdgeRef {
                        op: step_op.then(&cur.op),
                        target: cur.target,
                    };
                    cur = b.mk(g0, lo, hi)?;
                }
                2 => {
                    let (g0, g1) = (op.guards[0], op.guards[1]);
                    let (v_hi, v_lo) = if g0 < g1 { (g0, g1) } else { (g1, g0) };
                    let inner_hi = EdgeRef {
                        op: step_op.then(&cur.op),
                        target: cur.target,
                    };
                    let inner = b.mk(v_lo, cur.clone(), inner_hi)?;
                    cur = b.mk(v_hi, cur, inner)?;
                }
                _ => return None,
            }
        }
        return Some(b.finish(cur));
    }

    // Dynamic-guard mode (when an op writes/clears a guard tested by a later op):
    // Track symbolic Boolean support of each variable via small DNF/BDD? For compact
    // dynamic-guard programs (distinct variables tested <= 12), recursively branch on
    // initial support of the first undecided variable affecting the active guard!
    let mut guard_vars_init: Vec<u32> = Vec::new();
    collect_guard_cone_vars(ops, width, &mut guard_vars_init);
    if guard_vars_init.len() > 12 {
        return None;
    }
    let mut fixed = vec![0i8; width]; // 0 = unknown, -1 = zero, +1 = positive
    let root = build_dynamic_edge_dd(&mut b, ops, &guard_vars_init, 0, &mut fixed)?;
    Some(b.finish(root))
}

fn collect_guard_cone_vars(ops: &[CompactOp], width: usize, out: &mut Vec<u32>) {
    let mut needed = vec![false; width];
    for op in ops.iter().rev() {
        let writes_needed =
            needed[op.sources[0] as usize] || op.target_slice().iter().any(|&t| needed[t as usize]);
        if writes_needed {
            needed[op.sources[0] as usize] = true;
            for &g in op.guard_slice() {
                needed[g as usize] = true;
            }
        }
        for &g in op.guard_slice() {
            needed[g as usize] = true;
        }
    }
    for (v, &n) in needed.iter().enumerate() {
        if n {
            out.push(v as u32);
        }
    }
}

fn build_dynamic_edge_dd(
    b: &mut EdgeDdBuilder,
    ops: &[CompactOp],
    vars: &[u32],
    idx: usize,
    fixed: &mut [i8],
) -> Option<EdgeRef> {
    if idx == vars.len() {
        // All guard-cone initial supports are fixed: trace exact Boolean support through `ops`
        // and collect the exact sequence of fired unguarded elementary ops!
        let mut pos = vec![false; b.width];
        for (v, &f) in fixed.iter().enumerate() {
            pos[v] = f > 0;
        }
        let mut fired = EdgeOp::identity();
        for op in ops {
            let ok = op.guard_slice().iter().all(|&g| pos[g as usize]);
            if ok {
                let s = op.sources[0] as usize;
                fired.ops.push(CompactOp::from_slices(
                    op.src_slice(),
                    &[],
                    op.target_slice(),
                ));
                if pos[s] {
                    pos[s] = false;
                    for &t in op.target_slice() {
                        pos[t as usize] = true;
                    }
                }
            }
        }
        return Some(EdgeRef {
            op: fired,
            target: EDGE_DD_TERMINAL,
        });
    }
    let v = vars[idx];
    fixed[v as usize] = -1;
    let lo = build_dynamic_edge_dd(b, ops, vars, idx + 1, fixed)?;
    fixed[v as usize] = 1;
    let hi = build_dynamic_edge_dd(b, ops, vars, idx + 1, fixed)?;
    fixed[v as usize] = 0;
    b.mk(v, lo, hi)
}
