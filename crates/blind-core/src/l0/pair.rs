#[path = "pair_phases.rs"]
pub mod pair_phases;

use blind_bigint::{BitBudget, Nat};
use blind_ir::{find_synchronized_pair, CompactOp};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::d0::{MaskKey, NatMatrix};
use crate::l0::phase::eval_l0_collaborative;
use crate::l0::resources::eval_nat_matrix;
use crate::literal::{check_state_budget, step_ops_nat};
use crate::types::{EvalError, EvalResult, StopResult};

pub(super) struct PairPhasePlan {
    pub(super) pairs: Vec<(usize, usize)>,
    pub(super) resources: Vec<usize>,
    pub(super) lookup: Vec<Option<usize>>,
    pub(super) rindex: Vec<Option<usize>>,
}

#[inline]
pub(super) fn clr(m: &mut MaskKey, b: usize) {
    m.words[b / 64] &= !(1u64 << (b % 64));
}

#[inline]
pub(super) fn mk_res(v: Vec<Nat>, s: Nat, sv: Option<usize>, hit: Option<bool>) -> EvalResult {
    let fz = match hit {
        Some(true) => StopResult::Found(s.clone()),
        Some(false) => sv.map_or(StopResult::Never, |_| StopResult::UpTo(s.clone())),
        None => StopResult::Never,
    };
    EvalResult {
        values: v,
        steps: s,
        first_zero: fz,
        terminated: hit == Some(true),
    }
}

#[inline]
pub(super) fn shift_res(t: EvalResult, off: &Nat) -> EvalResult {
    let fz = match t.first_zero {
        StopResult::Found(x) => StopResult::Found(off.add_ref(&x)),
        StopResult::UpTo(x) => StopResult::UpTo(off.add_ref(&x)),
        StopResult::Never => StopResult::Never,
    };
    EvalResult {
        values: t.values,
        steps: off.add_ref(&t.steps),
        first_zero: fz,
        terminated: t.terminated,
    }
}

pub(super) fn add_row(dst: &mut [Nat], amt: &[Nat], bgt: &BitBudget) -> Result<(), EvalError> {
    for (d, a) in dst.iter_mut().zip(amt).filter(|(_, a)| !a.is_zero()) {
        d.add_assign_owned(a);
        bgt.check_value_bits(d.bit_len())?;
    }
    Ok(())
}

pub(super) fn flat_to_mat(
    flat: Vec<Nat>,
    n: usize,
    bgt: &BitBudget,
) -> Result<NatMatrix, EvalError> {
    bgt.check_matrix_bits(flat.iter().fold(0u64, |a, v| a.saturating_add(v.bit_len())))?;
    Ok(NatMatrix::from_dense(n, n, flat))
}

fn finite_closure(ops: &[CompactOp], w: usize) -> Vec<bool> {
    let (mut prod, mut pend, mut cons) = (
        vec![0usize; w],
        vec![0usize; ops.len()],
        vec![Vec::new(); w],
    );
    for (pc, op) in ops.iter().enumerate() {
        pend[pc] = op.nsrc as usize;
        op.src_slice()
            .iter()
            .for_each(|&s| cons[s as usize].push(pc));
        op.target_slice()
            .iter()
            .for_each(|&t| prod[t as usize] += 1);
    }
    let mut q: Vec<usize> = (0..w).filter(|&v| prod[v] == 0).collect();
    let (mut res, mut i) = (vec![false; ops.len()], 0);
    while i < q.len() {
        for &pc in &cons[q[i]] {
            pend[pc] -= 1;
            if pend[pc] != 0 {
                continue;
            }
            res[pc] = true;
            for &t in ops[pc].target_slice() {
                prod[t as usize] -= 1;
                if prod[t as usize] == 0 {
                    q.push(t as usize);
                }
            }
        }
        i += 1;
    }
    res
}

