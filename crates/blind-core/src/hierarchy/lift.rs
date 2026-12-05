use blind_bigint::{BitBudget, Nat};
use blind_ir::{CompactOp, RegionIr, RegionItem};
use rustc_hash::FxHashSet;

use crate::d0::{MaskKey, NatMatrix, SupportGraph, SupportMatrix};
use crate::hierarchy::{inductive, step_region_with_pool};
use crate::literal::check_state_budget;
use crate::pool::Pool;
use crate::types::{EvalError, EvalResult, StopResult};

/// Structural sub-classification of hierarchical `RegionIr` nodes.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HierarchyClass {
    PureD0Tree,
    AutonomousCalls,
    ConstantTimerLinear,
    GeneralHierarchical,
}

/// Returns `true` if `region` or any descendant `CallNode` contains a delta op.
#[must_use]
pub fn has_deltas_anywhere(region: &RegionIr) -> bool {
    region.has_deltas
        || region.items.iter().any(|it| match it {
            RegionItem::FlatBlock(ops) => ops.iter().any(CompactOp::is_delta),
            RegionItem::CallNode { child, .. } => has_deltas_anywhere(child),
        })
}

/// Mask of variables mutated anywhere in `region`; `false` entries are read-only parameters.
#[must_use]
pub fn compute_written_vars(region: &RegionIr) -> Vec<bool> {
    let mut written = vec![false; region.width];
    for &v in &region.ports.writes {
        written[v as usize] = true;
    }
    written
}

pub(crate) fn has_no_duplicates(slice: &[u32]) -> bool {
    let mut seen = FxHashSet::default();
    seen.reserve(slice.len());
    slice.iter().all(|&v| seen.insert(v))
}

pub(crate) fn collect_item_vars(item: &RegionItem, width: usize) -> Vec<bool> {
    let mut t = vec![false; width];
    match item {
        RegionItem::FlatBlock(ops) => {
            for op in ops {
                for &v in op
                    .src_slice()
                    .iter()
                    .chain(op.guard_slice())
                    .chain(op.target_slice())
                {
                    t[v as usize] = true;
                }
            }
        }
        RegionItem::CallNode {
            timer,
            guard,
            counter,
            local_to_parent,
            ..
        } => {
            t[*timer as usize] = true;
            for &v in guard.iter().chain(counter.iter()).chain(local_to_parent) {
                t[v as usize] = true;
            }
        }
    }
    t
}

/// Classify a `RegionIr` into its structural sub-engine class.
#[must_use]
pub fn classify_hierarchy_kind(region: &RegionIr) -> HierarchyClass {
    if !has_deltas_anywhere(region) {
        return HierarchyClass::PureD0Tree;
    }
    let wr = compute_written_vars(region);
    let ivs: Vec<_> = region
        .items
        .iter()
        .map(|it| collect_item_vars(it, region.width))
        .collect();
    let has_auto = region.items.iter().enumerate().any(|(i, it)| {
        let RegionItem::CallNode {
            timer,
            guard,
            counter,
            local_to_parent: l2p,
            ..
        } = it
        else {
            return false;
        };
        guard.is_none_or(|g| !wr[g as usize])
            && !l2p.contains(timer)
            && counter.is_none_or(|c| !l2p.contains(&c) && c != *timer)
            && has_no_duplicates(l2p)
            && l2p.iter().all(|&p| {
                !wr[p as usize]
                    || ivs
                        .iter()
                        .enumerate()
                        .all(|(j, vs)| j == i || !vs[p as usize])
            })
    });
    if has_auto {
        return HierarchyClass::AutonomousCalls;
    }
    let (res, is_res) = find_pure_reservoirs(region);
    let ctl = region.has_calls
        && res.len() <= 1
        && region.items.iter().all(|it| match it {
            RegionItem::FlatBlock(ops) => ops.iter().all(|op| {
                op.guard_slice().iter().all(|&g| !wr[g as usize])
                    && (!op.is_delta()
                        || is_res[op.sources[0] as usize] != is_res[op.sources[1] as usize])
            }),
            RegionItem::CallNode { .. } => call_ok(it, &wr),
        });
    if ctl {
        HierarchyClass::ConstantTimerLinear
    } else {
        HierarchyClass::GeneralHierarchical
    }
}

