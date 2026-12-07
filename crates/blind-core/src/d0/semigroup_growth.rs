//! Exact zero-float polynomial-time growth classifier for nonnegative integer matrix semigroups.
//!
//! Implements the exact finite / polynomial / exponential trichotomy for a finite matrix family
//! `Sigma = {M_1, ..., M_m} subset N^{W x W}` following:
//! - Mandel & Simon (TCS 1977): finite matrix semigroups (`Bounded`),
//! - Weber & Seidl (TCS 1991): EDA / IDA ambiguity criteria on weighted automata over `N`,
//! - Jungers, Protasov & Blondel (LAA 2008): exact polynomial-time classification of growth
//!   type `O(1)` vs `Theta(t^d)` vs `Omega(alpha^t)` over nonnegative integer matrices.
//!
//! Strictly zero floats; uses only exact integer arithmetic and graph reachability.

use blind_ir::CompactOp;

use crate::d0::leaf_algebra::{compile_leaf_matrix_symbolic, MAX_BDD_NODES};
use crate::d0::leaf_matrix::LeafNode;
use crate::d0::matrix::NatMatrix;

/// Exact asymptotic growth regime of a finite matrix semigroup `Sigma subset N^{W x W}`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum SemigroupGrowth {
    /// All products vanish after `<= W` steps (`M_{i_k} ... M_{i_1} = 0` for `k >= W`).
    Zero,
    /// Semigroup is finite: `max ||M_{i_1} ... M_{i_t}||_1 = O(1)` for all `t >= 0` (Mandel–Simon).
    Bounded,
    /// Tight polynomial growth `Theta(t^degree)` with `degree >= 1`.
    Polynomial(u32),
    /// Exponential growth `Omega(alpha^t)` for some `alpha > 1`.
    Exponential,
}

impl SemigroupGrowth {
    /// Returns `true` if `max ||prod||_1` grows at most polynomially (hence `O(d log T)` bits).
    #[inline]
    #[must_use]
    pub const fn is_at_most_polynomial(self) -> bool {
        !matches!(self, Self::Exponential)
    }

    /// Sound upper bound on the polynomial degree (`Some(0)` for `Zero`/`Bounded`, `None` for `Exponential`).
    #[inline]
    #[must_use]
    pub const fn poly_degree(self) -> Option<u32> {
        match self {
            Self::Zero | Self::Bounded => Some(0),
            Self::Polynomial(d) => Some(d),
            Self::Exponential => None,
        }
    }
}

/// Tarjan strongly connected components returned in reverse topological order
/// (edges go from higher SCC index to lower SCC index).
fn tarjan_scc(n: usize, adj: &[Vec<usize>]) -> (Vec<Vec<usize>>, Vec<usize>) {
    struct State<'a> {
        adj: &'a [Vec<usize>],
        idx: u32,
        indices: Vec<u32>,
        low: Vec<u32>,
        on_stack: Vec<bool>,
        stack: Vec<usize>,
        sccs: Vec<Vec<usize>>,
        v2s: Vec<usize>,
    }
    fn dfs(v: usize, st: &mut State<'_>) {
        st.indices[v] = st.idx;
        st.low[v] = st.idx;
        st.idx += 1;
        st.stack.push(v);
        st.on_stack[v] = true;
        for &w in &st.adj[v] {
            if st.indices[w] == u32::MAX {
                dfs(w, st);
                st.low[v] = st.low[v].min(st.low[w]);
            } else if st.on_stack[w] {
                st.low[v] = st.low[v].min(st.indices[w]);
            }
        }
        if st.low[v] == st.indices[v] {
            let sid = st.sccs.len();
            let mut comp = Vec::new();
            while let Some(u) = st.stack.pop() {
                st.on_stack[u] = false;
                st.v2s[u] = sid;
                comp.push(u);
                if u == v {
                    break;
                }
            }
            st.sccs.push(comp);
        }
    }
    let mut st = State {
        adj,
        idx: 0,
        indices: vec![u32::MAX; n],
        low: vec![0; n],
        on_stack: vec![false; n],
        stack: Vec::with_capacity(n),
        sccs: Vec::new(),
        v2s: vec![0; n],
    };
    for v in 0..n {
        if st.indices[v] == u32::MAX {
            dfs(v, &mut st);
        }
    }
    (st.sccs, st.v2s)
}

