use blind_bigint::{Nat, SignedInt};
use blind_ir::CompactOp;

use super::l2_compose::{div_ex, z, Z};
use crate::hierarchy::clocks::ChildOrbit;
use crate::l0::positive_fir::{ceil_div_nat, gcd_u64, nat_isqrt};
use crate::literal::step_ops_nat;

#[inline]
fn mod_signed(v: &Z, m: u64) -> u64 {
    if let Some(n) = v.to_nat() {
        n.div_rem_u64(m).1
    } else {
        let r = v.neg_ref().to_nat().unwrap().div_rem_u64(m).1;
        if r == 0 {
            0
        } else {
            m - r
        }
    }
}

fn first_sample<F: FnMut(&Nat) -> Nat>(
    mut f: F,
    wanted: &Nat,
    horizon: &Nat,
    lower: &Nat,
    ceiling: Option<&Nat>,
) -> Option<Nat> {
    let mut lo = lower.clone();
    let mut hi = match ceiling {
        Some(c) if c < wanted => return None,
        Some(_) => horizon.clone(),
        None => {
            let (mut r, mut d) = (lo.add_u64(1).min_ref(horizon).clone(), Nat::ONE);
            loop {
                if &f(&r) >= wanted {
                    break r;
                }
                if &r == horizon {
                    return None;
                }
                lo = r.clone();
                d = d.mul_ref(&Nat::from_u64(2));
                r = r.add_ref(&d).min_ref(horizon).clone();
            }
        }
    };
    while lo.add_u64(1) < hi {
        let mid = lo.add_ref(&hi).div_rem_u64(2).0;
        if &f(&mid) >= wanted {
            hi = mid;
        } else {
            lo = mid;
        }
    }
    Some(hi)
}

#[derive(Clone, Debug)]
pub(crate) enum PaidClock {
    Affine {
        first: Z,
        change: Z,
    },
    #[allow(dead_code)]
    Poly {
        coeffs: Vec<Z>,
    },
}

impl PaidClock {
    pub(crate) fn ticks(&self, passes: &Nat) -> Nat {
        if passes.is_zero() {
            return Nat::ZERO;
        }
        match self {
            Self::Affine { first, change } => {
                let p = Z::from_nat(passes);
                let pairs = passes
                    .mul_ref(&passes.sub_u64_checked(1).unwrap_or(Nat::ZERO))
                    .div_rem_u64(2)
                    .0;
                first
                    .mul_ref(&p)
                    .add_ref(&change.mul_ref(&Z::from_nat(&pairs)))
                    .to_nat()
                    .expect("nonneg paid clock")
            }
            Self::Poly { coeffs } => SignedInt::eval_newton(coeffs, passes)
                .to_nat()
                .expect("nonneg poly clock"),
        }
    }

    pub(crate) fn first(
        &self,
        wanted: &Nat,
        horizon: &Nat,
        lower: &Nat,
        ceiling: Option<&Nat>,
    ) -> Option<Nat> {
        if wanted.is_zero() {
            return Some(Nat::ZERO);
        }
        match self {
            Self::Affine { first, change } if change.is_zero() => {
                let a = first.to_nat().filter(|x| !x.is_zero())?;
                let d = ceil_div_nat(wanted, &a);
                (&d <= horizon).then_some(d)
            }
            Self::Affine { first, change } if change.is_positive() && lower.is_zero() => {
                let lin = first.mul_ref(&z(2)).sub_ref(change);
                let disc = lin
                    .mul_ref(&lin)
                    .add_ref(&change.mul_ref(&z(8)).mul_ref(&Z::from_nat(wanted)));
                let root = nat_isqrt(&disc.to_nat().unwrap());
                let mut d = Z::from_nat(&root)
                    .sub_ref(&lin)
                    .div_floor(&change.mul_ref(&z(2)))
                    .to_nat()
                    .unwrap_or(Nat::ZERO);
                while &self.ticks(&d) < wanted {
                    d = d.add_u64(1);
                }
                while let Some(prev) = d.sub_u64_checked(1) {
                    if &self.ticks(&prev) >= wanted {
                        d = prev;
                    } else {
                        break;
                    }
                }
                (&d <= horizon).then_some(d)
            }
            Self::Affine { .. } => {
                let ceil = ceiling.cloned().unwrap_or_else(|| self.ticks(horizon));
                first_sample(|p| self.ticks(p), wanted, horizon, lower, Some(&ceil))
            }
            Self::Poly { .. } => {
                let mut hc = ceiling.cloned().unwrap_or_else(|| self.ticks(horizon));
                if &hc < wanted {
                    return None;
                }
                let (mut lo, mut hi) = (lower.clone(), horizon.clone());
                if hi.sub_checked(&lo).is_some_and(|d| d > Nat::from_u64(8)) {
                    let near = lo.add_u64(8);
                    let paid = self.ticks(&near);
                    if &paid >= wanted {
                        (hi, hc) = (near, paid);
                    } else {
                        let tail = hi.sub_u64_checked(8).unwrap();
                        if &self.ticks(&tail) < wanted {
                            lo = if near > tail { near } else { tail };
                        } else {
                            (lo, hi) = (near, tail);
                            hc = self.ticks(&hi);
                        }
                    }
                }
                first_sample(|p| self.ticks(p), wanted, &hi, &lo, Some(&hc))
            }
        }
    }