fn find_pure_reservoirs(region: &RegionIr) -> (Vec<usize>, Vec<bool>) {
    let w = region.width;
    let (mut in_d, mut non_r) = (vec![false; w], vec![false; w]);
    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    for &t in op.target_slice() {
                        non_r[t as usize] = true;
                    }
                    if op.is_delta() {
                        for &s in op.src_slice() {
                            in_d[s as usize] = true;
                        }
                    } else if op.nsrc == 1 {
                        non_r[op.sources[0] as usize] = true;
                    }
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                local_to_parent,
                ..
            } => {
                non_r[*timer as usize] = true;
                for &v in guard.iter().chain(counter.iter()).chain(local_to_parent) {
                    non_r[v as usize] = true;
                }
            }
        }
    }
    let res: Vec<usize> = (0..w).filter(|&v| in_d[v] && !non_r[v]).collect();
    let mut is_res = vec![false; w];
    for &v in &res {
        is_res[v] = true;
    }
    (res, is_res)
}

fn call_ok(item: &RegionItem, wr: &[bool]) -> bool {
    let RegionItem::CallNode {
        timer,
        guard,
        counter,
        child,
        local_to_parent: l2p,
    } = item
    else {
        return false;
    };
    guard.is_none_or(|gv| !wr[gv as usize])
        && !child.has_calls
        && !child.has_deltas
        && !child.has_guards
        && !l2p.contains(timer)
        && counter.is_none_or(|cv| !l2p.contains(&cv) && cv != *timer)
        && has_no_duplicates(l2p)
}

/// Lift L1 `ResourceLoop` (or non-autonomous `PureD0Tree`) with constant-refilled or
/// identity `PureD0` children into an exact `(M, debit_rows)` semigroup over `O(log T)`.
pub fn try_eval_l1_resource_loop(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
) -> Result<Option<EvalResult>, EvalError> {
    if !region.has_calls || region.width == 0 || region.width > 32 || steps.is_zero() {
        return Ok(None);
    }
    try_eval_l1_inner(pool, region, initial, steps, stop_variable, true)
}

fn try_eval_l1_inner(
    pool: &mut Pool,
    region: &RegionIr,
    initial: &[Nat],
    steps: &Nat,
    stop: Option<usize>,
    peel: bool,
) -> Result<Option<EvalResult>, EvalError> {
    let b = pool.config().bit_budget;
    b.check_matrix_dims(region.width, region.width)?;
    let wr = compute_written_vars(region);
    let (res_vars, is_res) = find_pure_reservoirs(region);
    let Some((mat, debits, timers)) = build_l1_model(region, initial, &wr, &res_vars, &is_res, &b)?
    else {
        return Ok(None);
    };
    let mut u0 = initial.to_vec();
    for &f in &res_vars {
        u0[f] = Nat::ZERO;
    }
    if !verify_timers(&timers, &mat, &u0, &b)? {
        if peel && steps > &Nat::ONE {
            let mut p1 = initial.to_vec();
            step_region_with_pool(pool, region, &mut p1)?;
            check_state_budget(&p1, &b)?;
            if stop.is_some_and(|sv| p1[sv].is_zero()) {
                return Ok(Some(found_res(p1, Nat::ONE)));
            }
            let rem1 = steps.sub_u64_checked(1).unwrap();
            let tail = try_eval_l1_inner(pool, region, &p1, &rem1, stop, false)?;
            if let Some(t) = tail {
                return Ok(Some(shift_res(t, &Nat::ONE)));
            }
        }
        return Ok(None);
    }
    let active: Vec<_> = res_vars
        .into_iter()
        .zip(debits)
        .filter(|(f, r)| !initial[*f].is_zero() && r.iter().any(|v| !v.is_zero()))
        .collect();
    if active.is_empty() {
        let fz = if let Some(sv) = stop {
            let mut sg = SupportGraph::new(SupportMatrix::from_nat_matrix(&mat));
            match sg.first_zero(&MaskKey::from_state(initial), sv) {
                StopResult::Found(t) if &t <= steps => {
                    return Ok(Some(found_res(mat.apply_power(initial, &t, &b)?, t)))
                }
                known => known,
            }
        } else {
            StopResult::Never
        };
        return Ok(Some(EvalResult {
            values: mat.apply_power(initial, steps, &b)?,
            steps: steps.clone(),
            first_zero: fz,
            terminated: false,
        }));
    }
    let (ares, adeb): (Vec<_>, Vec<_>) = active.into_iter().unzip();
    eval_semigroup(
        pool, region, &mat, &adeb, &ares, initial, &u0, steps, stop, &b,
    )
}