fn map_role(sl: &[u32], map: &[usize]) -> ([u32; 2], usize) {
    let (mut o, mut n) = ([0u32; 2], sl.len());
    for (i, &v) in sl.iter().enumerate() {
        o[i] = map[v as usize] as u32;
    }
    if n == 2 {
        if o[0] > o[1] {
            o.swap(0, 1);
        }
        if o[0] == o[1] {
            n = 1;
        }
    }
    (o, n)
}

fn is_induced_dag(ops: &[CompactOp], w: usize, seeds: &[usize]) -> bool {
    let mut preds = vec![Vec::new(); w];
    for op in ops {
        for &t in op.target_slice() {
            for &s in op.src_slice() {
                if !preds[t as usize].contains(&(s as usize)) {
                    preds[t as usize].push(s as usize);
                }
            }
        }
    }
    fn dfs(v: usize, preds: &[Vec<usize>], col: &mut [u8]) -> bool {
        if col[v] != 0 {
            return col[v] == 2;
        }
        col[v] = 1;
        if !preds[v].iter().all(|&p| dfs(p, preds, col)) {
            return false;
        }
        col[v] = 2;
        true
    }
    let mut col = vec![0u8; w];
    seeds.iter().all(|&s| dfs(s, &preds, &mut col))
}

impl PairPhasePlan {
    pub(super) fn try_new(ops: &[CompactOp], w: usize) -> Option<Self> {
        let mut cons = vec![Vec::new(); w];
        let mut prod = vec![Vec::new(); w];
        let mut part = vec![Vec::new(); w];
        for (pc, op) in ops.iter().enumerate() {
            let (ss, gs, ts) = (op.src_slice(), op.guard_slice(), op.target_slice());
            if ss.iter().chain(gs).chain(ts).any(|&v| v as usize >= w) {
                return None;
            }
            for &s in ss {
                cons[s as usize].push(pc);
            }
            for &t in ts {
                if !prod[t as usize].contains(&pc) {
                    prod[t as usize].push(pc);
                }
            }
            if op.is_delta() {
                let (a, b) = (op.sources[0] as usize, op.sources[1] as usize);
                if a == b {
                    return None;
                }
                if !part[a].contains(&b) {
                    part[a].push(b);
                }
                if !part[b].contains(&a) {
                    part[b].push(a);
                }
            }
        }
        let fin = finite_closure(ops, w);
        for unary in [false, true] {
            let mut pairs = Vec::new();
            for a in 0..w {
                if part[a].len() != 1 || part[a][0] <= a || part[part[a][0]] != [a] {
                    continue;
                }
                for (u, l) in [(a, part[a][0]), (part[a][0], a)] {
                    let ok_p = prod[l]
                        .iter()
                        .all(|&pc| prod[u].contains(&pc) || (!unary && fin[pc]));
                    if cons[u].iter().all(|&pc| ops[pc].is_delta())
                        && (unary || cons[u] == cons[l])
                        && ok_p
                    {
                        pairs.push((u, l));
                        break;
                    }
                }
            }
            if pairs.is_empty() {
                continue;
            }
            let (mut lookup, mut rindex) = (vec![None; w], vec![None; w]);
            let (mut reps, mut map) = (Vec::new(), vec![0usize; w]);
            for (i, &(u, l)) in pairs.iter().enumerate() {
                (lookup[u], lookup[l]) = (Some(2 * i + 1), Some(2 * i));
            }
            for v in 0..w {
                if !lookup[v].is_some_and(|m| (m & 1) == 0) {
                    map[v] = reps.len();
                    reps.push(v);
                }
            }
            for &(u, l) in &pairs {
                map[l] = map[u];
            }
            if unary {
                let ok = ops.iter().filter(|o| o.is_delta()).all(|op| matches!((lookup[op.sources[0] as usize], lookup[op.sources[1] as usize]), (Some(x), Some(y)) if x / 2 == y / 2));
                if ok {
                    return Some(Self {
                        pairs,
                        resources: Vec::new(),
                        lookup,
                        rindex,
                    });
                }
                continue;
            }
            let proj: Vec<CompactOp> = ops
                .iter()
                .map(|op| {
                    let ((s, ns), (g, ng), (t, nt)) = (
                        map_role(op.src_slice(), &map),
                        map_role(op.guard_slice(), &map),
                        map_role(op.target_slice(), &map),
                    );
                    CompactOp::from_slices(&s[..ns], &g[..ng], &t[..nt])
                })
                .collect();
            let pfin = finite_closure(&proj, reps.len());
            let mut res_reps = Vec::new();
            if proj.iter().any(CompactOp::is_delta) {
                let mut vfin = vec![true; reps.len()];
                for (pc, op) in proj.iter().enumerate() {
                    if !pfin[pc] {
                        for &t in op.target_slice() {
                            vfin[t as usize] = false;
                        }
                    }
                }
                for op in proj.iter().filter(|o| o.is_delta()) {
                    let (a, b) = (op.sources[0] as usize, op.sources[1] as usize);
                    if !vfin[a] && !vfin[b] {
                        res_reps.clear();
                        break;
                    }
                    if !res_reps.contains(&a) && !res_reps.contains(&b) {
                        res_reps.push(if vfin[a] { a } else { b });
                    }
                }
                if res_reps.is_empty() || !is_induced_dag(&proj, reps.len(), &res_reps) {
                    continue;
                }
                res_reps.sort_unstable();
            }
            let mut cseeds = Vec::new();
            for op in ops {
                let ts = op.target_slice();
                if pairs
                    .iter()
                    .any(|&(u, l)| ts.contains(&(l as u32)) && !ts.contains(&(u as u32)))
                {
                    op.src_slice()
                        .iter()
                        .for_each(|&s| cseeds.push(map[s as usize]));
                }
            }
            if !cseeds.is_empty() && !is_induced_dag(&proj, reps.len(), &cseeds) {
                continue;
            }
            let resources: Vec<usize> = res_reps
                .iter()
                .enumerate()
                .map(|(i, &r)| {
                    rindex[reps[r]] = Some(i);
                    reps[r]
                })
                .collect();
            return Some(Self {
                pairs,
                resources,
                lookup,
                rindex,
            });
        }
        None
    }
}

