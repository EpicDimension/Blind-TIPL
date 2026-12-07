use blind_bigint::{BitBudget, Nat, SignedInt as Si};
use blind_ir::CompactOp;

use crate::l0::positive_fir::{ceil_div_nat, ceil_log_nat, gcd_u64, nat_isqrt};
use crate::l0::returns::{fin_r, fnd, hit, nu, si, step_flows, sub1, tn, Ctx};
use crate::literal::{check_state_budget, step_ops_nat};
use crate::types::{EvalError, EvalResult};

fn affine_eval(a: &Nat, c: &Nat, v: &Nat, n: &Nat, bgt: &BitBudget) -> Result<Nat, EvalError> {
    if n.is_zero() {
        return Ok(v.clone());
    }
    let out = if a.is_one() {
        v + &n.checked_mul_budget(c, bgt)?
    } else {
        let pa = a.pow_nat_budget(n, bgt)?;
        &pa.checked_mul_budget(v, bgt)?
            + &c.checked_mul_budget(&sub1(&pa), bgt)?.div_rem(&sub1(a)).0
    };
    bgt.check_value_bits(out.bit_len())?;
    Ok(out)
}

fn mod_inv(a: u64, m: u64) -> u64 {
    let (mut t, mut nt, mut r, mut nr) = (0i128, 1i128, m as i128, (a % m) as i128);
    while nr != 0 {
        let q = r / nr;
        (t, nt, r, nr) = (nt, t - q * nt, nr, r - q * nr);
    }
    t.rem_euclid(m as i128) as u64
}

fn mono_q(
    u: [u64; 6],
    ab: &[Nat; 6],
    out: bool,
    pref: &[Nat],
    seeds: &[(usize, Nat, Option<u64>)],
    t: &Nat,
    bgt: &BitBudget,
) -> Result<Nat, EvalError> {
    if let Some(tu) = t.to_usize().filter(|&tu| tu < pref.len()) {
        return Ok(pref[tu].clone());
    }
    let ([p, q, g, pp, _, inv], [a, b, ca, cb, rb, zb]) = (u, ab);
    if ca.is_zero() || cb.is_zero() {
        return Ok(Nat::ZERO);
    }
    let mut best: Option<Nat> = None;
    for (off, x, th) in seeds {
        let Some(n) = t.sub_u64_checked(*off as u64) else {
            continue;
        };
        let ((ndg, rg), ndq) = (n.div_rem_u64(g), n.div_rem_u64(q).0);
        let jr = if pp > 1 {
            (ndg.div_rem_u64(pp).1 * inv) % pp
        } else {
            0
        };
        if rg != 0 || nu(jr) > ndq {
            continue;
        }
        let mut j = nu(jr);
        if out && rb < zb {
            let mj = &j + &(&ndq.sub_u64_checked(jr).unwrap().div_rem_u64(pp).0 * &nu(pp));
            j = th.map_or(mj.clone(), |t| {
                if t > jr {
                    (&j + &nu((t - jr).div_ceil(pp) * pp)).min(mj)
                } else {
                    j.min(mj)
                }
            });
        }
        let i = n.sub_checked(&(&j * &nu(q))).unwrap().div_rem_u64(p).0;
        let c = if out {
            affine_eval(a, ca, &affine_eval(b, cb, x, &j, bgt)?, &i, bgt)?
        } else {
            affine_eval(b, cb, &affine_eval(a, ca, x, &i, bgt)?, &j, bgt)?
        };
        best = Some(best.map_or(c.clone(), |cur| cur.min(c)));
    }
    Ok(best.unwrap())
}

fn rot_ops(ops: &[CompactOp], pc: usize) -> Vec<CompactOp> {
    [&ops[pc..pc + 1], &ops[pc + 1..], &ops[..pc]].concat()
}

fn delta_imp(op: &CompactOp, w: usize) -> Vec<Si> {
    let mut v = vec![Si::ZERO; w];
    op.src_slice()
        .iter()
        .for_each(|&s| v[s as usize] = v[s as usize].sub_ref(&Si::ONE));
    op.target_slice()
        .iter()
        .for_each(|&t| v[t as usize] = v[t as usize].add_ref(&Si::ONE));
    v
}

