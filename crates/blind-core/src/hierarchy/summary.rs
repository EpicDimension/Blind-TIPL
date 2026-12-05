use blind_bigint::{BitBudget, Nat, SignedInt};
use blind_ir::{classify_l0_topology, L0Topology, RegionIr};
use std::sync::Arc;

use crate::d0::{MaskKey, MatrixHash, NatMatrix, SupportGraph, SupportHash, SupportMatrix};
use crate::l0::dynamic::NewtonPoly;
use crate::pool::Pool;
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

fn sub_identity_i128(m: &NatMatrix, indices: &[usize]) -> Option<Vec<i128>> {
    let p = indices.len();
    let mut nmat = vec![0i128; p * p];
    for (ri, &r) in indices.iter().enumerate() {
        for (ci, &c) in indices.iter().enumerate() {
            let v = m.get(r, c).to_u64()? as i128;
            nmat[ri * p + ci] = if ri == ci { v - 1 } else { v };
        }
    }
    Some(nmat)
}

fn mul_i128_mat(a: &[i128], b: &[i128], n: usize) -> Option<Vec<i128>> {
    let mut out = vec![0i128; n * n];
    for r in 0..n {
        for k in 0..n {
            let aik = a[r * n + k];
            if aik == 0 {
                continue;
            }
            for c in 0..n {
                let bkj = b[k * n + c];
                if bkj == 0 {
                    continue;
                }
                let prod = aik.checked_mul(bkj)?;
                out[r * n + c] = out[r * n + c].checked_add(prod)?;
            }
        }
    }
    Some(out)
}

/// Check if `(M - I)^2 == 0` (meaning `M^k = I + k*(M - I)` cleanly, e.g. pure adders/transfers).
#[must_use]
pub fn is_unipotent_order_two(m: &NatMatrix) -> bool {
    if m.rows != m.cols {
        return false;
    }
    let all: Vec<usize> = (0..m.rows).collect();
    let Some(n1) = sub_identity_i128(m, &all) else {
        return false;
    };
    let Some(n2) = mul_i128_mat(&n1, &n1, m.rows) else {
        return false;
    };
    n2.iter().all(|&v| v == 0)
}

/// Check if `(M - I)^3 == 0` (meaning `M^k = I + k*(M - I) + C(k, 2)*(M - I)^2` for all `k`).
#[must_use]
pub fn is_unipotent_order_three(m: &NatMatrix) -> bool {
    if m.rows != m.cols {
        return false;
    }
    let all: Vec<usize> = (0..m.rows).collect();
    let Some(n1) = sub_identity_i128(m, &all) else {
        return false;
    };
    let Some(n2) = mul_i128_mat(&n1, &n1, m.rows) else {
        return false;
    };
    if n2.iter().all(|&v| v == 0) {
        return true;
    }
    let Some(n3) = mul_i128_mat(&n2, &n1, m.rows) else {
        return false;
    };
    n3.iter().all(|&v| v == 0)
}

struct UnipotentData {
    active: Vec<usize>,
    n1: Vec<i128>,
    n2: Option<Vec<i128>>,
}

fn check_unipotent_on_indices(m: &NatMatrix, indices: &[usize]) -> Option<UnipotentData> {
    let p = indices.len();
    if p == 0 {
        return Some(UnipotentData {
            active: Vec::new(),
            n1: Vec::new(),
            n2: None,
        });
    }
    let n1 = sub_identity_i128(m, indices)?;
    let n2 = mul_i128_mat(&n1, &n1, p)?;
    if n2.iter().all(|&v| v == 0) {
        return Some(UnipotentData {
            active: indices.to_vec(),
            n1,
            n2: None,
        });
    }
    let n3 = mul_i128_mat(&n2, &n1, p)?;
    if n3.iter().all(|&v| v == 0) {
        return Some(UnipotentData {
            active: indices.to_vec(),
            n1,
            n2: Some(n2),
        });
    }
    None
}

fn extract_unipotent_up_to_three(m: &NatMatrix, sub_in: &[NewtonPoly]) -> Option<UnipotentData> {
    let n = m.rows;
    if n != m.cols || sub_in.len() != n {
        return None;
    }
    let all: Vec<usize> = (0..n).collect();
    if let Some(data) = check_unipotent_on_indices(m, &all) {
        return Some(data);
    }
    // Peel transient zero-row variables (e.g. `.xd` pass temporaries) when `sub_in[r] == 0`.
    let mut is_zero_var = vec![false; n];
    loop {
        let mut changed = false;
        for r in 0..n {
            if is_zero_var[r] {
                continue;
            }
            if (0..n).all(|c| is_zero_var[c] || m.get(r, c).is_zero()) {
                if !sub_in[r].is_identically_zero() {
                    return None;
                }
                is_zero_var[r] = true;
                changed = true;
            }
        }
        if !changed {
            break;
        }
    }
    let active: Vec<usize> = (0..n).filter(|&i| !is_zero_var[i]).collect();
    if active.len() == n {
        return None;
    }
    check_unipotent_on_indices(m, &active)
}

