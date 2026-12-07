use blind_bigint::BitBudget;
use blind_ir::CompactOp;
use rustc_hash::FxHashMap;

use crate::d0::leaf_matrix::{BddBuilder, LeafMatrix, LeafNode};
use crate::d0::matrix::NatMatrix;
use crate::types::EvalError;

/// Maximum relevant variables handled by the symbolic ADD/MTBDD `LeafMatrix` compiler.
pub const MAX_SYMBOLIC_LEAF_REL_VARS: usize = 64;
/// Maximum internal BDD / MTBDD nodes permitted during symbolic compilation or composition.
pub const MAX_BDD_NODES: usize = 2048;

const BDD_FALSE: u32 = 0;
const BDD_TRUE: u32 = 1;

/// Reduced ordered Boolean BDD arena (variable order `0 < 1 < ... < width - 1`).
struct BoolBdd {
    nodes: Vec<(u32, u32, u32)>, // (var, lo, hi); slots 0 & 1 are FALSE / TRUE sentinels
    unique: FxHashMap<(u32, u32, u32), u32>,
    and_memo: FxHashMap<(u32, u32), u32>,
    or_memo: FxHashMap<(u32, u32), u32>,
    not_memo: FxHashMap<u32, u32>,
    max_nodes: usize,
}

impl BoolBdd {
    fn new(max_nodes: usize) -> Self {
        Self {
            nodes: vec![(u32::MAX, 0, 0), (u32::MAX, 1, 1)],
            unique: FxHashMap::default(),
            and_memo: FxHashMap::default(),
            or_memo: FxHashMap::default(),
            not_memo: FxHashMap::default(),
            max_nodes: max_nodes.max(2),
        }
    }

    #[inline]
    fn top_var(&self, id: u32) -> u32 {
        self.nodes[id as usize].0
    }

    #[inline]
    fn cofactor(&self, id: u32, var: u32) -> (u32, u32) {
        let (v, lo, hi) = self.nodes[id as usize];
        if v == var {
            (lo, hi)
        } else {
            (id, id)
        }
    }

    fn mk(&mut self, var: u32, lo: u32, hi: u32) -> Option<u32> {
        if lo == hi {
            return Some(lo);
        }
        let key = (var, lo, hi);
        if let Some(&id) = self.unique.get(&key) {
            return Some(id);
        }
        if self.nodes.len() >= self.max_nodes {
            return None;
        }
        let id = self.nodes.len() as u32;
        self.nodes.push(key);
        self.unique.insert(key, id);
        Some(id)
    }

    #[inline]
    fn var(&mut self, v: u32) -> Option<u32> {
        self.mk(v, BDD_FALSE, BDD_TRUE)
    }

    fn not(&mut self, a: u32) -> Option<u32> {
        if a == BDD_FALSE {
            return Some(BDD_TRUE);
        }
        if a == BDD_TRUE {
            return Some(BDD_FALSE);
        }
        if let Some(&cached) = self.not_memo.get(&a) {
            return Some(cached);
        }
        let (v, lo, hi) = self.nodes[a as usize];
        let nlo = self.not(lo)?;
        let nhi = self.not(hi)?;
        let res = self.mk(v, nlo, nhi)?;
        self.not_memo.insert(a, res);
        Some(res)
    }

    fn and(&mut self, a: u32, b: u32) -> Option<u32> {
        if a == BDD_FALSE || b == BDD_FALSE {
            return Some(BDD_FALSE);
        }
        if a == BDD_TRUE {
            return Some(b);
        }
        if b == BDD_TRUE || a == b {
            return Some(a);
        }
        let key = (a.min(b), a.max(b));
        if let Some(&cached) = self.and_memo.get(&key) {
            return Some(cached);
        }
        let top = self.top_var(a).min(self.top_var(b));
        let (a0, a1) = self.cofactor(a, top);
        let (b0, b1) = self.cofactor(b, top);
        let lo = self.and(a0, b0)?;
        let hi = self.and(a1, b1)?;
        let res = self.mk(top, lo, hi)?;
        self.and_memo.insert(key, res);
        Some(res)
    }

