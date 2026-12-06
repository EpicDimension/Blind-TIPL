use std::collections::VecDeque;

use blind_bigint::{BitBudget, Nat};
use blind_ir::CompactOp;
use rustc_hash::FxHashMap;

use crate::d0::{GuardFlowPlan, MaskKey, NatMatrix, SupportGraph, SupportMatrix};
use crate::l0::positive_fir::{
    add_deb_mul, pow_reservoir_step, sq_md, step_md, try_shortcut_reservoir_step,
    ReservoirShortcutOutcome,
};
use crate::literal::{check_state_budget, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

/// Potential certificate kind for global or finite-supply L0 bounding.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BoundKind {
    TotalFlow,
    CoreBounded,
}

/// Certified integer potential `W` (`1..=8` per variable) proving `sum(W[v] * x[v])` is nonincreasing.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BoundCertificate {
    pub kind: BoundKind,
    pub weights: Vec<u64>,
}

/// Verify an integer potential `W` against every instruction in `ops`.
#[must_use]
pub fn check_certificate(ops: &[CompactOp], w: usize, weights: &[u64], kind: BoundKind) -> bool {
    weights.len() == w
        && ops.iter().all(|op| {
            let lhs = op.src_slice().iter().try_fold(0u64, |a, &s| {
                let u = s as usize;
                (u < w && (kind != BoundKind::CoreBounded || weights[u] > 0))
                    .then(|| a.checked_add(weights[u]))
                    .flatten()
            });
            let init = u64::from(kind == BoundKind::TotalFlow && op.is_delta());
            let rhs = op.target_slice().iter().try_fold(init, |a, &t| {
                ((t as usize) < w)
                    .then(|| a.checked_add(weights[t as usize]))
                    .flatten()
            });
            matches!((lhs, rhs), (Some(l), Some(r)) if l >= r)
        })
}

/// Find a compact integer potential `W` with weights in `0..=8` via column-deduplicated CSP.
#[must_use]
pub fn find_small_potential(
    ops: &[CompactOp],
    w: usize,
    kind: BoundKind,
) -> Option<BoundCertificate> {
    if w == 0 || w * ops.len().max(1) > 65_536 {
        return None;
    }
    let (mut used, mut rows, mut rhs) = (vec![false; w], Vec::new(), Vec::new());
    for op in ops {
        let mut r = vec![0i64; w];
        for &s in op.src_slice() {
            (used[s as usize], r[s as usize]) = (true, r[s as usize] + 1);
        }
        for &t in op.target_slice() {
            r[t as usize] -= 1;
        }
        rows.push(r);
        rhs.push(i64::from(kind == BoundKind::TotalFlow && op.is_delta()));
    }
    let lo: Vec<i64> = (0..w)
        .map(|v| i64::from(kind == BoundKind::CoreBounded && used[v]))
        .collect();
    [1i64, 2, 4, 8].into_iter().find_map(|b| {
        csp_search(&rows, &rhs, b, &lo)
            .filter(|wt| check_certificate(ops, w, wt, kind))
            .map(|weights| BoundCertificate { kind, weights })
    })
}

/// Classify `ops` using `TotalFlow` first, then `CoreBounded`.
#[must_use]
pub fn classify_bounds(ops: &[CompactOp], width: usize) -> Option<BoundCertificate> {
    find_small_potential(ops, width, BoundKind::TotalFlow)
        .or_else(|| find_small_potential(ops, width, BoundKind::CoreBounded))
}