fn add_scaled(dst: &mut [Nat], src: &[Nat], sc: &Nat, b: &BitBudget) -> Result<(), EvalError> {
    if sc.is_zero() {
        return Ok(());
    }
    let one = sc.is_one();
    for (d, s) in dst.iter_mut().zip(src) {
        if !s.is_zero() {
            if one {
                d.add_assign_owned(s);
            } else {
                d.add_assign_owned(&sc.checked_mul_budget(s, b)?);
            }
            b.check_value_bits(d.bit_len())?;
        }
    }
    Ok(())
}

type BuiltModel = (NatMatrix, Vec<Vec<Nat>>, Vec<(Vec<Nat>, Nat)>);

fn build_l1_model(
    region: &RegionIr,
    initial: &[Nat],
    wr: &[bool],
    res: &[usize],
    is_res: &[bool],
    b: &BitBudget,
) -> Result<Option<BuiltModel>, EvalError> {
    let w = region.width;
    let mut res_idx = vec![None; w];
    for (r, &f) in res.iter().enumerate() {
        res_idx[f] = Some(r);
    }
    let mut rows = vec![Nat::ZERO; w * w];
    for i in 0..w {
        rows[i * w + i] = Nat::ONE;
    }
    let mut u0 = initial.to_vec();
    for &f in res {
        u0[f] = Nat::ZERO;
    }
    let (mut debits, mut timers) = (vec![vec![Nat::ZERO; w]; res.len()], Vec::new());

    for item in &region.items {
        match item {
            RegionItem::FlatBlock(ops) => {
                for op in ops {
                    if op.guard_slice().iter().any(|&g| wr[g as usize]) {
                        return Ok(None);
                    }
                    if op
                        .guard_slice()
                        .iter()
                        .any(|&g| initial[g as usize].is_zero())
                    {
                        continue;
                    }
                    let (s, cp) = if !op.is_delta() {
                        let s = op.sources[0] as usize;
                        (s, rows[s * w..][..w].to_vec())
                    } else {
                        let (s0, s1) = (op.sources[0] as usize, op.sources[1] as usize);
                        let (f, u) = match (is_res[s0], is_res[s1]) {
                            (true, false) => (s0, s1),
                            (false, true) => (s1, s0),
                            _ => return Ok(None),
                        };
                        if initial[f].is_zero() {
                            continue;
                        }
                        let cp = rows[u * w..][..w].to_vec();
                        if res.iter().any(|&rf| !cp[rf].is_zero()) {
                            return Ok(None);
                        }
                        add_scaled(&mut debits[res_idx[f].unwrap()], &cp, &Nat::ONE, b)?;
                        (u, cp)
                    };
                    rows[s * w..][..w].fill(Nat::ZERO);
                    for &d in op.target_slice() {
                        add_scaled(&mut rows[d as usize * w..][..w], &cp, &Nat::ONE, b)?;
                    }
                }
            }
            RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent: l2p,
            } => {
                if !call_ok(item, wr) {
                    return Ok(None);
                }
                if guard.is_some_and(|g| initial[g as usize].is_zero()) {
                    continue;
                }
                let t = *timer as usize;
                let t_row = rows[t * w..][..w].to_vec();
                if res.iter().any(|&rf| !t_row[rf].is_zero()) {
                    return Ok(None);
                }
                rows[t * w..][..w].fill(Nat::ZERO);
                if t_row.iter().all(Nat::is_zero) {
                    continue;
                }
                let Some(c_ops) = child.flat_ops() else {
                    return Ok(None);
                };
                let c_mat = NatMatrix::from_d0_ops(c_ops, child.width);
                if !c_mat.is_identity() {
                    let b_val = dot(&t_row, &u0, b)?;
                    timers.push((t_row.clone(), b_val.clone()));
                    if !b_val.is_zero() {
                        let p_mat = c_mat.pow(&b_val, b)?;
                        let old: Vec<_> = l2p
                            .iter()
                            .map(|&p| rows[p as usize * w..][..w].to_vec())
                            .collect();
                        for (li, &pv) in l2p.iter().enumerate() {
                            let dst = &mut rows[pv as usize * w..][..w];
                            dst.fill(Nat::ZERO);
                            for (lj, sr) in old.iter().enumerate() {
                                add_scaled(dst, sr, p_mat.get(li, lj), b)?;
                            }
                        }
                    }
                }
                if let Some(cv) = *counter {
                    add_scaled(&mut rows[cv as usize * w..][..w], &t_row, &Nat::ONE, b)?;
                }
            }
        }
    }
    Ok(Some((NatMatrix::from_dense(w, w, rows), debits, timers)))
}

