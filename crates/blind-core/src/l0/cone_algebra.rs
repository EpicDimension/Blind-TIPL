use blind_bigint::Nat;
use blind_ir::CompactOp;
use smallvec::SmallVec;

use crate::d0::matrix::NatMatrix;

pub(super) const MAX_CORE_VARS: usize = 8;
pub(super) const MAX_FM_ROWS: usize = 40;
pub(super) const MAX_INEQS: usize = 12;

/// Homogeneous linear form `sum_{i=0..k} c[i] * x_i` over initial core coordinates (`i128`, zero floats).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct LinExpr {
    pub c: [i128; MAX_CORE_VARS],
}

impl LinExpr {
    pub const ZERO: Self = Self {
        c: [0; MAX_CORE_VARS],
    };

    #[inline]
    pub fn unit(i: usize) -> Self {
        let mut c = [0i128; MAX_CORE_VARS];
        c[i] = 1;
        Self { c }
    }

    #[inline]
    pub fn is_zero(&self, k: usize) -> bool {
        self.c[..k].iter().all(|&v| v == 0)
    }

    #[inline]
    pub fn mask_zeros(mut self, zero_mask: u8, k: usize) -> Self {
        for (i, slot) in self.c.iter_mut().enumerate().take(k) {
            if (zero_mask >> i) & 1 != 0 {
                *slot = 0;
            }
        }
        self
    }

    pub fn add(&self, rhs: &Self, k: usize) -> Option<Self> {
        let mut out = [0i128; MAX_CORE_VARS];
        for i in 0..k {
            out[i] = self.c[i].checked_add(rhs.c[i])?;
        }
        Some(Self { c: out })
    }

    pub fn sub(&self, rhs: &Self, k: usize) -> Option<Self> {
        let mut out = [0i128; MAX_CORE_VARS];
        for i in 0..k {
            out[i] = self.c[i].checked_sub(rhs.c[i])?;
        }
        Some(Self { c: out })
    }

    pub fn neg(&self, k: usize) -> Option<Self> {
        let mut out = [0i128; MAX_CORE_VARS];
        for i in 0..k {
            out[i] = self.c[i].checked_neg()?;
        }
        Some(Self { c: out })
    }

    pub fn normalize(&self, k: usize) -> Self {
        let mut g = 0u128;
        for &v in &self.c[..k] {
            g = gcd_u128(g, v.unsigned_abs());
            if g == 1 {
                return *self;
            }
        }
        if g <= 1 {
            return *self;
        }
        let gi = g as i128;
        let mut out = [0i128; MAX_CORE_VARS];
        for i in 0..k {
            out[i] = self.c[i] / gi;
        }
        Self { c: out }
    }

    /// Compose `self(state)`: substitute `x_i -> state[i]`.
    pub fn compose(&self, state: &[LinExpr], k: usize) -> Option<Self> {
        let mut acc = [0i128; MAX_CORE_VARS];
        for (i, st) in state.iter().enumerate().take(k) {
            let coef = self.c[i];
            if coef == 0 {
                continue;
            }
            for (slot, &sv) in acc[..k].iter_mut().zip(&st.c[..k]) {
                if sv != 0 {
                    *slot = slot.checked_add(coef.checked_mul(sv)?)?;
                }
            }
        }
        Some(Self { c: acc })
    }

    /// Evaluate exact sign of `self(x)` on a concrete `Nat` core vector: `(-1, 0, +1)` + `|val|`.
    pub fn eval_nat_sign(&self, x: &[Nat]) -> (i8, Nat) {
        let (mut pos, mut neg) = (Nat::ZERO, Nat::ZERO);
        for (&coef, val) in self.c.iter().zip(x) {
            if coef == 0 || val.is_zero() {
                continue;
            }
            let term = val.mul_ref(&Nat::from_u128(coef.unsigned_abs()));
            if coef > 0 {
                pos = pos.add_ref(&term);
            } else {
                neg = neg.add_ref(&term);
            }
        }
        if pos > neg {
            (1, pos.sub_checked(&neg).unwrap())
        } else if neg > pos {
            (-1, neg.sub_checked(&pos).unwrap())
        } else {
            (0, Nat::ZERO)
        }
    }

    pub fn eval_nat_nonneg(&self, x: &[Nat]) -> Option<Nat> {
        let (s, mag) = self.eval_nat_sign(x);
        (s >= 0).then_some(mag)
    }
}