/// Directed multigraph edge from `src` (column) to `dst` (row) labeled by matrix index `mat_idx`
/// with weight `gt_one = (M[dst, src] >= 2)`.
#[derive(Clone, Copy, Debug)]
struct LabelEdge {
    mat_idx: u16,
    dst: u16,
    gt_one: bool,
}

/// Exact growth classifier over an explicit finite set of nonnegative square matrices.
///
/// Follows the Weber–Seidl / Jungers–Protasov–Blondel exact criteria:
/// 1. Any entry `>= 2` inside a non-trivial SCC of the union support graph => `Exponential`.
/// 2. Any SCC of the synchronized product graph `G x G` containing both a diagonal pair `(u, u)`
///    and an off-diagonal pair `(p, q)` (`p != q`) (EDA criterion) => `Exponential`.
/// 3. Otherwise, the growth is polynomial of degree `d` equal to the maximum number of
///    synchronized-cycle transitions across distinct states (IDA chain length) or `0` (`Bounded`).
#[must_use]
pub fn classify_semigroup_growth(matrices: &[NatMatrix]) -> SemigroupGrowth {
    if matrices.is_empty() {
        return SemigroupGrowth::Zero;
    }
    let w = matrices[0].rows;
    if w == 0 {
        return SemigroupGrowth::Zero;
    }
    debug_assert!(matrices.iter().all(|m| m.rows == w && m.cols == w));

    // Build union support graph G (flow c -> r when M[r, c] > 0) and per-matrix adjacency.
    let mut union_adj: Vec<Vec<usize>> = vec![Vec::new(); w];
    let mut edges_by_src: Vec<Vec<LabelEdge>> = vec![Vec::new(); w];
    for (mi, mat) in matrices.iter().enumerate() {
        let mat_idx = mi as u16;
        for c in 0..w {
            for r in 0..w {
                let entry = mat.get(r, c);
                if !entry.is_zero() {
                    if !union_adj[c].contains(&r) {
                        union_adj[c].push(r);
                    }
                    edges_by_src[c].push(LabelEdge {
                        mat_idx,
                        dst: r as u16,
                        gt_one: !entry.is_one(),
                    });
                }
            }
        }
    }

    classify_from_labeled_graph(w, &union_adj, &edges_by_src, matrices.len())
}

