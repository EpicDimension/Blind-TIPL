use blind_bigint::{BitBudget, Nat};
use blind_ir::{classify_l0_topology, CompactOp, L0Topology};

use crate::d0::{GuardFlowPlan, MaskKey, NatMatrix, SupportGraph, SupportMatrix};
use crate::literal::{check_state_budget, eval_region_literal, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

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
            return Ok(EvalResult {
                values: initial.to_vec(),
                steps: Nat::ZERO,
                first_zero: StopResult::Found(Nat::ZERO),
                terminated: true,
            });
        }
    }
    if steps.is_zero() {
        return Ok(EvalResult {
            values: initial.to_vec(),
            steps: Nat::ZERO,
            first_zero: if stop_variable.is_some() {
                StopResult::UpTo(Nat::ZERO)
            } else {
                StopResult::Never
            },
            terminated: false,
        });
    }

    let topo = classify_l0_topology(ops, width);
    match topo {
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
        L0Topology::GeneralL0 => {
            if enable_dynamic {
                crate::l0::dynamic::eval_l0_dynamic(
                    ops,
                    width,
                    initial,
                    steps,
                    stop_variable,
                    budget,
                )
            } else {
                let region = blind_ir::region_from_flat_ops(ops.to_vec(), width);
                eval_region_literal(&region, initial, steps, stop_variable, budget)
            }
        }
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
    let has_guards = ops.iter().any(|op| op.nguard > 0);
    if !has_guards {
        let mat = NatMatrix::from_d0_ops(ops, width);
        let start_mask = MaskKey::from_state(initial);
        let mut sgraph = SupportGraph::new(SupportMatrix::from_nat_matrix(&mat));
        if let Some(sv) = stop_variable {
            match sgraph.first_zero(&start_mask, sv) {
                StopResult::Found(t) if &t <= steps => {
                    let values = mat.apply_power(initial, &t, budget)?;
                    return Ok(EvalResult {
                        values,
                        steps: t.clone(),
                        first_zero: StopResult::Found(t),
                        terminated: true,
                    });
                }
                known => {
                    let values = mat.apply_power(initial, steps, budget)?;
                    return Ok(EvalResult {
                        values,
                        steps: steps.clone(),
                        first_zero: known,
                        terminated: false,
                    });
                }
            }
        }
        let values = mat.apply_power(initial, steps, budget)?;
        return Ok(EvalResult {
            values,
            steps: steps.clone(),
            first_zero: StopResult::Never,
            terminated: false,
        });
    }

    let mut gf = GuardFlowPlan::new(ops.to_vec(), width);
    gf.evaluate(initial, steps, stop_variable, budget)
}

#[inline]
fn op_can_fire(op: &CompactOp, pos: &[bool]) -> bool {
    op.src_slice().iter().all(|&s| pos[s as usize])
        && op.guard_slice().iter().all(|&g| pos[g as usize])
}