fn csp_search(rows: &[Vec<i64>], rhs: &[i64], bound: i64, lower: &[i64]) -> Option<Vec<u64>> {
    let (m, w) = (rows.len(), lower.len());
    let mut map: FxHashMap<Vec<i64>, usize> = FxHashMap::default();
    let (mut cols, mut vg, mut cnt, mut ilo) = (Vec::new(), vec![0; w], Vec::new(), Vec::new());
    for (j, &lj) in lower.iter().enumerate() {
        let col: Vec<i64> = rows.iter().map(|r| r[j]).collect();
        let g = *map.entry(col.clone()).or_insert_with(|| {
            cols.push(col);
            cnt.push(0);
            ilo.push(0);
            cols.len() - 1
        });
        (vg[j], cnt[g], ilo[g]) = (g, cnt[g] + 1, ilo[g] + lj);
    }
    let n = cols.len();
    let ihi: Vec<i64> = (0..n)
        .map(|g| {
            if cols[g].iter().all(|&c| c == 0) {
                0
            } else {
                cnt[g] * bound
            }
        })
        .collect();
    let (mut terms, mut inc) = (vec![Vec::new(); m], vec![Vec::new(); n]);
    for (g, col) in cols.iter().enumerate() {
        for (pc, &c) in col.iter().enumerate().filter(|(_, c)| **c != 0) {
            terms[pc].push((g, c));
            inc[g].push(pc);
        }
    }
    let (mut stack, mut nodes, mut work) = (vec![(ilo.clone(), ihi)], 0usize, 0usize);
    'node: while let Some((mut lo, mut hi)) = stack.pop() {
        nodes += 1;
        if nodes > 256 {
            return None;
        }
        let (mut q, mut in_q) = ((0..m).collect::<VecDeque<_>>(), vec![true; m]);
        while let Some(pc) = q.pop_front() {
            in_q[pc] = false;
            work += 1 + terms[pc].len();
            let ms: i64 = terms[pc]
                .iter()
                .map(|&(g, c)| c * if c > 0 { hi[g] } else { lo[g] })
                .sum();
            if work > 100_000 {
                return None;
            }
            if ms < rhs[pc] {
                continue 'node;
            }
            for &(g, c) in &terms[pc] {
                let prev = (lo[g], hi[g]);
                if c > 0 {
                    lo[g] = lo[g].max((rhs[pc] - (ms - c * hi[g]) + c - 1).div_euclid(c));
                } else {
                    hi[g] = hi[g].min(((ms - c * lo[g]) - rhs[pc]).div_euclid(-c));
                }
                if lo[g] > hi[g] {
                    continue 'node;
                }
                if (lo[g], hi[g]) != prev {
                    for &o in &inc[g] {
                        if !core::mem::replace(&mut in_q[o], true) {
                            q.push_back(o);
                        }
                    }
                }
            }
        }
        let mut piv: Option<usize> = None;
        for pc in 0..m {
            if terms[pc].iter().map(|&(g, c)| c * lo[g]).sum::<i64>() < rhs[pc] {
                for &(g, c) in &terms[pc] {
                    let ok = piv.is_none_or(|p| {
                        (inc[g].len(), hi[p] - lo[p]) > (inc[p].len(), hi[g] - lo[g])
                    });
                    if c > 0 && lo[g] < hi[g] && ok {
                        piv = Some(g);
                    }
                }
            }
        }
        let Some(p) = piv else {
            let mut ex: Vec<i64> = lo.iter().zip(&ilo).map(|(a, b)| a - b).collect();
            let mut wt = Vec::with_capacity(w);
            for (j, &lj) in lower.iter().enumerate() {
                let give = (bound - lj).min(ex[vg[j]]).max(0);
                ex[vg[j]] -= give;
                wt.push((lj + give) as u64);
            }
            return ex.iter().all(|&e| e == 0).then_some(wt);
        };
        if stack.len() + (hi[p] - lo[p] + 1) as usize > 256 {
            return None;
        }
        for val in (lo[p]..=hi[p]).rev() {
            let (mut l2, mut h2) = (lo.clone(), hi.clone());
            (l2[p], h2[p]) = (val, val);
            stack.push((l2, h2));
        }
    }
    None
}

