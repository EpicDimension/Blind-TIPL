use blind_bigint::{BitBudget, Nat, SignedInt as Si};
use blind_ir::CompactOp;

use crate::d0::{MaskKey, NatMatrix, SupportGraph, SupportMatrix};
use crate::l0::bounds::mk_eval;
use crate::l0::positive_fir::{
    pow_reservoir_step, try_shortcut_reservoir_step, ReservoirShortcutOutcome as Rso,
};
use crate::literal::check_state_budget;
use crate::types::{EvalError, EvalResult, StopResult};

pub(super) struct Ctx<'a> {
    pub(super) ops: &'a [CompactOp],
    pub(super) w: usize,
    pub(super) init: &'a [Nat],
    pub(super) steps: &'a Nat,
    pub(super) sv: Option<usize>,
    pub(super) bgt: &'a BitBudget,
}

pub(super) fn si(n: &Nat) -> Si {
    Si::from_nat(n)
}
pub(super) fn nu(v: u64) -> Nat {
    Nat::from_u64(v)
}
pub(super) fn sub1(n: &Nat) -> Nat {
    n.sub_u64_checked(1).unwrap()
}
pub(super) fn tn(s: &Si) -> Nat {
    s.to_nat().unwrap()
}
pub(super) fn fnd(v: Vec<Nat>, d: Nat) -> EvalResult {
    mk_eval(v, d.clone(), StopResult::Found(d), true)
}
pub(super) fn hit(v: Vec<Nat>, ctx: &Ctx<'_>, rem: &Nat) -> EvalResult {
    fnd(v, ctx.steps.sub_checked(rem).unwrap())
}
pub(super) fn fin_r(v: Vec<Nat>, ctx: &Ctx<'_>, r: &Nat, nev: bool) -> EvalResult {
    let d = ctx.steps.sub_checked(r).unwrap();
    let stop = if ctx.sv.is_some() && !nev {
        StopResult::UpTo(d.clone())
    } else {
        StopResult::Never
    };
    mk_eval(v, d, stop, false)
}

fn prune_readonly_guards_for_state(
    ops: &[CompactOp],
    w: usize,
    init: &[Nat],
) -> Option<Vec<CompactOp>> {
    if !ops.iter().any(|o| o.nguard > 0) {
        return None;
    }
    let mut cur = ops.to_vec();
    let mut any_changed = false;
    loop {
        let mut written = vec![false; w];
        for op in &cur {
            for &v in op.src_slice().iter().chain(op.target_slice()) {
                if (v as usize) < w {
                    written[v as usize] = true;
                }
            }
        }
        let mut changed = false;
        let mut next = Vec::with_capacity(cur.len());
        for op in &cur {
            if op.nguard == 0 {
                next.push(*op);
                continue;
            }
            if op
                .guard_slice()
                .iter()
                .any(|&g| (g as usize) < w && !written[g as usize] && init[g as usize].is_zero())
            {
                changed = true;
                continue;
            }
            let new_g: smallvec::SmallVec<[u32; 2]> = op
                .guard_slice()
                .iter()
                .copied()
                .filter(|&g| (g as usize) >= w || written[g as usize])
                .collect();
            if new_g.len() != op.nguard as usize {
                changed = true;
                next.push(CompactOp::from_slices(
                    op.src_slice(),
                    &new_g,
                    op.target_slice(),
                ));
            } else {
                next.push(*op);
            }
        }
        cur = next;
        if !changed {
            break;
        }
        any_changed = true;
    }
    any_changed.then(|| blind_ir::prune_dead_at_cut(&cur, w))
}

