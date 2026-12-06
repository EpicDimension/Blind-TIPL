use blind_bigint::{BitBudget, Nat};
use blind_ir::{classify_l0_topology, CompactOp, L0Topology};

use crate::d0::{GuardFlowPlan, MaskKey, NatMatrix, SupportGraph, SupportMatrix};
use crate::l0::bounds::try_eval_produced_reservoir;
use crate::l0::pair::try_eval_synchronized_pair;
use crate::l0::positive_fir::{try_shortcut_reservoir_step, ReservoirShortcutOutcome};
use crate::literal::{check_state_budget, eval_region_literal, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

#[inline]
fn mk_res(values: Vec<Nat>, steps: Nat, first_zero: StopResult, terminated: bool) -> EvalResult {
    EvalResult {
        values,
        steps,
        first_zero,
        terminated,
    }
}

fn offset_tail(done: &Nat, mut tail: EvalResult) -> EvalResult {
    tail.steps = done.add_ref(&tail.steps);
    tail.first_zero = match tail.first_zero {
        StopResult::Found(t) => StopResult::Found(done.add_ref(&t)),
        StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(&t)),
        StopResult::Never => StopResult::Never,
    };
    tail
}

#[inline]
fn unfinished_res(values: Vec<Nat>, steps: Nat, sv: Option<usize>) -> EvalResult {
    let fz = sv.map_or(StopResult::Never, |_| StopResult::UpTo(steps.clone()));
    mk_res(values, steps, fz, false)
}

#[inline]
fn stopped_res(values: Vec<Nat>, done: Nat) -> EvalResult {
    mk_res(values, done.clone(), StopResult::Found(done), true)
}

fn eval_general_fallback(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
) -> Result<EvalResult, EvalError> {
    if enable_dynamic {
        crate::l0::dynamic::eval_l0_dynamic(ops, width, initial, steps, stop_variable, budget)
    } else {
        let region = blind_ir::region_from_flat_ops(ops.to_vec(), width);
        eval_region_literal(&region, initial, steps, stop_variable, budget)
    }
}

/// Evaluate a flat L0 component using its structural topology classification.
pub fn eval_l0_component(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
) -> Result<EvalResult, EvalError> {
    check_state_budget(initial, budget)?;
    if let Some(sv) = stop_variable {
        if initial[sv].is_zero() {
            return Ok(stopped_res(initial.to_vec(), Nat::ZERO));
        }
    }
    if steps.is_zero() {
        return Ok(unfinished_res(initial.to_vec(), Nat::ZERO, stop_variable));
    }

    let (pos0, (stripped, guard_changed)) = (
        reachable_from_state(ops, initial),
        blind_ir::decompose::strip_readonly_guards(ops, width),
    );
    let mut reduced: Option<Vec<CompactOp>> = None;
    if ops.iter().any(|op| !op_can_fire(op, &pos0)) {
        reduced = Some(blind_ir::prune_dead_at_cut(
            &ops.iter()
                .copied()
                .filter(|op| op_can_fire(op, &pos0))
                .collect::<Vec<_>>(),
            width,
        ));
    } else if guard_changed {
        reduced = Some(blind_ir::prune_dead_at_cut(&stripped, width));
    }
    if let Some(pruned) = reduced {
        if pruned.is_empty() {
            return Ok(mk_res(
                initial.to_vec(),
                steps.clone(),
                StopResult::Never,
                false,
            ));
        }
        return eval_l0_component(
            &pruned,
            width,
            initial,
            steps,
            stop_variable,
            budget,
            enable_dynamic,
        );
    }

    match classify_l0_topology(ops, width) {
        L0Topology::PureD0 => eval_pure_d0(ops, width, initial, steps, stop_variable, budget),
        L0Topology::Nonrenewable | L0Topology::FiniteSupply { .. } => eval_finite_supply(
            ops,
            width,
            initial,
            steps,
            stop_variable,
            budget,
            enable_dynamic,
        ),
        L0Topology::ResourceLoop {
            ref finite_sources, ..
        } => eval_resource_loop(
            ops,
            width,
            finite_sources,
            initial,
            steps,
            stop_variable,
            budget,
            enable_dynamic,
        ),
        L0Topology::GeneralL0 => eval_general_fallback(
            ops,
            width,
            initial,
            steps,
            stop_variable,
            budget,
            enable_dynamic,
        ),
    }
}