/// Boolean backward reader proof: `mask[v] == true` certifies `next_pass[v] >= cur[v]`.
#[must_use]
pub fn lower_diagonal_mask(ops: &[CompactOp], w: usize) -> Vec<bool> {
    let words = w.div_ceil(64).max(1);
    let (mut cols, z) = (vec![vec![0u64; words]; w], vec![0u64; words]);
    for (v, col) in cols.iter_mut().enumerate() {
        col[v / 64] = 1u64 << (v % 64);
    }
    for op in ops.iter().rev() {
        let t = op.target_slice();
        let x = t.first().map_or(&z, |&v| &cols[v as usize]).clone();
        let y = t.get(1).map_or(&z, |&v| &cols[v as usize]).clone();
        let a = op.sources[0] as usize;
        if !op.is_delta() {
            for k in 0..words {
                let u = x[k] | y[k];
                cols[a][k] = if op.nguard > 0 { cols[a][k] & u } else { u };
            }
        } else {
            let b = op.sources[1] as usize;
            let (oa, ob, bw, bb) = (cols[a].clone(), cols[b].clone(), b / 64, 1u64 << (b % 64));
            for k in 0..words {
                let (pb, two, one) = (if k == bw { bb } else { 0 }, x[k] & y[k], x[k] ^ y[k]);
                cols[a][k] = oa[k] & (two | (one & (!ob[k] | !pb)));
                cols[b][k] = ob[k] & (two | (one & (!oa[k] | pb)));
            }
        }
    }
    (0..w)
        .map(|v| ((cols[v][v / 64] >> (v % 64)) & 1) != 0)
        .collect()
}

pub(crate) fn live_ops_from_state(ops: &[CompactOp], state: &[Nat]) -> Vec<CompactOp> {
    let mut pos: Vec<bool> = state.iter().map(|v| !v.is_zero()).collect();
    let ok = |op: &CompactOp, p: &[bool]| {
        op.src_slice().iter().all(|&s| p[s as usize])
            && op.guard_slice().iter().all(|&g| p[g as usize])
    };
    while ops.iter().fold(false, |mut ch, op| {
        if ok(op, &pos) {
            for &t in op.target_slice() {
                ch |= !core::mem::replace(&mut pos[t as usize], true);
            }
        }
        ch
    }) {}
    ops.iter().copied().filter(|op| ok(op, &pos)).collect()
}

fn support_fz(mat: &NatMatrix, state: &[Nat], sv: usize) -> StopResult {
    SupportGraph::new(SupportMatrix::from_nat_matrix(mat))
        .first_zero(&MaskKey::from_state(state), sv)
}

fn brent_clamped_fz(
    live: &[CompactOp],
    state: &[Nat],
    sv: usize,
    clamp_one: &[bool],
    rem: Option<&Nat>,
    max_iters: usize,
) -> (Vec<Nat>, Nat, StopResult) {
    let mut x = state.to_vec();
    let clamp = |xs: &mut [Nat]| {
        for (v, &c) in xs.iter_mut().zip(clamp_one) {
            if c && !v.is_zero() {
                *v = Nat::ONE;
            }
        }
    };
    clamp(&mut x);
    let (mut ckpt, mut per, mut pwr, mut steps) = (x.clone(), 0u64, 1u64, Nat::ZERO);
    for _ in 0..max_iters {
        if rem.is_some_and(|r| &steps >= r) {
            return (x, steps.clone(), StopResult::UpTo(steps));
        }
        step_ops_nat(live, &mut x);
        clamp(&mut x);
        steps = steps.add_u64(1);
        if x[sv].is_zero() {
            return (x, steps.clone(), StopResult::Found(steps));
        }
        if x == ckpt {
            return (x, steps, StopResult::Never);
        }
        per += 1;
        if per == pwr {
            (ckpt, pwr, per) = (x.clone(), pwr.saturating_mul(2), 0);
        }
    }
    (x, steps.clone(), StopResult::UpTo(steps))
}

