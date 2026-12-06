use blind_bigint::{BitBudget, Nat};

use crate::d0::NatMatrix;
use crate::types::EvalError;

#[inline]
pub(crate) const fn gcd_u64(mut a: u64, mut b: u64) -> u64 {
    while b != 0 {
        (a, b) = (b, a % b);
    }
    a
}

/// Integer floor square root `floor(sqrt(n))` using Newton's method.
#[must_use]
pub fn nat_isqrt(n: &Nat) -> Nat {
    if n.is_zero() || n.is_one() {
        return n.clone();
    }
    let ub = BitBudget::unbounded();
    let mut x = Nat::from_u64(2)
        .pow_u64_budget(n.bit_len().div_ceil(2), &ub)
        .unwrap();
    loop {
        let nx = x.add_ref(&n.div_rem(&x).0).div_rem_u64(2).0;
        if nx >= x {
            return x;
        }
        x = nx;
    }
}

/// Exact integer `ceil(log_base(target))` for `base >= 2`.
#[must_use]
pub fn ceil_log_nat(base: &Nat, target: &Nat) -> Nat {
    if *target <= Nat::ONE {
        return Nat::ZERO;
    }
    if base >= target {
        return Nat::ONE;
    }
    let (mut lo, mut hi, ub) = (1u64, target.bit_len(), BitBudget::unbounded());
    while lo < hi {
        let m = (lo + hi) / 2;
        if base.pow_u64_budget(m, &ub).unwrap() >= *target {
            hi = m;
        } else {
            lo = m + 1;
        }
    }
    Nat::from_u64(lo)
}

#[inline]
pub(crate) fn dot_nat_cap(a: &[Nat], b: &[Nat], cap: Option<&Nat>) -> Nat {
    let mut acc = Nat::ZERO;
    for (x, y) in a.iter().zip(b) {
        if !x.is_zero() && !y.is_zero() {
            acc.add_assign_owned(&x.mul_ref(y));
            if let Some(c) = cap.filter(|&c| &acc >= c) {
                return c.clone();
            }
        }
    }
    acc
}

pub(crate) fn row_mul_mat(row: &[Nat], mat: &NatMatrix) -> Vec<Nat> {
    let mut out = vec![Nat::ZERO; mat.cols];
    for (k, rk) in row.iter().enumerate() {
        if !rk.is_zero() {
            for (c, out_c) in out.iter_mut().enumerate() {
                let mkc = mat.get(k, c);
                if !mkc.is_zero() {
                    out_c.add_assign_owned(&rk.mul_ref(mkc));
                }
            }
        }
    }
    out
}

/// Positive rank-1 DAG scalar recurrence clock: `A = Q + v * l` with `Q` acyclic.
#[inline]
#[must_use]
pub fn ceil_div_nat(a: &Nat, b: &Nat) -> Nat {
    if a.is_zero() {
        Nat::ZERO
    } else {
        a.sub_u64_checked(1).unwrap().div_rem(b).0.add_u64(1)
    }
}

pub(crate) fn bisect_crossing(limit: Option<&Nat>, eval_ge: impl Fn(&Nat) -> bool) -> Option<Nat> {
    if limit.is_some_and(Nat::is_zero) {
        return None;
    }
    let mut hi = Nat::ONE;
    while limit.is_none_or(|l| &hi < l) && !eval_ge(&hi) {
        hi = hi.mul_ref(&Nat::from_u64(2));
    }
    hi = limit.map_or(hi.clone(), |l| hi.min_ref(l).clone());
    if !eval_ge(&hi) {
        return None;
    }
    let mut lo = Nat::ONE;
    while lo < hi {
        let mid = lo.add_ref(&hi).div_rem_u64(2).0;
        if eval_ge(&mid) {
            hi = mid;
        } else {
            lo = mid.add_u64(1);
        }
    }
    Some(lo)
}

#[derive(Clone, Debug)]
pub struct PositiveFirClock {
    pub indices: Vec<usize>,
    dense: Vec<Vec<Nat>>,
    observer: Vec<Nat>,
    pub alpha: Vec<Nat>,
    pub offset: usize,
}