    fn or(&mut self, a: u32, b: u32) -> Option<u32> {
        if a == BDD_TRUE || b == BDD_TRUE {
            return Some(BDD_TRUE);
        }
        if a == BDD_FALSE {
            return Some(b);
        }
        if b == BDD_FALSE || a == b {
            return Some(a);
        }
        let key = (a.min(b), a.max(b));
        if let Some(&cached) = self.or_memo.get(&key) {
            return Some(cached);
        }
        let top = self.top_var(a).min(self.top_var(b));
        let (a0, a1) = self.cofactor(a, top);
        let (b0, b1) = self.cofactor(b, top);
        let lo = self.or(a0, b0)?;
        let hi = self.or(a1, b1)?;
        let res = self.mk(top, lo, hi)?;
        self.or_memo.insert(key, res);
        Some(res)
    }
}

struct SymbolicCtx<'a> {
    ops: &'a [CompactOp],
    width: usize,
    bdd: &'a BoolBdd,
    builder: BddBuilder,
    max_nodes: usize,
    words: usize,
    leaf_sig_cache: FxHashMap<Vec<u64>, usize>,
    expand_memo: FxHashMap<Vec<u32>, usize>,
}

impl<'a> SymbolicCtx<'a> {
    fn expand(&mut self, guards: Vec<u32>) -> Option<usize> {
        if self.builder.node_count() > self.max_nodes
            || self.expand_memo.len() > self.max_nodes.saturating_mul(8)
        {
            return None;
        }
        let mut top = u32::MAX;
        for &g in &guards {
            top = top.min(self.bdd.top_var(g));
        }
        if top == u32::MAX {
            let mut sig = vec![0u64; self.words];
            for (idx, &g) in guards.iter().enumerate() {
                if g == BDD_TRUE {
                    sig[idx / 64] |= 1u64 << (idx % 64);
                }
            }
            if let Some(&leaf_id) = self.leaf_sig_cache.get(&sig) {
                return Some(leaf_id);
            }
            let active: Vec<CompactOp> = self
                .ops
                .iter()
                .enumerate()
                .filter(|(idx, _)| guards[*idx] == BDD_TRUE)
                .map(|(_, op)| CompactOp::from_slices(op.src_slice(), &[], op.target_slice()))
                .collect();
            let leaf_id = self
                .builder
                .mk_leaf(NatMatrix::from_d0_ops(&active, self.width));
            if self.builder.node_count() > self.max_nodes {
                return None;
            }
            self.leaf_sig_cache.insert(sig, leaf_id);
            return Some(leaf_id);
        }
        if let Some(&cached) = self.expand_memo.get(&guards) {
            return Some(cached);
        }
        let mut g_zero = Vec::with_capacity(guards.len());
        let mut g_pos = Vec::with_capacity(guards.len());
        for &g in &guards {
            let (z, p) = self.bdd.cofactor(g, top);
            g_zero.push(z);
            g_pos.push(p);
        }
        let lo = self.expand(g_zero)?;
        let hi = self.expand(g_pos)?;
        let id = self.builder.mk_branch(top, lo, hi);
        if self.builder.node_count() > self.max_nodes {
            return None;
        }
        self.expand_memo.insert(guards, id);
        Some(id)
    }
}