#[inline]
pub(super) fn gcd_u128(mut a: u128, mut b: u128) -> u128 {
    while b != 0 {
        let r = a % b;
        a = b;
        b = r;
    }
    a
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Sign {
    Zero,
    Pos,
    NonNeg,
    Neg,
    NonPos,
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Feas {
    Sat,
    Unsat,
    Unknown,
}

/// Homogeneous polyhedral cone over `N^k` (`x_i >= 0`), represented with exact `i128` constraints.
#[derive(Clone, Debug)]
pub(super) struct Cone {
    pub k: usize,
    pub zero_mask: u8,
    pub pos_mask: u8,
    pub ineqs: SmallVec<[(LinExpr, bool); 10]>,
}

impl Cone {
    pub fn all(k: usize) -> Self {
        Self {
            k,
            zero_mask: 0,
            pos_mask: 0,
            ineqs: SmallVec::new(),
        }
    }

    pub fn from_masks(k: usize, zero_mask: u8, pos_mask: u8) -> Self {
        Self {
            k,
            zero_mask,
            pos_mask: pos_mask & !zero_mask,
            ineqs: SmallVec::new(),
        }
    }

    pub fn from_masks_and_eqs(
        k: usize,
        zero_mask: u8,
        pos_mask: u8,
        eq_pairs: &[(usize, usize)],
    ) -> Self {
        let mut c = Self::from_masks(k, zero_mask, pos_mask);
        for &(i, j) in eq_pairs {
            if c.ineqs.len() + 2 > MAX_INEQS {
                break;
            }
            if let Some(d) = LinExpr::unit(i).sub(&LinExpr::unit(j), k) {
                if let Some(nd) = d.neg(k) {
                    c.ineqs.push((d, false));
                    c.ineqs.push((nd, false));
                }
            }
        }
        c
    }

    pub fn matches_nat(&self, core_x: &[Nat]) -> bool {
        for (i, v) in core_x.iter().enumerate().take(self.k) {
            if (self.zero_mask >> i) & 1 != 0 && !v.is_zero() {
                return false;
            }
            if (self.pos_mask >> i) & 1 != 0 && v.is_zero() {
                return false;
            }
        }
        for &(e, strict) in &self.ineqs {
            let (s, _) = e.eval_nat_sign(core_x);
            if (strict && s <= 0) || (!strict && s < 0) {
                return false;
            }
        }
        true
    }

    fn dominated_by_one(&self, e: &LinExpr, u: &LinExpr, u_strict: bool) -> Option<bool> {
        let (mut lo_n, mut lo_d) = (0u128, 1u128);
        let mut hi: Option<(u128, u128)> = None;
        for i in 0..self.k {
            if (self.zero_mask >> i) & 1 != 0 {
                continue;
            }
            let (ei, ui) = (e.c[i], u.c[i]);
            if ui == 0 {
                if ei < 0 {
                    return None;
                }
            } else if ui > 0 {
                if ei < 0 {
                    return None;
                }
                let (en, ud) = (ei as u128, ui as u128);
                if let Some((hn, hd)) = hi {
                    if en.checked_mul(hd)? < hn.checked_mul(ud)? {
                        hi = Some((en, ud));
                    }
                } else {
                    hi = Some((en, ud));
                }
            } else if ei < 0 {
                let (en, ud) = (ei.unsigned_abs(), ui.unsigned_abs());
                if en.checked_mul(lo_d)? > lo_n.checked_mul(ud)? {
                    (lo_n, lo_d) = (en, ud);
                }
            }
        }
        let (p, q) = match hi {
            None => (lo_n.max(1), lo_d),
            Some((hn, hd)) => {
                if hn == 0 || lo_n.checked_mul(hd)? > hn.checked_mul(lo_d)? {
                    return None;
                }
                if lo_n > 0 {
                    (lo_n, lo_d)
                } else {
                    (hn, hd)
                }
            }
        };
        if u_strict {
            return Some(true);
        }
        let (pi, qi) = (i128::try_from(p).ok()?, i128::try_from(q).ok()?);
        for i in 0..self.k {
            if (self.pos_mask >> i) & 1 != 0
                && qi
                    .checked_mul(e.c[i])?
                    .checked_sub(pi.checked_mul(u.c[i])?)?
                    > 0
            {
                return Some(true);
            }
        }
        Some(false)
    }

    fn classify_sign_fast(&self, raw_e: &LinExpr) -> Sign {
        let e = raw_e.mask_zeros(self.zero_mask, self.k);
        if e.is_zero(self.k) {
            return Sign::Zero;
        }
        let (mut all_ge, mut all_le, mut hit_pos) = (true, true, false);
        for (i, &v) in e.c.iter().enumerate().take(self.k) {
            if v < 0 {
                all_ge = false;
            }
            if v > 0 {
                all_le = false;
                if (self.pos_mask >> i) & 1 != 0 {
                    hit_pos = true;
                }
            }
        }
        if all_ge {
            if hit_pos
                || self
                    .ineqs
                    .iter()
                    .any(|&(u, st)| st && self.dominated_by_one(&e, &u, true) == Some(true))
            {
                return Sign::Pos;
            }
            return Sign::NonNeg;
        }
        if all_le {
            let neg_hit = (0..self.k).any(|i| e.c[i] < 0 && ((self.pos_mask >> i) & 1 != 0));
            if neg_hit
                || e.neg(self.k).is_some_and(|ne| {
                    self.ineqs
                        .iter()
                        .any(|&(u, st)| st && self.dominated_by_one(&ne, &u, true) == Some(true))
                })
            {
                return Sign::Neg;
            }
            return Sign::NonPos;
        }
        let (mut best_ge, mut best_le) = (false, false);
        let neg_e = e.neg(self.k);
        for &(u, st) in &self.ineqs {
            if let Some(strict) = self.dominated_by_one(&e, &u, st) {
                if strict {
                    return Sign::Pos;
                }
                best_ge = true;
            }
            if let Some(ref ne) = neg_e {
                if let Some(strict) = self.dominated_by_one(ne, &u, st) {
                    if strict {
                        return Sign::Neg;
                    }
                    best_le = true;
                }
            }
        }
        match (best_ge, best_le) {
            (true, true) => Sign::Zero,
            (true, false) => Sign::NonNeg,
            (false, true) => Sign::NonPos,
            (false, false) => Sign::Unknown,
        }
    }

    pub fn classify_sign(&self, raw_e: &LinExpr) -> Sign {
        let fast = self.classify_sign_fast(raw_e);
        if matches!(fast, Sign::Zero | Sign::Pos | Sign::Neg) || self.ineqs.len() < 2 {
            return fast;
        }
        let e = raw_e.mask_zeros(self.zero_mask, self.k).normalize(self.k);
        let Some(ne) = e.neg(self.k) else {
            return fast;
        };
        let mut ge = matches!(fast, Sign::NonNeg);
        let mut le = matches!(fast, Sign::NonPos);
        if !ge && self.fm_unsat_with(ne, true) {
            ge = true;
        }
        if !le && self.fm_unsat_with(e, true) {
            le = true;
        }
        if ge && le {
            Sign::Zero
        } else if ge {
            if self.fm_unsat_with(ne, false) {
                Sign::Pos
            } else {
                Sign::NonNeg
            }
        } else if le {
            if self.fm_unsat_with(e, false) {
                Sign::Neg
            } else {
                Sign::NonPos
            }
        } else {
            Sign::Unknown
        }
    }

    fn fm_unsat_with(&self, extra: LinExpr, strict: bool) -> bool {
        let mut rows: Vec<(LinExpr, bool)> = Vec::with_capacity(self.ineqs.len() + self.k + 1);
        for i in 0..self.k {
            if (self.zero_mask >> i) & 1 == 0 {
                rows.push((LinExpr::unit(i), (self.pos_mask >> i) & 1 != 0));
            }
        }
        rows.extend(self.ineqs.iter().copied());
        rows.push((extra.mask_zeros(self.zero_mask, self.k), strict));
        is_feasible_fm(rows, self.k, self.zero_mask) == Feas::Unsat
    }

    pub fn is_feasible(&self) -> Feas {
        if (self.zero_mask & self.pos_mask) != 0 {
            return Feas::Unsat;
        }
        let mut rows: Vec<(LinExpr, bool)> = Vec::with_capacity(self.ineqs.len() + self.k);
        for i in 0..self.k {
            if (self.zero_mask >> i) & 1 == 0 {
                rows.push((LinExpr::unit(i), (self.pos_mask >> i) & 1 != 0));
            }
        }
        rows.extend(self.ineqs.iter().copied());
        is_feasible_fm(rows, self.k, self.zero_mask)
    }

    pub fn with_eq_zero(&self, raw_e: LinExpr) -> Option<Self> {
        let e = raw_e.mask_zeros(self.zero_mask, self.k).normalize(self.k);
        if e.is_zero(self.k) {
            return Some(self.clone());
        }
        let all_ge = e.c[..self.k].iter().all(|&v| v >= 0);
        let all_le = e.c[..self.k].iter().all(|&v| v <= 0);
        if all_ge || all_le {
            let mut next = self.clone();
            for (i, &v) in e.c.iter().enumerate().take(self.k) {
                if v != 0 {
                    if (next.pos_mask >> i) & 1 != 0 {
                        return None;
                    }
                    next.zero_mask |= 1 << i;
                }
            }
            let mut new_ineqs = SmallVec::new();
            for (u, st) in next.ineqs.iter().copied() {
                let u2 = u.mask_zeros(next.zero_mask, next.k).normalize(next.k);
                if u2.is_zero(next.k) {
                    if st {
                        return None;
                    }
                    continue;
                }
                new_ineqs.push((u2, st));
            }
            next.ineqs = new_ineqs;
            return (next.is_feasible() != Feas::Unsat).then_some(next);
        }
        let ne = e.neg(self.k)?;
        if matches!(self.classify_sign(&e), Sign::Pos | Sign::Neg) {
            return None;
        }
        let mut next = self.clone();
        if next.ineqs.len() + 2 <= MAX_INEQS {
            next.ineqs.push((e, false));
            next.ineqs.push((ne, false));
        }
        (next.is_feasible() != Feas::Unsat).then_some(next)
    }

    pub fn with_constraint(&self, raw_e: LinExpr, strict: bool) -> Option<Self> {
        let e = raw_e.mask_zeros(self.zero_mask, self.k).normalize(self.k);
        match self.classify_sign(&e) {
            Sign::Zero => return (!strict).then(|| self.clone()),
            Sign::Pos => return Some(self.clone()),
            Sign::NonNeg => {
                if !strict {
                    return Some(self.clone());
                }
            }
            Sign::Neg => return None,
            Sign::NonPos => {
                if strict {
                    return None;
                }
                return self.with_eq_zero(e);
            }
            Sign::Unknown => {}
        }
        let mut next = self.clone();
        if strict {
            let mut pos_idx = None;
            let mut multi = false;
            for (i, &v) in e.c.iter().enumerate().take(self.k) {
                if v > 0 {
                    if pos_idx.is_some() {
                        multi = true;
                        break;
                    }
                    pos_idx = Some(i);
                }
            }
            if !multi {
                if let Some(pi) = pos_idx {
                    next.pos_mask |= 1 << pi;
                    if e.c[..self.k]
                        .iter()
                        .enumerate()
                        .all(|(j, &v)| j == pi || v == 0)
                    {
                        return (next.is_feasible() != Feas::Unsat).then_some(next);
                    }
                }
            }
        }
        if next.ineqs.len() < MAX_INEQS {
            next.ineqs.push((e, strict));
        }
        (next.is_feasible() != Feas::Unsat).then_some(next)
    }

    pub fn exprs_equal(&self, a: &LinExpr, b: &LinExpr) -> bool {
        a.sub(b, self.k)
            .is_some_and(|d| matches!(self.classify_sign(&d), Sign::Zero))
    }

    pub fn states_equal_masked(&self, a: &[LinExpr], b: &[LinExpr], ignore_mask: u8) -> bool {
        (0..self.k).all(|i| ((ignore_mask >> i) & 1 != 0) || self.exprs_equal(&a[i], &b[i]))
    }
}

/// Exact homogeneous `i128` Fourier-Motzkin elimination over `R_{>=0}^k` (equivalent to `N^k`).
/// Returns `Feas::Unsat` ONLY when exact overflow-free arithmetic derives `0 > 0`.
fn is_feasible_fm(mut rows: Vec<(LinExpr, bool)>, k: usize, zero_mask: u8) -> Feas {
    for v in 0..k {
        if (zero_mask >> v) & 1 != 0 {
            continue;
        }
        let (mut pos, mut neg, mut next) = (Vec::new(), Vec::new(), Vec::new());
        for (r, st) in rows {
            if r.c[v] > 0 {
                pos.push((r, st));
            } else if r.c[v] < 0 {
                neg.push((r, st));
            } else if r.is_zero(k) {
                if st {
                    return Feas::Unsat;
                }
            } else {
                next.push((r, st));
            }
        }
        for &(rp, sp) in &pos {
            let ap = rp.c[v];
            for &(rn, sn) in &neg {
                let Some(an) = rn.c[v].checked_neg() else {
                    return Feas::Unknown;
                };
                let g = gcd_u128(ap as u128, an as u128) as i128;
                let (mp, mn) = (an / g, ap / g);
                let mut c = [0i128; MAX_CORE_VARS];
                for i in 0..k {
                    let (Some(t1), Some(t2)) = (rp.c[i].checked_mul(mp), rn.c[i].checked_mul(mn))
                    else {
                        return Feas::Unknown;
                    };
                    let Some(sum) = t1.checked_add(t2) else {
                        return Feas::Unknown;
                    };
                    c[i] = sum;
                }
                let comb = LinExpr { c }.normalize(k);
                let st = sp || sn;
                if comb.is_zero(k) {
                    if st {
                        return Feas::Unsat;
                    }
                    continue;
                }
                if !next.iter().any(|&(e, es)| e == comb && (es || !st)) {
                    if next.len() >= MAX_FM_ROWS {
                        return Feas::Unknown;
                    }
                    next.push((comb, st));
                }
            }
        }
        rows = next;
    }
    if rows.iter().any(|(r, st)| r.is_zero(k) && *st) {
        Feas::Unsat
    } else {
        Feas::Sat
    }
}

pub(super) struct PassOut {
    pub cone: Cone,
    pub core: SmallVec<[LinExpr; MAX_CORE_VARS]>,
    pub sinks: Vec<LinExpr>,
}

fn add_amt_to_targets(
    op: &CompactOp,
    amt: &LinExpr,
    k: usize,
    core_idx: &[Option<usize>],
    sink_idx: &[Option<usize>],
    core: &mut [LinExpr],
    sinks: &mut [LinExpr],
) -> Option<()> {
    for &t in op.target_slice() {
        if let Some(ct) = core_idx[t as usize] {
            core[ct] = core[ct].add(amt, k)?;
        } else if let Some(st) = sink_idx[t as usize] {
            sinks[st] = sinks[st].add(amt, k)?;
        }
    }
    Some(())
}

/// Symbolically execute `ops` for one pass from `(cone, core, sinks)`, branching on undecided guards/deltas.
#[allow(clippy::too_many_arguments)]
pub(super) fn step_symbolic_ops(
    ops: &[CompactOp],
    pc: usize,
    guard_start: usize,
    core_idx: &[Option<usize>],
    sink_idx: &[Option<usize>],
    cone: Cone,
    mut core: SmallVec<[LinExpr; MAX_CORE_VARS]>,
    mut sinks: Vec<LinExpr>,
    out: &mut Vec<PassOut>,
    max_leaves: usize,
) -> Option<()> {
    if out.len() >= max_leaves {
        return None;
    }
    let k = cone.k;
    for i in pc..ops.len() {
        let op = ops[i];
        let gs = if i == pc { guard_start } else { 0 };
        let mut op_dead = false;
        for (g_idx, &g) in op.guard_slice().iter().enumerate().skip(gs) {
            let ci = core_idx[g as usize]?;
            match cone.classify_sign(&core[ci]) {
                Sign::Zero => {
                    op_dead = true;
                    break;
                }
                Sign::Pos => {}
                Sign::NonNeg | Sign::Unknown => {
                    if cone.ineqs.len() >= MAX_INEQS {
                        return None;
                    }
                    if let Some(c0) = cone.with_eq_zero(core[ci]) {
                        step_symbolic_ops(
                            ops,
                            i + 1,
                            0,
                            core_idx,
                            sink_idx,
                            c0,
                            core.clone(),
                            sinks.clone(),
                            out,
                            max_leaves,
                        )?;
                    }
                    let Some(c1) = cone.with_constraint(core[ci], true) else {
                        return Some(());
                    };
                    return step_symbolic_ops(
                        ops,
                        i,
                        g_idx + 1,
                        core_idx,
                        sink_idx,
                        c1,
                        core,
                        sinks,
                        out,
                        max_leaves,
                    );
                }
                Sign::Neg | Sign::NonPos => return None,
            }
        }
        if op_dead {
            continue;
        }
        if !op.is_delta() {
            let s0 = core_idx[op.sources[0] as usize]?;
            let amt = core[s0];
            core[s0] = LinExpr::ZERO;
            add_amt_to_targets(&op, &amt, k, core_idx, sink_idx, &mut core, &mut sinks)?;
        } else {
            let s0 = core_idx[op.sources[0] as usize]?;
            let s1 = core_idx[op.sources[1] as usize]?;
            let diff = core[s1].sub(&core[s0], k)?;
            match cone.classify_sign(&diff) {
                Sign::Zero | Sign::Pos | Sign::NonNeg => {
                    let amt = core[s0];
                    core[s0] = LinExpr::ZERO;
                    core[s1] = diff;
                    add_amt_to_targets(&op, &amt, k, core_idx, sink_idx, &mut core, &mut sinks)?;
                }
                Sign::Neg | Sign::NonPos => {
                    let amt = core[s1];
                    core[s1] = LinExpr::ZERO;
                    core[s0] = diff.neg(k)?;
                    add_amt_to_targets(&op, &amt, k, core_idx, sink_idx, &mut core, &mut sinks)?;
                }
                Sign::Unknown => {
                    if cone.ineqs.len() >= MAX_INEQS {
                        return None;
                    }
                    if let Some(ca) = cone.with_constraint(diff, false) {
                        let (mut c_a, mut s_a) = (core.clone(), sinks.clone());
                        let amt = c_a[s0];
                        c_a[s0] = LinExpr::ZERO;
                        c_a[s1] = diff;
                        add_amt_to_targets(&op, &amt, k, core_idx, sink_idx, &mut c_a, &mut s_a)?;
                        step_symbolic_ops(
                            ops,
                            i + 1,
                            0,
                            core_idx,
                            sink_idx,
                            ca,
                            c_a,
                            s_a,
                            out,
                            max_leaves,
                        )?;
                    }
                    if let Some(cb) = cone.with_constraint(diff.neg(k)?, true) {
                        let amt = core[s1];
                        core[s1] = LinExpr::ZERO;
                        core[s0] = diff.neg(k)?;
                        add_amt_to_targets(
                            &op, &amt, k, core_idx, sink_idx, &mut core, &mut sinks,
                        )?;
                        return step_symbolic_ops(
                            ops,
                            i + 1,
                            0,
                            core_idx,
                            sink_idx,
                            cb,
                            core,
                            sinks,
                            out,
                            max_leaves,
                        );
                    }
                    return Some(());
                }
            }
        }
    }
    if out.len() >= max_leaves {
        return None;
    }
    out.push(PassOut { cone, core, sinks });
    Some(())
}

pub(super) fn split_core_and_sinks(
    ops: &[CompactOp],
    width: usize,
) -> (SmallVec<[usize; MAX_CORE_VARS]>, Vec<usize>, u8) {
    let mut is_src = vec![false; width];
    let mut is_guard = vec![false; width];
    let mut is_written = vec![false; width];
    for op in ops {
        for &v in op.src_slice() {
            is_src[v as usize] = true;
        }
        for &g in op.guard_slice() {
            is_guard[g as usize] = true;
        }
        for &t in op.target_slice() {
            is_written[t as usize] = true;
        }
    }
    let (mut core, mut sinks, mut never_src_mask) = (SmallVec::new(), Vec::new(), 0u8);
    for v in 0..width {
        if is_src[v] || is_guard[v] {
            if !is_src[v] && core.len() < MAX_CORE_VARS {
                never_src_mask |= 1 << core.len();
            }
            core.push(v);
        } else if is_written[v] {
            sinks.push(v);
        }
    }
    (core, sinks, never_src_mask)
}

pub(super) fn build_full_nat_matrix(
    width: usize,
    core_vars: &[usize],
    sink_vars: &[usize],
    core_out: &[LinExpr],
    sink_out: &[LinExpr],
) -> Option<NatMatrix> {
    let k = core_vars.len();
    let mut data = vec![Nat::ZERO; width * width];
    let mut is_core = vec![false; width];
    for &gv in core_vars {
        is_core[gv] = true;
    }
    for (ci, &gv) in core_vars.iter().enumerate() {
        for (cj, &cv) in core_vars.iter().enumerate().take(k) {
            let coef = core_out[ci].c[cj];
            if coef < 0 {
                return None;
            }
            if coef > 0 {
                data[gv * width + cv] = Nat::from_u128(coef as u128);
            }
        }
    }
    for (si, &sv) in sink_vars.iter().enumerate() {
        data[sv * width + sv] = Nat::ONE;
        for (cj, &cv) in core_vars.iter().enumerate().take(k) {
            let coef = sink_out[si].c[cj];
            if coef < 0 {
                return None;
            }
            if coef > 0 {
                data[sv * width + cv] = Nat::from_u128(coef as u128);
            }
        }
    }
    for v in 0..width {
        if !is_core[v] && !sink_vars.contains(&v) {
            data[v * width + v] = Nat::ONE;
        }
    }
    Some(NatMatrix::from_dense(width, width, data))
}