impl PositiveFirClock {
    #[must_use]
    pub fn recognize(mat: &NatMatrix, observer_row: &[Nat], min_order: usize) -> Option<Self> {
        let n = mat.rows;
        if n == 0 || n != mat.cols || observer_row.len() != n {
            return None;
        }
        let (mut in_anc, mut pending) = (vec![false; n], Vec::new());
        for (j, ov) in observer_row.iter().enumerate() {
            if !ov.is_zero() {
                in_anc[j] = true;
                pending.push(j);
            }
        }
        if pending.is_empty() {
            return None;
        }
        while let Some(i) = pending.pop() {
            for (j, seen) in in_anc.iter_mut().enumerate().take(n) {
                if !mat.get(i, j).is_zero() && !core::mem::replace(seen, true) {
                    pending.push(j);
                }
            }
        }
        let indices: Vec<usize> = (0..n).filter(|&i| in_anc[i]).collect();
        let k = indices.len();
        let dense: Vec<Vec<Nat>> = indices
            .iter()
            .map(|&r| indices.iter().map(|&c| mat.get(r, c).clone()).collect())
            .collect();
        let observer: Vec<Nat> = indices.iter().map(|&c| observer_row[c].clone()).collect();
        'flow: for flow in 0..k {
            let nz: Vec<usize> = (0..k).filter(|&j| !dense[flow][j].is_zero()).collect();
            if nz.is_empty() {
                continue;
            }
            let v: Vec<Nat> = dense
                .iter()
                .map(|r| {
                    nz.iter()
                        .map(|&j| r[j].div_rem(&dense[flow][j]).0)
                        .min()
                        .unwrap()
                })
                .collect();
            let (mut q, mut deg) = (vec![vec![Nat::ZERO; k]; k], vec![0usize; k]);
            for i in 0..k {
                for j in 0..k {
                    let Some(d) = dense[i][j].sub_checked(&v[i].mul_ref(&dense[flow][j])) else {
                        continue 'flow;
                    };
                    deg[i] += usize::from(!d.is_zero());
                    q[i][j] = d;
                }
            }
            let mut order = 0usize;
            while let Some(j) = (0..k).find(|&j| deg[j] == 0) {
                (deg[j], order) = (usize::MAX, order + 1);
                for i in 0..k {
                    if !q[i][j].is_zero() {
                        deg[i] -= 1;
                    }
                }
            }
            if order != k {
                continue;
            }
            let (mut r, mut alpha) = (dense[flow].clone(), Vec::with_capacity(k));
            for _ in 0..k {
                alpha.push(dot_nat_cap(&r, &v, None));
                let mut nr = vec![Nat::ZERO; k];
                for (ri, qi) in r.iter().zip(&q) {
                    if !ri.is_zero() {
                        for (dst, qij) in nr.iter_mut().zip(qi).filter(|(_, q)| !q.is_zero()) {
                            dst.add_assign_owned(&ri.mul_ref(qij));
                        }
                    }
                }
                r = nr;
            }
            while alpha.last().is_some_and(Nat::is_zero) {
                alpha.pop();
            }
            if alpha.len() >= min_order {
                return Some(Self {
                    indices,
                    dense,
                    observer,
                    offset: k - alpha.len(),
                    alpha,
                });
            }
        }
        None
    }

    fn seeds(&self, values: &[Nat], cap: &Nat) -> (Vec<Nat>, Vec<Nat>) {
        let mut x: Vec<Nat> = self
            .indices
            .iter()
            .map(|&i| values[i].min_ref(cap).clone())
            .collect();
        let mut out = Vec::with_capacity(self.indices.len());
        for _ in 0..self.indices.len() {
            out.push(dot_nat_cap(&self.observer, &x, Some(cap)));
            x = self
                .dense
                .iter()
                .map(|row| dot_nat_cap(row, &x, Some(cap)))
                .collect();
        }
        (out[..self.offset].to_vec(), out[self.offset..].to_vec())
    }

    fn sum_after_offset(&self, seeds: &[Nat], rem: &Nat, cap: &Nat) -> Nat {
        let h = self.alpha.len();
        let red: Vec<(usize, Nat)> = self
            .alpha
            .iter()
            .rev()
            .enumerate()
            .filter(|(_, c)| !c.is_zero())
            .map(|(i, c)| (i, c.min_ref(cap).clone()))
            .collect();
        let (mut p, mut s, mut q, mut t) = (
            vec![Nat::ZERO; h],
            vec![Nat::ZERO; h],
            vec![Nat::ZERO; h],
            vec![Nat::ZERO; h],
        );
        (p[0], t[0]) = (Nat::ONE.min_ref(cap).clone(), Nat::ONE.min_ref(cap).clone());
        if h == 1 {
            q[0] = self.alpha[0].min_ref(cap).clone();
        } else {
            q[1] = t[0].clone();
        }
        let (bytes, bits) = (rem.to_le_bytes(), rem.bit_len());
        for bi in 0..bits {
            if ((bytes[(bi / 8) as usize] >> (bi % 8)) & 1) == 1 {
                (p, s) = (
                    fir_mul(&p, &q, &red, cap, h),
                    fir_add(&s, &fir_mul(&p, &t, &red, cap, h), cap),
                );
            }
            if bi + 1 < bits {
                (q, t) = (
                    fir_mul(&q, &q, &red, cap, h),
                    fir_add(&t, &fir_mul(&q, &t, &red, cap, h), cap),
                );
            }
        }
        dot_nat_cap(&s, seeds, Some(cap))
    }

    /// Exact cumulative debit `min(cap, sum_{t=0}^{count-1} y_t)` in `O(h^2 log count)`.
    #[must_use]
    pub fn debit(&self, values: &[Nat], count: &Nat, cap: &Nat) -> Nat {
        if count.is_zero() || cap.is_zero() {
            return Nat::ZERO;
        }
        let (prefix, seeds) = self.seeds(values, cap);
        let mut total = Nat::ZERO;
        for x in prefix.iter().take(count.to_usize().unwrap_or(prefix.len())) {
            total = total.add_ref(x).min_ref(cap).clone();
            if &total == cap {
                return cap.clone();
            }
        }
        if let Some(rem) = count
            .sub_u64_checked(prefix.len() as u64)
            .filter(|r| !r.is_zero())
        {
            total = total
                .add_ref(&self.sum_after_offset(&seeds, &rem, cap))
                .min_ref(cap)
                .clone();
        }
        total
    }

    /// Smallest `k >= 1` (`<= limit` if given) with `sum_{t=0}^{k-1} y_t >= fuel`, else `None`.
    #[must_use]
    pub fn first_crossing(&self, values: &[Nat], fuel: &Nat, limit: Option<&Nat>) -> Option<Nat> {
        if fuel.is_zero() || limit.is_some_and(Nat::is_zero) {
            return None;
        }
        let (_, seeds) = self.seeds(values, fuel);
        let h = Nat::from_u64(self.offset as u64);
        if &self.debit(values, &h, fuel) >= fuel {
            let k = bisect_crossing(Some(&h), |m| &self.debit(values, m, fuel) >= fuel)?;
            return limit.is_none_or(|l| &k <= l).then_some(k);
        }
        if seeds.iter().all(Nat::is_zero) {
            return None;
        }
        bisect_crossing(limit, |m| &self.debit(values, m, fuel) >= fuel)
    }
}