/// Clean finite-returns solver for private-bank comparable, single-lag
/// monomial, and Euclidean loops (with pre-graph `BitBudget` gating).
pub fn try_eval_finite_returns(
    ops: &[CompactOp],
    w: usize,
    init: &[Nat],
    steps: &Nat,
    sv: Option<usize>,
    bgt: &BitBudget,
) -> Result<Option<EvalResult>, EvalError> {
    if w == 0 || w > 64 || ops.is_empty() || steps.is_zero() || !ops.iter().any(CompactOp::is_delta)
    {
        return Ok(None);
    }
    let cleaned_buf;
    let ops = if let Some(clean) = prune_readonly_guards_for_state(ops, w, init) {
        if clean.is_empty() {
            if sv.is_some_and(|s| init[s].is_zero()) {
                return Ok(Some(fnd(init.to_vec(), Nat::ZERO)));
            }
            return Ok(Some(mk_eval(
                init.to_vec(),
                steps.clone(),
                StopResult::Never,
                false,
            )));
        }
        if !clean.iter().any(CompactOp::is_delta) {
            return Ok(Some(crate::l0::resources::eval_pure_d0(
                &clean, w, init, steps, sv, bgt,
            )?));
        }
        cleaned_buf = clean;
        &cleaned_buf[..]
    } else {
        ops
    };
    bgt.check_matrix_dims(w, w)?;
    let ctx = Ctx {
        ops,
        w,
        init,
        steps,
        sv,
        bgt,
    };
    let dag = !ops.iter().any(|o| o.nguard > 0) && d0_dag(ops, w, None).is_some();
    if let Some((pcs, banks)) = private_banks(ops, w) {
        let (mut need, mut sel, mut ch) = (vec![false; w], vec![false; ops.len()], true);
        banks
            .iter()
            .for_each(|&(a, b)| (need[a], need[b]) = (true, true));
        while core::mem::take(&mut ch) {
            for (pc, op) in ops.iter().enumerate() {
                if op
                    .src_slice()
                    .iter()
                    .chain(op.target_slice())
                    .any(|&v| need[v as usize])
                {
                    sel[pc] = true;
                    for &v in op.src_slice().iter().chain(op.guard_slice()) {
                        ch |= !core::mem::replace(&mut need[v as usize], true);
                    }
                }
            }
        }
        let no_g = !ops
            .iter()
            .enumerate()
            .any(|(pc, o)| sel[pc] && o.nguard > 0);
        if let Some(h) = no_g
            .then(|| d0_dag(ops, w, Some(&sel)))
            .flatten()
            .filter(|&h| h <= 64)
        {
            if let Some((lag, ker)) = kernels(ops, w, &pcs, &banks, &sel, h) {
                if let Some(r) = try_comp(&ctx, &pcs, &banks, h, lag, &ker)? {
                    return Ok(Some(r));
                }
                if pcs.len() == 1 && dag {
                    return super::returns_loops::try_mono(&ctx, pcs[0], banks[0], &ker[0][0]);
                }
            }
        }
    }
    if dag && ops.iter().filter(|o| o.is_delta()).count() == 1 {
        return super::returns_loops::try_euclid(&ctx);
    }
    Ok(None)
}

type BankList = (Vec<usize>, Vec<(usize, usize)>);

fn private_banks(ops: &[CompactOp], w: usize) -> Option<BankList> {
    let (mut pcs, mut banks, mut own) = (Vec::new(), Vec::new(), vec![usize::MAX; w]);
    for (pc, op) in ops.iter().enumerate().filter(|(_, o)| o.is_delta()) {
        let (a, b) = (op.sources[0] as usize, op.sources[1] as usize);
        if a == b || own[a] != usize::MAX || own[b] != usize::MAX {
            return None;
        }
        (own[a], own[b]) = (banks.len(), banks.len());
        pcs.push(pc);
        banks.push((a, b));
    }
    (!pcs.is_empty()
        && !ops
            .iter()
            .any(|o| !o.is_delta() && own[o.sources[0] as usize] != usize::MAX))
    .then_some((pcs, banks))
}