pub(super) fn try_mono(
    ctx: &Ctx<'_>,
    pc: usize,
    bank: (usize, usize),
    k0: &[(Si, Si)],
) -> Result<Option<EvalResult>, EvalError> {
    let (ops, w) = (ctx.ops, ctx.w);
    let c0: Vec<_> = k0
        .iter()
        .enumerate()
        .filter(|(_, (x, _))| !x.is_zero())
        .map(|(l, (x, _))| (l, tn(x)))
        .collect();
    let c1: Vec<_> = k0
        .iter()
        .enumerate()
        .filter(|(_, (_, y))| !y.is_zero())
        .map(|(l, (_, y))| (l, tn(y)))
        .collect();
    if c0.len() != 1 || c1.len() != 1 || c0[0].0 == 0 || c1[0].0 == 0 {
        return Ok(None);
    }
    let rot = rot_ops(ops, pc);
    let Some((h, ord_s, pm_s)) = d0_fp(&rot[1..], w) else {
        return Ok(None);
    };
    let (bm_s, imp) = (smat(&ops[pc + 1..], w, None), delta_imp(&ops[pc], w));
    let (mut pkt, mut prev, mut wr) = (sm_mv(&ord_s, &imp, w), vec![Si::ZERO; w], Vec::new());
    if pc > 0 {
        prev = sm_mv(&bm_s, &imp, w);
        wr.push(prev.clone());
    }
    for age in 0..=h {
        let cur = if pc > 0 {
            sm_mv(&bm_s, &pkt, w)
        } else {
            pkt.clone()
        };
        wr.push((0..w).map(|i| cur[i].sub_ref(&prev[i])).collect());
        if age != h {
            pkt = sm_mv(&ord_s, &pkt, w);
        }
        prev = cur;
    }
    let (start, mut pmask, mut rounds) = (h + wr.len(), 0u64, 0usize);
    loop {
        let mut f = pmask;
        for op in ops {
            let pos = op.is_delta() || ((f >> op.sources[0]) & 1) != 0;
            op.src_slice().iter().for_each(|&s| f &= !(1u64 << s));
            if pos {
                op.target_slice().iter().for_each(|&t| f |= 1u64 << t);
            }
        }
        if f == pmask {
            break;
        }
        (pmask, rounds) = (f, rounds + 1);
    }
    let (mut p, mut q, mut a, mut b) = (
        c0[0].0 as u64,
        c1[0].0 as u64,
        c0[0].1.clone(),
        c1[0].1.clone(),
    );
    let (g, mut cut) = (gcd_u64(p, q), ctx.init.to_vec());
    step_ops_nat(&ops[..pc], &mut cut);
    let px = s_mv_nat(&pm_s, &cut, w, ctx.bgt)?;
    let (mut ca, mut cb, ub) = (
        px[bank.0].clone(),
        px[bank.1].clone(),
        BitBudget::unbounded(),
    );
    let (r0, z0) = (
        a.pow_u64_budget(q / g, &ub).unwrap(),
        b.pow_u64_budget(p / g, &ub).unwrap(),
    );
    if !(if a.is_one() && b.is_one() {
        &ca * &nu(q) <= &cb * &nu(p)
    } else {
        r0 < z0 || (r0 == z0 && &ca * &sub1(&b) <= &cb * &sub1(&a))
    }) {
        (p, q, a, b, ca, cb) = (q, p, b, a, cb, ca);
    }
    let (pp, qq) = (p / g, q / g);
    let (inv, out) = (
        if pp > 1 { mod_inv(qq, pp) } else { 0 },
        &sub1(&a) * &cb <= &sub1(&b) * &ca,
    );
    let (rb, zb) = (
        a.pow_u64_budget(qq, &ub).unwrap(),
        b.pow_u64_budget(pp, &ub).unwrap(),
    );
    let (mut pref, mut x) = (vec![Nat::ZERO], cut);
    (0..h).for_each(|_| pref.push(pref.last().unwrap() + &step_flows(&rot, &mut x, &[0]).0[0]));
    let cst = if pc == 0 {
        px
    } else {
        s_mv_nat(&bm_s, &px, w, ctx.bgt)?
    };
    let (u, ab, mut seeds) = ([p, q, g, pp, qq, inv], [a, b, ca, cb, rb, zb], Vec::new());
    for (d, rat, base) in [(p as usize, &ab[0], &ab[2]), (q as usize, &ab[1], &ab[3])] {
        for s in (h as isize - d as isize + 1)..=(h as isize) {
            let v = base
                + &(rat
                    * if s >= 0 {
                        &pref[s as usize]
                    } else {
                        &Nat::ZERO
                    });
            let th = if !out || ab[4] == ab[5] {
                Some(0)
            } else {
                let (bm1, cn) = (sub1(&ab[1]), &(&sub1(&ab[1]) * &v) + &ab[3]);
                let (num, den) = if ab[0].is_one() {
                    (&(&nu(qq) * &ab[2]) * &bm1, &cn * &sub1(&ab[5]))
                } else {
                    let am1 = sub1(&ab[0]);
                    (
                        &(&bm1 * &ab[2]).sub_checked(&(&am1 * &ab[3])).unwrap() * &sub1(&ab[4]),
                        &(&am1 * &cn) * &ab[5].sub_checked(&ab[4]).unwrap(),
                    )
                };
                (!den.is_zero()).then(|| {
                    ceil_log_nat(&ab[1], &ceil_div_nat(&num, &den))
                        .to_u64()
                        .unwrap()
                })
            };
            seeds.push((s as usize + d, v, th));
        }
    }
    let eval_at = |t: &Nat, b: &BitBudget| -> Result<Vec<Si>, EvalError> {
        let mut vals: Vec<Si> = cst.iter().map(si).collect();
        for (j, r) in wr
            .iter()
            .enumerate()
            .filter(|(_, r)| r.iter().any(|c| !c.is_zero()))
        {
            let qv = mono_q(
                u,
                &ab,
                out,
                &pref,
                &seeds,
                &t.sub_u64_checked(j as u64).unwrap(),
                b,
            )?;
            if !qv.is_zero() {
                let qs = si(&qv);
                (0..w)
                    .filter(|&i| !r[i].is_zero())
                    .for_each(|i| vals[i] = vals[i].add_ref(&r[i].mul_ref(&qs)));
            }
        }
        Ok(vals)
    };
    let apply = |t: &Nat| -> Result<Vec<Nat>, EvalError> {
        let res: Vec<Nat> = eval_at(t, ctx.bgt)?.iter().map(tn).collect();
        check_state_budget(&res, ctx.bgt)?;
        Ok(res)
    };
    let (pwin, period) = ((p as usize).max(q as usize).max(rounds), pp * q);
    let pos_r = ctx.sv.is_some_and(|sv| ((pmask >> sv) & 1) != 0);
    let probe = (start as u64)
        + if ctx.sv.is_some() {
            4096u64.min(64 * period.max(1))
        } else {
            0
        };
    let (mut state, mut streak, mut elapsed) = (ctx.init.to_vec(), 0usize, 0u64);
    for t in 1..=ctx.steps.to_u64().map_or(probe, |t| t.min(probe)) {
        let (prev_s, (flow, _)) = (state.clone(), step_flows(ops, &mut state, &[pc]));
        check_state_budget(&state, ctx.bgt)?;
        (elapsed, streak) = (t, if !flow[0].is_zero() { streak + 1 } else { 0 });
        if ctx.sv.is_some_and(|sv| state[sv].is_zero()) {
            return Ok(Some(fnd(state, nu(t))));
        }
        if t > start as u64 && (state == prev_s || (pos_r && streak >= pwin)) {
            return Ok(Some(fin_r(apply(ctx.steps)?, ctx, &Nat::ZERO, true)));
        }
    }
    if *ctx.steps <= nu(start as u64) {
        return Ok(Some(fin_r(state, ctx, &Nat::ZERO, false)));
    }
    let Some(sv) = ctx.sv else {
        return Ok(Some(fin_r(apply(ctx.steps)?, ctx, &Nat::ZERO, true)));
    };
    let (no_tap, all_nonneg, all_nonpos) = (
        wr.iter().all(|r| r[sv].is_zero()),
        wr.iter().all(|r| !r[sv].is_negative()),
        wr.iter().all(|r| !r[sv].is_positive()),
    );
    if no_tap || (pos_r && streak >= pwin) || (!cst[sv].is_zero() && all_nonneg) {
        return Ok(Some(fin_r(apply(ctx.steps)?, ctx, &Nat::ZERO, true)));
    }
    if !all_nonpos || period > 256 {
        return Ok(None);
    }
    let mut best_t: Option<Nat> = None;
    for first in (elapsed + 1)..=(elapsed + period) {
        let fnat = nu(first);
        if &fnat > ctx.steps {
            break;
        }
        let mut max_m = ctx
            .steps
            .sub_u64_checked(first)
            .unwrap()
            .div_rem_u64(period)
            .0;
        if let Some(ref bt) = best_t {
            let Some(bd) = bt.sub_u64_checked(first) else {
                continue;
            };
            max_m = max_m.min(bd.div_rem_u64(period).0);
        }
        let at = |m: &Nat| &fnat + &(m * &nu(period));
        if eval_at(&at(&max_m), &ub)?[sv].is_positive() {
            continue;
        }
        let (mut lo, mut hi) = (Nat::ZERO, max_m);
        while lo < hi {
            let mid = (&lo + &hi).div_rem_u64(2).0;
            if !eval_at(&at(&mid), &ub)?[sv].is_positive() {
                hi = mid;
            } else {
                lo = mid.add_u64(1);
            }
        }
        let cand_t = at(&lo);
        if !eval_at(&cand_t, &ub)?[sv].is_zero() {
            return Ok(None);
        }
        best_t = Some(best_t.map_or(cand_t.clone(), |b| b.min(cand_t)));
    }
    match best_t {
        Some(t) => Ok(Some(fnd(apply(&t)?, t))),
        None => Ok(Some(fin_r(apply(ctx.steps)?, ctx, &Nat::ZERO, true))),
    }
}