    /// Returns `(hit_step, unconditional_never, clock_never)`.
    /// - `unconditional_never`: child orbit has zero zeros anywhere (holds regardless of clock regime).
    /// - `clock_never`: this `PaidClock` misses all zeros of `orbit` forever (valid iff core regime holds forever).
    pub(crate) fn sampled(
        &self,
        orbit: &ChildOrbit,
        horizon: &Nat,
    ) -> Option<(Option<Nat>, bool, bool)> {
        if !orbit.zeros.iter().any(|&is_z| is_z) {
            return Some((None, true, true));
        }
        if let Self::Affine { first, change } = self {
            if change.is_zero() {
                let a = first.to_nat()?;
                let hit = orbit.stride_nat(&Nat::ZERO, &a, &Nat::ONE, horizon);
                let clk_never = hit.is_none() && stride_never_hits(orbit, &Nat::ZERO, &a);
                return Some((hit, false, clk_never));
            }
        }
        for (tick, &is_zero) in orbit.zeros.iter().enumerate().take(orbit.prefix).skip(1) {
            if is_zero {
                let tn = Nat::from_u64(tick as u64);
                if let Some(d) = self.first(&tn, horizon, &Nat::ZERO, None) {
                    if self.ticks(&d) == tn {
                        return Some((Some(d), false, false));
                    }
                }
            }
        }
        let Some(s0) = self.first(
            &Nat::from_u64(orbit.prefix as u64),
            horizon,
            &Nat::ZERO,
            None,
        ) else {
            return Some((None, false, false));
        };
        let start = if s0.is_zero() { Nat::ONE } else { s0 };
        if &start > horizon {
            return Some((None, false, false));
        }
        let period = orbit.period() as u64;
        let rem_cnt = horizon.sub_checked(&start).unwrap().add_u64(1);
        match self {
            Self::Affine { first, change } => {
                let (am, bm) = (mod_signed(first, period), mod_signed(change, period));
                let lim = if (bm * (period - 1)).is_multiple_of(2) {
                    period
                } else {
                    2 * period
                };
                let mut ph = self
                    .ticks(&start)
                    .sub_u64_checked(orbit.prefix as u64)
                    .unwrap()
                    .div_rem_u64(period)
                    .1;
                let mut st = (am + bm * start.div_rem_u64(period).1) % period;
                let full_cycle = rem_cnt.to_u64().is_none_or(|r| r >= lim);
                let cnt = rem_cnt.to_u64().map_or(lim, |r| r.min(lim));
                for off in 0..cnt {
                    if orbit.zeros[orbit.prefix + ph as usize] {
                        return Some((Some(start.add_u64(off)), false, false));
                    }
                    (ph, st) = ((ph + st) % period, (st + bm) % period);
                }
                Some((None, false, full_cycle))
            }
            Self::Poly { coeffs } => {
                let mut diffs: Vec<u64> = (0..coeffs.len())
                    .map(|j| mod_signed(&SignedInt::eval_newton(&coeffs[j..], &start), period))
                    .collect();
                let init = diffs.clone();
                let lcm_v =
                    (1..coeffs.len() as u64).fold(1u64, |a, j| a.saturating_mul(j / gcd_u64(a, j)));
                let cyc = period.saturating_mul(lcm_v);
                let cnt = rem_cnt.to_u64().map_or(cyc, |r| r.min(cyc));
                let pm = (orbit.prefix as u64) % period;
                for off in 0..cnt.min(4096) {
                    if orbit.zeros[orbit.prefix + ((diffs[0] + period - pm) % period) as usize] {
                        return Some((Some(start.add_u64(off)), false, false));
                    }
                    for j in 0..diffs.len() - 1 {
                        diffs[j] = (diffs[j] + diffs[j + 1]) % period;
                    }
                    if diffs == init {
                        return Some((None, false, true));
                    }
                }
                (cnt <= 4096).then_some((None, false, false))
            }
        }
    }
}