fn d0_dag(ops: &[CompactOp], w: usize, sel: Option<&[bool]>) -> Option<usize> {
    let mut rank = vec![0usize; w];
    for r in 0..=w {
        let mut ch = false;
        for (pc, op) in ops.iter().enumerate() {
            if op.is_delta() || sel.is_some_and(|s| !s[pc]) {
                continue;
            }
            let need = rank[op.sources[0] as usize] + 1;
            for &t in op.target_slice() {
                if need > rank[t as usize] {
                    if r == w {
                        return None;
                    }
                    (rank[t as usize], ch) = (need, true);
                }
            }
        }
        if !ch {
            return Some(rank.into_iter().max().unwrap_or(0) + 1);
        }
    }
    None
}

#[allow(clippy::type_complexity)]
fn kernels(
    ops: &[CompactOp],
    w: usize,
    pcs: &[usize],
    banks: &[(usize, usize)],
    sel: &[bool],
    h: usize,
) -> Option<(usize, Vec<Vec<Vec<(Si, Si)>>>)> {
    let (cnt, mut bpc) = (pcs.len(), vec![usize::MAX; ops.len()]);
    pcs.iter().enumerate().for_each(|(j, &p)| bpc[p] = j);
    let (mut out, mut lnz) = (vec![Vec::with_capacity(cnt); cnt], 0);
    for inj in 0..cnt {
        let (mut x, mut prev, mut chs) = (
            vec![Nat::ZERO; w],
            vec![(Nat::ZERO, Nat::ZERO); cnt],
            vec![Vec::new(); cnt],
        );
        for lag in 0..=h + 1 {
            for (pc, op) in ops.iter().enumerate() {
                let j = bpc[pc];
                if j != usize::MAX {
                    let (na, nb) = (&x[banks[j].0], &x[banks[j].1]);
                    let (da, db) = (
                        si(na).sub_ref(&si(&prev[j].0)),
                        si(nb).sub_ref(&si(&prev[j].1)),
                    );
                    if !da.is_zero() || !db.is_zero() {
                        lnz = lnz.max(lag);
                    }
                    prev[j] = (na.clone(), nb.clone());
                    chs[j].push((da, db));
                    if lag == 0 && j == inj {
                        op.target_slice()
                            .iter()
                            .for_each(|&t| x[t as usize].add_assign_owned(&Nat::ONE));
                    }
                } else if sel[pc] {
                    let amt = core::mem::replace(&mut x[op.sources[0] as usize], Nat::ZERO);
                    op.target_slice()
                        .iter()
                        .for_each(|&t| x[t as usize].add_assign_owned(&amt));
                }
            }
        }
        for (dst, ch) in out.iter_mut().zip(chs.iter_mut()) {
            let last = ch.last().unwrap();
            if !last.0.is_zero() || !last.1.is_zero() {
                return None;
            }
            ch.truncate(lnz + 1);
            dst.push(core::mem::take(ch));
        }
    }
    Some((lnz, out))
}

pub(super) fn step_flows(ops: &[CompactOp], st: &mut [Nat], pcs: &[usize]) -> (Vec<Nat>, Vec<Si>) {
    let (mut flows, mut gaps) = (vec![Nat::ZERO; pcs.len()], vec![Si::ZERO; pcs.len()]);
    for (pc, op) in ops.iter().enumerate() {
        let ok = op.guard_slice().iter().all(|&g| !st[g as usize].is_zero());
        if !op.is_delta() {
            if ok {
                let amt = core::mem::replace(&mut st[op.sources[0] as usize], Nat::ZERO);
                op.target_slice()
                    .iter()
                    .for_each(|&t| st[t as usize].add_assign_owned(&amt));
            }
            continue;
        }
        let (s0, s1, j) = (
            op.sources[0] as usize,
            op.sources[1] as usize,
            pcs.iter().position(|&p| p == pc).unwrap(),
        );
        gaps[j] = si(&st[s0]).sub_ref(&si(&st[s1]));
        let m = if ok {
            st[s0].min_ref(&st[s1]).clone()
        } else {
            Nat::ZERO
        };
        if !m.is_zero() {
            st[s0].sub_assign_ref(&m);
            st[s1].sub_assign_ref(&m);
            op.target_slice()
                .iter()
                .for_each(|&t| st[t as usize].add_assign_owned(&m));
            flows[j] = m;
        }
    }
    (flows, gaps)
}