fn verify_timers(
    timers: &[(Vec<Nat>, Nat)],
    mat: &NatMatrix,
    u0: &[Nat],
    b: &BitBudget,
) -> Result<bool, EvalError> {
    for (t_row, b_val) in timers {
        let (mut hist, mut closed) = (vec![t_row.clone()], false);
        for _ in 0..4 {
            let mut next = vec![Nat::ZERO; t_row.len()];
            for (k, rk) in hist.last().unwrap().iter().enumerate() {
                if !rk.is_zero() {
                    add_scaled(&mut next, &mat.data[k * mat.cols..][..mat.cols], rk, b)?;
                }
            }
            if hist.contains(&next) {
                closed = true;
                break;
            }
            if dot(&next, u0, b)? != *b_val {
                return Ok(false);
            }
            hist.push(next);
        }
        if !closed {
            return Ok(false);
        }
    }
    Ok(true)
}

#[allow(clippy::too_many_arguments)]
fn eval_semigroup(
    pool: &mut Pool,
    region: &RegionIr,
    m_mat: &NatMatrix,
    deb_rows: &[Vec<Nat>],
    res: &[usize],
    initial: &[Nat],
    u0: &[Nat],
    steps: &Nat,
    stop: Option<usize>,
    b: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    let (w, nr) = (m_mat.rows, res.len());
    let (mut state, mut done, mut rem) = (initial.to_vec(), Nat::ZERO, steps.clone());
    let u1 = m_mat.mul_vec(u0, b)?;
    let deb1: Vec<Nat> = deb_rows
        .iter()
        .map(|r| dot(r, u0, b))
        .collect::<Result<_, _>>()?;
    let avail: Vec<Nat> = res
        .iter()
        .map(|&f| {
            if stop == Some(f) {
                state[f].sub_u64_checked(1).unwrap()
            } else {
                state[f].clone()
            }
        })
        .collect();

    if u1.as_slice() == u0 {
        if deb1.iter().all(Nat::is_zero) {
            return Ok(Some(EvalResult {
                values: state,
                steps: steps.clone(),
                first_zero: StopResult::Never,
                terminated: false,
            }));
        }
        let mq = deb1
            .iter()
            .enumerate()
            .filter(|(_, d)| !d.is_zero())
            .map(|(r, d)| avail[r].div_rem(d).0)
            .fold(rem.clone(), |a, q| a.min_ref(&q).clone());
        if !mq.is_zero() {
            for (r, &f) in res.iter().enumerate() {
                if !deb1[r].is_zero() {
                    state[f].sub_assign_ref(&mq.mul_ref(&deb1[r]));
                }
            }
            done = done.add_ref(&mq);
            rem = rem.sub_checked(&mq).unwrap();
        }
    } else {
        let mut eff_rem = rem.clone();
        if let Some(sv) = stop.filter(|sv| !res.contains(sv)) {
            let mut sg = SupportGraph::new(SupportMatrix::from_nat_matrix(m_mat));
            if let StopResult::Found(t) = sg.first_zero(&MaskKey::from_state(u0), sv) {
                eff_rem = eff_rem.min_ref(&t).clone();
            }
        }
        let dim = w + nr;
        let mut aug = vec![Nat::ZERO; dim * dim];
        for r in 0..w {
            aug[r * dim..][..w].clone_from_slice(&m_mat.data[r * w..][..w]);
        }
        for ri in 0..nr {
            aug[(w + ri) * dim..][..w].clone_from_slice(&deb_rows[ri]);
            aug[(w + ri) * dim + w + ri] = Nat::ONE;
        }
        let mut aug0 = u0.to_vec();
        aug0.resize(dim, Nat::ZERO);
        let mut pows = Vec::new();
        if deb1.iter().enumerate().all(|(ri, d)| d <= &state[res[ri]]) {
            pows.push((NatMatrix::from_dense(dim, dim, aug), Nat::ONE));
            while let Some((pm, pw)) = pows.last() {
                let npw = pw.mul_ref(&Nat::from_u64(2));
                if npw > eff_rem {
                    break;
                }
                let Ok(np) = pm.mul_mat(pm, b) else { break };
                let ok = np
                    .mul_vec(&aug0, b)
                    .is_ok_and(|v| (0..nr).all(|i| v[w + i] <= state[res[i]]));
                if !ok {
                    break;
                }
                pows.push((np, npw));
            }
        }
        if !pows.is_empty() && deb1.iter().zip(&avail).all(|(d, a)| d <= a) {
            let (mut ck, mut cur) = (Nat::ZERO, aug0);
            for (pm, p2) in pows.iter().rev() {
                let nk = ck.add_ref(p2);
                if nk <= eff_rem {
                    if let Some(cand) = pm
                        .mul_vec(&cur, b)
                        .ok()
                        .filter(|v| (0..nr).all(|i| v[w + i] <= avail[i]))
                    {
                        ck = nk;
                        cur = cand;
                    }
                }
            }
            if !ck.is_zero() {
                state[..w].clone_from_slice(&cur[..w]);
                for (ri, &f) in res.iter().enumerate() {
                    state[f] = initial[f].sub_checked(&cur[w + ri]).unwrap();
                }
                done = done.add_ref(&ck);
                rem = rem.sub_checked(&ck).unwrap();
                if stop.is_some_and(|sv| state[sv].is_zero()) {
                    return Ok(Some(found_res(state, done)));
                }
            }
        }
    }

    let mut bsteps = 0usize;
    while !rem.is_zero() {
        if bsteps >= 4
            && pool.config().enable_hierarchy_induction
            && rem.to_u64().is_none_or(|t| t >= 12)
        {
            return Ok(Some(shift_res(
                inductive::eval_region_inductive(pool, region, &state, &rem, stop, b)?,
                &done,
            )));
        }
        step_region_with_pool(pool, region, &mut state)?;
        check_state_budget(&state, b)?;
        done = done.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();
        bsteps += 1;
        if stop.is_some_and(|sv| state[sv].is_zero()) {
            return Ok(Some(found_res(state, done)));
        }
        if !rem.is_zero() && res.iter().any(|&f| state[f].is_zero()) {
            if let Some(tail) = try_eval_l1_inner(pool, region, &state, &rem, stop, true)? {
                return Ok(Some(shift_res(tail, &done)));
            }
        }
    }
    Ok(Some(EvalResult {
        values: state,
        steps: done.clone(),
        first_zero: if stop.is_some() {
            StopResult::UpTo(done)
        } else {
            StopResult::Never
        },
        terminated: false,
    }))
}