fn fir_add(a: &[Nat], b: &[Nat], cap: &Nat) -> Vec<Nat> {
    a.iter()
        .zip(b)
        .map(|(x, y)| x.add_ref(y).min_ref(cap).clone())
        .collect()
}

fn fir_mul(a: &[Nat], b: &[Nat], red: &[(usize, Nat)], cap: &Nat, h: usize) -> Vec<Nat> {
    let mut out = vec![Nat::ZERO; 2 * h - 1];
    for (i, x) in a.iter().enumerate().filter(|(_, x)| !x.is_zero()) {
        for (j, y) in b.iter().enumerate().filter(|(_, y)| !y.is_zero()) {
            out[i + j] = out[i + j].add_ref(&x.mul_ref(y)).min_ref(cap).clone();
        }
    }
    for i in (h..(2 * h - 1)).rev() {
        if !out[i].is_zero() {
            let x = out[i].clone();
            for &(j, ref y) in red {
                out[i - h + j] = out[i - h + j].add_ref(&x.mul_ref(y)).min_ref(cap).clone();
            }
        }
    }
    out.truncate(h);
    out
}

/// Functional unit-weight D0 graph for O(n) cycle crossing and debit queries.
#[derive(Clone, Debug)]
pub struct FunctionalCrossing {
    row_functional: bool,
    following: Vec<Option<usize>>,
    depth: Vec<usize>,
    phase: Vec<usize>,
    owner: Vec<Option<usize>>,
    cycles: Vec<Vec<usize>>,
    order: Vec<usize>,
    height: usize,
}