fn shift_gaps(out: &mut [Nat], gaps: &[Si], ori: &[(usize, usize)], add: bool) {
    for (j, g) in gaps.iter().enumerate().filter(|(_, g)| !g.is_zero()) {
        let (idx, mag) = if g.is_positive() {
            (ori[j].0, tn(g))
        } else {
            (ori[j].1, tn(&g.neg_ref()))
        };
        if add {
            out[idx].add_assign_owned(&mag);
        } else {
            out[idx].sub_assign_ref(&mag);
        }
    }
}

fn mode_edge(
    ops: &[CompactOp],
    w: usize,
    ori: &[(usize, usize)],
    gam: &[Vec<Vec<Nat>>],
    lag: usize,
    sgn: &[i8],
    mask: u64,
) -> (u64, NatMatrix, Vec<Vec<Nat>>, u64) {
    let (cnt, sz) = (ori.len(), w + ori.len() * lag);
    let lg = ori
        .iter()
        .zip(sgn)
        .filter(|(_, &s)| s != 0)
        .fold(0u64, |m, (&(u, v), &s)| {
            m | (1u64 << if s > 0 { u } else { v })
        });
    let mut rows = vec![Nat::ZERO; sz * sz];
    (0..sz).for_each(|i| rows[i * sz + i] = Nat::ONE);
    let (mut flows, mut debs, mut fol, mut j) = (
        vec![Vec::new(); cnt],
        vec![vec![Nat::ZERO; sz]; cnt],
        mask,
        0,
    );
    for op in ops {
        let (clr, src): (&[u32], usize) = if op.is_delta() {
            for (i, ch) in gam[j].iter().enumerate() {
                for (l, c) in ch.iter().enumerate().filter(|(_, c)| !c.is_zero()) {
                    let row = if l == 0 {
                        &flows[i][..]
                    } else {
                        &rows[(w + (l - 1) * cnt + i) * sz..][..sz]
                    };
                    (0..sz)
                        .filter(|&col| !row[col].is_zero())
                        .for_each(|col| debs[j][col].add_assign_owned(&(c * &row[col])));
                }
            }
            (op.src_slice(), if sgn[j] > 0 { ori[j].1 } else { ori[j].0 })
        } else if op
            .guard_slice()
            .iter()
            .all(|&g| (((fol | lg) >> g) & 1) != 0)
        {
            (&[], op.sources[0] as usize)
        } else {
            continue;
        };
        let (amt, pos) = (
            rows[src * sz..(src + 1) * sz].to_vec(),
            ((fol >> src) & 1) != 0,
        );
        if op.is_delta() {
            (flows[j], j) = (amt.clone(), j + 1);
        }
        let one = [src as u32];
        for &s in if clr.is_empty() { &one[..] } else { clr } {
            rows[s as usize * sz..(s as usize + 1) * sz].fill(Nat::ZERO);
            fol &= !(1u64 << s);
        }
        for &t in op.target_slice() {
            (0..sz).for_each(|c| rows[t as usize * sz + c].add_assign_owned(&amt[c]));
            if pos {
                fol |= 1u64 << t;
            }
        }
    }
    for l in (2..=lag).rev() {
        let (s, d) = ((w + (l - 2) * cnt) * sz, (w + (l - 1) * cnt) * sz);
        let tmp = rows[s..s + cnt * sz].to_vec();
        rows[d..d + cnt * sz].clone_from_slice(&tmp);
    }
    if lag > 0 {
        flows
            .into_iter()
            .enumerate()
            .for_each(|(i, f)| rows[(w + i) * sz..(w + i + 1) * sz].clone_from_slice(&f));
    }
    (fol, NatMatrix::from_dense(sz, sz, rows), debs, lg)
}