fn smat(ops: &[CompactOp], w: usize, sel: Option<usize>) -> Vec<Si> {
    let mut out = vec![Si::ZERO; w * w];
    (0..w).for_each(|i| out[i * w + i] = Si::ONE);
    for op in ops {
        let Some(src) = (if !op.is_delta() {
            Some(op.sources[0] as usize)
        } else {
            sel.map(|s| op.sources[s] as usize)
        }) else {
            continue;
        };
        let amt = out[src * w..(src + 1) * w].to_vec();
        op.src_slice().iter().for_each(|&s| {
            (0..w).for_each(|c| out[s as usize * w + c] = out[s as usize * w + c].sub_ref(&amt[c]))
        });
        op.target_slice().iter().for_each(|&t| {
            (0..w).for_each(|c| out[t as usize * w + c] = out[t as usize * w + c].add_ref(&amt[c]))
        });
    }
    out
}

fn sm_mul(a: &[Si], b: &[Si], n: usize) -> Vec<Si> {
    let mut out = vec![Si::ZERO; n * n];
    for i in 0..n {
        for k in (0..n).filter(|&k| !a[i * n + k].is_zero()) {
            (0..n).filter(|&j| !b[k * n + j].is_zero()).for_each(|j| {
                out[i * n + j] = out[i * n + j].add_ref(&a[i * n + k].mul_ref(&b[k * n + j]))
            });
        }
    }
    out
}