/// Compile a guarded D0 pass (`ops`, `width`) into its canonical ROBDD [`LeafMatrix`]
/// using symbolic Boolean BDD propagation + memoized Shannon expansion (no `2^r` enumeration).
///
/// Produces bit-identical `LeafMatrix` and `LeafMatrixHash` to the truth-table compiler
/// for every `rel <= 8`, while scaling up to `max_relevant_vars <= 64` bounded by `max_bdd_nodes`.
#[must_use]
pub fn compile_leaf_matrix_symbolic(
    ops: &[CompactOp],
    width: usize,
    max_relevant_vars: usize,
    max_bdd_nodes: usize,
) -> Option<LeafMatrix> {
    if width == 0 || ops.iter().any(CompactOp::is_delta) {
        return None;
    }
    let in_bounds = ops.iter().all(|op| {
        op.src_slice()
            .iter()
            .chain(op.guard_slice())
            .chain(op.target_slice())
            .all(|&v| (v as usize) < width)
    });
    if !in_bounds {
        return None;
    }

    let mut rel = vec![false; width];
    for op in ops.iter().rev() {
        if op.target_slice().iter().any(|&t| rel[t as usize]) {
            for &s in op.src_slice() {
                rel[s as usize] = true;
            }
        }
        for &g in op.guard_slice() {
            rel[g as usize] = true;
        }
    }
    let rel_count = rel.iter().filter(|&&b| b).count();
    let cap = max_relevant_vars.min(MAX_SYMBOLIC_LEAF_REL_VARS);
    if rel_count > cap {
        return None;
    }

    if rel_count == 0 {
        let mut builder = BddBuilder::new(width);
        let leaf = builder.mk_leaf(NatMatrix::from_d0_ops(ops, width));
        return Some(builder.canonicalize(leaf));
    }

    let bdd_cap = max_bdd_nodes.max(64);
    let mut bdd = BoolBdd::new(bdd_cap);
    let mut pos = vec![BDD_FALSE; width];
    let mut live = vec![BDD_TRUE; width];
    for (v, is_rel) in rel.iter().copied().enumerate() {
        if is_rel {
            pos[v] = bdd.var(v as u32)?;
        }
    }

    let mut guard_bdds = Vec::with_capacity(ops.len());
    for op in ops {
        let s_u32 = op.sources[0];
        let s = s_u32 as usize;
        if op.target_slice() == [s_u32] {
            guard_bdds.push(BDD_FALSE);
            continue;
        }
        let mut g_bdd = BDD_TRUE;
        for &g in op.guard_slice() {
            g_bdd = bdd.and(g_bdd, pos[g as usize])?;
        }

        // Row `s` is identically zero iff `live[s] == FALSE`; gating `g_bdd` by `live[s]`
        // preserves the exact matrix M(m) for all masks while collapsing dead downstream cascades.
        let s_live = live[s];
        let eff_g = if s_live == BDD_FALSE {
            BDD_FALSE
        } else if g_bdd == BDD_TRUE {
            BDD_TRUE
        } else {
            bdd.and(g_bdd, s_live)?
        };
        guard_bdds.push(eff_g);

        let self_target = op.target_slice().contains(&s_u32);
        let fire_live = if s_live == BDD_FALSE {
            BDD_FALSE
        } else {
            bdd.and(g_bdd, s_live)?
        };
        if !self_target && s_live != BDD_FALSE {
            let not_g = bdd.not(g_bdd)?;
            live[s] = bdd.and(s_live, not_g)?;
        }
        if fire_live != BDD_FALSE {
            for &t in op.target_slice() {
                if t != s_u32 {
                    live[t as usize] = bdd.or(live[t as usize], fire_live)?;
                }
            }
        }

        let touches_rel = rel[s] || op.target_slice().iter().any(|&t| rel[t as usize]);
        if !touches_rel {
            continue;
        }
        let s_old = pos[s];
        let fire_pos = bdd.and(g_bdd, s_old)?;
        if rel[s] && !self_target {
            let not_g = bdd.not(g_bdd)?;
            pos[s] = bdd.and(s_old, not_g)?;
        }
        for &t in op.target_slice() {
            if t != s_u32 && rel[t as usize] {
                pos[t as usize] = bdd.or(pos[t as usize], fire_pos)?;
            }
        }
    }

    let mut ctx = SymbolicCtx {
        ops,
        width,
        bdd: &bdd,
        builder: BddBuilder::new(width),
        max_nodes: bdd_cap,
        words: ops.len().div_ceil(64).max(1),
        leaf_sig_cache: FxHashMap::default(),
        expand_memo: FxHashMap::default(),
    };
    let root = ctx.expand(guard_bdds)?;
    Some(ctx.builder.canonicalize(root))
}

/// Return the sorted, deduplicated list of semantically essential guard variables in `lm`.
///
/// Because `lm` is a reduced ordered BDD (`if_zero != if_pos`), a variable is semantically
/// essential if and only if it appears as a reachable `LeafNode::Branch`.
#[must_use]
pub fn essential_vars(lm: &LeafMatrix) -> Vec<u32> {
    if lm.nodes.is_empty() || lm.root >= lm.nodes.len() {
        return Vec::new();
    }
    let mut seen = vec![false; lm.nodes.len()];
    let mut stack = vec![lm.root];
    let mut vars = Vec::new();
    while let Some(idx) = stack.pop() {
        if seen[idx] {
            continue;
        }
        seen[idx] = true;
        if let LeafNode::Branch {
            var,
            if_zero,
            if_pos,
        } = lm.nodes[idx]
        {
            vars.push(var);
            stack.push(if_zero);
            stack.push(if_pos);
        }
    }
    vars.sort_unstable();
    vars.dedup();
    vars
}