impl FunctionalCrossing {
    #[must_use]
    pub fn from_matrix(mat: &NatMatrix) -> Option<Self> {
        let n = mat.rows;
        if n == 0 || n != mat.cols {
            return None;
        }
        'mode: for row_mode in [true, false] {
            let mut following = Vec::with_capacity(n);
            for a in 0..n {
                let mut found = None;
                for b in 0..n {
                    let v = if row_mode {
                        mat.get(a, b)
                    } else {
                        mat.get(b, a)
                    };
                    if !v.is_zero() {
                        if !v.is_one() || found.is_some() {
                            continue 'mode;
                        }
                        found = Some(b);
                    }
                }
                following.push(found);
            }
            let (mut depth, mut phase, mut owner, mut cycles, mut order) = (
                vec![usize::MAX; n],
                vec![0; n],
                vec![None; n],
                Vec::new(),
                Vec::new(),
            );
            for start in 0..n {
                if depth[start] != usize::MAX {
                    continue;
                }
                let (mut path, mut cur_opt) = (Vec::new(), Some(start));
                while let Some(cur) = cur_opt.filter(|&c| depth[c] == usize::MAX) {
                    if let Some(pivot) = path.iter().position(|&v| v == cur) {
                        let cyc = path.split_off(pivot);
                        for (pos, &v) in cyc.iter().enumerate() {
                            (depth[v], phase[v], owner[v]) = (0, pos, Some(cycles.len()));
                        }
                        cycles.push(cyc);
                        break;
                    }
                    path.push(cur);
                    cur_opt = following[cur];
                }
                for &v in path.iter().rev() {
                    (depth[v], phase[v], owner[v]) = following[v]
                        .map_or((1, 0, None), |nxt| (depth[nxt] + 1, phase[nxt], owner[nxt]));
                    order.push(v);
                }
            }
            let height = depth
                .iter()
                .copied()
                .filter(|&d| d != usize::MAX)
                .max()
                .unwrap_or(0);
            return Some(Self {
                row_functional: row_mode,
                following,
                depth,
                phase,
                owner,
                cycles,
                order,
                height,
            });
        }
        None
    }

    fn cum_debit(&self, b_row: &[Nat], u_vals: &[Nat], count: &Nat) -> Nat {
        let (sv, w) = if self.row_functional {
            (u_vals, b_row)
        } else {
            (b_row, u_vals)
        };
        let prefixes: Vec<Vec<Nat>> = self
            .cycles
            .iter()
            .map(|c| {
                let mut p = vec![Nat::ZERO];
                for &v in c {
                    p.push(p.last().unwrap().add_ref(&sv[v]));
                }
                p
            })
            .collect();
        let mut tails = vec![Nat::ZERO; sv.len()];
        for &v in &self.order {
            tails[v] =
                self.following[v].map_or_else(|| sv[v].clone(), |nxt| sv[v].add_ref(&tails[nxt]));
        }
        let mut total = Nat::ZERO;
        for (i, wi) in w.iter().enumerate().filter(|(_, wi)| !wi.is_zero()) {
            let d = self.depth[i];
            let s = if *count < Nat::from_u64(d as u64) {
                let mut e = Some(i);
                for _ in 0..count.to_usize().unwrap() {
                    e = e.and_then(|v| self.following[v]);
                }
                e.map_or_else(
                    || tails[i].clone(),
                    |v| tails[i].sub_checked(&tails[v]).unwrap(),
                )
            } else if let Some(cid) = self.owner[i] {
                let (pref, len) = (&prefixes[cid], prefixes[cid].len() - 1);
                let (whole, tail) = count
                    .sub_u64_checked(d as u64)
                    .unwrap()
                    .div_rem_u64(len as u64);
                let (st, en) = (self.phase[i], self.phase[i] + tail as usize);
                let extra = if en <= len {
                    pref[en].sub_checked(&pref[st]).unwrap()
                } else {
                    pref[len]
                        .sub_checked(&pref[st])
                        .unwrap()
                        .add_ref(&pref[en - len])
                };
                tails[i].add_ref(&whole.mul_ref(&pref[len])).add_ref(&extra)
            } else {
                tails[i].clone()
            };
            total.add_assign_owned(&wi.mul_ref(&s));
        }
        total
    }

    fn first_crossing(
        &self,
        b_row: &[Nat],
        u_vals: &[Nat],
        fuel: &Nat,
        limit: Option<&Nat>,
    ) -> Option<Nat> {
        if fuel.is_zero() || limit.is_some_and(Nat::is_zero) {
            return None;
        }
        let (sv, w) = if self.row_functional {
            (u_vals, b_row)
        } else {
            (b_row, u_vals)
        };
        let h_nat = Nat::from_u64(self.height as u64);
        if &self.cum_debit(b_row, u_vals, &h_nat) >= fuel {
            let k = bisect_crossing(Some(&h_nat), |m| &self.cum_debit(b_row, u_vals, m) >= fuel)?;
            return limit.is_none_or(|l| &k <= l).then_some(k);
        }
        let grows = w.iter().enumerate().any(|(j, wt)| {
            !wt.is_zero()
                && self.owner[j]
                    .is_some_and(|cid| self.cycles[cid].iter().any(|&v| !sv[v].is_zero()))
        });
        if !grows {
            return None;
        }
        bisect_crossing(limit, |m| &self.cum_debit(b_row, u_vals, m) >= fuel)
    }
}