/// Horizon-free exact `StopResult::Never` promotion from `state` (`state[sv] > 0`).
pub fn try_prove_never_after_horizon(
    ops: &[CompactOp],
    w: usize,
    state: &[Nat],
    sv: usize,
    bgt: &BitBudget,
) -> bool {
    if sv >= w || state[sv].is_zero() {
        return false;
    }
    let live = live_ops_from_state(ops, state);
    if live.is_empty()
        || !live.iter().any(|op| op.src_slice().contains(&(sv as u32)))
        || lower_diagonal_mask(&live, w)[sv]
    {
        return true;
    }
    if let Some(tf) = find_small_potential(&live, w, BoundKind::TotalFlow) {
        if tf
            .weights
            .iter()
            .zip(state)
            .all(|(&wt, v)| wt == 0 || v.is_zero())
        {
            let d0: Vec<CompactOp> = live.iter().copied().filter(|op| !op.is_delta()).collect();
            let never = d0.is_empty()
                || if !d0.iter().any(|op| op.nguard > 0) {
                    support_fz(&NatMatrix::from_d0_ops(&d0, w), state, sv) == StopResult::Never
                } else {
                    GuardFlowPlan::new(d0, w)
                        .evaluate(state, &Nat::from_u64(1_000_000_000_000), Some(sv), bgt)
                        .is_ok_and(|r| r.first_zero == StopResult::Never)
                };
            if never {
                return true;
            }
        }
    }
    if let Some(cb) = find_small_potential(&live, w, BoundKind::CoreBounded) {
        let mask: Vec<bool> = cb.weights.iter().map(|&wt| wt == 0).collect();
        if brent_clamped_fz(&live, state, sv, &mask, None, 4096).2 == StopResult::Never {
            return true;
        }
    }
    let mut next = state.to_vec();
    step_ops_nat(&live, &mut next);
    next == state
}

/// Backward topological obligation profile for a produced-reservoir finite-supply component.
#[derive(Clone, Debug)]
pub struct FiniteSupplyProfile {
    pub width: usize,
    pub res_vars: Vec<usize>,
    pub in_cone: Vec<bool>,
    pub weights: Vec<Nat>,
    pub is_barrier: Vec<bool>,
}

impl FiniteSupplyProfile {
    #[must_use]
    pub fn analyze(ops: &[CompactOp], width: usize) -> Option<Self> {
        if width == 0 || ops.is_empty() || !ops.iter().any(CompactOp::is_delta) {
            return None;
        }
        let (mut in_f, mut vfin) = (vec![false; ops.len()], vec![false; width]);
        loop {
            vfin.fill(true);
            for (pc, op) in ops.iter().enumerate() {
                if !in_f[pc] {
                    for &t in op.target_slice() {
                        vfin[t as usize] = false;
                    }
                }
            }
            let mut ch = false;
            for (pc, op) in ops.iter().enumerate() {
                if !in_f[pc] && op.src_slice().iter().all(|&s| vfin[s as usize]) {
                    (in_f[pc], ch) = (true, true);
                }
            }
            if !ch {
                break;
            }
        }
        let mut is_res = vec![false; width];
        for op in ops.iter().filter(|op| op.is_delta()) {
            let (s0, s1) = (op.sources[0] as usize, op.sources[1] as usize);
            if !is_res[s0] && !is_res[s1] {
                is_res[match (vfin[s0], vfin[s1]) {
                    (true, true) => s0.min(s1),
                    (true, false) => s0,
                    (false, true) => s1,
                    (false, false) => return None,
                }] = true;
            }
        }
        let res_vars: Vec<usize> = (0..width).filter(|&v| is_res[v]).collect();
        let mut in_cone = is_res.clone();
        while ops.iter().fold(false, |mut ch, op| {
            if op.target_slice().iter().any(|&t| in_cone[t as usize]) {
                for &s in op.src_slice() {
                    ch |= !core::mem::replace(&mut in_cone[s as usize], true);
                }
            }
            ch
        }) {}
        if (0..width).any(|v| in_cone[v] && !vfin[v]) {
            return None;
        }
        let mut weights: Vec<Nat> = in_cone
            .iter()
            .map(|&b| if b { Nat::ONE } else { Nat::ZERO })
            .collect();
        for round in 0..=width {
            let mut ch = false;
            for op in ops {
                let st = op
                    .target_slice()
                    .iter()
                    .fold(Nat::ZERO, |a, &t| a.add_ref(&weights[t as usize]));
                for &s in op.src_slice() {
                    if in_cone[s as usize] && st > weights[s as usize] {
                        if st.bit_len() > 2048 || round == width {
                            return None;
                        }
                        (weights[s as usize], ch) = (st.clone(), true);
                    }
                }
            }
            if !ch {
                break;
            }
        }
        let is_barrier = ops
            .iter()
            .map(|op| {
                op.target_slice().iter().any(|&t| is_res[t as usize])
                    || (!op.is_delta() && is_res[op.sources[0] as usize])
                    || (op.is_delta()
                        && is_res[op.sources[0] as usize]
                        && is_res[op.sources[1] as usize])
            })
            .collect();
        Some(Self {
            width,
            res_vars,
            in_cone,
            weights,
            is_barrier,
        })
    }