fn build_reduced_ops(ops: &[CompactOp], keep: u32, elim: u32, eq: bool) -> Option<Vec<CompactOp>> {
    let rw = |sl: &[u32]| -> SmallVec<[u32; 2]> {
        let mut out: SmallVec<[u32; 2]> = SmallVec::new();
        for &x in sl {
            let y = if x == elim {
                if eq {
                    keep
                } else {
                    continue;
                }
            } else {
                x
            };
            if !out.contains(&y) {
                out.push(y);
            }
        }
        out.sort_unstable();
        out
    };
    let mut red = Vec::with_capacity(ops.len());
    for &op in ops {
        let (g, t, k) = (rw(op.guard_slice()), rw(op.target_slice()), [keep]);
        let pd = op.is_delta()
            && ((op.sources[0] == keep && op.sources[1] == elim)
                || (op.sources[0] == elim && op.sources[1] == keep));
        let no = CompactOp::from_slices(if pd { &k } else { op.src_slice() }, &g, &t);
        let (ns, ng, nt) = (no.src_slice(), no.guard_slice(), no.target_slice());
        if ns.iter().any(|x| ng.contains(x) || nt.contains(x)) || ng.iter().any(|x| nt.contains(x))
        {
            return None;
        }
        red.push(no);
    }
    Some(red)
}