/// Exact unbounded check: returns `true` iff `base + k * inc` never lands on any zero of `orbit`
/// for any `k >= 1`.
pub(crate) fn stride_never_hits(orbit: &ChildOrbit, base: &Nat, inc: &Nat) -> bool {
    if inc.is_zero() {
        return !orbit.empty(base);
    }
    let period = orbit.period() as u64;
    let inc_mod = inc.div_rem_u64(period).1;
    let div = gcd_u64(period, inc_mod);
    let base_mod = base.div_rem_u64(period).1;
    for (at, &is_zero) in orbit.zeros.iter().enumerate() {
        if !is_zero {
            continue;
        }
        if at < orbit.prefix {
            let at_n = Nat::from_u64(at as u64);
            if base <= &at_n {
                let (q, r) = at_n.sub_checked(base).unwrap().div_rem(inc);
                if r.is_zero() && !q.is_zero() {
                    return false;
                }
            }
        } else {
            let res_mod = ((at as u64 % period) + period - base_mod) % period;
            if res_mod.is_multiple_of(div) {
                return false;
            }
        }
    }
    true
}

pub(crate) struct CoreCall {
    pub(crate) timer: usize,
    pub(crate) guard: Option<usize>,
    pub(crate) counter: Option<usize>,
    pub(crate) body: Vec<CompactOp>,
    pub(crate) touched: Vec<usize>,
}

pub(crate) enum CoreOp {
    Flat(CompactOp),
    Call(CoreCall),
}

struct AffineReplay {
    vals: Vec<Z>,
    rates: Vec<Z>,
    last: Nat,
    unbounded: bool,
    work: usize,
}

fn adj_z(arr: &mut [Z], op: &CompactOp, amt: &Z) {
    for &s in op.src_slice() {
        arr[s as usize] = arr[s as usize].sub_ref(amt);
    }
    for &t in op.target_slice() {
        arr[t as usize] = arr[t as usize].add_ref(amt);
    }
}

fn hold_cond(a: &Z, b: &Z, c: &Z, p: &Z, pr: &Z, last: &mut Nat, unb: &mut bool) -> bool {
    let (av, bv) = if c.is_negative() {
        (
            a.add_ref(&c.mul_ref(&p.sub_ref(&Z::ONE))),
            b.add_ref(&c.mul_ref(pr)),
        )
    } else {
        (a.clone(), b.clone())
    };
    if av.is_negative() {
        return false;
    }
    if bv.is_negative() {
        *unb = false;
        let lim = av.div_floor(&bv.neg_ref()).to_nat().unwrap();
        *last = last.min_ref(&lim).clone();
    }
    true
}

impl AffineReplay {
    fn new(vals: Vec<Z>, rates: Vec<Z>, last: Nat) -> Self {
        Self {
            vals,
            rates,
            last,
            unbounded: true,
            work: 2048,
        }
    }

    fn fence(&mut self, off: &Z, rate: &Z) -> Result<(), ()> {
        if off.is_negative() {
            return Err(());
        }
        if rate.is_negative() {
            self.unbounded = false;
            let b = off.div_floor(&rate.neg_ref()).to_nat().ok_or(())?;
            self.last = self.last.min_ref(&b).clone();
        }
        Ok(())
    }

    fn pos(&mut self, off: &Z, rate: &Z) -> Result<bool, ()> {
        if off.is_negative() {
            return Err(());
        }
        if off.is_positive() {
            self.fence(&off.sub_ref(&Z::ONE), rate)?;
            return Ok(true);
        }
        if !rate.is_zero() {
            self.unbounded = false;
            self.last = Nat::ZERO;
        }
        Ok(false)
    }