fn try_comp(
    ctx: &Ctx<'_>,
    pcs: &[usize],
    banks: &[(usize, usize)],
    horizon: usize,
    lag: usize,
    ker: &[Vec<Vec<(Si, Si)>>],
) -> Result<Option<EvalResult>, EvalError> {
    let (w, cnt, sz) = (ctx.w, banks.len(), ctx.w + banks.len() * lag);
    if sz > 64 || ctx.bgt.check_matrix_dims(sz, sz).is_err() {
        return Ok(None);
    }
    let (mut ori, mut same, mut gam) = (Vec::new(), Vec::new(), Vec::new());
    for (j, &(a, b)) in banks.iter().enumerate() {
        let pos = ker[j]
            .iter()
            .all(|c| c.iter().all(|(x, y)| !x.sub_ref(y).is_negative()));
        let neg = ker[j]
            .iter()
            .all(|c| c.iter().all(|(x, y)| !x.sub_ref(y).is_positive()));
        if !pos && !neg {
            return Ok(None);
        }
        ori.push(if pos { (a, b) } else { (b, a) });
        same.push(pos);
        gam.push(
            ker[j]
                .iter()
                .map(|c| {
                    c.iter()
                        .map(|(x, y)| tn(&if pos { x.sub_ref(y) } else { y.sub_ref(x) }))
                        .collect()
                })
                .collect::<Vec<Vec<Nat>>>(),
        );
    }
    let (mut vals, mut rem, mut done) = (ctx.init.to_vec(), ctx.steps.clone(), 0usize);
    let (mut hist, mut gaps): (Vec<Vec<Nat>>, _) =
        (Vec::with_capacity(lag + 1), vec![Si::ZERO; cnt]);
    while !rem.is_zero() {
        if done >= horizon {
            let mut enc = vals.clone();
            shift_gaps(&mut enc, &gaps, &ori, false);
            hist.iter()
                .rev()
                .take(lag)
                .for_each(|f| enc.extend(f.iter().cloned()));
            enc.resize(sz, Nat::ZERO);
            let sgn: Vec<i8> = gaps
                .iter()
                .map(|h| i8::from(h.is_positive()) - i8::from(h.is_negative()))
                .collect();
            let mask = enc[..w]
                .iter()
                .enumerate()
                .filter(|(_, v)| !v.is_zero())
                .fold(0u64, |m, (i, _)| m | (1 << i));
            let (nm, m_step, d_step, lg) = mode_edge(ctx.ops, w, &ori, &gam, lag, &sgn, mask);
            if nm == mask {
                let (mut avail, mut rows, mut idx) = (Vec::new(), Vec::new(), Vec::new());
                let (mut pos_rows, mut pos_idx) = (Vec::new(), Vec::new());
                for j in 0..cnt {
                    if !gam[j].iter().any(|ch| ch.iter().any(|c| !c.is_zero())) {
                        continue;
                    }
                    if sgn[j] > 0 {
                        pos_rows.push(d_step[j].clone());
                        pos_idx.push(j);
                        continue;
                    }
                    let f = if sgn[j] == 0 {
                        Nat::ONE
                    } else {
                        tn(&gaps[j].neg_ref())
                    };
                    avail.push(sub1(&f));
                    rows.push(d_step[j].clone());
                    idx.push(j);
                }
                let (mut sg, key) = (
                    SupportGraph::new(SupportMatrix::from_nat_matrix(&m_step)),
                    MaskKey::from_state(&enc),
                );
                let sv_fz = ctx
                    .sv
                    .filter(|&sv| ((lg >> sv) & 1) == 0)
                    .map(|sv| sg.first_zero(&key, sv));
                let sv_hit = match &sv_fz {
                    Some(StopResult::Found(t)) if t <= &rem => Some(t.clone()),
                    _ => None,
                };
                let sv_nev = rows.is_empty()
                    && ctx.sv.is_some_and(|sv| {
                        ((lg >> sv) & 1) != 0 || sv_fz == Some(StopResult::Never)
                    });
                let jump = if rows.is_empty() {
                    let dt = sv_hit.as_ref().map_or_else(|| rem.clone(), Clone::clone);
                    if dt.is_zero() {
                        None
                    } else if pos_rows.is_empty() {
                        Some((
                            m_step.apply_power(&enc, &dt, ctx.bgt)?,
                            Vec::new(),
                            Vec::new(),
                            dt,
                            sv_hit.is_some(),
                        ))
                    } else {
                        let (nu_s, pos_debs) = pow_reservoir_step(
                            m_step.clone(),
                            pos_rows.clone(),
                            &enc,
                            &dt,
                            None,
                            ctx.bgt,
                        )?;
                        Some((nu_s, Vec::new(), pos_debs, dt, sv_hit.is_some()))
                    }
                } else {
                    try_shortcut_reservoir_step(
                        &m_step,
                        &rows,
                        &enc,
                        &avail,
                        &avail,
                        &rem,
                        sv_hit.as_ref(),
                        ctx.bgt,
                    )?
                    .map(|o| {
                        let (nu_s, debs, dt, stp) = match o {
                            Rso::Stopped {
                                next_u,
                                next_debits,
                                steps,
                            } => (next_u, next_debits, steps, true),
                            Rso::Jumped {
                                next_u,
                                debits,
                                steps,
                            } => (next_u, debits, steps, false),
                        };
                        let pos_debs = if !dt.is_zero() && !pos_rows.is_empty() {
                            pow_reservoir_step(
                                m_step.clone(),
                                pos_rows.clone(),
                                &enc,
                                &dt,
                                None,
                                ctx.bgt,
                            )?
                            .1
                        } else {
                            Vec::new()
                        };
                        Ok::<_, EvalError>((nu_s, debs, pos_debs, dt, stp))
                    })
                    .transpose()?
                };
                if let Some((nu_s, debs, pos_debs, dt, stp)) =
                    jump.filter(|(_, _, _, dt, _)| !dt.is_zero())
                {
                    idx.iter()
                        .zip(&debs)
                        .chain(pos_idx.iter().zip(&pos_debs))
                        .for_each(|(&j, d)| gaps[j] = gaps[j].add_ref(&si(d)));
                    vals = nu_s[..w].to_vec();
                    shift_gaps(&mut vals, &gaps, &ori, true);
                    check_state_budget(&vals, ctx.bgt)?;
                    rem = rem.sub_checked(&dt).unwrap();
                    if stp {
                        return Ok(Some(hit(vals, ctx, &rem)));
                    }
                    if rem.is_zero() {
                        return Ok(Some(fin_r(vals, ctx, &rem, sv_nev)));
                    }
                    if lag > 0 {
                        hist = (0..lag)
                            .rev()
                            .map(|a| nu_s[w + a * cnt..w + (a + 1) * cnt].to_vec())
                            .collect();
                    }
                    continue;
                }
            }
        }
        let (q, raw) = step_flows(ctx.ops, &mut vals, pcs);
        check_state_budget(&vals, ctx.bgt)?;
        if lag > 0 {
            if hist.len() == lag {
                hist.remove(0);
            }
            hist.push(q);
        }
        gaps = raw
            .iter()
            .zip(&same)
            .map(|(g, &s)| if s { g.clone() } else { g.neg_ref() })
            .collect();
        (rem, done) = (sub1(&rem), done.saturating_add(1));
        if ctx.sv.is_some_and(|sv| vals[sv].is_zero()) {
            return Ok(Some(hit(vals, ctx, &rem)));
        }
    }
    Ok(Some(fin_r(vals, ctx, &rem, false)))
}