#[inline]
pub fn shrink_horizon(k_safe: &mut Option<Nat>, poly: &NewtonPoly, cap: &Nat) {
    let eff_cap = k_safe.as_ref().unwrap_or(cap);
    if let Some(h) = poly.same_sign_horizon(eff_cap) {
        *k_safe = Some(match k_safe.take() {
            Some(cur) => cur.min_ref(&h).clone(),
            None => h,
        });
    }
}

#[must_use]
pub fn apply_nat_matrix_to_polys(m: &NatMatrix, x: &[NewtonPoly], deg: usize) -> Vec<NewtonPoly> {
    let mut out = vec![NewtonPoly::zero(deg); m.rows];
    for (r, slot) in out.iter_mut().enumerate() {
        for (c, xc) in x.iter().enumerate() {
            let coeff = m.get(r, c);
            if coeff.is_zero() {
                continue;
            }
            let s = SignedInt::from_nat(coeff);
            for i in 0..=deg {
                if !xc.c[i].is_zero() {
                    slot.c[i] = slot.c[i].add_ref(&xc.c[i].mul_ref(&s));
                }
            }
        }
    }
    out
}

#[inline]
fn poly_true_degree(p: &NewtonPoly) -> usize {
    p.c.iter().rposition(|x| !x.is_zero()).unwrap_or(0)
}

fn apply_i128_submatrix_to_polys(
    mat: &[i128],
    active: &[usize],
    sub_in: &[NewtonPoly],
    deg: usize,
) -> Vec<NewtonPoly> {
    let p = active.len();
    let mut out = vec![NewtonPoly::zero(deg); p];
    for (ai, slot) in out.iter_mut().enumerate() {
        for (aj, &c) in active.iter().enumerate() {
            let coeff = mat[ai * p + aj];
            if coeff == 0 {
                continue;
            }
            let s = SignedInt::from_i128(coeff);
            let xc = &sub_in[c];
            for i in 0..=deg {
                if !xc.c[i].is_zero() {
                    slot.c[i] = slot.c[i].add_ref(&xc.c[i].mul_ref(&s));
                }
            }
        }
    }
    out
}

fn samples_to_newton(mut row: Vec<SignedInt>, deg: usize) -> NewtonPoly {
    let mut c = vec![SignedInt::ZERO; deg + 1];
    c[0] = row[0].clone();
    for slot in c.iter_mut().skip(1) {
        let mut next = Vec::with_capacity(row.len() - 1);
        for i in 0..row.len() - 1 {
            next.push(row[i + 1].sub_ref(&row[i]));
        }
        *slot = next[0].clone();
        row = next;
    }
    NewtonPoly { c }
}

/// Evaluate `M^B(k) * sub_in(k)` symbolically for unipotent order-2 (`(M - I)^2 == 0`) or
/// order-3 (`(M - I)^3 == 0`) matrices, returning `None` if not unipotent <= 3 or degree > `deg`.
pub fn apply_unipotent_poly_timer(
    mat: &NatMatrix,
    sub_in: &[NewtonPoly],
    tpoly: &NewtonPoly,
    deg: usize,
) -> Option<Vec<NewtonPoly>> {
    let uni = extract_unipotent_up_to_three(mat, sub_in)?;
    let p = uni.active.len();
    let deg_b = poly_true_degree(tpoly);
    let nx = apply_i128_submatrix_to_polys(&uni.n1, &uni.active, sub_in, deg);
    let n2x = uni
        .n2
        .as_ref()
        .map(|n2| apply_i128_submatrix_to_polys(n2, &uni.active, sub_in, deg));

    for ai in 0..p {
        if !nx[ai].is_identically_zero() && deg_b + poly_true_degree(&nx[ai]) > deg {
            return None;
        }
        if let Some(ref n2v) = n2x {
            if !n2v[ai].is_identically_zero() && 2 * deg_b + poly_true_degree(&n2v[ai]) > deg {
                return None;
            }
        }
    }

    let mut b_vals = Vec::with_capacity(deg + 1);
    let mut cb2_vals = Vec::new();
    for k in 0..=deg as u64 {
        let bv = tpoly.eval(&Nat::from_u64(k));
        if n2x.is_some() {
            let cb2 = bv
                .mul_ref(&bv.sub_ref(&SignedInt::ONE))
                .div_exact(2)
                .expect("B*(B-1) is always even");
            cb2_vals.push(cb2);
        }
        b_vals.push(bv);
    }

    let mut out = vec![NewtonPoly::zero(deg); mat.rows];
    for (ai, &r) in uni.active.iter().enumerate() {
        let nx_zero = nx[ai].is_identically_zero();
        let n2x_zero = n2x.as_ref().is_none_or(|v| v[ai].is_identically_zero());
        if nx_zero && n2x_zero {
            out[r] = sub_in[r].clone();
            continue;
        }
        let mut samples = Vec::with_capacity(deg + 1);
        for k in 0..=deg as u64 {
            let kn = Nat::from_u64(k);
            let mut val = sub_in[r].eval(&kn);
            if !nx_zero {
                val = val.add_ref(&b_vals[k as usize].mul_ref(&nx[ai].eval(&kn)));
            }
            if !n2x_zero {
                let n2_poly = &n2x.as_ref().unwrap()[ai];
                val = val.add_ref(&cb2_vals[k as usize].mul_ref(&n2_poly.eval(&kn)));
            }
            samples.push(val);
        }
        out[r] = samples_to_newton(samples, deg);
    }
    Some(out)
}