pub fn eval_pure_d0(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<EvalResult, EvalError> {
    if ops.iter().any(|op| op.nguard > 0) {
        return GuardFlowPlan::new(ops.to_vec(), width).evaluate(
            initial,
            steps,
            stop_variable,
            budget,
        );
    }
    eval_nat_matrix(
        &NatMatrix::from_d0_ops(ops, width),
        initial,
        steps,
        stop_variable,
        budget,
    )
}

pub(crate) fn eval_nat_matrix(
    mat: &NatMatrix,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<EvalResult, EvalError> {
    let mut sgraph = SupportGraph::new(SupportMatrix::from_nat_matrix(mat));
    if let Some(sv) = stop_variable {
        match sgraph.first_zero(&MaskKey::from_state(initial), sv) {
            StopResult::Found(t) if &t <= steps => {
                return Ok(stopped_res(mat.apply_power(initial, &t, budget)?, t))
            }
            known => {
                return Ok(mk_res(
                    mat.apply_power(initial, steps, budget)?,
                    steps.clone(),
                    known,
                    false,
                ))
            }
        }
    }
    Ok(mk_res(
        mat.apply_power(initial, steps, budget)?,
        steps.clone(),
        StopResult::Never,
        false,
    ))
}

#[inline]
fn op_can_fire(op: &CompactOp, pos: &[bool]) -> bool {
    op.src_slice().iter().all(|&s| pos[s as usize])
        && op.guard_slice().iter().all(|&g| pos[g as usize])
}

/// Exact monotone positivity closure over `ops` starting from `{v : state[v] > 0}`.
fn reachable_from_state(ops: &[CompactOp], state: &[Nat]) -> Vec<bool> {
    let mut pos: Vec<bool> = state.iter().map(|v| !v.is_zero()).collect();
    while ops.iter().fold(false, |mut ch, op| {
        if op_can_fire(op, &pos) {
            for &t in op.target_slice() {
                if !core::mem::replace(&mut pos[t as usize], true) {
                    ch = true;
                }
            }
        }
        ch
    }) {}
    pos
}

fn eval_finite_supply(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
) -> Result<EvalResult, EvalError> {
    let mut live_ops: Vec<CompactOp> = ops.to_vec();
    let (mut state, mut done, mut rem) = (initial.to_vec(), Nat::ZERO, steps.clone());

    let pos0 = reachable_from_state(&live_ops, &state);
    live_ops.retain(|op| !op.is_delta() || op_can_fire(op, &pos0));
    if !live_ops.iter().any(|op| op.is_delta()) {
        return if live_ops.is_empty() {
            Ok(mk_res(state, steps.clone(), StopResult::Never, false))
        } else {
            eval_pure_d0(&live_ops, width, &state, &rem, stop_variable, budget)
        };
    }

    let mut stalled = 0usize;
    while !rem.is_zero() && stalled < width + 8 {
        let mut any_delta = false;
        for op in &live_ops {
            if op.is_delta()
                && op
                    .guard_slice()
                    .iter()
                    .all(|&g| !state[g as usize].is_zero())
                && !state[op.sources[0] as usize].is_zero()
                && !state[op.sources[1] as usize].is_zero()
            {
                any_delta = true;
            }
            crate::literal::exec_op_nat(op, &mut state);
        }
        check_state_budget(&state, budget)?;
        done = done.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();
        if stop_variable.is_some_and(|sv| state[sv].is_zero()) {
            return Ok(stopped_res(state, done));
        }
        let pos = reachable_from_state(&live_ops, &state);
        live_ops.retain(|op| !op.is_delta() || op_can_fire(op, &pos));
        if !live_ops.iter().any(|op| op.is_delta()) {
            if rem.is_zero() {
                break;
            }
            if live_ops.is_empty() {
                return Ok(mk_res(state, steps.clone(), StopResult::Never, false));
            }
            let tail = eval_pure_d0(&live_ops, width, &state, &rem, stop_variable, budget)?;
            return Ok(offset_tail(&done, tail));
        }
        stalled = if any_delta { 0 } else { stalled + 1 };
    }
    if rem.is_zero() {
        return Ok(unfinished_res(state, done, stop_variable));
    }
    let tail = eval_general_fallback(
        &live_ops,
        width,
        &state,
        &rem,
        stop_variable,
        budget,
        enable_dynamic,
    )?;
    Ok(offset_tail(&done, tail))
}

/// Evaluate a `ResourceLoop` component using the `(M, B)` debit-operator semigroup
/// when pure reservoirs pay an unguarded or guard-invariant linear loop, falling back
/// cleanly to `eval_l0_dynamic` for general/multi-phase cases.
#[allow(clippy::too_many_arguments)]
fn eval_resource_loop(
    ops: &[CompactOp],
    w: usize,
    finite_sources: &[u32],
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    b: &BitBudget,
    dyn_en: bool,
) -> Result<EvalResult, EvalError> {
    if let Some(res) = try_eval_short_u64_loop(ops, w, init, steps, sv, b)? {
        return Ok(res);
    }
    if !finite_sources.is_empty() && w <= 64 {
        let mut is_res = vec![false; w];
        for &f in finite_sources {
            is_res[f as usize] = true;
        }
        let pure = ops.iter().all(|op| {
            !op.target_slice().iter().any(|&t| is_res[t as usize])
                && !(op.nsrc == 1 && is_res[op.sources[0] as usize])
        });
        if pure {
            let rvars: Vec<usize> = finite_sources.iter().map(|&f| f as usize).collect();
            if let Some(res) =
                try_eval_reservoir_semigroup(ops, w, &rvars, init, steps, sv, b, dyn_en)?
            {
                return Ok(res);
            }
        }
    }
    if let Some(res) = try_eval_produced_reservoir(ops, w, init, steps, sv, b)? {
        return Ok(res);
    }
    if let Some(res) = try_eval_synchronized_pair(ops, w, init, steps, sv, b, dyn_en)? {
        return Ok(res);
    }
    eval_general_fallback(ops, w, init, steps, sv, b, dyn_en)
}

fn try_eval_short_u64_loop(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    let Some(t) = steps
        .to_u64()
        .filter(|&t| t <= 256 || (width > 16 && t <= 1024))
    else {
        return Ok(None);
    };
    if budget.max_value_bits.is_some_and(|b| b < 64) {
        return Ok(None);
    }
    let Some(mut buf) = initial
        .iter()
        .map(Nat::to_u64)
        .collect::<Option<Vec<u64>>>()
    else {
        return Ok(None);
    };
    for step_idx in 1..=t {
        if !crate::literal::try_step_ops_u64(ops, &mut buf) {
            return Ok(None);
        }
        if stop_variable.is_some_and(|sv| buf[sv] == 0) {
            let vals: Vec<Nat> = buf.into_iter().map(Nat::from_u64).collect();
            check_state_budget(&vals, budget)?;
            return Ok(Some(stopped_res(vals, Nat::from_u64(step_idx))));
        }
    }
    let vals: Vec<Nat> = buf.into_iter().map(Nat::from_u64).collect();
    check_state_budget(&vals, budget)?;
    Ok(Some(unfinished_res(vals, steps.clone(), stop_variable)))
}

#[allow(clippy::too_many_arguments)]
fn try_eval_reservoir_semigroup(
    ops: &[CompactOp],
    width: usize,
    res_vars: &[usize],
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
) -> Result<Option<EvalResult>, EvalError> {
    let num_res = res_vars.len();
    let (mut is_res, mut res_idx) = (vec![false; width], vec![None; width]);
    for (r, &f) in res_vars.iter().enumerate() {
        (is_res[f], res_idx[f]) = (true, Some(r));
    }
    let mut u_state = initial.to_vec();
    for &f in res_vars {
        u_state[f] = Nat::ZERO;
    }
    let mut rows = vec![Nat::ZERO; width * width];
    for i in 0..width {
        rows[i * width + i] = Nat::ONE;
    }
    let (mut debit_rows, mut f_used_as_guard) =
        (vec![vec![Nat::ZERO; width]; num_res], vec![false; num_res]);
    let (mut u_guard_checks, mut u_step_ops) = (Vec::new(), Vec::with_capacity(ops.len()));

    for op in ops {
        if op.nguard > 0 {
            let (mut active0, mut umasks, mut rguards, mut pzero) =
                (true, Vec::new(), Vec::new(), None);
            for &g in op.guard_slice() {
                let g = g as usize;
                if is_res[g] {
                    rguards.push(res_idx[g].unwrap());
                } else {
                    let g_row = &rows[g * width..(g + 1) * width];
                    if g_row
                        .iter()
                        .enumerate()
                        .any(|(c, v)| is_res[c] && !v.is_zero())
                    {
                        return Ok(None);
                    }
                    let (mut mask, mut pos0) = (MaskKey::zeros(width), false);
                    for (c, _v) in g_row.iter().enumerate().filter(|(_, v)| !v.is_zero()) {
                        mask.set(c);
                        pos0 |= !u_state[c].is_zero();
                    }
                    if !pos0 {
                        (active0, pzero) = (false, Some(mask));
                        break;
                    }
                    umasks.push(mask);
                }
            }
            if !active0 {
                if let Some(m) = pzero {
                    u_guard_checks.push((m, false));
                }
                continue;
            }
            for r in rguards {
                f_used_as_guard[r] = true;
            }
            u_guard_checks.extend(umasks.into_iter().map(|m| (m, true)));
        }

        let (u_src, deb_r) = if !op.is_delta() {
            (op.sources[0] as usize, None)
        } else {
            let (s0, s1) = (op.sources[0] as usize, op.sources[1] as usize);
            let (f, u) = match (is_res[s0], is_res[s1]) {
                (true, false) => (s0, s1),
                (false, true) => (s1, s0),
                _ => return Ok(None),
            };
            (u, Some(res_idx[f].unwrap()))
        };
        let u_copy = rows[u_src * width..(u_src + 1) * width].to_vec();
        if deb_r.is_some() && res_vars.iter().any(|&rf| !u_copy[rf].is_zero()) {
            return Ok(None);
        }
        for c in 0..width {
            if let Some(r) = deb_r {
                debit_rows[r][c].add_assign_owned(&u_copy[c]);
            }
            rows[u_src * width + c] = Nat::ZERO;
        }
        for &d in op.target_slice() {
            for c in 0..width {
                rows[(d as usize) * width + c].add_assign_owned(&u_copy[c]);
            }
        }
        u_step_ops.push(CompactOp::from_slices(
            &[u_src as u32],
            &[],
            op.target_slice(),
        ));
    }

    if debit_rows.iter().all(|row| row.iter().all(Nat::is_zero)) {
        return Ok(None);
    }

    let m_mat = NatMatrix::from_dense(width, width, rows);
    let u1 = m_mat.mul_vec(&u_state, budget)?;
    let start_mask = MaskKey::from_state(&u_state);
    let mut sgraph_opt = None;
    if u1 != u_state && !u_guard_checks.is_empty() {
        let mut sg = SupportGraph::new(SupportMatrix::from_nat_matrix(&m_mat));
        if !verify_guards_invariant(&mut sg, &start_mask, &u_guard_checks) {
            return Ok(None);
        }
        sgraph_opt = Some(sg);
    }

    let (mut state, mut done, mut rem) = (initial.to_vec(), Nat::ZERO, steps.clone());
    let mut one_pass_deb = Vec::with_capacity(num_res);
    for row in &debit_rows {
        one_pass_deb.push(m_mat_dot(row, &u_state, budget)?);
    }
    let (mut avail, mut max_deb_stop) = (Vec::with_capacity(num_res), Vec::with_capacity(num_res));
    for (r, &f) in res_vars.iter().enumerate() {
        let a = if stop_variable == Some(f) || f_used_as_guard[r] {
            state[f].sub_u64_checked(1).unwrap()
        } else {
            state[f].clone()
        };
        max_deb_stop.push(if f_used_as_guard[r] {
            a.clone()
        } else {
            state[f].clone()
        });
        avail.push(a);
    }
    let debit_const = u1 == u_state
        || debit_rows
            .iter()
            .zip(&one_pass_deb)
            .all(|(r, d)| debit_is_constant(r, &m_mat, &u_state, d, budget));
    let sv_hit = stop_variable
        .filter(|&s| u1 != u_state && !is_res[s])
        .and_then(|sv| {
            let sg = sgraph_opt
                .get_or_insert_with(|| SupportGraph::new(SupportMatrix::from_nat_matrix(&m_mat)));
            match sg.first_zero(&start_mask, sv) {
                StopResult::Found(t) if t <= rem => Some(t),
                _ => None,
            }
        });

    if debit_const {
        if u1 == u_state && one_pass_deb.iter().all(Nat::is_zero) {
            return Ok(Some(mk_res(state, steps.clone(), StopResult::Never, false)));
        }
        if let Some(t) = sv_hit {
            if one_pass_deb
                .iter()
                .zip(&max_deb_stop)
                .all(|(d, c)| t.mul_ref(d) <= *c)
            {
                let mut next_u = m_mat.apply_power(&u_state, &t, budget)?;
                for (r, &f) in res_vars.iter().enumerate() {
                    next_u[f] = state[f].sub_checked(&t.mul_ref(&one_pass_deb[r])).unwrap();
                }
                return Ok(Some(stopped_res(next_u, done.add_ref(&t))));
            }
        }
        let min_q = one_pass_deb
            .iter()
            .enumerate()
            .filter(|(_, d)| !d.is_zero())
            .map(|(r, d)| avail[r].div_rem(d).0)
            .fold(rem.clone(), Ord::min);
        if !min_q.is_zero() {
            if u1 != u_state {
                let next_u = m_mat.apply_power(&u_state, &min_q, budget)?;
                for (i, val) in next_u.into_iter().enumerate().filter(|(i, _)| !is_res[*i]) {
                    state[i] = val;
                }
            }
            for (r, &f) in res_vars.iter().enumerate() {
                if !one_pass_deb[r].is_zero() {
                    state[f].sub_assign_ref(&min_q.mul_ref(&one_pass_deb[r]));
                }
            }
            done = done.add_ref(&min_q);
            rem = rem.sub_checked(&min_q).unwrap();
        }
    } else if let Some(outcome) = try_shortcut_reservoir_step(
        &m_mat,
        &debit_rows,
        &u_state,
        &avail,
        &max_deb_stop,
        &rem,
        sv_hit.as_ref(),
        budget,
    )? {
        match outcome {
            ReservoirShortcutOutcome::Stopped {
                mut next_u,
                next_debits,
                steps: t,
            } => {
                for (r, &f) in res_vars.iter().enumerate() {
                    next_u[f] = state[f].sub_checked(&next_debits[r]).unwrap();
                }
                return Ok(Some(stopped_res(next_u, done.add_ref(&t))));
            }
            ReservoirShortcutOutcome::Jumped {
                next_u,
                debits,
                steps: k_safe,
            } if !k_safe.is_zero() => {
                state = next_u;
                for (r, &f) in res_vars.iter().enumerate() {
                    state[f] = initial[f].sub_checked(&debits[r]).unwrap();
                }
                done = done.add_ref(&k_safe);
                rem = rem.sub_checked(&k_safe).unwrap();
            }
            _ => {}
        }
    } else if width > 16 {
        return Ok(None);
    } else {
        let tables = build_doubling_tables(
            &m_mat,
            debit_rows,
            &u_state,
            &one_pass_deb,
            &max_deb_stop,
            &rem,
            budget,
        );
        if let Some(t) = sv_hit.filter(|t| (t.bit_len() as usize) <= tables.len()) {
            let (mut cur_u, mut cur_deb, bytes, mut ok) = (
                u_state.to_vec(),
                vec![Nat::ZERO; num_res],
                t.to_le_bytes(),
                true,
            );
            for (bi, (p_i, d_i, _)) in tables.iter().enumerate() {
                if bi < t.bit_len() as usize && ((bytes[bi / 8] >> (bi % 8)) & 1) == 1 {
                    let Some(nd) = accumulate_debits(d_i, &cur_u, &cur_deb, &max_deb_stop, budget)
                    else {
                        ok = false;
                        break;
                    };
                    let Ok(nu) = p_i.mul_vec(&cur_u, budget) else {
                        ok = false;
                        break;
                    };
                    (cur_deb, cur_u) = (nd, nu);
                }
            }
            if ok {
                for (r, &f) in res_vars.iter().enumerate() {
                    cur_u[f] = state[f].sub_checked(&cur_deb[r]).unwrap();
                }
                return Ok(Some(stopped_res(cur_u, done.add_ref(&t))));
            }
        }
        if !tables.is_empty() && one_pass_deb.iter().zip(&avail).all(|(d, a)| d <= a) {
            let (mut cur_k, mut cur_u, mut cur_deb) =
                (Nat::ZERO, u_state.clone(), vec![Nat::ZERO; num_res]);
            for (p_i, d_i, pow2_i) in tables.iter().rev() {
                let cand_k = cur_k.add_ref(pow2_i);
                if cand_k <= rem {
                    if let Some(cand_deb) = accumulate_debits(d_i, &cur_u, &cur_deb, &avail, budget)
                    {
                        if let Ok(cand_u) = p_i.mul_vec(&cur_u, budget) {
                            (cur_k, cur_u, cur_deb) = (cand_k, cand_u, cand_deb);
                        }
                    }
                }
            }
            if !cur_k.is_zero() {
                state = cur_u;
                for (r, &f) in res_vars.iter().enumerate() {
                    state[f] = initial[f].sub_checked(&cur_deb[r]).unwrap();
                }
                done = done.add_ref(&cur_k);
                rem = rem.sub_checked(&cur_k).unwrap();
            }
        }
    }

    while !rem.is_zero() {
        step_ops_nat(ops, &mut state);
        check_state_budget(&state, budget)?;
        done = done.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();
        if stop_variable.is_some_and(|sv| state[sv].is_zero()) {
            return Ok(Some(stopped_res(state, done)));
        }
        if !rem.is_zero() && res_vars.iter().any(|&f| state[f].is_zero()) {
            let live_ops: Vec<CompactOp> = ops
                .iter()
                .copied()
                .filter(|op| {
                    !op.src_slice()
                        .iter()
                        .any(|&s| is_res[s as usize] && state[s as usize].is_zero())
                        && !op
                            .guard_slice()
                            .iter()
                            .any(|&g| is_res[g as usize] && state[g as usize].is_zero())
                })
                .collect();
            if live_ops.is_empty() {
                return Ok(Some(mk_res(state, steps.clone(), StopResult::Never, false)));
            }
            let tail = eval_l0_component(
                &live_ops,
                width,
                &state,
                &rem,
                stop_variable,
                budget,
                enable_dynamic,
            )?;
            return Ok(Some(offset_tail(&done, tail)));
        }
    }
    Ok(Some(unfinished_res(state, done, stop_variable)))
}

fn build_doubling_tables(
    m_mat: &NatMatrix,
    debit_rows: Vec<Vec<Nat>>,
    u_state: &[Nat],
    one_pass_deb: &[Nat],
    max_deb_stop: &[Nat],
    rem: &Nat,
    budget: &BitBudget,
) -> Vec<(NatMatrix, Vec<Vec<Nat>>, Nat)> {
    let mut tables = Vec::new();
    if !one_pass_deb
        .iter()
        .zip(max_deb_stop)
        .all(|(d, cap)| d <= cap)
    {
        return tables;
    }
    tables.push((m_mat.clone(), debit_rows, Nat::ONE));
    loop {
        let (p_prev, d_prev, pow_prev) = tables.last().unwrap();
        let pow_next = pow_prev.mul_ref(&Nat::from_u64(2));
        if &pow_next > rem {
            break;
        }
        let mut d_next = Vec::with_capacity(d_prev.len());
        for (r, row) in d_prev.iter().enumerate() {
            let Ok(nr) = row_mul_mat_acc(row, p_prev, true, budget) else {
                return tables;
            };
            if m_mat_dot(&nr, u_state, budget)
                .ok()
                .is_none_or(|d| d > max_deb_stop[r])
            {
                return tables;
            }
            d_next.push(nr);
        }
        let Ok(p_next) = p_prev.mul_mat(p_prev, budget) else {
            break;
        };
        tables.push((p_next, d_next, pow_next));
    }
    tables
}

fn accumulate_debits(
    d_rows: &[Vec<Nat>],
    cur_u: &[Nat],
    cur_deb: &[Nat],
    max_deb: &[Nat],
    budget: &BitBudget,
) -> Option<Vec<Nat>> {
    d_rows
        .iter()
        .enumerate()
        .map(|(r, row)| {
            let sum_d = cur_deb[r].add_ref(&m_mat_dot(row, cur_u, budget).ok()?);
            (sum_d <= max_deb[r]).then_some(sum_d)
        })
        .collect()
}

fn row_mul_mat_acc(
    row: &[Nat],
    mat: &NatMatrix,
    add_self: bool,
    budget: &BitBudget,
) -> Result<Vec<Nat>, EvalError> {
    let mut out = if add_self {
        row.to_vec()
    } else {
        vec![Nat::ZERO; row.len()]
    };
    for (k, rk) in row.iter().enumerate().filter(|(_, v)| !v.is_zero()) {
        for (c, out_c) in out.iter_mut().enumerate() {
            let mkc = mat.get(k, c);
            if !mkc.is_zero() {
                out_c.add_assign_owned(&rk.checked_mul_budget(mkc, budget)?);
                budget.check_value_bits(out_c.bit_len())?;
            }
        }
    }
    Ok(out)
}

fn debit_is_constant(
    row: &[Nat],
    mat: &NatMatrix,
    u_state: &[Nat],
    deb0: &Nat,
    budget: &BitBudget,
) -> bool {
    let Ok(r1) = row_mul_mat_acc(row, mat, false, budget) else {
        return false;
    };
    r1 == row
        || row_mul_mat_acc(&r1, mat, false, budget)
            .ok()
            .is_some_and(|r2| {
                r2 == r1 && m_mat_dot(&r1, u_state, budget).ok().as_ref() == Some(deb0)
            })
}

fn verify_guards_invariant(
    sgraph: &mut SupportGraph,
    start: &MaskKey,
    checks: &[(MaskKey, bool)],
) -> bool {
    sgraph.ensure_orbit(start);
    let node = sgraph.nodes.get(start).unwrap().clone();
    let cycle = &sgraph.cycles[node.cycle_id];
    if node.dist_to_cycle + cycle.len() > 256 {
        return false;
    }
    let ok = |m: &MaskKey| {
        checks
            .iter()
            .all(|(gm, exp)| !gm.bit_and(m).words.iter().all(|&w| w == 0) == *exp)
    };
    let mut cur = start.clone();
    for _ in 0..node.dist_to_cycle {
        if !ok(&cur) {
            return false;
        }
        cur = sgraph.nodes[&cur].next.clone();
    }
    cycle.iter().all(ok)
}

fn m_mat_dot(row: &[Nat], x: &[Nat], budget: &BitBudget) -> Result<Nat, EvalError> {
    let mut acc = Nat::ZERO;
    for (a, b) in row
        .iter()
        .zip(x)
        .filter(|(a, b)| !a.is_zero() && !b.is_zero())
    {
        acc.add_assign_owned(&a.checked_mul_budget(b, budget)?);
        budget.check_value_bits(acc.bit_len())?;
    }
    Ok(acc)
}

#[cfg(test)]
mod tests {
    use super::*;
    use blind_codec::{decode, Limits};
    use blind_ir::{lower_tree, region_from_flat_ops};

    fn op(s: &[u32], g: &[u32], t: &[u32]) -> CompactOp {
        CompactOp::from_slices(s, g, t)
    }
    fn n(v: u64) -> Nat {
        Nat::from_u64(v)
    }

    fn check_against_literal(ops: &[CompactOp], width: usize, init: &[u64], max_t: u64) {
        let (region, b) = (
            region_from_flat_ops(ops.to_vec(), width),
            BitBudget::default(),
        );
        let init_nat: Vec<Nat> = init.iter().copied().map(n).collect();
        for t in [1u64, 2, 5, 13, max_t] {
            for sv in [None, Some(0), Some(width - 1)] {
                let fast = eval_l0_component(ops, width, &init_nat, &n(t), sv, &b, true).unwrap();
                let lit = eval_region_literal(&region, &init_nat, &n(t), sv, &b).unwrap();
                assert_eq!(
                    (fast.values, fast.steps, fast.terminated),
                    (lit.values, lit.steps, lit.terminated),
                    "t={t} sv={sv:?}"
                );
            }
        }
    }

    #[test]
    fn pid1771_t1e12_stop_exact_and_fast() {
        let ir = lower_tree(&decode(&n(1771), &Limits::l0(), None).unwrap()).unwrap();
        let (ops, b) = (ir.flat_ops().unwrap(), BitBudget::default());
        let (init, steps) = (vec![Nat::ONE, n(3), n(10u64.pow(12))], n(10u64.pow(12)));
        let res = eval_l0_component(ops, ir.width, &init, &steps, Some(2), &b, true).unwrap();
        assert_eq!(
            (res.steps, res.first_zero),
            (n(250_000_000_000), StopResult::Found(n(250_000_000_000)))
        );
        assert!(res.terminated && res.values[2].is_zero());
    }

    #[test]
    fn nonstationary_doubling_multi_reservoir_and_guards() {
        let m = [
            op(&[0], &[], &[4]),
            op(&[1], &[], &[0]),
            op(&[4], &[], &[1]),
            op(&[2, 0], &[], &[0, 5]),
            op(&[3, 1], &[], &[1, 6]),
        ];
        check_against_literal(&m, 7, &[2, 5, 11, 20, 0, 0, 0], 40);
        let init_big = vec![
            n(2),
            n(5),
            n(10u64.pow(9)),
            n(3 * 10u64.pow(9)),
            Nat::ZERO,
            Nat::ZERO,
            Nat::ZERO,
        ];
        let big = eval_l0_component(
            &m,
            7,
            &init_big,
            &n(10u64.pow(9)),
            Some(2),
            &BitBudget::default(),
            true,
        )
        .unwrap();
        assert!(big.terminated && big.values[2].is_zero());
        for (g, i) in [
            (
                [
                    op(&[1], &[], &[4]),
                    op(&[2], &[], &[1]),
                    op(&[4], &[], &[2]),
                    op(&[0, 1], &[3], &[1, 5]),
                ]
                .as_slice(),
                [25, 3, 7, 1, 0, 0],
            ),
            (
                [
                    op(&[3], &[], &[4]),
                    op(&[0, 1], &[3], &[1]),
                    op(&[4], &[], &[3]),
                    op(&[0, 1], &[], &[1, 5]),
                ]
                .as_slice(),
                [20, 3, 0, 1, 0, 0],
            ),
            (
                [op(&[0, 1], &[3], &[1, 5]), op(&[3], &[], &[4])].as_slice(),
                [20, 3, 0, 1, 0, 0],
            ),
        ] {
            check_against_literal(g, 6, &i, 30);
        }
    }

    #[test]
    fn cascading_resource_loop_pids_match_literal() {
        for pid in [
            1_000_000_632u64,
            1_000_000_636,
            1_000_000_704,
            1_000_000_708,
        ] {
            let ir = lower_tree(&decode(&n(pid), &Limits::l0(), None).unwrap()).unwrap();
            let ops = ir.flat_ops().unwrap();
            check_against_literal(ops, ir.width, &[25, 3, 19, 4, 11, 2, 7], 35);
            check_against_literal(ops, ir.width, &[5, 30, 18, 1, 9, 1, 0], 35);
        }
    }
}