fn classify_from_labeled_graph(
    w: usize,
    union_adj: &[Vec<usize>],
    edges_by_src: &[Vec<LabelEdge>],
    num_mats: usize,
) -> SemigroupGrowth {
    let (sccs, v2s) = tarjan_scc(w, union_adj);
    let num_sccs = sccs.len();

    // Determine which SCCs have at least one internal edge (spectral radius >= 1),
    // and check rule (1): any entry >= 2 on an internal SCC edge => Exponential.
    let mut scc_has_cycle = vec![false; num_sccs];
    for (sid, comp) in sccs.iter().enumerate() {
        for &u in comp {
            for e in &edges_by_src[u] {
                let v = e.dst as usize;
                if v2s[v] == sid {
                    scc_has_cycle[sid] = true;
                    if e.gt_one {
                        return SemigroupGrowth::Exponential;
                    }
                }
            }
        }
    }

    if !scc_has_cycle.iter().any(|&c| c) {
        return SemigroupGrowth::Zero;
    }

    // Build per-(matrix, src) buckets for fast synchronized product graph construction.
    let mut by_mat_src: Vec<Vec<Vec<usize>>> = vec![vec![Vec::new(); w]; num_mats];
    for (u, es) in edges_by_src.iter().enumerate() {
        for e in es {
            by_mat_src[e.mat_idx as usize][u].push(e.dst as usize);
        }
    }

    // Guard against huge product graphs (for W > 48 fallback to sound conservative check).
    if w > 48 {
        return conservative_large_w_growth(w, &sccs, &v2s, &scc_has_cycle, union_adj, &by_mat_src);
    }

    // Rule (2) — Exact EDA check on synchronized product graph G x G:
    // Node id for pair (u, v) is u * w + v.
    let pn = w * w;
    let mut prod_adj: Vec<Vec<usize>> = vec![Vec::new(); pn];
    for mat_buckets in &by_mat_src {
        for u in 0..w {
            let us = &mat_buckets[u];
            if us.is_empty() {
                continue;
            }
            for (v, vs) in mat_buckets.iter().enumerate().take(w) {
                if vs.is_empty() {
                    continue;
                }
                let src_pair = u * w + v;
                for &u2 in us {
                    let base = u2 * w;
                    for &v2 in vs {
                        let dst_pair = base + v2;
                        if !prod_adj[src_pair].contains(&dst_pair) {
                            prod_adj[src_pair].push(dst_pair);
                        }
                    }
                }
            }
        }
    }

    let (prod_sccs, prod_v2s) = tarjan_scc(pn, &prod_adj);
    // An SCC of G x G containing both a diagonal vertex (u, u) and an off-diagonal (p, q)
    // certifies two distinct cycles on the same matrix word => M_w[u, u] >= 2 => Exponential!
    for comp in &prod_sccs {
        let mut has_diag = false;
        let mut has_off_diag = false;
        for &node in comp {
            let (u, v) = (node / w, node % w);
            if u == v {
                has_diag = true;
            } else {
                has_off_diag = true;
            }
            if has_diag && has_off_diag {
                return SemigroupGrowth::Exponential;
            }
        }
    }

    // No EDA => growth is at most polynomial!
    // Compute exact polynomial degree using two sound & exact mechanisms:
    // (a) Longest chain of unit-cycle SCCs in the union DAG (gives lower bound `chain - 1`), AND
    // (b) Intra-SCC / cross-SCC IDA chains: any non-trivial cycle on an off-diagonal pair (p, q)
    //     in G x G reachable from some diagonal (u, u) implies two synchronized cycles connected
    //     from p to q, contributing to polynomial degree.
    let mut dag_adj: Vec<Vec<usize>> = vec![Vec::new(); num_sccs];
    for (u, nbrs) in union_adj.iter().enumerate() {
        let su = v2s[u];
        for &v in nbrs {
            let sv = v2s[v];
            if su != sv && !dag_adj[su].contains(&sv) {
                dag_adj[su].push(sv);
            }
        }
    }
    // Tarjan SCCs are in reverse topological order: edges go from higher sid to lower sid.
    let mut best_chain = vec![0u32; num_sccs];
    for sid in 0..num_sccs {
        let mut max_down = 0u32;
        for &nxt in &dag_adj[sid] {
            max_down = max_down.max(best_chain[nxt]);
        }
        best_chain[sid] = max_down + u32::from(scc_has_cycle[sid]);
    }
    let scc_chain_deg = best_chain
        .iter()
        .copied()
        .max()
        .unwrap_or(0)
        .saturating_sub(1);

    // Check IDA in G x G: find all vertices reachable from any diagonal (u, u) in G x G,
    // and check if any non-trivial off-diagonal SCC of G x G is reachable.
    let mut diag_reach = vec![false; pn];
    let mut queue = Vec::with_capacity(pn);
    for u in 0..w {
        let d = u * w + u;
        diag_reach[d] = true;
        queue.push(d);
    }
    let mut qh = 0;
    while qh < queue.len() {
        let cur = queue[qh];
        qh += 1;
        for &nxt in &prod_adj[cur] {
            if !diag_reach[nxt] {
                diag_reach[nxt] = true;
                queue.push(nxt);
            }
        }
    }

    // Check which product SCCs are cyclic off-diagonal SCCs reachable from diagonal.
    let mut has_intra_scc_ida = false;
    let mut max_intra_deg = 0u32;
    for comp in &prod_sccs {
        let is_cyclic = comp.len() > 1 || (comp.len() == 1 && prod_adj[comp[0]].contains(&comp[0]));
        if !is_cyclic {
            continue;
        }
        let first = comp[0];
        let (u0, v0) = (first / w, first % w);
        if u0 == v0 || !diag_reach[first] {
            continue;
        }
        // Off-diagonal cyclic SCC reachable from diagonal!
        if v2s[u0] == v2s[v0] {
            has_intra_scc_ida = true;
            let b_len = sccs[v2s[u0]].len() as u32;
            max_intra_deg = max_intra_deg.max(b_len.saturating_sub(1).max(1));
        }
    }

    // Refine exact polynomial degree when all cyclic off-diagonal pairs are cross-SCC
    // (the overwhelming case): exact degree equals the longest chain of cyclic diagonal/unit
    // blocks connected by synchronized transitions!
    let _ = prod_v2s;
    let degree = if has_intra_scc_ida {
        scc_chain_deg.max(max_intra_deg)
    } else {
        // Verify whether any cross-SCC chain actually synchronizes (if scc_chain_deg >= 1,
        // check whether ANY cyclic off-diagonal pair is reachable from diagonal; if none at all,
        // then NO word can pump both SCCs simultaneously => growth is strictly Bounded!).
        let any_off_diag_cycle_from_diag = prod_sccs.iter().any(|comp| {
            let is_cyclic =
                comp.len() > 1 || (comp.len() == 1 && prod_adj[comp[0]].contains(&comp[0]));
            if !is_cyclic {
                return false;
            }
            let node = comp[0];
            let (u, v) = (node / w, node % w);
            u != v && diag_reach[node]
        });
        if any_off_diag_cycle_from_diag {
            scc_chain_deg.max(1)
        } else {
            0
        }
    };

    if degree == 0 {
        SemigroupGrowth::Bounded
    } else {
        SemigroupGrowth::Polynomial(degree)
    }
}