    #[must_use]
    pub fn potential(&self, state: &[Nat]) -> Nat {
        state
            .iter()
            .enumerate()
            .filter(|&(v, val)| self.in_cone[v] && !val.is_zero())
            .fold(Nat::ZERO, |a, (v, val)| {
                a.add_ref(&self.weights[v].mul_ref(val))
            })
    }

    #[must_use]
    pub fn saturate_state(&self, state: &[Nat], cap: &Nat) -> Vec<Nat> {
        state
            .iter()
            .enumerate()
            .map(|(v, val)| {
                if self.in_cone[v] {
                    val.clone()
                } else {
                    val.min_ref(cap).clone()
                }
            })
            .collect()
    }
}

enum EdgeFacts {
    Barrier,
    Safe {
        next_mask: MaskKey,
        mat: NatMatrix,
        debits: Vec<Vec<Nat>>,
    },
}

fn build_edge_facts(
    ops: &[CompactOp],
    prof: &FiniteSupplyProfile,
    is_res: &[bool],
    res_idx: &[usize],
    cur: &MaskKey,
) -> EdgeFacts {
    let w = prof.width;
    let mut pos: Vec<bool> = (0..w).map(|i| cur.test(i)).collect();
    let (mut rows, mut debits) = (
        vec![Nat::ZERO; w * w],
        vec![vec![Nat::ZERO; w]; prof.res_vars.len()],
    );
    for i in 0..w {
        rows[i * w + i] = Nat::ONE;
    }
    for (pc, op) in ops.iter().enumerate() {
        let srcs_ok = op.src_slice().iter().all(|&s| pos[s as usize]);
        let grds_ok = op.guard_slice().iter().all(|&g| pos[g as usize]);
        if !srcs_ok || !grds_ok {
            continue;
        }
        if prof.is_barrier[pc] {
            return EdgeFacts::Barrier;
        }
        let s0 = op.sources[0] as usize;
        let s1 = op.sources.get(1).copied().unwrap_or(0) as usize;
        let (u, deb_r) = match (op.is_delta(), is_res[s0], is_res[s1]) {
            (false, _, _) => (s0, None),
            (true, true, false) => (s1, Some(res_idx[s0])),
            (true, false, true) => (s0, Some(res_idx[s1])),
            _ => return EdgeFacts::Barrier,
        };
        let u_row = rows[u * w..(u + 1) * w].to_vec();
        if let Some(r) = deb_r {
            if prof.res_vars.iter().any(|&rv| !u_row[rv].is_zero()) {
                return EdgeFacts::Barrier;
            }
            for (c, uv) in u_row.iter().enumerate() {
                debits[r][c].add_assign_owned(uv);
            }
        }
        rows[u * w..(u + 1) * w].fill(Nat::ZERO);
        pos[u] = false;
        for &t in op.target_slice() {
            let tu = t as usize;
            for (c, uv) in u_row.iter().enumerate() {
                rows[tu * w + c].add_assign_owned(uv);
            }
            pos[tu] = true;
        }
    }
    let mut next_mask = MaskKey::zeros(w);
    for (i, &p) in pos.iter().enumerate() {
        if p {
            next_mask.set(i);
        }
    }
    EdgeFacts::Safe {
        next_mask,
        mat: NatMatrix::from_dense(w, w, rows),
        debits,
    }
}