/// Exact monotone positivity closure over `ops` starting from `{v : state[v] > 0}`.
fn reachable_from_state(ops: &[CompactOp], width: usize, state: &[Nat]) -> Vec<bool> {
    let mut pos = vec![false; width];
    for (i, v) in state.iter().enumerate() {
        if !v.is_zero() {
            pos[i] = true;
        }
    }
    loop {
        let mut changed = false;
        for op in ops {
            if op_can_fire(op, &pos) {
                for &t in op.target_slice() {
                    if !pos[t as usize] {
                        pos[t as usize] = true;
                        changed = true;
                    }
                }
            }
        }
        if !changed {
            break;
        }
    }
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
    // Once all deltas are permanently unreachable under exact monotone positivity closure,
    // the remainder is PureD0 on the non-delta instructions (or a Never no-op if d0_only is empty).
    let d0_only: Vec<CompactOp> = ops.iter().copied().filter(|op| !op.is_delta()).collect();
    let mut live_ops: Vec<CompactOp> = ops.to_vec();

    let mut state = initial.to_vec();
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();

    let pos0 = reachable_from_state(&live_ops, width, &state);
    live_ops.retain(|op| !op.is_delta() || op_can_fire(op, &pos0));
    if !live_ops.iter().any(|op| op.is_delta()) {
        if d0_only.is_empty() {
            return Ok(EvalResult {
                values: state,
                steps: steps.clone(),
                first_zero: StopResult::Never,
                terminated: false,
            });
        }
        return eval_pure_d0(&d0_only, width, &state, &rem, stop_variable, budget);
    }

    // Drain multi-stage finite DAGs until zero deltas remain reachable (or stalled for width + 8 passes).
    let max_stalled = width + 8;
    let mut stalled_without_delta = 0usize;
    while !rem.is_zero() && stalled_without_delta < max_stalled {
        let mut any_delta_fired = false;
        for op in &live_ops {
            if op.is_delta() {
                let guards_ok = op
                    .guard_slice()
                    .iter()
                    .all(|&g| !state[g as usize].is_zero());
                let s0 = op.sources[0] as usize;
                let s1 = op.sources[1] as usize;
                if guards_ok && !state[s0].is_zero() && !state[s1].is_zero() {
                    any_delta_fired = true;
                }
            }
            crate::literal::exec_op_nat(op, &mut state);
        }
        check_state_budget(&state, budget)?;
        done = done.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();

        if let Some(sv) = stop_variable {
            if state[sv].is_zero() {
                return Ok(EvalResult {
                    values: state,
                    steps: done.clone(),
                    first_zero: StopResult::Found(done),
                    terminated: true,
                });
            }
        }

        let pos = reachable_from_state(&live_ops, width, &state);
        live_ops.retain(|op| !op.is_delta() || op_can_fire(op, &pos));

        if !live_ops.iter().any(|op| op.is_delta()) {
            if rem.is_zero() {
                break;
            }
            if d0_only.is_empty() {
                // Remaining passes are complete no-ops!
                return Ok(EvalResult {
                    values: state,
                    steps: steps.clone(),
                    first_zero: StopResult::Never,
                    terminated: false,
                });
            }
            let mut tail = eval_pure_d0(&d0_only, width, &state, &rem, stop_variable, budget)?;
            tail.steps = done.add_ref(&tail.steps);
            tail.first_zero = match tail.first_zero {
                StopResult::Found(t) => StopResult::Found(done.add_ref(&t)),
                StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(&t)),
                StopResult::Never => StopResult::Never,
            };
            return Ok(tail);
        }

        if any_delta_fired {
            stalled_without_delta = 0;
        } else {
            stalled_without_delta += 1;
        }
    }

    if rem.is_zero() {
        return Ok(EvalResult {
            values: state,
            steps: done.clone(),
            first_zero: if stop_variable.is_some() {
                StopResult::UpTo(done)
            } else {
                StopResult::Never
            },
            terminated: false,
        });
    }

    let mut tail = if enable_dynamic {
        crate::l0::dynamic::eval_l0_dynamic(&live_ops, width, &state, &rem, stop_variable, budget)?
    } else {
        let region = blind_ir::region_from_flat_ops(live_ops, width);
        eval_region_literal(&region, &state, &rem, stop_variable, budget)?
    };
    tail.steps = done.add_ref(&tail.steps);
    tail.first_zero = match tail.first_zero {
        StopResult::Found(t) => StopResult::Found(done.add_ref(&t)),
        StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(&t)),
        StopResult::Never => StopResult::Never,
    };
    Ok(tail)
}