/// Attempt exact synchronized-pair contraction on a flat L0 component, falling back
/// to generalized pair-phase compression ([`pair_phases::try_eval_generalized_pair_phases`]).
pub fn try_eval_synchronized_pair(
    ops: &[CompactOp],
    w: usize,
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    bgt: &BitBudget,
    dyn_en: bool,
) -> Result<Option<EvalResult>, EvalError> {
    if let Some((u, v)) = find_synchronized_pair(ops, w) {
        let eq = init[u as usize] == init[v as usize];
        let (lo, hi) = if init[u as usize] <= init[v as usize] {
            (u, v)
        } else {
            (v, u)
        };
        if let Some(red_ops) = build_reduced_ops(ops, lo, hi, eq) {
            let d = init[hi as usize].sub_checked(&init[lo as usize]).unwrap();
            let mut red_init = init.to_vec();
            if !eq {
                red_init[hi as usize] = Nat::ZERO;
            }
            let stop_hi = !eq && sv == Some(hi as usize);
            let rstop = if eq {
                sv.map(|s| if s == hi as usize { lo as usize } else { s })
            } else {
                sv.filter(|&s| s != hi as usize)
            };
            let mut res = eval_l0_collaborative(&red_ops, w, &red_init, steps, rstop, bgt, dyn_en)?;
            if eq {
                res.values[hi as usize] = res.values[lo as usize].clone();
            } else {
                let lv = &res.values[lo as usize];
                bgt.check_value_bits(lv.bit_len().max(d.bit_len()))?;
                res.values[hi as usize] = lv.add_ref(&d);
                bgt.check_value_bits(res.values[hi as usize].bit_len())?;
                if stop_hi {
                    (res.first_zero, res.terminated) = (StopResult::Never, false);
                }
            }
            return Ok(Some(res));
        }
    }
    if let Some(res) = pair_phases::try_eval_generalized_pair_phases(ops, w, init, steps, sv, bgt)?
    {
        return Ok(Some(res));
    }
    if let Some(res) = try_eval_sym_mask(ops, w, init, steps, sv, bgt)? {
        return Ok(Some(res));
    }
    try_eval_core_cycle(ops, w, init, steps, sv, bgt)
}

fn row0(f: &[Nat], r: usize, w: usize) -> bool {
    f[r * w..][..w].iter().all(Nat::is_zero)
}

fn try_eval_sym_mask(
    ops: &[CompactOp],
    w: usize,
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    bgt: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    if w == 0 || w > 32 || steps <= &Nat::from_u64(8) || !ops.iter().any(CompactOp::is_delta) {
        return Ok(None);
    }
    let (mut st, mut done, mut rem) = (init.to_vec(), Nat::ZERO, steps.clone());
    for _ in 0..4 {
        let m = MaskKey::from_state(&st);
        let mut flat = vec![Nat::ZERO; w * w];
        (0..w)
            .filter(|&i| m.test(i))
            .for_each(|i| flat[i * w + i] = Nat::ONE);
        let (mut cur, mut ok) = (m.clone(), true);
        for op in ops {
            if op.guard_slice().iter().any(|&g| row0(&flat, g as usize, w)) {
                continue;
            }
            let (lo, hi) = if op.is_delta() {
                let (a, b) = (op.sources[0] as usize, op.sources[1] as usize);
                if row0(&flat, a, w) || row0(&flat, b, w) {
                    continue;
                }
                let (ra, rb) = (&flat[a * w..][..w], &flat[b * w..][..w]);
                let (ab, ba) = (
                    (0..w).all(|c| ra[c] <= rb[c]),
                    (0..w).all(|c| rb[c] <= ra[c]),
                );
                if !ab && !ba {
                    ok = false;
                    break;
                }
                if ab {
                    (a, Some(b))
                } else {
                    (b, Some(a))
                }
            } else {
                (op.sources[0] as usize, None)
            };
            let amt = flat[lo * w..][..w].to_vec();
            if amt.iter().all(Nat::is_zero) {
                continue;
            }
            flat[lo * w..][..w].fill(Nat::ZERO);
            clr(&mut cur, lo);
            if let Some(h) = hi {
                for c in 0..w {
                    flat[h * w + c] = flat[h * w + c].sub_checked(&amt[c]).unwrap();
                }
                if row0(&flat, h, w) {
                    clr(&mut cur, h);
                }
            }
            for &t in op.target_slice() {
                add_row(&mut flat[t as usize * w..][..w], &amt, bgt)?;
                cur.set(t as usize);
            }
        }
        if ok && cur == m {
            let mat = flat_to_mat(flat, w, bgt)?;
            return Ok(Some(shift_res(
                eval_nat_matrix(&mat, &st, &rem, sv, bgt)?,
                &done,
            )));
        }
        step_ops_nat(ops, &mut st);
        check_state_budget(&st, bgt)?;
        done = done.add_u64(1);
        rem = rem.sub_u64_checked(1).unwrap();
        if sv.is_some_and(|s| st[s].is_zero()) {
            return Ok(Some(mk_res(st, done, sv, Some(true))));
        }
        if rem.is_zero() {
            return Ok(Some(mk_res(st, done, sv, Some(false))));
        }
    }
    Ok(None)
}