/// Restrict guaranteed-zero input variables (`zero_inputs`) and zero out ignored output rows
/// (`dead_outputs`), then re-canonicalize into a minimal ROBDD `LeafMatrix`.
#[must_use]
pub fn normalize_dead_ports(
    lm: &LeafMatrix,
    zero_inputs: &[u32],
    dead_outputs: &[u32],
) -> LeafMatrix {
    let w = lm.width;
    let mut zero_in = vec![false; w];
    for &v in zero_inputs {
        if (v as usize) < w {
            zero_in[v as usize] = true;
        }
    }
    let mut dead_out = vec![false; w];
    for &r in dead_outputs {
        if (r as usize) < w {
            dead_out[r as usize] = true;
        }
    }
    let mut builder = BddBuilder::new(w);
    let mut memo: FxHashMap<usize, usize> = FxHashMap::default();

    fn walk(
        lm: &LeafMatrix,
        idx: usize,
        zero_in: &[bool],
        dead_out: &[bool],
        builder: &mut BddBuilder,
        memo: &mut FxHashMap<usize, usize>,
    ) -> usize {
        if let Some(&cached) = memo.get(&idx) {
            return cached;
        }
        let res = match &lm.nodes[idx] {
            LeafNode::Branch {
                var,
                if_zero,
                if_pos,
            } => {
                if zero_in[*var as usize] {
                    walk(lm, *if_zero, zero_in, dead_out, builder, memo)
                } else {
                    let lo = walk(lm, *if_zero, zero_in, dead_out, builder, memo);
                    let hi = walk(lm, *if_pos, zero_in, dead_out, builder, memo);
                    builder.mk_branch(*var, lo, hi)
                }
            }
            LeafNode::Leaf { mat, .. } => {
                let w = mat.rows;
                let mut data = mat.data.clone();
                for r in 0..w {
                    if dead_out[r] {
                        for c in 0..w {
                            data[r * w + c] = blind_bigint::Nat::ZERO;
                        }
                    } else {
                        for (c, &is_z) in zero_in.iter().enumerate() {
                            if is_z {
                                data[r * w + c] = blind_bigint::Nat::ZERO;
                            }
                        }
                    }
                }
                builder.mk_leaf(NatMatrix::from_dense(w, w, data))
            }
        };
        memo.insert(idx, res);
        res
    }

    let root = walk(lm, lm.root, &zero_in, &dead_out, &mut builder, &mut memo);
    builder.canonicalize(root)
}

/// Restrict guaranteed-zero input variables only (convenience wrapper over [`normalize_dead_ports`]).
#[must_use]
pub fn restrict_zero_vars(lm: &LeafMatrix, zero_vars: &[u32]) -> LeafMatrix {
    normalize_dead_ports(lm, zero_vars, &[])
}

struct ComposeCtx<'a> {
    first: &'a LeafMatrix,
    second: &'a LeafMatrix,
    second_ess: Vec<u32>,
    budget: &'a BitBudget,
    max_nodes: usize,
    bdd: BoolBdd,
    builder: BddBuilder,
    ite_memo: FxHashMap<(u32, usize, usize), usize>,
    walk_a_memo: FxHashMap<usize, usize>,
}

impl<'a> ComposeCtx<'a> {
    fn ite_leaf(&mut self, cond: u32, hi: usize, lo: usize) -> Option<usize> {
        if cond == BDD_FALSE || hi == lo {
            return Some(lo);
        }
        if cond == BDD_TRUE {
            return Some(hi);
        }
        let key = (cond, hi, lo);
        if let Some(&cached) = self.ite_memo.get(&key) {
            return Some(cached);
        }
        if self.builder.node_count() > self.max_nodes
            || self.ite_memo.len() > self.max_nodes.saturating_mul(8)
        {
            return None;
        }
        let top = self
            .bdd
            .top_var(cond)
            .min(self.builder.top_var(hi))
            .min(self.builder.top_var(lo));
        let (c0, c1) = self.bdd.cofactor(cond, top);
        let (h0, h1) = self.builder.cofactor(hi, top);
        let (l0, l1) = self.builder.cofactor(lo, top);
        let r0 = self.ite_leaf(c0, h0, l0)?;
        let r1 = self.ite_leaf(c1, h1, l1)?;
        let id = self.builder.mk_branch(top, r0, r1);
        if self.builder.node_count() > self.max_nodes {
            return None;
        }
        self.ite_memo.insert(key, id);
        Some(id)
    }