/// Evaluate a `ResourceLoop` component using the `(M, B)` debit-operator semigroup
/// when pure reservoirs pay an unguarded or guard-invariant linear loop, falling back
/// cleanly to `eval_l0_dynamic` for general/multi-phase cases.
#[allow(clippy::too_many_arguments)]
fn eval_resource_loop(
    ops: &[CompactOp],
    width: usize,
    finite_sources: &[u32],
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
) -> Result<EvalResult, EvalError> {
    if !finite_sources.is_empty() && width <= 16 {
        let mut is_res = vec![false; width];
        for &f in finite_sources {
            is_res[f as usize] = true;
        }
        let all_pure_reservoirs = ops.iter().all(|op| {
            !op.target_slice().iter().any(|&t| is_res[t as usize])
                && !(op.nsrc == 1 && is_res[op.sources[0] as usize])
        });
        if all_pure_reservoirs {
            // Prune any ops referencing a pure reservoir that already starts at 0.
            let has_zero_res = finite_sources
                .iter()
                .any(|&f| initial[f as usize].is_zero());
            if has_zero_res {
                let pruned = prune_dead_reservoir_ops(ops, &is_res, initial);
                if pruned.is_empty() {
                    return Ok(EvalResult {
                        values: initial.to_vec(),
                        steps: steps.clone(),
                        first_zero: StopResult::Never,
                        terminated: false,
                    });
                }
                if pruned.len() < ops.len() {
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
            }

            let res_vars: Vec<usize> = finite_sources.iter().map(|&f| f as usize).collect();
            if let Some(res) = try_eval_reservoir_semigroup(
                ops,
                width,
                &res_vars,
                initial,
                steps,
                stop_variable,
                budget,
                enable_dynamic,
            )? {
                return Ok(res);
            }
        }
    }

    if enable_dynamic {
        crate::l0::dynamic::eval_l0_dynamic(ops, width, initial, steps, stop_variable, budget)
    } else {
        let region = blind_ir::region_from_flat_ops(ops.to_vec(), width);
        eval_region_literal(&region, initial, steps, stop_variable, budget)
    }
}

fn prune_dead_reservoir_ops(ops: &[CompactOp], is_res: &[bool], state: &[Nat]) -> Vec<CompactOp> {
    ops.iter()
        .copied()
        .filter(|op| {
            let dead_src = op
                .src_slice()
                .iter()
                .any(|&s| is_res[s as usize] && state[s as usize].is_zero());
            let dead_guard = op
                .guard_slice()
                .iter()
                .any(|&g| is_res[g as usize] && state[g as usize].is_zero());
            !dead_src && !dead_guard
        })
        .collect()
}

/// Build the linear `(M, debit_rows)` model for one pass and verify guard invariance.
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
    let mut is_res = vec![false; width];
    let mut res_idx = vec![None; width];
    for (r, &f) in res_vars.iter().enumerate() {
        is_res[f] = true;
        res_idx[f] = Some(r);
    }

    let mut u_state = initial.to_vec();
    for &f in res_vars {
        u_state[f] = Nat::ZERO;
    }

    let mut rows = vec![Nat::ZERO; width * width];
    for i in 0..width {
        rows[i * width + i] = Nat::ONE;
    }
    let mut debit_rows = vec![vec![Nat::ZERO; width]; num_res];
    let mut f_used_as_guard = vec![false; num_res];
    let mut u_guard_checks: Vec<(MaskKey, bool)> = Vec::new();

    for op in ops {
        if op.nguard > 0 {
            let mut active_pass0 = true;
            let mut op_u_masks: Vec<MaskKey> = Vec::new();
            let mut op_res_guards: Vec<usize> = Vec::new();
            let mut perm_zero_mask: Option<MaskKey> = None;

            for &g in op.guard_slice() {
                let g = g as usize;
                if is_res[g] {
                    // Dead zero reservoirs were pruned upfront, so state[g] > 0.
                    op_res_guards.push(res_idx[g].unwrap());
                } else {
                    let g_row = &rows[g * width..(g + 1) * width];
                    if g_row
                        .iter()
                        .enumerate()
                        .any(|(c, v)| is_res[c] && !v.is_zero())
                    {
                        return Ok(None);
                    }
                    let mut mask = MaskKey::zeros(width);
                    let mut pos0 = false;
                    for (c, v) in g_row.iter().enumerate() {
                        if !v.is_zero() {
                            mask.set(c);
                            if !u_state[c].is_zero() {
                                pos0 = true;
                            }
                        }
                    }
                    if !pos0 {
                        active_pass0 = false;
                        perm_zero_mask = Some(mask);
                        break;
                    }
                    op_u_masks.push(mask);
                }
            }

            if !active_pass0 {
                if let Some(m) = perm_zero_mask {
                    u_guard_checks.push((m, false));
                }
                continue;
            }
            for r in op_res_guards {
                f_used_as_guard[r] = true;
            }
            for m in op_u_masks {
                u_guard_checks.push((m, true));
            }
        }

        if !op.is_delta() {
            let s = op.sources[0] as usize;
            let s_copy: Vec<Nat> = rows[s * width..(s + 1) * width].to_vec();
            for c in 0..width {
                rows[s * width + c] = Nat::ZERO;
            }
            for &d in op.target_slice() {
                let d = d as usize;
                for c in 0..width {
                    rows[d * width + c].add_assign_owned(&s_copy[c]);
                }
            }
        } else {
            let s0 = op.sources[0] as usize;
            let s1 = op.sources[1] as usize;
            let (f, u) = match (is_res[s0], is_res[s1]) {
                (true, false) => (s0, s1),
                (false, true) => (s1, s0),
                _ => return Ok(None),
            };
            let r = res_idx[f].unwrap();
            let u_copy: Vec<Nat> = rows[u * width..(u + 1) * width].to_vec();
            if res_vars.iter().any(|&rf| !u_copy[rf].is_zero()) {
                return Ok(None);
            }
            for c in 0..width {
                debit_rows[r][c].add_assign_owned(&u_copy[c]);
                rows[u * width + c] = Nat::ZERO;
            }
            for &d in op.target_slice() {
                let d = d as usize;
                for c in 0..width {
                    rows[d * width + c].add_assign_owned(&u_copy[c]);
                }
            }
        }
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

    let mut state = initial.to_vec();
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();

    let mut one_pass_deb = Vec::with_capacity(num_res);
    for row in &debit_rows {
        one_pass_deb.push(m_mat_dot(row, &u_state, budget)?);
    }

    let mut avail = Vec::with_capacity(num_res);
    let mut max_deb_stop = Vec::with_capacity(num_res);
    for (r, &f) in res_vars.iter().enumerate() {
        let need_strict = (stop_variable == Some(f)) || f_used_as_guard[r];
        let a = if need_strict {
            state[f].sub_u64_checked(1).unwrap()
        } else {
            state[f].clone()
        };
        let m = if f_used_as_guard[r] {
            a.clone()
        } else {
            state[f].clone()
        };
        avail.push(a);
        max_deb_stop.push(m);
    }

    if u1 == u_state {
        // O(1) stationary U-state / constant-debit fast path!
        if one_pass_deb.iter().all(Nat::is_zero) {
            return Ok(Some(EvalResult {
                values: state,
                steps: steps.clone(),
                first_zero: StopResult::Never,
                terminated: false,
            }));
        }
        let mut min_q = rem.clone();
        for (r, deb) in one_pass_deb.iter().enumerate() {
            if !deb.is_zero() {
                let (q, _) = avail[r].div_rem(deb);
                if q < min_q {
                    min_q = q;
                }
            }
        }
        if !min_q.is_zero() {
            for (r, &f) in res_vars.iter().enumerate() {
                if !one_pass_deb[r].is_zero() {
                    let total_deb = min_q.mul_ref(&one_pass_deb[r]);
                    state[f].sub_assign_ref(&total_deb);
                }
            }
            done = done.add_ref(&min_q);
            rem = rem.sub_checked(&min_q).unwrap();
        }
    } else {
        // Build doubling table (M^{2^i}, debit_row * S_{2^i}) once up to 2^i <= rem.
        let mut tables: Vec<(NatMatrix, Vec<Vec<Nat>>, Nat)> = Vec::new();
        let can_start = one_pass_deb
            .iter()
            .zip(max_deb_stop.iter())
            .all(|(d, cap)| d <= cap);
        if can_start {
            tables.push((m_mat.clone(), debit_rows, Nat::ONE));
            loop {
                let (p_prev, d_prev, pow_prev) = tables.last().unwrap();
                let pow_next = pow_prev.mul_ref(&Nat::from_u64(2));
                if pow_next > rem {
                    break;
                }
                let mut d_next = Vec::with_capacity(num_res);
                let mut ok = true;
                for (r, row) in d_prev.iter().enumerate() {
                    let Ok(next_row) = row_add_mul_mat(row, p_prev, budget) else {
                        ok = false;
                        break;
                    };
                    let Ok(deb_val) = m_mat_dot(&next_row, &u_state, budget) else {
                        ok = false;
                        break;
                    };
                    if deb_val > max_deb_stop[r] {
                        ok = false;
                        break;
                    }
                    d_next.push(next_row);
                }
                if !ok {
                    break;
                }
                let Ok(p_next) = p_prev.mul_mat(p_prev, budget) else {
                    break;
                };
                tables.push((p_next, d_next, pow_next));
            }
        }

        // Check if support of U-vars guarantees an early stop before any reservoir exhausts.
        if let Some(sv) = stop_variable {
            if !is_res[sv] {
                let sgraph = sgraph_opt.get_or_insert_with(|| {
                    SupportGraph::new(SupportMatrix::from_nat_matrix(&m_mat))
                });
                if let StopResult::Found(t) = sgraph.first_zero(&start_mask, sv) {
                    if t <= rem && (t.bit_len() as usize) <= tables.len() {
                        if let Some((mut next_u, deb_t)) =
                            eval_from_doubling_table(&tables, &u_state, &t, &max_deb_stop, budget)
                        {
                            for (r, &f) in res_vars.iter().enumerate() {
                                next_u[f] = state[f].sub_checked(&deb_t[r]).unwrap();
                            }
                            let d = done.add_ref(&t);
                            return Ok(Some(EvalResult {
                                values: next_u,
                                steps: d.clone(),
                                first_zero: StopResult::Found(d),
                                terminated: true,
                            }));
                        }
                    }
                }
            }
        }

        // Top-down O(log k) vector-only assembly of largest safe k <= rem.
        if !tables.is_empty() && one_pass_deb.iter().zip(avail.iter()).all(|(d, a)| d <= a) {
            let mut cur_k = Nat::ZERO;
            let mut cur_u = u_state.clone();
            let mut cur_deb = vec![Nat::ZERO; num_res];

            for (p_i, d_i, pow2_i) in tables.iter().rev() {
                let cand_k = cur_k.add_ref(pow2_i);
                if cand_k > rem {
                    continue;
                }
                let mut cand_deb = Vec::with_capacity(num_res);
                let mut ok = true;
                for (r, row) in d_i.iter().enumerate() {
                    let Ok(extra) = m_mat_dot(row, &cur_u, budget) else {
                        ok = false;
                        break;
                    };
                    let sum_d = cur_deb[r].add_ref(&extra);
                    if sum_d > avail[r] {
                        ok = false;
                        break;
                    }
                    cand_deb.push(sum_d);
                }
                if !ok {
                    continue;
                }
                let Ok(cand_u) = p_i.mul_vec(&cur_u, budget) else {
                    continue;
                };
                cur_k = cand_k;
                cur_u = cand_u;
                cur_deb = cand_deb;
            }

            if !cur_k.is_zero() {
                let mut next_state = cur_u;
                for (r, &f) in res_vars.iter().enumerate() {
                    next_state[f] = state[f].sub_checked(&cur_deb[r]).unwrap();
                }
                state = next_state;
                done = done.add_ref(&cur_k);
                rem = rem.sub_checked(&cur_k).unwrap();
            }
        }
    }

    // Execute remaining boundary crossing pass(es), pruning any dead reservoir ops on handoff!
    while !rem.is_zero() {
        step_ops_nat(ops, &mut state);
        check_state_budget(&state, budget)?;
        done = done.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();
        if let Some(sv) = stop_variable {
            if state[sv].is_zero() {
                return Ok(Some(EvalResult {
                    values: state,
                    steps: done.clone(),
                    first_zero: StopResult::Found(done),
                    terminated: true,
                }));
            }
        }
        if !rem.is_zero() && res_vars.iter().any(|&f| state[f].is_zero()) {
            let live_ops = prune_dead_reservoir_ops(ops, &is_res, &state);
            if live_ops.is_empty() {
                return Ok(Some(EvalResult {
                    values: state,
                    steps: steps.clone(),
                    first_zero: StopResult::Never,
                    terminated: false,
                }));
            }
            let mut tail = eval_l0_component(
                &live_ops,
                width,
                &state,
                &rem,
                stop_variable,
                budget,
                enable_dynamic,
            )?;
            tail.steps = done.add_ref(&tail.steps);
            tail.first_zero = match tail.first_zero {
                StopResult::Found(t) => StopResult::Found(done.add_ref(&t)),
                StopResult::UpTo(t) => StopResult::UpTo(done.add_ref(&t)),
                StopResult::Never => StopResult::Never,
            };
            return Ok(Some(tail));
        }
    }

    Ok(Some(EvalResult {
        values: state,
        steps: done.clone(),
        first_zero: if stop_variable.is_some() {
            StopResult::UpTo(done)
        } else {
            StopResult::Never
        },
        terminated: false,
    }))
}

fn verify_guards_invariant(
    sgraph: &mut SupportGraph,
    start_mask: &MaskKey,
    checks: &[(MaskKey, bool)],
) -> bool {
    sgraph.ensure_orbit(start_mask);
    let node = sgraph.nodes.get(start_mask).unwrap().clone();
    let cycle = &sgraph.cycles[node.cycle_id];
    if node.dist_to_cycle + cycle.len() > 256 {
        return false;
    }
    let mask_matches = |mask: &MaskKey| -> bool {
        checks.iter().all(|(g_mask, expected)| {
            let is_pos = !g_mask.bit_and(mask).words.iter().all(|&w| w == 0);
            is_pos == *expected
        })
    };
    let mut cur = start_mask.clone();
    for _ in 0..node.dist_to_cycle {
        if !mask_matches(&cur) {
            return false;
        }
        cur = sgraph.nodes[&cur].next.clone();
    }
    cycle.iter().all(mask_matches)
}

fn eval_from_doubling_table(
    tables: &[(NatMatrix, Vec<Vec<Nat>>, Nat)],
    u_state: &[Nat],
    t: &Nat,
    max_deb: &[Nat],
    budget: &BitBudget,
) -> Option<(Vec<Nat>, Vec<Nat>)> {
    let num_res = max_deb.len();
    let mut cur_u = u_state.to_vec();
    let mut cur_deb = vec![Nat::ZERO; num_res];
    let bytes = t.to_le_bytes();
    let total_bits = t.bit_len() as usize;
    for bit_idx in 0..total_bits {
        if ((bytes[bit_idx / 8] >> (bit_idx % 8)) & 1) == 1 {
            let (p_i, d_i, _) = &tables[bit_idx];
            for (r, row) in d_i.iter().enumerate() {
                let extra = m_mat_dot(row, &cur_u, budget).ok()?;
                let sum_d = cur_deb[r].add_ref(&extra);
                if sum_d > max_deb[r] {
                    return None;
                }
                cur_deb[r] = sum_d;
            }
            cur_u = p_i.mul_vec(&cur_u, budget).ok()?;
        }
    }
    Some((cur_u, cur_deb))
}

fn row_add_mul_mat(
    row: &[Nat],
    mat: &NatMatrix,
    budget: &BitBudget,
) -> Result<Vec<Nat>, EvalError> {
    let w = row.len();
    let mut out = row.to_vec();
    for (k, rk) in row.iter().enumerate().take(w) {
        if rk.is_zero() {
            continue;
        }
        for (c, out_c) in out.iter_mut().enumerate().take(w) {
            let mkc = mat.get(k, c);
            if !mkc.is_zero() {
                let prod = rk.checked_mul_budget(mkc, budget)?;
                out_c.add_assign_owned(&prod);
                budget.check_value_bits(out_c.bit_len())?;
            }
        }
    }
    Ok(out)
}

fn m_mat_dot(row: &[Nat], x: &[Nat], budget: &BitBudget) -> Result<Nat, EvalError> {
    let mut acc = Nat::ZERO;
    for (a, b) in row.iter().zip(x.iter()) {
        if !a.is_zero() && !b.is_zero() {
            let prod = a.checked_mul_budget(b, budget)?;
            acc.add_assign_owned(&prod);
            budget.check_value_bits(acc.bit_len())?;
        }
    }
    Ok(acc)
}

#[cfg(test)]
mod tests {
    use super::*;
    use blind_codec::{decode, Limits};
    use blind_ir::{lower_tree, region_from_flat_ops};

    fn check_against_literal(ops: &[CompactOp], width: usize, init: &[u64], max_t: u64) {
        let region = region_from_flat_ops(ops.to_vec(), width);
        let init_nat: Vec<Nat> = init.iter().copied().map(Nat::from_u64).collect();
        let budget = BitBudget::default();
        for t in [1u64, 2, 5, 13, max_t] {
            for sv in [None, Some(0), Some(width - 1)] {
                let fast =
                    eval_l0_component(ops, width, &init_nat, &Nat::from_u64(t), sv, &budget, true)
                        .unwrap();
                let lit = eval_region_literal(&region, &init_nat, &Nat::from_u64(t), sv, &budget)
                    .unwrap();
                assert_eq!(fast.values, lit.values, "t={t} sv={sv:?} values");
                assert_eq!(fast.steps, lit.steps, "t={t} sv={sv:?} steps");
                assert_eq!(fast.terminated, lit.terminated, "t={t} sv={sv:?} term");
            }
        }
    }

    #[test]
    fn pid1771_t1e12_stop_exact_and_fast() {
        let tree = decode(&Nat::from_u64(1771), &Limits::l0(), None).unwrap();
        let ir = lower_tree(&tree).unwrap();
        let ops = ir.flat_ops().unwrap();
        let init = vec![
            Nat::from_u64(1),
            Nat::from_u64(3),
            Nat::from_u64(10u64.pow(12)),
        ];
        let steps = Nat::from_u64(10u64.pow(12));
        let budget = BitBudget::default();
        let res = eval_l0_component(ops, ir.width, &init, &steps, Some(2), &budget, true).unwrap();
        assert_eq!(res.steps, Nat::from_u64(250_000_000_000));
        assert_eq!(
            res.first_zero,
            StopResult::Found(Nat::from_u64(250_000_000_000))
        );
        assert!(res.terminated);
        assert_eq!(res.values[2], Nat::ZERO);

        let t0 = std::time::Instant::now();
        for _ in 0..100 {
            let r =
                eval_l0_component(ops, ir.width, &init, &steps, Some(2), &budget, true).unwrap();
            std::hint::black_box(r);
        }
        let per_call = t0.elapsed() / 100;
        assert!(per_call.as_micros() < 500, "pid1771 too slow: {per_call:?}");
    }

    #[test]
    fn nonstationary_doubling_multi_reservoir_and_guards() {
        // Non-stationary cycling U-vars (0 <-> 1) with two pure reservoirs (2, 3):
        // (0 -> 4), (1 -> 0), (4 -> 1), (2, 0 -> 0, 5), (3, 1 -> 1, 6)
        let ops_multi = vec![
            CompactOp::from_slices(&[0], &[], &[4]),
            CompactOp::from_slices(&[1], &[], &[0]),
            CompactOp::from_slices(&[4], &[], &[1]),
            CompactOp::from_slices(&[2, 0], &[], &[0, 5]),
            CompactOp::from_slices(&[3, 1], &[], &[1, 6]),
        ];
        check_against_literal(&ops_multi, 7, &[2, 5, 11, 20, 0, 0, 0], 40);

        // Large-horizon multi-reservoir: verify T=10^9 handles sequential reservoir exhaustion.
        let big = eval_l0_component(
            &ops_multi,
            7,
            &[
                Nat::from_u64(2),
                Nat::from_u64(5),
                Nat::from_u64(10u64.pow(9)),
                Nat::from_u64(3 * 10u64.pow(9)),
                Nat::ZERO,
                Nat::ZERO,
                Nat::ZERO,
            ],
            &Nat::from_u64(10u64.pow(9)),
            Some(2),
            &BitBudget::default(),
            true,
        )
        .unwrap();
        assert!(big.terminated);
        assert_eq!(big.values[2], Nat::ZERO);

        // Guard-invariant active + mid-pass zeroed guard + flipping guard fallback.
        // 1) Untouched active guard v3=1 on reservoir v0, non-stationary v1<->v2.
        let guarded_const = vec![
            CompactOp::from_slices(&[1], &[], &[4]),
            CompactOp::from_slices(&[2], &[], &[1]),
            CompactOp::from_slices(&[4], &[], &[2]),
            CompactOp::from_slices(&[0, 1], &[3], &[1, 5]),
        ];
        check_against_literal(&guarded_const, 6, &[25, 3, 7, 1, 0, 0], 30);

        // 2) Guard v3 temporarily emptied before guarded delta, then restored: delta never fires!
        let guarded_mid_empty = vec![
            CompactOp::from_slices(&[3], &[], &[4]),
            CompactOp::from_slices(&[0, 1], &[3], &[1]),
            CompactOp::from_slices(&[4], &[], &[3]),
            CompactOp::from_slices(&[0, 1], &[], &[1, 5]),
        ];
        check_against_literal(&guarded_mid_empty, 6, &[20, 3, 0, 1, 0, 0], 30);

        // 3) Guard v3 consumed after pass 0 (flips 1 -> 0): must safely fall back!
        let guarded_flip = vec![
            CompactOp::from_slices(&[0, 1], &[3], &[1, 5]),
            CompactOp::from_slices(&[3], &[], &[4]),
        ];
        check_against_literal(&guarded_flip, 6, &[20, 3, 0, 1, 0, 0], 10);
    }
}