fn try_eval_core_cycle(
    ops: &[CompactOp],
    w: usize,
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    bgt: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    let ok_dims = w > 0 && w <= 16 && ops.len() <= 16 && steps >= &Nat::from_u64(32);
    if !ok_dims || !ops.iter().any(CompactOp::is_delta) {
        return Ok(None);
    }
    let mut is_core = vec![false; w];
    ops.iter().for_each(|op| {
        op.src_slice()
            .iter()
            .chain(op.guard_slice())
            .for_each(|&v| is_core[v as usize] = true)
    });
    let (core_v, wo_v): (Vec<usize>, Vec<usize>) = (0..w).partition(|&v| is_core[v]);
    let max_probe = steps.to_u64().map_or(48usize, |t| (t as usize).min(48));
    let mut seen: FxHashMap<Vec<Nat>, usize> = FxHashMap::default();
    let mut snaps: Vec<(Vec<Nat>, Vec<Nat>)> = Vec::new();
    let mut st = init.to_vec();
    for idx in 0..=max_probe {
        let ck: Vec<Nat> = core_v.iter().map(|&v| st[v].clone()).collect();
        let wk: Vec<Nat> = wo_v.iter().map(|&v| st[v].clone()).collect();
        if let Some(&t0) = seen.get(&ck) {
            let (q, r) = steps
                .sub_u64_checked(idx as u64)
                .unwrap()
                .div_rem_u64((idx - t0) as u64);
            let ir = t0 + r as usize;
            core_v
                .iter()
                .enumerate()
                .for_each(|(ci, &cv)| st[cv] = snaps[ir].0[ci].clone());
            for (wi, &wv) in wo_v.iter().enumerate() {
                let cd = wk[wi].sub_checked(&snaps[t0].1[wi]).unwrap();
                let rd = snaps[ir].1[wi].sub_checked(&snaps[t0].1[wi]).unwrap();
                st[wv] = wk[wi].add_ref(&q.checked_mul_budget(&cd, bgt)?.add_ref(&rd));
            }
            check_state_budget(&st, bgt)?;
            return Ok(Some(mk_res(st, steps.clone(), sv, None)));
        }
        seen.insert(ck.clone(), idx);
        snaps.push((ck, wk));
        if idx == max_probe {
            if Nat::from_u64(idx as u64) == *steps {
                return Ok(Some(mk_res(st, steps.clone(), sv, Some(false))));
            }
            break;
        }
        step_ops_nat(ops, &mut st);
        check_state_budget(&st, bgt)?;
        if sv.is_some_and(|s| st[s].is_zero()) {
            let done = Nat::from_u64(idx as u64 + 1);
            return Ok(Some(mk_res(st, done, sv, Some(true))));
        }
    }
    Ok(None)
}
// Synchronized-pair, deadcut, and wave7 frontier tests live in `tests/l0_pair_phases.rs` to stay under the LOC limit.