fn sat_cross(
    mat: &NatMatrix,
    debs: &[Vec<Nat>],
    s: &[Nat],
    avail: &[Nat],
    rem: &Nat,
    cap: &Nat,
) -> (Nat, Vec<Nat>, Vec<Nat>) {
    let exceeds = |ds: &[Nat]| ds.iter().zip(avail).any(|(d, a)| d > a);
    if exceeds(&step_md(mat, debs, s, Some(cap)).1) {
        return (Nat::ZERO, s.to_vec(), vec![Nat::ZERO; debs.len()]);
    }
    let (mut tbls, ub) = (
        vec![(mat.clone(), debs.to_vec(), Nat::ONE)],
        BitBudget::unbounded(),
    );
    while &tbls.last().unwrap().2.mul_ref(&Nat::from_u64(2)) <= rem {
        let (ref mp, ref dp, ref p2) = *tbls.last().unwrap();
        let next_p2 = p2.mul_ref(&Nat::from_u64(2));
        let (ms, ds) = sq_md(mp, dp, Some(cap), &ub).unwrap();
        let stop = exceeds(&step_md(&ms, &ds, s, Some(cap)).1);
        tbls.push((ms, ds, next_p2));
        if stop {
            break;
        }
    }
    let (mut ck, mut cs, mut cd) = (Nat::ZERO, s.to_vec(), vec![Nat::ZERO; debs.len()]);
    for (mi, di, p2) in tbls.iter().rev() {
        let cand = ck.add_ref(p2);
        if &cand <= rem {
            let (ns, ex) = step_md(mi, di, &cs, Some(cap));
            let nd: Vec<Nat> = cd
                .iter()
                .zip(&ex)
                .map(|(a, b)| a.add_ref(b).min_ref(cap).clone())
                .collect();
            if !exceeds(&nd) {
                (ck, cs, cd) = (cand, ns, nd);
            }
        }
    }
    (ck, cs, cd)
}

pub(crate) fn mk_eval(v: Vec<Nat>, s: Nat, fz: StopResult, t: bool) -> EvalResult {
    EvalResult {
        values: v,
        steps: s,
        first_zero: fz,
        terminated: t,
    }
}