#[derive(Clone, Debug)]
enum ShortcutKind {
    Geometric {
        d0: Nat,
        q: Nat,
    },
    Nilpotent {
        coeffs: Vec<Nat>,
    },
    Functional {
        graph: FunctionalCrossing,
        b_live: Vec<Nat>,
        u_live: Vec<Nat>,
    },
    PositiveFir {
        clock: PositiveFirClock,
        u_live: Vec<Nat>,
    },
}

impl ShortcutKind {
    fn recognize(
        m_live: &NatMatrix,
        b_live: &[Nat],
        u_live: &[Nat],
        func_opt: Option<&FunctionalCrossing>,
        min_fir: usize,
    ) -> Option<Self> {
        let Some((idx, b0)) = b_live.iter().enumerate().find(|(_, v)| !v.is_zero()) else {
            return Some(Self::Geometric {
                d0: Nat::ZERO,
                q: Nat::ZERO,
            });
        };
        let b1 = row_mul_mat(b_live, m_live);
        let (q, r) = b1[idx].div_rem(b0);
        if r.is_zero() && b_live.iter().zip(&b1).all(|(x, y)| q.mul_ref(x) == *y) {
            return Some(Self::Geometric {
                d0: dot_nat_cap(b_live, u_live, None),
                q,
            });
        }
        if let Some(coeffs) = detect_nilpotent(m_live, b_live, u_live) {
            return Some(Self::Nilpotent { coeffs });
        }
        if let Some(fg) = func_opt {
            return Some(Self::Functional {
                graph: fg.clone(),
                b_live: b_live.to_vec(),
                u_live: u_live.to_vec(),
            });
        }
        PositiveFirClock::recognize(m_live, b_live, min_fir).map(|clock| Self::PositiveFir {
            clock,
            u_live: u_live.to_vec(),
        })
    }