    fn eval_second_on_leaf(
        &mut self,
        node_b: usize,
        mat_a: &NatMatrix,
        row_bdds: &[Option<u32>],
        memo_b: &mut FxHashMap<usize, usize>,
    ) -> Result<Option<usize>, EvalError> {
        if let Some(&cached) = memo_b.get(&node_b) {
            return Ok(Some(cached));
        }
        let res = match &self.second.nodes[node_b] {
            LeafNode::Leaf { mat: mat_b, .. } => {
                let prod = mat_b.mul_mat(mat_a, self.budget)?;
                let id = self.builder.mk_leaf(prod);
                if self.builder.node_count() > self.max_nodes {
                    return Ok(None);
                }
                id
            }
            LeafNode::Branch {
                var,
                if_zero,
                if_pos,
            } => {
                let Some(cond) = row_bdds[*var as usize] else {
                    return Ok(None);
                };
                if cond == BDD_FALSE {
                    let Some(id) = self.eval_second_on_leaf(*if_zero, mat_a, row_bdds, memo_b)?
                    else {
                        return Ok(None);
                    };
                    id
                } else if cond == BDD_TRUE {
                    let Some(id) = self.eval_second_on_leaf(*if_pos, mat_a, row_bdds, memo_b)?
                    else {
                        return Ok(None);
                    };
                    id
                } else {
                    let Some(lo) = self.eval_second_on_leaf(*if_zero, mat_a, row_bdds, memo_b)?
                    else {
                        return Ok(None);
                    };
                    let Some(hi) = self.eval_second_on_leaf(*if_pos, mat_a, row_bdds, memo_b)?
                    else {
                        return Ok(None);
                    };
                    let Some(id) = self.ite_leaf(cond, hi, lo) else {
                        return Ok(None);
                    };
                    id
                }
            }
        };
        memo_b.insert(node_b, res);
        Ok(Some(res))
    }

    fn walk_first(&mut self, node_a: usize) -> Result<Option<usize>, EvalError> {
        if let Some(&cached) = self.walk_a_memo.get(&node_a) {
            return Ok(Some(cached));
        }
        let res = match &self.first.nodes[node_a] {
            LeafNode::Leaf { mat: mat_a, .. } => {
                let w = self.first.width;
                let mut row_bdds = vec![None; w];
                for &r in &self.second_ess {
                    let ru = r as usize;
                    let mut cond = BDD_FALSE;
                    for c in 0..w {
                        if !mat_a.get(ru, c).is_zero() {
                            let Some(vc) = self.bdd.var(c as u32) else {
                                return Ok(None);
                            };
                            let Some(next_c) = self.bdd.or(cond, vc) else {
                                return Ok(None);
                            };
                            cond = next_c;
                        }
                    }
                    row_bdds[ru] = Some(cond);
                }
                let mut memo_b = FxHashMap::default();
                let Some(id) =
                    self.eval_second_on_leaf(self.second.root, mat_a, &row_bdds, &mut memo_b)?
                else {
                    return Ok(None);
                };
                id
            }
            LeafNode::Branch {
                var,
                if_zero,
                if_pos,
            } => {
                let Some(lo) = self.walk_first(*if_zero)? else {
                    return Ok(None);
                };
                let Some(hi) = self.walk_first(*if_pos)? else {
                    return Ok(None);
                };
                let Some(v_bdd) = self.bdd.var(*var) else {
                    return Ok(None);
                };
                let Some(id) = self.ite_leaf(v_bdd, hi, lo) else {
                    return Ok(None);
                };
                id
            }
        };
        self.walk_a_memo.insert(node_a, res);
        Ok(Some(res))
    }
}

/// Exact closed composition `second ∘ first` in the `LeafMatrix` algebra:
/// `(second ∘ first)(x) = second(first(x))` for every state `x ∈ ℕ^width`.
///
/// Returns `Ok(None)` if intermediate BDD/MTBDD node counts exceed `max_bdd_nodes`.
pub fn compose_step(
    first: &LeafMatrix,
    second: &LeafMatrix,
    budget: &BitBudget,
    max_bdd_nodes: usize,
) -> Result<Option<LeafMatrix>, EvalError> {
    if first.width != second.width || first.width == 0 {
        return Err(EvalError::InvalidInput(format!(
            "LeafMatrix composition width mismatch: {} vs {}",
            first.width, second.width
        )));
    }
    let cap = max_bdd_nodes.max(64);
    let mut ctx = ComposeCtx {
        first,
        second,
        second_ess: essential_vars(second),
        budget,
        max_nodes: cap,
        bdd: BoolBdd::new(cap),
        builder: BddBuilder::new(first.width),
        ite_memo: FxHashMap::default(),
        walk_a_memo: FxHashMap::default(),
    };
    let Some(root) = ctx.walk_first(first.root)? else {
        return Ok(None);
    };
    Ok(Some(ctx.builder.canonicalize(root)))
}