fn resolve_pure_d0_child(
    pool: &mut Pool,
    child: &RegionIr,
) -> Option<(Arc<NatMatrix>, SupportGraph)> {
    let summary = pool.get_or_build_child_summary(child);
    let ChildSummary::PureD0 {
        mat_hash,
        support_hash,
        ..
    } = summary
    else {
        return None;
    };
    let mat = if let Some(m) = pool.get_matrix(&mat_hash) {
        Arc::clone(m)
    } else {
        let ops = child.flat_ops()?;
        let built = NatMatrix::from_d0_ops(ops, child.width);
        pool.intern_matrix_and_support(built).2
    };
    let sgraph = if let Some(sg) = pool.get_support(&support_hash) {
        sg.clone()
    } else {
        SupportGraph::new(SupportMatrix::from_nat_matrix(&mat))
    };
    Some((mat, sgraph))
}

/// Apply constant power `b_nat` of a `PureD0` child using `Pool`'s cached `ChildSummary` & matrix.
#[allow(clippy::too_many_arguments)]
pub fn eval_pure_d0_child_power(
    pool: &mut Pool,
    child: &RegionIr,
    sub_in: &[NewtonPoly],
    b_nat: &Nat,
    guard_local: Option<usize>,
    k_safe: &mut Option<Nat>,
    cap: &Nat,
    deg: usize,
) -> Option<(Vec<NewtonPoly>, Nat)> {
    let (mat, mut sgraph) = resolve_pure_d0_child(pool, child)?;
    let executed = if let Some(gl) = guard_local {
        if sub_in.iter().any(|p| p.c[0].is_negative()) {
            return None;
        }
        let mut start_mask = MaskKey::zeros(child.width);
        for (li, p) in sub_in.iter().enumerate() {
            if p.c[0].is_positive() {
                start_mask.set(li);
            }
        }
        let exec = match sgraph.first_zero(&start_mask, gl) {
            StopResult::Found(z) if &z < b_nat => z,
            _ => b_nat.clone(),
        };
        let full_b = &exec == b_nat;
        for p in sub_in {
            if !full_b || p.c[0].is_positive() {
                shrink_horizon(k_safe, p, cap);
            }
        }
        exec
    } else {
        b_nat.clone()
    };

    let mpow = mat.pow(&executed, &pool.config().bit_budget).ok()?;
    Some((apply_nat_matrix_to_polys(&mpow, sub_in, deg), executed))
}