    fn first_crossing(&self, fuel: &Nat, limit: Option<&Nat>) -> Option<Nat> {
        if fuel.is_zero() || limit.is_some_and(Nat::is_zero) {
            return None;
        }
        match self {
            Self::Geometric { d0, .. } if d0.is_zero() => None,
            Self::Geometric { d0, q } if q.is_zero() => {
                (d0 >= fuel && limit.is_none_or(|l| l >= &Nat::ONE)).then_some(Nat::ONE)
            }
            Self::Geometric { d0, q } if q.is_one() => {
                let k = ceil_div_nat(fuel, d0);
                limit.is_none_or(|l| &k <= l).then_some(k)
            }
            Self::Geometric { d0, q } => {
                let qm1 = q.sub_u64_checked(1).unwrap();
                let k = ceil_log_nat(q, &Nat::ONE.add_ref(&ceil_div_nat(&fuel.mul_ref(&qm1), d0)));
                limit.is_none_or(|l| &k <= l).then_some(k)
            }
            Self::Nilpotent { coeffs } if !coeffs.is_empty() => {
                let ub = BitBudget::unbounded();
                bisect_crossing(limit, |k| {
                    eval_nilpotent_budget(coeffs, k, fuel, &ub).unwrap() >= *fuel
                })
            }
            Self::Nilpotent { .. } => None,
            Self::Functional {
                graph,
                b_live,
                u_live,
            } => graph.first_crossing(b_live, u_live, fuel, limit),
            Self::PositiveFir { clock, u_live } => clock.first_crossing(u_live, fuel, limit),
        }
    }

    fn cum_debit(&self, count: &Nat, cap: &Nat, budget: &BitBudget) -> Result<Nat, EvalError> {
        if count.is_zero() || cap.is_zero() {
            return Ok(Nat::ZERO);
        }
        match self {
            Self::Geometric { d0, .. } if d0.is_zero() => Ok(Nat::ZERO),
            Self::Geometric { d0, q } if q.is_zero() || count.is_one() => {
                Ok(d0.min_ref(cap).clone())
            }
            Self::Geometric { d0, q } if q.is_one() => {
                Ok(d0.checked_mul_budget(count, budget)?.min_ref(cap).clone())
            }
            Self::Geometric { d0, q } => {
                let qm1 = q.sub_u64_checked(1).unwrap();
                if count >= &ceil_log_nat(q, &ceil_div_nat(cap, d0).mul_ref(&qm1).add_u64(1)) {
                    return Ok(cap.clone());
                }
                let qk_b = BitBudget {
                    max_value_bits: budget
                        .max_value_bits
                        .map(|b| b.max(cap.bit_len()).saturating_add(q.bit_len() + 2)),
                    ..*budget
                };
                let qk = q.pow_nat_budget(count, &qk_b)?;
                let out = d0
                    .mul_ref(&qk.sub_u64_checked(1).unwrap())
                    .div_rem(&qm1)
                    .0
                    .min_ref(cap)
                    .clone();
                budget.check_value_bits(out.bit_len())?;
                Ok(out)
            }
            Self::Nilpotent { coeffs } => eval_nilpotent_budget(coeffs, count, cap, budget),
            Self::Functional {
                graph,
                b_live,
                u_live,
            } => Ok(graph.cum_debit(b_live, u_live, count).min_ref(cap).clone()),
            Self::PositiveFir { clock, u_live } => Ok(clock.debit(u_live, count, cap)),
        }
    }
}

fn eval_nilpotent_budget(
    coeffs: &[Nat],
    count: &Nat,
    cap: &Nat,
    bgt: &BitBudget,
) -> Result<Nat, EvalError> {
    let (mut total, mut binom) = (Nat::ZERO, Nat::ONE);
    for (j, c) in coeffs.iter().enumerate() {
        if *count < Nat::from_u64((j + 1) as u64) {
            break;
        }
        binom = binom
            .checked_mul_budget(&count.sub_u64_checked(j as u64).unwrap(), bgt)?
            .div_rem_u64((j + 1) as u64)
            .0;
        if !c.is_zero() {
            total.add_assign_owned(&c.checked_mul_budget(&binom, bgt)?);
            if &total >= cap {
                return Ok(cap.clone());
            }
        }
    }
    Ok(total)
}