    fn row(&mut self, op: &CompactOp) -> Result<(), ()> {
        for &g in op.guard_slice() {
            let (ov, rv) = (
                self.vals[g as usize].clone(),
                self.rates[g as usize].clone(),
            );
            if !self.pos(&ov, &rv)? {
                return Ok(());
            }
        }
        let mut a = op.sources[0] as usize;
        if op.is_delta() {
            let b = op.sources[1] as usize;
            let (lo, hi) = if (&self.vals[b], &self.rates[b]) < (&self.vals[a], &self.rates[a]) {
                (b, a)
            } else {
                (a, b)
            };
            a = lo;
            self.fence(
                &self.vals[hi].sub_ref(&self.vals[lo]),
                &self.rates[hi].sub_ref(&self.rates[lo]),
            )?;
        }
        let (amt, slope) = (self.vals[a].clone(), self.rates[a].clone());
        adj_z(&mut self.vals, op, &amt);
        adj_z(&mut self.rates, op, &slope);
        Ok(())
    }

    fn translate(
        &mut self,
        call: &CoreCall,
        q: &Z,
        qr: &Z,
        split: bool,
    ) -> Result<Option<(Z, Z)>, ()> {
        let rows = &call.body;
        self.work = self.work.checked_sub(2 * rows.len()).ok_or(())?;
        let mut once_n: Vec<Nat> = self
            .vals
            .iter()
            .map(|v| v.to_nat().ok_or(()))
            .collect::<Result<_, _>>()?;
        step_ops_nat(rows, &mut once_n);
        let once: Vec<Z> = once_n.iter().map(Z::from_nat).collect();
        let mot: Vec<Z> = once
            .iter()
            .zip(&self.vals)
            .map(|(b, a)| b.sub_ref(a))
            .collect();
        let (mut off, mut out, mut inn) = (self.vals.clone(), self.rates.clone(), mot.clone());
        let (mut last, mut unb, mut paid, mut pr) =
            (self.last.clone(), self.unbounded, q.clone(), qr.clone());
        if !split {
            if let Some(g) = call.guard.filter(|&g| mot[g].is_negative()) {
                let dr = mot[g].neg_ref();
                if let (Some(mut cut), Some(mut cut_r)) =
                    (div_ex(&self.vals[g], &dr), div_ex(&self.rates[g], &dr))
                {
                    if (&cut, &cut_r) < (&paid, &pr) {
                        core::mem::swap(&mut paid, &mut cut);
                        core::mem::swap(&mut pr, &mut cut_r);
                    }
                    let df = cut_r.sub_ref(&pr);
                    if df.is_negative() {
                        unb = false;
                        let b = cut
                            .sub_ref(&paid)
                            .div_floor(&df.neg_ref())
                            .to_nat()
                            .unwrap();
                        last = last.min_ref(&b).clone();
                    }
                    if pr.is_negative() {
                        unb = false;
                        let b = paid
                            .sub_ref(&Z::ONE)
                            .div_floor(&pr.neg_ref())
                            .to_nat()
                            .unwrap();
                        last = last.min_ref(&b).clone();
                    }
                }
            }
        }
        let mut cons: Vec<(Z, Z, Z)> = Vec::new();
        let mut fence = |a: Z, b: Z, c: Z, l: &mut Nat, u: &mut bool| -> bool {
            if !split {
                hold_cond(&a, &b, &c, &paid, &pr, l, u)
            } else if a.is_negative() {
                false
            } else {
                cons.push((a, b, c));
                true
            }
        };
        if let Some(g) = call.guard {
            if !fence(
                off[g].sub_ref(&Z::ONE),
                out[g].clone(),
                inn[g].clone(),
                &mut last,
                &mut unb,
            ) {
                return Ok(None);
            }
        }
        'rows: for op in rows {
            for &g in op.guard_slice() {
                let gi = g as usize;
                let (a, b, c) = (off[gi].clone(), out[gi].clone(), inn[gi].clone());
                if a.is_zero() {
                    if !fence(a.clone(), b.clone(), c.clone(), &mut last, &mut unb)
                        || !fence(a.neg_ref(), b.neg_ref(), c.neg_ref(), &mut last, &mut unb)
                    {
                        return Ok(None);
                    }
                    continue 'rows;
                }
                if !fence(a.sub_ref(&Z::ONE), b, c, &mut last, &mut unb) {
                    return Ok(None);
                }
            }
            let mut a = op.sources[0] as usize;
            if op.is_delta() {
                let b = op.sources[1] as usize;
                let (lo, hi) = if (&off[b], &inn[b], &out[b]) < (&off[a], &inn[a], &out[a]) {
                    (b, a)
                } else {
                    (a, b)
                };
                a = lo;
                if !fence(
                    off[hi].sub_ref(&off[lo]),
                    out[hi].sub_ref(&out[lo]),
                    inn[hi].sub_ref(&inn[lo]),
                    &mut last,
                    &mut unb,
                ) {
                    return Ok(None);
                }
            }
            let (am, rt, inc) = (off[a].clone(), out[a].clone(), inn[a].clone());
            adj_z(&mut off, op, &am);
            adj_z(&mut out, op, &rt);
            adj_z(&mut inn, op, &inc);
        }
        if out != self.rates || inn != mot || off != once {
            return Ok(None);
        }
        if split {
            let mut lims = vec![(q.clone(), qr.clone())];
            for (a, b, c) in &cons {
                if c.is_negative() {
                    let d = c.neg_ref();
                    if let Some(dr) = div_ex(b, &d) {
                        lims.push((a.div_floor(&d).add_ref(&Z::ONE), dr));
                    }
                }
            }
            (paid, pr) = lims.iter().min().unwrap().clone();
            let ok = hold_cond(
                &paid.sub_ref(&Z::ONE),
                &pr,
                &Z::ZERO,
                &paid,
                &pr,
                &mut last,
                &mut unb,
            ) && lims.iter().all(|(a, b)| {
                hold_cond(
                    &a.sub_ref(&paid),
                    &b.sub_ref(&pr),
                    &Z::ZERO,
                    &paid,
                    &pr,
                    &mut last,
                    &mut unb,
                )
            }) && cons
                .iter()
                .all(|(a, b, c)| hold_cond(a, b, c, &paid, &pr, &mut last, &mut unb));
            if !ok {
                return Ok(None);
            }
        }
        self.last = last;
        self.unbounded = unb;
        for (v, amt) in mot.iter().enumerate() {
            if !amt.is_zero() {
                self.vals[v] = self.vals[v].add_ref(&paid.mul_ref(amt));
                self.rates[v] = self.rates[v].add_ref(&pr.mul_ref(amt));
            }
        }
        Ok(Some((paid, pr)))
    }

    fn tranches(&mut self, call: &CoreCall, q: &Z, sl: &Z) -> Option<(Z, Z)> {
        let (sv, sr, s_last, s_unb) = (
            self.vals.clone(),
            self.rates.clone(),
            self.last.clone(),
            self.unbounded,
        );
        let (mut paid, mut pr) = (Z::ZERO, Z::ZERO);
        let res = (|| -> Result<Option<(Z, Z)>, ()> {
            for _ in 0..3 {
                if let Some(g) = call.guard {
                    if !self.pos(&self.vals[g].clone(), &self.rates[g].clone())? {
                        return Ok(Some((paid.clone(), pr.clone())));
                    }
                }
                let (rem, chg) = (q.sub_ref(&paid), sl.sub_ref(&pr));
                if !self.pos(&rem, &chg)? {
                    return Ok(Some((paid.clone(), pr.clone())));
                }
                let Some((amt, rt)) = self.translate(call, &rem, &chg, true)? else {
                    break;
                };
                (paid, pr) = (paid.add_ref(&amt), pr.add_ref(&rt));
                if (&paid, &pr) == (q, sl) {
                    return Ok(Some((paid, pr)));
                }
                if let Some(g) = call.guard {
                    if !self.pos(&self.vals[g].clone(), &self.rates[g].clone())? {
                        return Ok(Some((paid, pr)));
                    }
                }
                if !self.pos(&q.sub_ref(&paid), &sl.sub_ref(&pr))? {
                    return Ok(Some((paid, pr)));
                }
                for op in &call.body {
                    self.row(op)?;
                }
                paid = paid.add_ref(&Z::ONE);
            }
            Ok(((&paid, &pr) == (q, sl)).then_some((paid, pr)))
        })();
        if let Ok(Some(ans)) = res {
            return Some(ans);
        }
        (self.vals, self.rates, self.last, self.unbounded) = (sv, sr, s_last, s_unb);
        None
    }

    fn call(&mut self, call: &CoreCall) -> Result<(Z, Z), ()> {
        let (q, sl) = (
            self.vals[call.timer].clone(),
            self.rates[call.timer].clone(),
        );
        let (mut paid, mut pr, mut lit, mut seen) = (Z::ZERO, Z::ZERO, 0usize, Vec::new());
        while paid != q || !sl.is_zero() {
            if let Some(g) = call.guard {
                if !self.pos(&self.vals[g].clone(), &self.rates[g].clone())? {
                    break;
                }
            }
            let rem = q.sub_ref(&paid);
            if !self.pos(&rem, &sl)? {
                break;
            }
            if call.body.is_empty() {
                (paid, pr) = (q.clone(), sl.clone());
                break;
            }
            if lit == 0 && q >= z(4) {
                let tr = match self.translate(call, &q, &sl, false)? {
                    Some(h) => Some(h),
                    None if q > z(16) => self.tranches(call, &q, &sl),
                    None => None,
                };
                if let Some((p, r)) = tr {
                    (paid, pr) = (p, r);
                    break;
                }
            }
            if rem > z(4) || !sl.is_zero() {
                let key: Vec<_> = call
                    .touched
                    .iter()
                    .map(|&v| (self.vals[v].clone(), self.rates[v].clone()))
                    .collect();
                if let Some(&(_, prev)) = seen.iter().find(|(k, _)| k == &key) {
                    let per = z((lit - prev) as i64);
                    if div_ex(&sl, &per).is_none() {
                        return Err(());
                    }
                    let tail = rem
                        .sub_ref(&rem.div_floor(&per).mul_ref(&per))
                        .to_nat()
                        .and_then(|n| n.to_u64())
                        .ok_or(())?;
                    for _ in 0..tail {
                        for op in &call.body {
                            self.row(op)?;
                        }
                    }
                    (paid, pr) = (q.clone(), sl.clone());
                    break;
                }
                seen.push((key, lit));
            }
            if lit == 16 {
                return Err(());
            }
            self.work = self.work.checked_sub(call.body.len().max(1)).ok_or(())?;
            for op in &call.body {
                self.row(op)?;
            }
            paid = paid.add_ref(&Z::ONE);
            lit += 1;
        }
        self.vals[call.timer] = self.vals[call.timer].sub_ref(&paid);
        self.rates[call.timer] = self.rates[call.timer].sub_ref(&pr);
        if let Some(c) = call.counter {
            self.vals[c] = self.vals[c].add_ref(&paid);
            self.rates[c] = self.rates[c].add_ref(&pr);
        }
        Ok((paid, pr))
    }

    fn run(&mut self, ops: &[CoreOp], mut pays: Option<&mut Vec<(Z, Z)>>) -> Result<(), ()> {
        self.work = self.work.checked_sub(ops.len().max(1)).ok_or(())?;
        for op in ops {
            match op {
                CoreOp::Flat(c) => self.row(c)?,
                CoreOp::Call(c) => {
                    let p = self.call(c)?;
                    if let Some(ps) = pays.as_deref_mut() {
                        ps.push(p);
                    }
                }
            }
        }
        Ok(())
    }
}

pub(crate) type AffineCoreProof = (Nat, Vec<Z>, Vec<Z>, Vec<(Z, Z)>, bool);

pub(crate) fn affine_core(
    body: &[CoreOp],
    reads: &[usize],
    st: &[Nat],
    h: &Nat,
) -> Option<AffineCoreProof> {
    let vals: Vec<Z> = st.iter().map(Z::from_nat).collect();
    let mut exact = AffineReplay::new(vals.clone(), vec![Z::ZERO; vals.len()], Nat::ZERO);
    exact.run(body, None).ok()?;
    let first: Vec<Z> = exact
        .vals
        .iter()
        .zip(&vals)
        .map(|(b, a)| b.sub_ref(a))
        .collect();
    let mut rep = AffineReplay::new(vals, first.clone(), h.sub_u64_checked(1)?);
    let mut pays = Vec::new();
    rep.run(body, Some(&mut pays)).ok()?;
    let second: Vec<Z> = rep
        .rates
        .iter()
        .zip(&first)
        .map(|(b, a)| b.sub_ref(a))
        .collect();
    (rep.vals == exact.vals && reads.iter().all(|&v| second[v].is_zero()))
        .then(|| (rep.last.add_u64(1), first, second, pays, rep.unbounded))
}