fn sdot(row: &[Si], x: &[Si]) -> Si {
    row.iter()
        .zip(x)
        .filter(|(a, b)| !a.is_zero() && !b.is_zero())
        .fold(Si::ZERO, |acc, (a, b)| acc.add_ref(&a.mul_ref(b)))
}
fn sm_mv(a: &[Si], x: &[Si], n: usize) -> Vec<Si> {
    (0..n).map(|i| sdot(&a[i * n..(i + 1) * n], x)).collect()
}
fn s_mv_nat(a: &[Si], x: &[Nat], n: usize, bgt: &BitBudget) -> Result<Vec<Nat>, EvalError> {
    let sx: Vec<Si> = x.iter().map(si).collect();
    let out: Vec<Nat> = sm_mv(a, &sx, n).iter().map(tn).collect();
    check_state_budget(&out, bgt)?;
    Ok(out)
}
fn try_s_mv_nat(
    a: &[Si],
    x: &[Nat],
    n: usize,
    bgt: &BitBudget,
) -> Result<Option<Vec<Nat>>, EvalError> {
    let sx: Vec<Si> = x.iter().map(si).collect();
    let Some(out) = sm_mv(a, &sx, n)
        .iter()
        .map(Si::to_nat)
        .collect::<Option<Vec<Nat>>>()
    else {
        return Ok(None);
    };
    check_state_budget(&out, bgt)?;
    Ok(Some(out))
}
fn d0_fp(ops: &[CompactOp], w: usize) -> Option<(usize, Vec<Si>, Vec<Si>)> {
    let (a, mut p) = (smat(ops, w, None), smat(&[], w, None));
    for step in 0..=w {
        let q = sm_mul(&a, &p, w);
        if q == p {
            return Some((step, a, p));
        }
        p = q;
    }
    None
}