fn detect_nilpotent(m_live: &NatMatrix, b_live: &[Nat], u_live: &[Nat]) -> Option<Vec<Nat>> {
    let (n, max_terms) = (m_live.rows, (4 * m_live.rows).max(128));
    let mut terms = b_live.iter().filter(|v| !v.is_zero()).count();
    let (mut coeffs, mut cursor) = (vec![dot_nat_cap(b_live, u_live, None)], b_live.to_vec());
    for _ in 0..n {
        let adv = row_mul_mat(&cursor, m_live);
        let (mut next, mut nz) = (Vec::with_capacity(n), 0usize);
        for (a, c) in adv.iter().zip(&cursor) {
            let d = a.sub_checked(c)?;
            nz += usize::from(!d.is_zero());
            next.push(d);
        }
        if nz == 0 {
            while coeffs.last().is_some_and(Nat::is_zero) {
                coeffs.pop();
            }
            return Some(coeffs);
        }
        terms += nz;
        if terms > max_terms {
            return None;
        }
        coeffs.push(dot_nat_cap(&next, u_live, None));
        cursor = next;
    }
    None
}

/// Result of attempting an algebraic/functional crossing shortcut in `try_eval_reservoir_semigroup`.
pub enum ReservoirShortcutOutcome {
    Stopped {
        next_u: Vec<Nat>,
        next_debits: Vec<Nat>,
        steps: Nat,
    },
    Jumped {
        next_u: Vec<Nat>,
        debits: Vec<Nat>,
        steps: Nat,
    },
}

/// Attempt algebraic (`b*M = q*b`, nilpotent/Newton), functional-graph, or `PositiveFIR`
/// crossing shortcuts on `(m_mat, debit_rows, u_state)`, lifting `width <= 16` when applicable.
#[allow(clippy::too_many_arguments)]
pub fn try_shortcut_reservoir_step(
    m_mat: &NatMatrix,
    debit_rows: &[Vec<Nat>],
    u_state: &[Nat],
    avail: &[Nat],
    max_deb_stop: &[Nat],
    rem: &Nat,
    sv_hit: Option<&Nat>,
    budget: &BitBudget,
) -> Result<Option<ReservoirShortcutOutcome>, EvalError> {
    let width = m_mat.rows;
    let mut live: Vec<bool> = u_state.iter().map(|v| !v.is_zero()).collect();
    while (0..width).any(|c| {
        live[c]
            && (0..width).any(|r| {
                !live[r] && !m_mat.get(r, c).is_zero() && {
                    live[r] = true;
                    true
                }
            })
    }) {}
    let live_idx: Vec<usize> = (0..width).filter(|&i| live[i]).collect();
    if live_idx.is_empty() {
        return Ok(None);
    }
    let m_live = m_mat.submatrix(&live_idx);
    let u_live: Vec<Nat> = live_idx.iter().map(|&i| u_state[i].clone()).collect();
    let (func_opt, min_fir) = (
        FunctionalCrossing::from_matrix(&m_live),
        if width > 16 { 1 } else { 4 },
    );
    let mut shortcuts = Vec::with_capacity(debit_rows.len());
    for row in debit_rows {
        let b_live: Vec<Nat> = live_idx.iter().map(|&i| row[i].clone()).collect();
        let Some(sc) =
            ShortcutKind::recognize(&m_live, &b_live, &u_live, func_opt.as_ref(), min_fir)
        else {
            return Ok(None);
        };
        shortcuts.push(sc);
    }
    let (mut debits, mut k_safe, rem_lim) = (
        Vec::with_capacity(shortcuts.len()),
        rem.clone(),
        rem.add_u64(1),
    );
    if let Some(t) = sv_hit {
        for (r, sc) in shortcuts.iter().enumerate() {
            let d = sc.cum_debit(t, &max_deb_stop[r].add_u64(1), budget)?;
            if d > max_deb_stop[r] {
                break;
            }
            debits.push(d);
        }
        if debits.len() == shortcuts.len() {
            return Ok(Some(ReservoirShortcutOutcome::Stopped {
                next_u: m_mat.apply_power(u_state, t, budget)?,
                next_debits: debits,
                steps: t.clone(),
            }));
        }
        debits.clear();
    }
    for (r, sc) in shortcuts.iter().enumerate() {
        if let Some(kc) = sc.first_crossing(&avail[r].add_u64(1), Some(&rem_lim)) {
            k_safe = k_safe.min(kc.sub_u64_checked(1).unwrap());
        }
    }
    for (r, sc) in shortcuts.iter().enumerate() {
        debits.push(sc.cum_debit(&k_safe, &avail[r].add_u64(1), budget)?);
    }
    let next_u = if k_safe.is_zero() {
        u_state.to_vec()
    } else {
        m_mat.apply_power(u_state, &k_safe, budget)?
    };
    Ok(Some(ReservoirShortcutOutcome::Jumped {
        next_u,
        debits,
        steps: k_safe,
    }))
}