/// Apply polynomial timer `tpoly(k)` of a unipotent (order <= 3) `PureD0` child using `Pool` caches.
#[allow(clippy::too_many_arguments)]
pub fn eval_pure_d0_child_poly_timer(
    pool: &mut Pool,
    child: &RegionIr,
    sub_in: &[NewtonPoly],
    tpoly: &NewtonPoly,
    guard_local: Option<usize>,
    k_safe: &mut Option<Nat>,
    cap: &Nat,
    deg: usize,
) -> Option<Vec<NewtonPoly>> {
    let (mat, mut sgraph) = resolve_pure_d0_child(pool, child)?;
    if let Some(gl) = guard_local {
        if sub_in.iter().any(|p| p.c[0].is_negative()) {
            return None;
        }
        let mut start_mask = MaskKey::zeros(child.width);
        for (li, p) in sub_in.iter().enumerate() {
            if p.c[0].is_positive() {
                start_mask.set(li);
            }
        }
        if !matches!(sgraph.first_zero(&start_mask, gl), StopResult::Never) {
            return None;
        }
        for p in sub_in {
            if p.c[0].is_positive() {
                shrink_horizon(k_safe, p, cap);
            }
        }
    }

    if let Some(res) = apply_unipotent_poly_timer(&mat, sub_in, tpoly, deg) {
        return Some(res);
    }
    // If `tpoly >= 1` on `0..=k_safe` and transient vars were nonzero on pass 0, peel one pass first.
    if tpoly.c[0].is_positive() {
        let after_one = apply_nat_matrix_to_polys(&mat, sub_in, deg);
        let mut one = NewtonPoly::zero(deg);
        one.c[0] = SignedInt::ONE;
        let rem_t = tpoly.sub_ref(&one);
        return apply_unipotent_poly_timer(&mat, &after_one, &rem_t, deg);
    }
    None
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

#[cfg(test)]
mod tests {
    use crate::literal::eval_region_literal;
    use crate::pool::Pool;
    use crate::types::StopResult;
    use blind_bigint::Nat;
    use blind_codec::{encode, Limits, Node, Row};
    use blind_ir::RegionIr;
    use smallvec::smallvec;
    use std::sync::Arc;

    fn build_ir(nodes: &[Node]) -> (Arc<RegionIr>, Vec<u32>) {
        let (pid, order) = encode(nodes, &Limits::default()).unwrap();
        let mut pool = Pool::default();
        let ir = pool.analyze(&pid, &Limits::default(), None).unwrap();
        (ir, order)
    }

    fn remap_init(orig: &[u64], order: &[u32]) -> Vec<Nat> {
        order
            .iter()
            .map(|&o| Nat::from_u64(orig[o as usize]))
            .collect()
    }

    fn pos(order: &[u32], orig_v: u32) -> usize {
        order.iter().position(|&o| o == orig_v).unwrap()
    }

    fn assert_matches_literal(
        pool: &mut Pool,
        ir: &RegionIr,
        init: &[Nat],
        steps: u64,
        sv: Option<usize>,
    ) -> crate::types::EvalResult {
        let fast = pool.evaluate(ir, init, &Nat::from_u64(steps), sv).unwrap();
        let lit = eval_region_literal(
            ir,
            init,
            &Nat::from_u64(steps),
            sv,
            &pool.config().bit_budget,
        )
        .unwrap();
        assert_eq!(
            fast.values, lit.values,
            "values mismatch at T={steps} sv={sv:?}"
        );
        assert_eq!(
            fast.steps, lit.steps,
            "steps mismatch at T={steps} sv={sv:?}"
        );
        assert_eq!(
            fast.terminated, lit.terminated,
            "terminated mismatch at T={steps} sv={sv:?}"
        );
        if matches!(lit.first_zero, StopResult::Found(_)) {
            assert_eq!(fast.first_zero, lit.first_zero);
        }
        fast
    }

    #[test]
    fn child_summary_and_guard_flow_wired_in_step_region() {
        let mut pool = Pool::default();
        // L1 call with PureD0 child (0 -> 1 -> 2 -> 0) and GuardFlow child (3 [g=4] -> 5, 4 -> 6 -> 4)
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![10], smallvec![], smallvec![11]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2])),
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![0])),
                ],
            },
            Node::Call {
                header: Row::new(smallvec![12], smallvec![], smallvec![13]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![3], smallvec![4], smallvec![5])),
                    Node::Ordinary(Row::new(smallvec![4], smallvec![], smallvec![6])),
                    Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![4])),
                ],
            },
        ];
        let (ir, order) = build_ir(&tree);
        let orig = [1, 2, 3, 5, 1, 0, 0, 0, 0, 0, 100, 0, 50, 0];
        let init = remap_init(&orig, &order);
        let res = assert_matches_literal(&mut pool, &ir, &init, 1, None);
        assert_eq!(res.values[pos(&order, 11)], Nat::from_u64(100));
        assert_eq!(res.values[pos(&order, 13)], Nat::from_u64(50));
        assert!(pool.stats().summary_misses >= 1);
        assert!(pool.stats().guard_face_misses >= 1);

        // Second evaluation hits ChildSummary & GuardFlow cache
        let _ = assert_matches_literal(&mut pool, &ir, &init, 2, None);
        assert!(pool.stats().summary_hits >= 1);
        assert!(pool.stats().guard_face_hits >= 1);
    }

    #[test]
    fn autonomous_payment_accumulation_and_early_stop() {
        let mut pool = Pool::default();
        // Autonomous L1 call: timer=3 drained on every pass, counter=4 accumulates payments,
        // FlatBlock refills timer=3 by 1 (5 -> 3, 6; 6 -> 5) and counts down stop var 7 (7,8->9; 9->8).
        // Child transfers 0 -> 1 -> 2 -> 0 (3-cycle).
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![3], smallvec![], smallvec![4]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2])),
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![0])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![7, 8], smallvec![], smallvec![9])),
            Node::Ordinary(Row::new(smallvec![9], smallvec![], smallvec![8])),
        ];
        let (ir, order) = build_ir(&tree);
        let orig = [10, 20, 30, 5, 2, 1, 0, 12, 1, 0];
        let init = remap_init(&orig, &order);
        let sv7 = pos(&order, 7);

        // Terminates early at T=12 when var 7 reaches 0; total payments = 5 + 11*1 = 16!
        let r1 = assert_matches_literal(&mut pool, &ir, &init, 50, Some(sv7));
        assert_eq!(r1.steps, Nat::from_u64(12));
        assert!(r1.terminated);
        assert_eq!(r1.values[pos(&order, 4)], Nat::from_u64(2 + 16));

        // Zero-payment edge case: timer=0, refill=0 => 0 payments, child untouched!
        let orig_zero = [10, 20, 30, 0, 7, 0, 0, 5, 1, 0];
        let init_zero = remap_init(&orig_zero, &order);
        let r2 = assert_matches_literal(&mut pool, &ir, &init_zero, 10, None);
        assert_eq!(r2.values[pos(&order, 4)], Nat::from_u64(7));
        assert_eq!(r2.values[pos(&order, 0)], Nat::from_u64(10));

        // Huge horizon O(1): 1_000_000 steps without stop
        let orig_big = [10, 20, 30, 5, 0, 1, 0, 10_000_000, 1, 0];
        let init_big = remap_init(&orig_big, &order);
        let r3 = pool
            .evaluate(&ir, &init_big, &Nat::from_u64(1_000_000), None)
            .unwrap();
        assert_eq!(r3.values[pos(&order, 4)], Nat::from_u64(1_000_004));

        // Mixed autonomous (counter=None) + non-autonomous CallNode in same parent region:
        let tree_mixed = vec![
            // Autonomous CallNode (timer=3, counter=None) rotating 0->1->2->0
            Node::Call {
                header: Row::new(smallvec![3], smallvec![], smallvec![]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2])),
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![0])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            // Non-autonomous guarded CallNode (guard=7 modified by outer delta)
            Node::Call {
                header: Row::new(smallvec![8], smallvec![7], smallvec![9]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![11])),
                    Node::Ordinary(Row::new(smallvec![11], smallvec![], smallvec![10])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![12], smallvec![], smallvec![8, 13])),
            Node::Ordinary(Row::new(smallvec![13], smallvec![], smallvec![12])),
            Node::Ordinary(Row::new(smallvec![7, 14], smallvec![], smallvec![15])),
            Node::Ordinary(Row::new(smallvec![15], smallvec![], smallvec![14])),
        ];
        let (ir_m, ord_m) = build_ir(&tree_mixed);
        let orig_m = [1, 2, 3, 2, 0, 1, 0, 15, 2, 0, 5, 0, 2, 0, 1, 0];
        let init_m = remap_init(&orig_m, &ord_m);
        let _ = assert_matches_literal(&mut pool, &ir_m, &init_m, 25, Some(pos(&ord_m, 7)));
    }

    #[test]
    fn nested_l1_l2_l3_hierarchy_matches_literal() {
        let mut pool = Pool::default();
        // L3 -> L2 -> L1 -> L0 PureD0 adder: x0 += 1 each L0 pass.
        // L1 calls L0 with timer=1 (refilled by 2->1,3; 3->2).
        // L2 calls L1 with timer=4 (refilled by 5->4,6; 6->5).
        // L3 calls L2 with timer=7 (refilled by 8->7,9; 9->8).
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![7], smallvec![], smallvec![10]),
                body: vec![
                    Node::Call {
                        header: Row::new(smallvec![4], smallvec![], smallvec![]),
                        body: vec![
                            Node::Call {
                                header: Row::new(smallvec![1], smallvec![], smallvec![]),
                                body: vec![
                                    Node::Ordinary(Row::new(
                                        smallvec![11],
                                        smallvec![],
                                        smallvec![0, 12],
                                    )),
                                    Node::Ordinary(Row::new(
                                        smallvec![12],
                                        smallvec![],
                                        smallvec![11],
                                    )),
                                ],
                            },
                            Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![1, 3])),
                            Node::Ordinary(Row::new(smallvec![3], smallvec![], smallvec![2])),
                        ],
                    },
                    Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![4, 6])),
                    Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![8], smallvec![], smallvec![7, 9])),
            Node::Ordinary(Row::new(smallvec![9], smallvec![], smallvec![8])),
        ];
        let (ir, order) = build_ir(&tree);
        assert_eq!(ir.depth, 3);
        let orig = [0, 2, 1, 0, 2, 1, 0, 2, 1, 0, 0, 1, 0];
        let init = remap_init(&orig, &order);

        for t in [1, 4, 15] {
            let _ = assert_matches_literal(&mut pool, &ir, &init, t, None);
        }

        // Large horizon T = 1000 at L3: check exact formula and StopResult::Never!
        let r_big = pool
            .evaluate(&ir, &init, &Nat::from_u64(1000), Some(pos(&order, 11)))
            .unwrap();
        assert_eq!(r_big.first_zero, StopResult::Never);
        assert!(!r_big.values[pos(&order, 0)].is_zero());
    }

    #[test]
    fn guarded_pured0_child_induction_and_never_proof() {
        let mut pool = Pool::default();
        // Inductive loop with guarded PureD0 child (`timer = 12 > 8`), guard var 0 inside child:
        // Child: (0 -> 10), (10 -> 0) keeps guard 0 > 0 forever, and (1 -> 2, 4), (4 -> 1) adds x1=1 to x2!
        // Outer loop: refills timer=3 by 12 each pass (5 -> 3, 6; 6 -> 5 with x5=12) and reads x2
        // via delta (7, 2 -> 8; 8 -> 2) so x2 is NOT autonomous!
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![3], smallvec![0], smallvec![9]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![10])),
                    Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![0])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2, 4])),
                    Node::Ordinary(Row::new(smallvec![4], smallvec![], smallvec![1])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![7, 2], smallvec![], smallvec![8])),
            Node::Ordinary(Row::new(smallvec![8], smallvec![], smallvec![2])),
        ];
        let (ir, order) = build_ir(&tree);
        let orig = [1, 1, 0, 12, 0, 12, 0, 100_000, 0, 0, 0];
        let init = remap_init(&orig, &order);
        let sv0 = pos(&order, 0);
        let sv7 = pos(&order, 7);

        let _ = assert_matches_literal(&mut pool, &ir, &init, 30, Some(sv0));
        let _ = assert_matches_literal(&mut pool, &ir, &init, 30, Some(sv7));

        // Prove StopResult::Never on var 0 at huge horizon!
        let r_never = pool
            .evaluate(&ir, &init, &Nat::from_u64(1_000_000), Some(sv0))
            .unwrap();
        assert_eq!(r_never.first_zero, StopResult::Never);
        assert_eq!(r_never.values[pos(&order, 9)], Nat::from_u64(12_000_000));

        // Now test guarded PureD0 child where guard dies early (`z = 1 < b = 12`):
        let tree_early = vec![
            Node::Call {
                header: Row::new(smallvec![3], smallvec![0], smallvec![9]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![2])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![7], smallvec![], smallvec![0])),
        ];
        let (ir_e, ord_e) = build_ir(&tree_early);
        let orig_e = [1, 0, 0, 12, 0, 12, 0, 1, 0, 0];
        let init_e = remap_init(&orig_e, &ord_e);
        for t in [1, 5, 25] {
            let _ = assert_matches_literal(&mut pool, &ir_e, &init_e, t, Some(pos(&ord_e, 2)));
        }
    }

    #[test]
    fn period2_hierarchical_loop_and_brent_observer_cycle() {
        let mut pool = Pool::default();

        // Period-2 hierarchical loop: var 0 toggles 1 <-> 0 via swap (0->10, 1->0, 10->1).
        // Guarded call runs when var 0 > 0 with timer=3 (refilled by 5->4,6; 6->5), preserving
        // child var 2 via (2->12, 12->2) and adding passes to counter 7!
        let tree_p2 = vec![
            Node::Call {
                header: Row::new(smallvec![4], smallvec![0], smallvec![7]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![12])),
                    Node::Ordinary(Row::new(smallvec![12], smallvec![], smallvec![2])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![4, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![10])),
            Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![0])),
            Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![1])),
            Node::Ordinary(Row::new(smallvec![8, 9], smallvec![], smallvec![11])),
            Node::Ordinary(Row::new(smallvec![11], smallvec![], smallvec![9])),
        ];
        let (ir_p2, ord_p2) = build_ir(&tree_p2);
        let orig_p2 = [1, 0, 1, 0, 3, 3, 0, 0, 50, 1, 0, 0, 0];
        let init_p2 = remap_init(&orig_p2, &ord_p2);
        let sv8 = pos(&ord_p2, 8);
        let sv2 = pos(&ord_p2, 2);

        // Matches literal for even/odd horizons and stop on var 8:
        let _ = assert_matches_literal(&mut pool, &ir_p2, &init_p2, 31, None);
        let _ = assert_matches_literal(&mut pool, &ir_p2, &init_p2, 100, Some(sv8));

        // Prove StopResult::Never on var 2 at large horizon (period-2 unbounded proof)!
        // Pass 1 pays 3; every subsequent 2-pass cycle accumulates 3+3=6 on odd passes => 3 + 499_999*6 = 2_999_997.
        let r_p2_never = pool
            .evaluate(&ir_p2, &init_p2, &Nat::from_u64(1_000_000), Some(sv2))
            .unwrap();
        assert_eq!(r_p2_never.first_zero, StopResult::Never);
        assert_eq!(r_p2_never.values[pos(&ord_p2, 7)], Nat::from_u64(2_999_997));

        // Period-2 where stop_variable hits 0 on an ODD step (must not overshoot!):
        // Wait: var 8 starts at 50; on pass 1..50 it hits 0 at step 50 (even).
        // With var 8 starting at 49, it hits 0 at step 49 (ODD)!
        let mut orig_p2_odd = orig_p2;
        orig_p2_odd[8] = 49;
        let init_p2_odd = remap_init(&orig_p2_odd, &ord_p2);
        let r_p2_odd = assert_matches_literal(&mut pool, &ir_p2, &init_p2_odd, 200, Some(sv8));
        assert_eq!(r_p2_odd.steps, Nat::from_u64(49));
        assert!(r_p2_odd.terminated);

        // Period-3 core cycle with write-only observer (triggers Brent core probe!):
        // Core 3-cycle: 0->10, 1->0, 2->1, 10->2. Call runs when var 0 > 0, adding to write_only var 7!
        let tree_p3 = vec![
            Node::Call {
                header: Row::new(smallvec![4], smallvec![0], smallvec![7]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![3], smallvec![], smallvec![11])),
                    Node::Ordinary(Row::new(smallvec![11], smallvec![], smallvec![3])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![4, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![0], smallvec![], smallvec![10])),
            Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![0])),
            Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![1])),
            Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![2])),
        ];
        let (ir_p3, ord_p3) = build_ir(&tree_p3);
        let orig_p3 = [1, 0, 0, 1, 2, 2, 0, 0, 0, 0, 0, 0];
        let init_p3 = remap_init(&orig_p3, &ord_p3);
        let sv3 = pos(&ord_p3, 3);
        let _ = assert_matches_literal(&mut pool, &ir_p3, &init_p3, 55, Some(sv3));

        // Step 1 pays 2; each subsequent 3-pass cycle accumulates 2+2+2=6 => 2 + 1_000_000*6 = 6_000_002.
        let r_p3_big = pool
            .evaluate(&ir_p3, &init_p3, &Nat::from_u64(3_000_001), Some(sv3))
            .unwrap();
        assert_eq!(r_p3_big.first_zero, StopResult::Never);
        assert_eq!(r_p3_big.values[pos(&ord_p3, 7)], Nat::from_u64(6_000_002));
    }

    #[test]
    fn unipotent_order_three_and_poly_timer_composition() {
        use super::{apply_unipotent_poly_timer, is_unipotent_order_three};
        use crate::d0::NatMatrix;
        use crate::l0::dynamic::NewtonPoly;
        use blind_bigint::SignedInt;

        assert!(is_unipotent_order_three(&NatMatrix::identity(3)));
        let ord3 = NatMatrix::from_dense(
            3,
            3,
            [1, 1, 0, 0, 1, 1, 0, 0, 1]
                .into_iter()
                .map(Nat::from_u64)
                .collect(),
        );
        assert!(is_unipotent_order_three(&ord3));
        let ord4 = NatMatrix::from_dense(
            4,
            4,
            [1, 1, 0, 0, 0, 1, 1, 0, 0, 0, 1, 1, 0, 0, 0, 1]
                .into_iter()
                .map(Nat::from_u64)
                .collect(),
        );
        assert!(!is_unipotent_order_three(&ord4));

        // B(k) = k + 1 on [0, 1, 1] => out[0](k) = (k+1)*(k+2)/2
        let sub_in = vec![
            NewtonPoly {
                c: vec![SignedInt::ZERO; 4],
            },
            NewtonPoly {
                c: vec![
                    SignedInt::ONE,
                    SignedInt::ZERO,
                    SignedInt::ZERO,
                    SignedInt::ZERO,
                ],
            },
            NewtonPoly {
                c: vec![
                    SignedInt::ONE,
                    SignedInt::ZERO,
                    SignedInt::ZERO,
                    SignedInt::ZERO,
                ],
            },
        ];
        let tpoly = NewtonPoly {
            c: vec![
                SignedInt::ONE,
                SignedInt::ONE,
                SignedInt::ZERO,
                SignedInt::ZERO,
            ],
        };
        let out = apply_unipotent_poly_timer(&ord3, &sub_in, &tpoly, 3).unwrap();
        for k in 0u64..=5 {
            assert_eq!(
                out[0].eval(&Nat::from_u64(k)),
                SignedInt::from_i64(((k + 1) * (k + 2) / 2) as i64)
            );
        }

        // End-to-end hierarchical $triangular child with temp vars (3,4,5) & linear outer timer:
        let mut pool = Pool::default();
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![6], smallvec![], smallvec![]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![1], smallvec![], smallvec![3, 4])),
                    Node::Ordinary(Row::new(smallvec![3], smallvec![], smallvec![0])),
                    Node::Ordinary(Row::new(smallvec![4], smallvec![], smallvec![1])),
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![1, 5])),
                    Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![2])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![7], smallvec![], smallvec![6, 8])),
            Node::Ordinary(Row::new(smallvec![8], smallvec![], smallvec![7])),
            Node::Ordinary(Row::new(smallvec![9], smallvec![], smallvec![7, 10])),
            Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![9])),
            Node::Ordinary(Row::new(smallvec![11, 2], smallvec![], smallvec![12])),
            Node::Ordinary(Row::new(smallvec![12], smallvec![], smallvec![2])),
        ];
        let (ir, ord) = build_ir(&tree);
        let orig = [0, 1, 1, 0, 0, 0, 1, 2, 0, 1, 0, 20, 0];
        let init = remap_init(&orig, &ord);
        for t in [1, 5, 12, 25] {
            let _ = assert_matches_literal(&mut pool, &ir, &init, t, Some(pos(&ord, 2)));
        }
        let big = pool
            .evaluate(&ir, &init, &Nat::from_u64(10_000), Some(pos(&ord, 2)))
            .unwrap();
        assert_eq!(big.first_zero, StopResult::Never);
        assert!(!big.values[pos(&ord, 0)].is_zero());
    }

    #[test]
    fn guarded_flat_child_constant_timer_induction() {
        let mut pool = Pool::default();
        // Period-2 GuardFlow child (x2 <-> x12; x0 += x1 when x2 > 0) with constant timer=20 > 16:
        let tree = vec![
            Node::Call {
                header: Row::new(smallvec![3], smallvec![], smallvec![9]),
                body: vec![
                    Node::Ordinary(Row::new(smallvec![1], smallvec![2], smallvec![10])),
                    Node::Ordinary(Row::new(smallvec![10], smallvec![], smallvec![1, 0])),
                    Node::Ordinary(Row::new(smallvec![2], smallvec![], smallvec![11])),
                    Node::Ordinary(Row::new(smallvec![12], smallvec![], smallvec![2])),
                    Node::Ordinary(Row::new(smallvec![11], smallvec![], smallvec![12])),
                ],
            },
            Node::Ordinary(Row::new(smallvec![5], smallvec![], smallvec![3, 6])),
            Node::Ordinary(Row::new(smallvec![6], smallvec![], smallvec![5])),
            Node::Ordinary(Row::new(smallvec![7, 1], smallvec![], smallvec![8])),
            Node::Ordinary(Row::new(smallvec![8], smallvec![], smallvec![1])),
        ];
        let (ir, ord) = build_ir(&tree);
        let orig = [0, 1, 1, 20, 0, 20, 0, 50, 0, 0, 0, 0, 0];
        let init = remap_init(&orig, &ord);
        for t in [1, 5, 25, 60] {
            let _ = assert_matches_literal(&mut pool, &ir, &init, t, Some(pos(&ord, 1)));
        }
        let r_big = pool
            .evaluate(&ir, &init, &Nat::from_u64(100_000), Some(pos(&ord, 1)))
            .unwrap();
        assert_eq!(r_big.first_zero, StopResult::Never);
        assert_eq!(r_big.values[pos(&ord, 0)], Nat::from_u64(1_000_000));
        assert_eq!(r_big.values[pos(&ord, 9)], Nat::from_u64(2_000_000));
    }
}