fn qzero(val: &Nat, d1: &Si, d2: &Si, up: &Nat) -> Option<Nat> {
    if d2.is_zero() {
        if d1.is_zero() {
            return val.is_zero().then_some(Nat::ONE);
        }
        let (q, r) = d1.is_negative().then(|| val.div_rem(&tn(&d1.neg_ref())))?;
        return (r.is_zero() && q >= Nat::ONE && &q <= up).then_some(q);
    }
    let (s2, s4) = (Si::from_i64(2), Si::from_i64(4));
    let (a, b, c) = (
        d2.clone(),
        d1.mul_ref(&s2).sub_ref(d2),
        si(val).mul_ref(&s2),
    );
    let disc = b.mul_ref(&b).sub_ref(&a.mul_ref(&c).mul_ref(&s4));
    let dn = (!disc.is_negative()).then(|| tn(&disc))?;
    let root = nat_isqrt(&dn);
    if &root * &root != dn {
        return None;
    }
    let (rs, two_a, mut best): (_, _, Option<Nat>) = (si(&root), a.mul_ref(&s2), None);
    for num in [b.neg_ref().sub_ref(&rs), b.neg_ref().add_ref(&rs)] {
        if two_a.is_positive() != !num.is_negative() {
            continue;
        }
        let (nn, dd) = if two_a.is_positive() {
            (tn(&num), tn(&two_a))
        } else {
            (tn(&num.neg_ref()), tn(&two_a.neg_ref()))
        };
        let (q, r) = nn.div_rem(&dd);
        if r.is_zero() && q >= Nat::ONE && &q <= up {
            best = Some(best.map_or(q.clone(), |cur| cur.min(q)));
        }
    }
    best
}