fn found_res(values: Vec<Nat>, steps: Nat) -> EvalResult {
    EvalResult {
        values,
        steps: steps.clone(),
        first_zero: StopResult::Found(steps),
        terminated: true,
    }
}

fn shift_res(mut tail: EvalResult, off: &Nat) -> EvalResult {
    tail.steps = off.add_ref(&tail.steps);
    tail.first_zero = match tail.first_zero {
        StopResult::Found(t) => StopResult::Found(off.add_ref(&t)),
        StopResult::UpTo(t) => StopResult::UpTo(off.add_ref(&t)),
        StopResult::Never => StopResult::Never,
    };
    tail
}

fn dot(row: &[Nat], x: &[Nat], b: &BitBudget) -> Result<Nat, EvalError> {
    let mut acc = Nat::ZERO;
    for (a, bv) in row.iter().zip(x) {
        if !a.is_zero() && !bv.is_zero() {
            acc.add_assign_owned(&a.checked_mul_budget(bv, b)?);
            b.check_value_bits(acc.bit_len())?;
        }
    }
    Ok(acc)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::literal::eval_region_literal;
    use blind_codec::{encode, Limits, Node, Row};
    use smallvec::SmallVec;

    fn ops(list: &[(&[u32], &[u32], &[u32])]) -> Vec<Node> {
        list.iter()
            .map(|(s, g, t)| {
                Node::Ordinary(Row::new(
                    SmallVec::from_slice(s),
                    SmallVec::from_slice(g),
                    SmallVec::from_slice(t),
                ))
            })
            .collect()
    }
    fn call(t: u32, g: Option<u32>, c: Option<u32>, body: &[(&[u32], &[u32], &[u32])]) -> Node {
        let (gv, cv): (SmallVec<[u32; 2]>, SmallVec<[u32; 2]>) =
            (g.into_iter().collect(), c.into_iter().collect());
        Node::Call {
            header: Row::new(SmallVec::from_elem(t, 1), gv, cv),
            body: ops(body),
        }
    }
    fn cook(pool: &mut Pool, nodes: &[Node]) -> (std::sync::Arc<RegionIr>, Vec<u32>) {
        let (pid, ord) = encode(nodes, &Limits::default()).unwrap();
        (pool.analyze(&pid, &Limits::default(), None).unwrap(), ord)
    }
    fn mi(ord: &[u32], orig: &[u64]) -> Vec<Nat> {
        ord.iter()
            .map(|&v| Nat::from_u64(orig[v as usize]))
            .collect()
    }
    fn p(ord: &[u32], v: u32) -> usize {
        ord.iter().position(|&x| x == v).unwrap()
    }
    fn par(pool: &mut Pool, ir: &RegionIr, init: &[Nat], t: u64, sv: Option<usize>) {
        let f = pool.evaluate(ir, init, &Nat::from_u64(t), sv).unwrap();
        let l = eval_region_literal(ir, init, &Nat::from_u64(t), sv, &pool.config().bit_budget)
            .unwrap();
        assert_eq!(
            (&f.values, &f.steps, f.terminated),
            (&l.values, &l.steps, l.terminated)
        );
        if matches!(l.first_zero, StopResult::Found(_)) {
            assert_eq!(f.first_zero, l.first_zero);
        }
    }

    #[test]
    fn classify_hierarchy_kind_covers_all_four_variants() {
        let mut pool = Pool::default();
        let c1 = vec![call(2, None, None, &[(&[0], &[], &[1])])];
        let mut c2 = vec![call(3, Some(4), None, &[(&[0, 1], &[], &[2])])];
        c2.extend(ops(&[(&[5], &[], &[3, 6]), (&[6], &[], &[5])]));
        let mut c3 = vec![call(3, None, None, &[(&[0], &[], &[1])])];
        c3.extend(ops(&[
            (&[4, 1], &[], &[5]),
            (&[2], &[], &[3, 6]),
            (&[6], &[], &[2]),
        ]));
        let mut c4 = vec![call(3, Some(4), None, &[(&[0, 1], &[], &[2])])];
        c4.extend(ops(&[(&[4], &[], &[0])]));
        for (tree, exp) in [
            (c1, HierarchyClass::PureD0Tree),
            (c2, HierarchyClass::AutonomousCalls),
            (c3, HierarchyClass::ConstantTimerLinear),
            (c4, HierarchyClass::GeneralHierarchical),
        ] {
            assert_eq!(classify_hierarchy_kind(&cook(&mut pool, &tree).0), exp);
        }
    }

    #[test]
    fn readonly_guarded_calls_strip_dead_and_accumulate_live() {
        let mut pool = Pool::default();
        let mut t1 = vec![call(
            2,
            Some(4),
            Some(3),
            &[(&[0], &[], &[1]), (&[1], &[], &[0])],
        )];
        t1.extend(ops(&[(&[5], &[], &[2, 6]), (&[6], &[], &[5])]));
        let (ir, ord) = cook(&mut pool, &t1);
        let dead = mi(&ord, &[7, 0, 1, 0, 0, 2, 0]);
        for t in [5u64, 17] {
            par(&mut pool, &ir, &dead, t, None);
            par(&mut pool, &ir, &dead, t, Some(p(&ord, 0)));
        }
        let mut t2 = vec![call(
            3,
            Some(4),
            Some(5),
            &[(&[0], &[], &[1]), (&[1], &[], &[2]), (&[2], &[], &[0])],
        )];
        t2.extend(ops(&[(&[6], &[], &[3, 7]), (&[7], &[], &[6])]));
        let (air, aord) = cook(&mut pool, &t2);
        let live = mi(&aord, &[10, 20, 30, 0, 1, 0, 1, 0]);
        par(&mut pool, &air, &live, 11, None);
        let big = pool
            .evaluate(&air, &live, &Nat::from_u64(1_000_000_000), None)
            .unwrap();
        assert_eq!(
            (&big.values[p(&aord, 5)], &big.values[p(&aord, 0)]),
            (&Nat::from_u64(999_999_999), &Nat::from_u64(60))
        );
    }

    #[test]
    fn l1_resource_loop_lifting_parameter_timer_t1e10() {
        let mut pool = Pool::default();
        let mut t = ops(&[(&[2], &[], &[3, 6]), (&[6], &[], &[2])]);
        t.push(call(
            3,
            None,
            None,
            &[(&[0], &[], &[7]), (&[7], &[], &[1]), (&[1], &[], &[0])],
        ));
        t.extend(ops(&[(&[4, 0], &[], &[5]), (&[5], &[], &[0])]));
        let (ir, ord) = cook(&mut pool, &t);
        assert_eq!(
            classify_hierarchy_kind(&ir),
            HierarchyClass::ConstantTimerLinear
        );
        let init = mi(&ord, &[5, 2, 3, 0, 25, 0, 0, 0]);
        for k in [4u64, 7, 15, 25] {
            par(&mut pool, &ir, &init, k, None);
            par(&mut pool, &ir, &init, k, Some(p(&ord, 4)));
        }
        let big = mi(&ord, &[5, 2, 3, 0, 10_000_000_000, 0, 0, 0]);
        let res = pool
            .evaluate(&ir, &big, &Nat::from_u64(10_000_000_000), Some(p(&ord, 4)))
            .unwrap();
        assert!(res.terminated && res.values[p(&ord, 4)].is_zero());
    }

    #[test]
    fn stern_brocot_large_horizon_and_oracle_parity() {
        let mut pool = Pool::default();
        let mut t = ops(&[
            (&[10], &[], &[1, 12]),
            (&[11], &[], &[2, 13]),
            (&[12], &[], &[4]),
            (&[13], &[], &[4]),
        ]);
        t.push(call(
            4,
            None,
            None,
            &[
                (&[1, 2], &[], &[5]),
                (&[3], &[], &[6, 7]),
                (&[7], &[], &[3]),
                (&[6], &[1], &[0]),
                (&[3], &[], &[8, 9]),
                (&[9], &[], &[3]),
                (&[8], &[2], &[0]),
                (&[5], &[1], &[2]),
                (&[5], &[2], &[1]),
                (&[5], &[], &[1, 2]),
            ],
        ));
        let (ir, ord) = cook(&mut pool, &t);
        assert_eq!(
            classify_hierarchy_kind(&ir),
            HierarchyClass::GeneralHierarchical
        );
        let oracle = |mut a: u64, mut b: u64| {
            let (mut s, mut f1, mut f2) = (0u64, 0u64, 0u64);
            while a != b {
                if a > b {
                    let q = (a - 1) / b;
                    s += q + f1;
                    f1 = 0;
                    f2 += q;
                    a -= q * b;
                } else {
                    let q = (b - 1) / a;
                    s += q + f2;
                    f2 = 0;
                    f1 += q;
                    b -= q * a;
                }
            }
            (s, a, b)
        };
        for (a, b) in [
            (13, 8),
            (21, 13),
            (100, 35),
            (1_000_000_000, 7),
            (100_000_000, 61_803_399),
        ] {
            let init = mi(&ord, &[0, 0, 0, 1, 0, 0, 0, 0, 0, 0, a, b, 0, 0]);
            let res = pool.evaluate(&ir, &init, &Nat::ONE, None).unwrap();
            let got = (
                res.values[p(&ord, 0)].to_u64().unwrap(),
                res.values[p(&ord, 1)].to_u64().unwrap(),
                res.values[p(&ord, 2)].to_u64().unwrap(),
            );
            assert_eq!(got, oracle(a, b));
        }
    }
}