fn run_produced_reservoir(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    sv_opt: Option<usize>,
    sat: bool,
    bgt: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    if (!sat && width > 64) || steps.is_zero() {
        return Ok(None);
    }
    let Some(prof) = FiniteSupplyProfile::analyze(ops, width) else {
        return Ok(None);
    };
    let (mut is_res, mut res_idx) = (vec![false; width], vec![usize::MAX; width]);
    for (r, &rv) in prof.res_vars.iter().enumerate() {
        (is_res[rv], res_idx[rv]) = (true, r);
    }
    let off_cone: Vec<bool> = prof.in_cone.iter().map(|&b| !b).collect();
    let mut state = if sat {
        let c = prof.potential(initial).add_u64(1);
        bgt.check_value_bits(c.bit_len())?;
        prof.saturate_state(initial, &c)
    } else {
        initial.to_vec()
    };
    let mut done = Nat::ZERO;
    let mut rem = steps.clone();
    let mut cache = FxHashMap::default();
    let mut barriers = 0usize;
    let ub = BitBudget::unbounded();
    let found = |s: Vec<Nat>, d: Nat| mk_eval(s, d.clone(), StopResult::Found(d), true);

    while !rem.is_zero() {
        let p_cur = prof.potential(&state);
        if p_cur.is_zero() {
            let live = live_ops_from_state(ops, &state);
            if live.is_empty() {
                return Ok(Some(mk_eval(
                    state,
                    done.add_ref(&rem),
                    StopResult::Never,
                    false,
                )));
            }
            if !live.iter().any(CompactOp::is_delta) {
                let off_fz = |fz| match fz {
                    StopResult::Found(x) => StopResult::Found(done.add_ref(&x)),
                    StopResult::UpTo(x) => StopResult::UpTo(done.add_ref(&x)),
                    StopResult::Never => StopResult::Never,
                };
                if !sat {
                    let mut t = crate::l0::resources::eval_pure_d0(
                        &live, width, &state, &rem, sv_opt, bgt,
                    )?;
                    t.steps = done.add_ref(&t.steps);
                    t.first_zero = off_fz(t.first_zero);
                    return Ok(Some(t));
                }
                let sv = sv_opt.unwrap();
                let (ns, tot, fz) = if !live.iter().any(|op| op.nguard > 0) {
                    let fz = match support_fz(&NatMatrix::from_d0_ops(&live, width), &state, sv) {
                        StopResult::Found(t) if t <= rem => StopResult::Found(done.add_ref(&t)),
                        StopResult::Never => StopResult::Never,
                        _ => StopResult::UpTo(done.add_ref(&rem)),
                    };
                    (state, done.add_ref(&rem), fz)
                } else {
                    let (ns, sd, raw) =
                        brent_clamped_fz(&live, &state, sv, &off_cone, Some(&rem), usize::MAX);
                    let fz = off_fz(raw);
                    let tot = done.add_ref(&if fz == StopResult::Never { rem } else { sd });
                    (ns, tot, fz)
                };
                let term = matches!(fz, StopResult::Found(_));
                return Ok(Some(mk_eval(ns, tot, fz, term)));
            }
        }
        let cap = p_cur.add_u64(1);
        if sat {
            state = prof.saturate_state(&state, &cap);
        }
        let (mut path, mut seen, mut cur, mut cyc_start) = (
            Vec::new(),
            FxHashMap::default(),
            MaskKey::from_state(&state),
            None,
        );
        while path.len() < 256 {
            if let Some(&idx) = seen.get(&cur) {
                cyc_start = Some(idx);
                break;
            }
            match cache
                .entry(cur.clone())
                .or_insert_with(|| build_edge_facts(ops, &prof, &is_res, &res_idx, &cur))
            {
                EdgeFacts::Barrier => break,
                EdgeFacts::Safe {
                    next_mask,
                    mat,
                    debits,
                } => {
                    seen.insert(cur, path.len());
                    path.push((mat.clone(), debits.clone()));
                    cur = next_mask.clone();
                }
            }
        }
        let cyc_u64 = path.len() as u64;
        let full = if cyc_start == Some(0) {
            rem.div_rem_u64(cyc_u64).0
        } else {
            Nat::ZERO
        };
        if !full.is_zero() {
            let cb = if sat { &ub } else { bgt };
            let (mut m_cyc, mut d_cyc) = path[0].clone();
            for (m_i, d_i) in &path[1..] {
                add_deb_mul(&mut d_cyc, d_i, &m_cyc, None, cb)?;
                m_cyc = m_i.mul_mat(&m_cyc, cb)?;
            }
            let avail: Vec<Nat> = prof
                .res_vars
                .iter()
                .map(|&rv| {
                    let g = sat
                        || sv_opt == Some(rv)
                        || ops.iter().any(|op| op.guard_slice().contains(&(rv as u32)));
                    if g {
                        state[rv].sub_u64_checked(1).unwrap_or(Nat::ZERO)
                    } else {
                        state[rv].clone()
                    }
                })
                .collect();
            let sv_hit = sv_opt
                .filter(|&sv| sat || !prof.res_vars.contains(&sv))
                .and_then(|sv| match support_fz(&m_cyc, &state, sv) {
                    StopResult::Found(t) if t <= full => Some(t),
                    _ => None,
                });
            let (mut u_only, mut ready, mut pow_kj) = (state.clone(), None, None);
            if !sat {
                for &rv in &prof.res_vars {
                    u_only[rv] = Nat::ZERO;
                }
                if let Some(out) = try_shortcut_reservoir_step(
                    &m_cyc,
                    &d_cyc,
                    &u_only,
                    &avail,
                    &avail,
                    &full,
                    sv_hit.as_ref(),
                    bgt,
                )? {
                    match out {
                        ReservoirShortcutOutcome::Stopped {
                            next_u,
                            next_debits,
                            steps: ct,
                        } if path.len() == 1 => ready = Some((ct, next_u, next_debits, true)),
                        ReservoirShortcutOutcome::Stopped { steps: ct, .. } => {
                            pow_kj = Some(ct.sub_u64_checked(1).unwrap());
                        }
                        ReservoirShortcutOutcome::Jumped {
                            next_u,
                            debits,
                            steps: ks,
                        } => {
                            ready = Some((ks, next_u, debits, false));
                        }
                    }
                }
            }
            if ready.is_none() && pow_kj.is_none() {
                let sat_s = if sat {
                    state.clone()
                } else {
                    prof.saturate_state(&state, &cap)
                };
                let lim = sv_hit
                    .as_ref()
                    .map_or(full.clone(), |t| t.min_ref(&full).clone());
                let (k_safe, ss, sd) = sat_cross(&m_cyc, &d_cyc, &sat_s, &avail, &lim, &cap);
                if sat && sv_hit.as_ref().is_some_and(|t| &k_safe >= t) {
                    return Ok(Some(found(
                        state,
                        done.add_ref(&sv_hit.unwrap().mul_ref(&Nat::from_u64(cyc_u64))),
                    )));
                }
                let clamp_hit = sv_hit
                    .as_ref()
                    .is_some_and(|t| &k_safe >= t && path.len() > 1);
                let kj = if clamp_hit {
                    sv_hit.unwrap().sub_u64_checked(1).unwrap()
                } else {
                    k_safe
                };
                if sat && !clamp_hit && !kj.is_zero() {
                    ready = Some((kj, ss, sd, false));
                } else {
                    pow_kj = Some(kj);
                }
            }
            if let Some(kj) = pow_kj.filter(|k| !k.is_zero()) {
                let (src, c_opt, pb) = if sat {
                    (&state, Some(&cap), &ub)
                } else {
                    (&u_only, None, bgt)
                };
                let (nu, ds) = pow_reservoir_step(m_cyc, d_cyc, src, &kj, c_opt, pb)?;
                ready = Some((kj, nu, ds, false));
            }
            if let Some((kj, mut nu, debs, stopped)) = ready.filter(|x| !x.0.is_zero()) {
                for (r, &rv) in prof.res_vars.iter().enumerate() {
                    nu[rv] = state[rv].sub_checked(&debs[r]).unwrap_or(Nat::ZERO);
                }
                if !sat {
                    check_state_budget(&nu, bgt)?;
                }
                state = nu;
                let sd = kj.mul_ref(&Nat::from_u64(cyc_u64));
                (done, rem) = (done.add_ref(&sd), rem.sub_checked(&sd).unwrap());
                if stopped || sv_opt.is_some_and(|sv| state[sv].is_zero()) {
                    return Ok(Some(found(state, done)));
                }
                if rem.is_zero() {
                    break;
                }
            }
        }
        if path.is_empty() {
            barriers += 1;
            if barriers > 64 + 4 * width {
                return Ok(None);
            }
        }
        let burst = cyc_start
            .filter(|&cs| cs > 0)
            .unwrap_or_else(|| path.len().max(1))
            .min(rem.to_usize().unwrap_or(usize::MAX));
        for _ in 0..burst {
            step_ops_nat(ops, &mut state);
            if sat {
                state = prof.saturate_state(&state, &prof.potential(&state).add_u64(1));
            } else {
                check_state_budget(&state, bgt)?;
            }
            (done, rem) = (done.add_u64(1), rem.sub_u64_checked(1).unwrap());
            if sv_opt.is_some_and(|sv| state[sv].is_zero()) {
                return Ok(Some(found(state, done)));
            }
            if rem.is_zero() {
                break;
            }
        }
    }
    let fz = match sv_opt {
        Some(sv) if !sat && !try_prove_never_after_horizon(ops, width, &state, sv, bgt) => {
            StopResult::UpTo(done.clone())
        }
        _ if sat => StopResult::UpTo(done.clone()),
        _ => StopResult::Never,
    };
    Ok(Some(mk_eval(state, done, fz, false)))
}

/// Pure `P`-saturated `STOP` (`first_zero`) query using backward obligation weights `W`.
pub fn first_zero_saturated(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    sv: usize,
    bgt: &BitBudget,
) -> Result<Option<StopResult>, EvalError> {
    if initial[sv].is_zero() {
        return Ok(Some(StopResult::Found(Nat::ZERO)));
    }
    if steps.is_zero() {
        return Ok(Some(StopResult::UpTo(Nat::ZERO)));
    }
    Ok(
        run_produced_reservoir(ops, width, initial, steps, Some(sv), true, bgt)?
            .map(|r| r.first_zero),
    )
}

/// Produced-reservoir finite-supply recharge compression for `ResourceLoop` / `FiniteSupply`.
pub fn try_eval_produced_reservoir(
    ops: &[CompactOp],
    width: usize,
    initial: &[Nat],
    steps: &Nat,
    sv_opt: Option<usize>,
    bgt: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    run_produced_reservoir(ops, width, initial, steps, sv_opt, false, bgt)
}