pub(super) fn try_euclid(ctx: &Ctx<'_>) -> Result<Option<EvalResult>, EvalError> {
    let (ops, w) = (ctx.ops, ctx.w);
    let pc = ops.iter().position(CompactOp::is_delta).unwrap();
    let rot = rot_ops(ops, pc);
    let Some((warm, a_mat, p_mat)) = d0_fp(&rot[1..], w) else {
        return Ok(None);
    };
    let mut vecs: Vec<Vec<Si>> = (0..w)
        .map(|j| (0..w).map(|i| p_mat[i * w + j].clone()).collect())
        .collect();
    let mut pkt = sm_mv(&a_mat, &delta_imp(&ops[pc], w), w);
    for _ in 0..=warm {
        vecs.push(pkt.clone());
        pkt = sm_mv(&a_mat, &pkt, w);
    }
    let (s0, s1, mut spec) = (
        ops[pc].sources[0] as usize,
        ops[pc].sources[1] as usize,
        None,
    );
    for orient in [0usize, 1] {
        let (f, s) = if orient == 0 { (s0, s1) } else { (s1, s0) };
        let (c0, c1) = (smat(&rot, w, Some(orient)), smat(&rot, w, Some(1 - orient)));
        if !vecs.iter().all(|v| {
            sdot(&c0[f * w..], v) == v[f]
                && sdot(&c0[s * w..], v) == v[s].sub_ref(&v[f])
                && sdot(&c1[f * w..], v) == v[s]
                && sdot(&c1[s * w..], v) == v[f].sub_ref(&v[s])
        }) {
            continue;
        }
        let rep = smat(ops, w, Some(orient));
        let mut minus = rep.clone();
        (0..w).for_each(|i| minus[i * w + i] = minus[i * w + i].sub_ref(&Si::ONE));
        let (cube, mut pwr) = (
            sm_mul(&minus, &sm_mul(&minus, &minus, w), w),
            smat(&[], w, None),
        );
        for poly in 0..=(w + 1) {
            if sm_mul(&pwr, &cube, w).iter().all(Si::is_zero) {
                let d0: Vec<_> = ops.iter().copied().filter(|op| !op.is_delta()).collect();
                let Some((bg_fixed, bg, _)) = d0_fp(&d0, w) else {
                    return Ok(None);
                };
                let pref = smat(&ops[..pc], w, None);
                spec = Some((
                    poly,
                    rep,
                    pref[f * w..(f + 1) * w].to_vec(),
                    pref[s * w..(s + 1) * w].to_vec(),
                    bg,
                    bg_fixed,
                ));
                break;
            }
            pwr = sm_mul(&rep, &pwr, w);
        }
        if spec.is_some() {
            break;
        }
    }
    let Some((poly, rep, pf, ps, bg, bg_fixed)) = spec else {
        return Ok(None);
    };
    let (mut state, mut rem) = (ctx.init.to_vec(), ctx.steps.clone());
    let tick = |st: &mut Vec<Nat>, r: &mut Nat, m: Option<&[Si]>| -> Result<bool, EvalError> {
        if let Some(mat) = m {
            *st = s_mv_nat(mat, st, w, ctx.bgt)?;
        } else {
            step_ops_nat(ops, st);
            check_state_budget(st, ctx.bgt)?;
        }
        *r = sub1(r);
        Ok(ctx.sv.is_some_and(|sv| st[sv].is_zero()))
    };
    for _ in 0..warm {
        if rem.is_zero() {
            return Ok(Some(fin_r(state, ctx, &rem, false)));
        }
        if tick(&mut state, &mut rem, None)? {
            return Ok(Some(hit(state, ctx, &rem)));
        }
    }
    while !rem.is_zero() {
        let sv_vec: Vec<Si> = state.iter().map(si).collect();
        let (a, b) = (
            sdot(&pf, &sv_vec).to_nat().unwrap_or(Nat::ZERO),
            sdot(&ps, &sv_vec).to_nat().unwrap_or(Nat::ZERO),
        );
        if a.is_zero() || b.is_zero() {
            let count = rem.to_usize().map_or(bg_fixed, |r| r.min(bg_fixed));
            for _ in 0..count {
                if tick(&mut state, &mut rem, Some(&bg))? {
                    return Ok(Some(hit(state, ctx, &rem)));
                }
            }
            let nev = !rem.is_zero()
                || ctx.sv.is_none_or(|sv| {
                    let mut p = state.clone();
                    (count..bg_fixed).all(|_| {
                        p = s_mv_nat(&bg, &p, w, &BitBudget::unbounded()).unwrap();
                        !p[sv].is_zero()
                    })
                });
            return Ok(Some(fin_r(state, ctx, &Nat::ZERO, nev)));
        }
        if a >= b {
            if tick(&mut state, &mut rem, None)? {
                return Ok(Some(hit(state, ctx, &rem)));
            }
            continue;
        }
        let mut len = sub1(&b).div_rem(&a).0.min_ref(&rem).clone();
        for _ in 0..len.to_usize().map_or(poly, |l| l.min(poly)) {
            let hit_z = tick(&mut state, &mut rem, Some(&rep))?;
            len = sub1(&len);
            if hit_z {
                return Ok(Some(hit(state, ctx, &rem)));
            }
        }
        if len.is_zero() {
            continue;
        }
        if len.is_one() {
            if tick(&mut state, &mut rem, Some(&rep))? {
                return Ok(Some(hit(state, ctx, &rem)));
            }
            continue;
        }
        let Some(n1) = try_s_mv_nat(&rep, &state, w, ctx.bgt)? else {
            return Ok(None);
        };
        let Some(n2) = try_s_mv_nat(&rep, &n1, w, ctx.bgt)? else {
            return Ok(None);
        };
        let s2 = Si::from_i64(2);
        let tri: Vec<[Si; 3]> = (0..w)
            .map(|i| {
                let (v0, v1, v2) = (si(&state[i]), si(&n1[i]), si(&n2[i]));
                [
                    v0.clone(),
                    v1.sub_ref(&v0),
                    v2.sub_ref(&v1.mul_ref(&s2)).add_ref(&v0),
                ]
            })
            .collect();
        let eval_poly = |k: &Nat| -> Result<Option<Vec<Nat>>, EvalError> {
            let mut out = Vec::with_capacity(w);
            for t in &tri {
                let Some(v) = Si::eval_newton(t, k).to_nat() else {
                    return Ok(None);
                };
                ctx.bgt.check_value_bits(v.bit_len())?;
                out.push(v);
            }
            Ok(Some(out))
        };
        if let Some(root) = ctx
            .sv
            .and_then(|sv| qzero(&state[sv], &tri[sv][1], &tri[sv][2], &len))
        {
            let Some(v) = eval_poly(&root)? else {
                return Ok(None);
            };
            return Ok(Some(hit(v, ctx, &rem.sub_checked(&root).unwrap())));
        }
        let Some(next) = eval_poly(&len)? else {
            return Ok(None);
        };
        (state, rem) = (next, rem.sub_checked(&len).unwrap());
    }
    Ok(Some(fin_r(state, ctx, &rem, false)))
}