pub(crate) fn step_md(
    m: &NatMatrix,
    d: &[Vec<Nat>],
    s: &[Nat],
    cap: Option<&Nat>,
) -> (Vec<Nat>, Vec<Nat>) {
    let w = m.rows;
    (
        (0..w)
            .map(|r| dot_nat_cap(&m.data[r * w..(r + 1) * w], s, cap))
            .collect(),
        d.iter().map(|r| dot_nat_cap(r, s, cap)).collect(),
    )
}

pub(crate) fn add_deb_mul(
    dst: &mut [Vec<Nat>],
    sr: &[Vec<Nat>],
    m: &NatMatrix,
    cap: Option<&Nat>,
    bgt: &BitBudget,
) -> Result<(), EvalError> {
    for (row, r) in dst.iter_mut().zip(sr) {
        for (a, b) in row.iter_mut().zip(row_mul_mat(r, m)) {
            a.add_assign_owned(&b);
            *a = cap.map_or_else(|| a.clone(), |c| a.min_ref(c).clone());
            bgt.check_value_bits(a.bit_len())?;
        }
    }
    Ok(())
}

pub(crate) fn sq_md(
    m: &NatMatrix,
    d: &[Vec<Nat>],
    cap: Option<&Nat>,
    bgt: &BitBudget,
) -> Result<(NatMatrix, Vec<Vec<Nat>>), EvalError> {
    let mut nd = d.to_vec();
    add_deb_mul(&mut nd, d, m, cap, bgt)?;
    let mut nm = m.mul_mat(m, bgt)?;
    if let Some(c) = cap {
        nm.data.iter_mut().for_each(|v| *v = v.min_ref(c).clone());
    }
    Ok((nm, nd))
}

pub(crate) fn pow_reservoir_step(
    mut pm: NatMatrix,
    mut pd: Vec<Vec<Nat>>,
    s: &[Nat],
    k: &Nat,
    cap: Option<&Nat>,
    bgt: &BitBudget,
) -> Result<(Vec<Nat>, Vec<Nat>), EvalError> {
    let (bytes, bits) = (k.to_le_bytes(), k.bit_len());
    let (mut cd, mut cu) = (vec![Nat::ZERO; pd.len()], s.to_vec());
    for bi in 0..bits {
        if ((bytes[(bi / 8) as usize] >> (bi % 8)) & 1) == 1 {
            let (nu, ex) = step_md(&pm, &pd, &cu, cap);
            for (a, b) in cd.iter_mut().zip(&ex) {
                a.add_assign_owned(b);
                *a = cap.map_or_else(|| a.clone(), |c| a.min_ref(c).clone());
                bgt.check_value_bits(a.bit_len())?;
            }
            cu = nu;
            crate::literal::check_state_budget(&cu, bgt)?;
        }
        if bi + 1 < bits {
            (pm, pd) = sq_md(&pm, &pd, cap, bgt)?;
        }
    }
    Ok((cu, cd))
}