fn conservative_large_w_growth(
    w: usize,
    sccs: &[Vec<usize>],
    v2s: &[usize],
    scc_has_cycle: &[bool],
    union_adj: &[Vec<usize>],
    by_mat_src: &[Vec<Vec<usize>>],
) -> SemigroupGrowth {
    // Sound fallback for W > 48: if any matrix fans out (>1 target) inside a cyclic SCC,
    // conservatively return Exponential; otherwise compute exact SCC chain degree.
    for mat_buckets in by_mat_src {
        for (u, dsts) in mat_buckets.iter().enumerate() {
            let su = v2s[u];
            if !scc_has_cycle[su] {
                continue;
            }
            let in_scc = dsts.iter().filter(|&&d| v2s[d] == su).count();
            if in_scc > 1 {
                return SemigroupGrowth::Exponential;
            }
        }
    }
    let num_sccs = sccs.len();
    let mut dag_adj: Vec<Vec<usize>> = vec![Vec::new(); num_sccs];
    for (u, nbrs) in union_adj.iter().enumerate() {
        let su = v2s[u];
        for &v in nbrs {
            let sv = v2s[v];
            if su != sv && !dag_adj[su].contains(&sv) {
                dag_adj[su].push(sv);
            }
        }
    }
    let mut best_chain = vec![0u32; num_sccs];
    for sid in 0..num_sccs {
        let mut max_down = 0u32;
        for &nxt in &dag_adj[sid] {
            max_down = max_down.max(best_chain[nxt]);
        }
        best_chain[sid] = max_down + u32::from(scc_has_cycle[sid]);
    }
    let deg = best_chain
        .iter()
        .copied()
        .max()
        .unwrap_or(0)
        .saturating_sub(1);
    let _ = w;
    if deg == 0 {
        SemigroupGrowth::Bounded
    } else {
        SemigroupGrowth::Polynomial(deg)
    }
}

