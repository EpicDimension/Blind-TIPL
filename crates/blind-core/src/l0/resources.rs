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

fn eval_finite_supply(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
    enable_dynamic: bool,
) -> Result<EvalResult, EvalError> {
    // Check which variables belong to the finite closure (actually non-delta-target DAG).
    // Once all delta instructions have a zero source that cannot be replenished by any D0 op,
    // the remainder is PureD0 on the non-delta instructions!
    let d0_only: Vec<CompactOp> = ops.iter().copied().filter(|op| !op.is_delta()).collect();
    let deltas: Vec<&CompactOp> = ops.iter().filter(|op| op.is_delta()).collect();

    // Precompute which variables can ever receive supply from D0-only ops.
    let mut has_d0_producer = vec![false; width];
    for op in &d0_only {
        for &t in op.target_slice() {
            has_d0_producer[t as usize] = true;
        }
    }

    let mut state = initial.to_vec();
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();

    // Run up to 64 bounded passes to drain immediate finite/nonrenewable deltas,
    // checking after each pass whether all deltas are permanently dead.
    let mut stalled_without_delta = 0usize;
    while !rem.is_zero() && stalled_without_delta < 8 {
        let mut any_delta_fired = false;
        let mut all_deltas_permanently_dead = true;
        for op in ops {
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

        // Check if every delta has at least one source that is zero and has no positive ancestor in finite closure.
        // Conservative exact check: if NO variable with a D0 producer or delta source is positive, or if every delta
        // has a source with zero value and zero D0 producer:
        for d in &deltas {
            let s0 = d.sources[0] as usize;
            let s1 = d.sources[1] as usize;
            let dead0 = state[s0].is_zero() && !has_d0_producer[s0];
            let dead1 = state[s1].is_zero() && !has_d0_producer[s1];
            if !dead0 && !dead1 {
                all_deltas_permanently_dead = false;
                break;
            }
        }

        if all_deltas_permanently_dead {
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
        crate::l0::dynamic::eval_l0_dynamic(ops, width, &state, &rem, stop_variable, budget)?
    } else {
        let region = blind_ir::region_from_flat_ops(ops.to_vec(), width);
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
/// when a single reservoir variable pays an unguarded linear loop, falling back cleanly
/// to `eval_l0_dynamic` for general/multi-phase cases.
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
    // Fast path for the canonical single-reservoir `(M, B)` regime:
    // One finite source `f` that never receives targets in `ops` (pure reservoir),
    // unguarded ops (or all guards currently satisfied and invariant), and every delta uses `f`.
    if finite_sources.len() == 1 && !ops.iter().any(|op| op.nguard > 0) {
        let f = finite_sources[0] as usize;
        let f_never_target = ops.iter().all(|op| {
            !op.target_slice().contains(&(f as u32))
                && !(op.nsrc == 1 && op.sources[0] as usize == f)
        });
        let all_deltas_use_f = ops
            .iter()
            .filter(|op| op.is_delta())
            .all(|op| op.sources[0] as usize == f || op.sources[1] as usize == f);

        if f_never_target && all_deltas_use_f && width <= 16 {
            if let Some(res) =
                try_eval_reservoir_semigroup(ops, width, f, initial, steps, stop_variable, budget)?
            {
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

/// Pure-reservoir `(M, B)` semigroup solver:
/// While `x[f] > debit_in_pass(x)` for each delta cut, `x_U' = M * x_U` and `debit = b . x_U`.
/// Uses `O(log k)` doubling `(M^k, sum_{i=0}^{k-1} M^i)` + exact binary search for max safe `k`.
fn try_eval_reservoir_semigroup(
    ops: &[CompactOp],
    width: usize,
    f: usize,
    initial: &[Nat],
    steps: &Nat,
    stop_variable: Option<usize>,
    budget: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    // Build symbolic linear pass `(M, b)` assuming at every delta `(f, u)` we have `f >= u`.
    // Keep `f`'s row as identity `[0..0, 1, 0..0]` in `M`, and accumulate how much is subtracted from `f`
    // in `b` (linear functional on `x`, with `b[f] = 0`).
    let mut rows = vec![Nat::ZERO; width * width];
    for i in 0..width {
        rows[i * width + i] = Nat::ONE;
    }
    let mut debit_row = vec![Nat::ZERO; width];

    for op in ops {
        if !op.is_delta() {
            let s = op.sources[0] as usize;
            let s_copy: Vec<Nat> = rows[s * width..(s + 1) * width].to_vec();
            for &d in op.target_slice() {
                let d = d as usize;
                for c in 0..width {
                    rows[d * width + c].add_assign_owned(&s_copy[c]);
                }
            }
            for c in 0..width {
                rows[s * width + c] = Nat::ZERO;
            }
        } else {
            let u = if op.sources[0] as usize == f {
                op.sources[1] as usize
            } else {
                op.sources[0] as usize
            };
            // Under `f >= u`, delta transfers `row[u]` to targets, zeroes `row[u]`, and debits `row[u]` from `f`.
            let u_copy: Vec<Nat> = rows[u * width..(u + 1) * width].to_vec();
            if !u_copy[f].is_zero() {
                // `u` already depends on `f` within the same pass — fall back to dynamic/literal.
                return Ok(None);
            }
            for c in 0..width {
                debit_row[c].add_assign_owned(&u_copy[c]);
            }
            for &d in op.target_slice() {
                let d = d as usize;
                for c in 0..width {
                    rows[d * width + c].add_assign_owned(&u_copy[c]);
                }
            }
            for c in 0..width {
                rows[u * width + c] = Nat::ZERO;
            }
        }
    }

    if debit_row.iter().all(Nat::is_zero) {
        return Ok(None);
    }

    let m_mat = NatMatrix::from_dense(width, width, rows);
    let mut state = initial.to_vec();
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();

    // Check if support of U-vars guarantees stop_variable never vanishes on M.
    let mut u_state = state.clone();
    u_state[f] = Nat::ZERO;
    let mut sgraph = SupportGraph::new(SupportMatrix::from_nat_matrix(&m_mat));

    if let Some(sv) = stop_variable {
        if sv != f {
            if let StopResult::Found(t) = sgraph.first_zero(&MaskKey::from_state(&u_state), sv) {
                if t <= rem {
                    // Check if reservoir covers `t` passes; if so, stop occurs right at `t`.
                    if let Ok((p_t, s_t)) = pow_and_prefix_sum(&m_mat, &t, budget) {
                        let deb_t = dot_sum(&debit_row, &s_t, &u_state, budget)?;
                        if deb_t <= state[f] {
                            let mut next_u = p_t.mul_vec(&u_state, budget)?;
                            next_u[f] = state[f].sub_checked(&deb_t).unwrap();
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
    }

    // Binary search largest `k <= rem` such that total debit over `k` passes <= state[f]
    // (and strictly `< state[f]` if `stop_variable == Some(f)` so `f` doesn't hit 0 early).
    let mut low = Nat::ZERO;
    let mut high = rem.clone();
    let one_pass_deb = m_mat_dot(&debit_row, &u_state, budget)?;
    if state[f] >= one_pass_deb {
        // Exponential bracketing first from 1, 2, 4, ... up to rem
        let mut probe = Nat::ONE;
        while probe <= rem {
            match pow_and_prefix_sum(&m_mat, &probe, budget) {
                Ok((_, s_p)) => {
                    let deb = dot_sum(&debit_row, &s_p, &u_state, budget)?;
                    let ok = if stop_variable == Some(f) {
                        deb < state[f]
                    } else {
                        deb <= state[f]
                    };
                    if ok {
                        low = probe.clone();
                        if probe == rem {
                            high = rem.clone();
                            break;
                        }
                        probe = probe.mul_ref(&Nat::from_u64(2)).min_ref(&rem).clone();
                    } else {
                        high = probe;
                        break;
                    }
                }
                Err(_) => {
                    high = probe;
                    break;
                }
            }
        }
        // Binary search between low and high
        while low.add_u64(1) < high {
            let sum = low.add_ref(&high);
            let (mid, _) = sum.div_rem_u64(2);
            match pow_and_prefix_sum(&m_mat, &mid, budget) {
                Ok((_, s_m)) => {
                    let deb = dot_sum(&debit_row, &s_m, &u_state, budget)?;
                    let ok = if stop_variable == Some(f) {
                        deb < state[f]
                    } else {
                        deb <= state[f]
                    };
                    if ok {
                        low = mid;
                    } else {
                        high = mid;
                    }
                }
                Err(_) => {
                    high = mid;
                }
            }
        }
    }

    if !low.is_zero() {
        let (p_k, s_k) = pow_and_prefix_sum(&m_mat, &low, budget)?;
        let deb_k = dot_sum(&debit_row, &s_k, &u_state, budget)?;
        let mut next_state = p_k.mul_vec(&u_state, budget)?;
        next_state[f] = state[f].sub_checked(&deb_k).unwrap();
        state = next_state;
        done = done.add_ref(&low);
        rem = rem.sub_checked(&low).unwrap();
    }

    // Execute remaining boundary crossing pass(es) where fuel exhausts (`<= 4` passes to settle),
    // then hand off tail to PureD0 if `state[f] == 0`!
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
        if state[f].is_zero() && !rem.is_zero() {
            let d0_only: Vec<CompactOp> = ops.iter().copied().filter(|op| !op.is_delta()).collect();
            if d0_only.is_empty() {
                return Ok(Some(EvalResult {
                    values: state,
                    steps: steps.clone(),
                    first_zero: StopResult::Never,
                    terminated: false,
                }));
            }
            let mut tail = eval_pure_d0(&d0_only, width, &state, &rem, stop_variable, budget)?;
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

fn dot_sum(
    row: &[Nat],
    sum_mat: &NatMatrix,
    x: &[Nat],
    budget: &BitBudget,
) -> Result<Nat, EvalError> {
    let sx = sum_mat.mul_vec(x, budget)?;
    m_mat_dot(row, &sx, budget)
}

/// Binary doubling to compute `(M^k, sum_{i=0}^{k-1} M^i)` in `O(n^3 log k)`.
fn pow_and_prefix_sum(
    m: &NatMatrix,
    k: &Nat,
    budget: &BitBudget,
) -> Result<(NatMatrix, NatMatrix), EvalError> {
    let n = m.rows;
    if k.is_zero() {
        return Ok((NatMatrix::identity(n), NatMatrix::zeros(n, n)));
    }
    if k.is_one() {
        return Ok((m.clone(), NatMatrix::identity(n)));
    }
    let mut p = NatMatrix::identity(n); // M^{cur}
    let mut s = NatMatrix::zeros(n, n); // sum_{0..cur-1} M^i
    let total_bits = k.bit_len();
    let bytes = k.to_le_bytes();

    // MSB-to-LSB binary method:
    // bit == 0: s' = (I + p) * s; p' = p * p
    // bit == 1: first double, then s'' = s' + p'; p'' = p' * M
    for bit_idx in (0..total_bits).rev() {
        // Double
        if !s.is_zero() {
            let i_plus_p = add_identity(&p, budget)?;
            s = i_plus_p.mul_mat(&s, budget)?;
            p = p.mul_mat(&p, budget)?;
        }
        let byte = bytes[(bit_idx / 8) as usize];
        if ((byte >> (bit_idx % 8)) & 1) == 1 {
            s = add_mats(&s, &p, budget)?;
            p = p.mul_mat(m, budget)?;
        }
    }
    Ok((p, s))
}

fn add_identity(m: &NatMatrix, budget: &BitBudget) -> Result<NatMatrix, EvalError> {
    let mut data = m.data.clone();
    for i in 0..m.rows {
        let idx = i * m.cols + i;
        data[idx] = data[idx].add_u64(1);
        budget.check_value_bits(data[idx].bit_len())?;
    }
    Ok(NatMatrix::from_dense(m.rows, m.cols, data))
}

fn add_mats(a: &NatMatrix, b: &NatMatrix, budget: &BitBudget) -> Result<NatMatrix, EvalError> {
    let mut data = Vec::with_capacity(a.data.len());
    for (x, y) in a.data.iter().zip(b.data.iter()) {
        let s = x.add_ref(y);
        budget.check_value_bits(s.bit_len())?;
        data.push(s);
    }
    Ok(NatMatrix::from_dense(a.rows, a.cols, data))
}