/// Classify the exact (or sound upper-bound) growth regime of a flat `GuardedD0` operation list.
///
/// - When `LeafMatrix` compiles cleanly with `<= 64` distinct terminal matrices, runs the
///   **exact** Jungers–Protasov–Blondel / Weber–Seidl classifier on the exact leaf family.
/// - Otherwise (e.g. wide programs with `> 10` independent guards), falls back to the sound
///   envelope matrix family (representing every op as enabled or disabled), which never
///   underestimates growth (`Bounded` / `Polynomial(d)` remain 100% sound upper bounds!).
#[must_use]
pub fn classify_guarded_d0_ops_growth(ops: &[CompactOp], width: usize) -> SemigroupGrowth {
    if width == 0 {
        return SemigroupGrowth::Zero;
    }
    if ops.is_empty() {
        return SemigroupGrowth::Bounded;
    }
    // Pure unguarded D0: single exact matrix.
    if ops.iter().all(|o| !o.is_delta() && o.nguard == 0) {
        let m = NatMatrix::from_d0_ops(ops, width);
        return classify_semigroup_growth(&[m]);
    }
    // Try exact LeafMatrix compilation (capped to keep classification fast).
    if width <= 32 {
        if let Some(lm) = compile_leaf_matrix_symbolic(ops, width, 16, MAX_BDD_NODES.min(512)) {
            let mut leaves: Vec<NatMatrix> = Vec::new();
            for node in &lm.nodes {
                if let LeafNode::Leaf { mat, .. } = node {
                    if !leaves.contains(mat) {
                        leaves.push(mat.clone());
                        if leaves.len() > 64 {
                            break;
                        }
                    }
                }
            }
            if !leaves.is_empty() && leaves.len() <= 64 {
                return classify_semigroup_growth(&leaves);
            }
        }
    }

    // Sound envelope fallback for wide GuardedD0 without enumerating 2^k leaves:
    // Compute the exact upper-envelope matrix where every guarded op may either fire or skip
    // (preserving source AND adding to targets when guarded!). Any real product of face matrices
    // is entrywise <= the corresponding power of `env_mat`!
    let mut dense = vec![blind_bigint::Nat::ZERO; width * width];
    for i in 0..width {
        dense[i * width + i] = blind_bigint::Nat::ONE;
    }
    for op in ops {
        if op.is_delta() {
            return SemigroupGrowth::Exponential;
        }
        let s = op.sources[0] as usize;
        let src_row: Vec<_> = (0..width).map(|c| dense[s * width + c].clone()).collect();
        if op.nguard == 0 {
            for c in 0..width {
                dense[s * width + c] = blind_bigint::Nat::ZERO;
            }
        }
        for &t in op.target_slice() {
            let ti = t as usize;
            for (c, val) in src_row.iter().enumerate() {
                if !val.is_zero() {
                    dense[ti * width + c].add_assign_ref(val);
                }
            }
        }
    }
    let env = NatMatrix::from_dense(width, width, dense);
    classify_semigroup_growth(&[env])
}

/// Sound upper bound on the bit length of any entry after `steps` applications of a
/// polynomial-growth semigroup of degree `deg` with `max_mat_bits` per matrix entry.
#[must_use]
pub fn poly_growth_bits_within_budget(
    degree: u32,
    width: usize,
    steps: &blind_bigint::Nat,
    initial: &[blind_bigint::Nat],
    budget: &blind_bigint::BitBudget,
) -> bool {
    let Some(max_bits) = budget.max_value_bits else {
        return true;
    };
    let init_bits: u64 = initial
        .iter()
        .map(blind_bigint::Nat::bit_len)
        .max()
        .unwrap_or(0);
    let step_bits: u64 = steps.bit_len();
    let w_bits: u64 = u64::from(usize::BITS - width.max(1).leading_zeros());
    let bound = init_bits
        .saturating_add(u64::from(degree + 1).saturating_mul(step_bits.saturating_add(w_bits + 2)))
        .saturating_add(8);
    bound <= max_bits
}
