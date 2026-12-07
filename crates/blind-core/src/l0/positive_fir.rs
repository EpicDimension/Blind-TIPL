#[path = "positive_fir_fast.rs"]
mod fast;

use std::sync::Arc;

use blind_bigint::{BitBudget, Nat};

use crate::d0::NatMatrix;
use crate::l0::algebraic_ring::{positive_deg2_first_sum_ge, positive_deg2_sum_capped};
use crate::types::EvalError;

pub use fast::FunctionalCrossing;
pub(crate) use fast::{add_deb_mul, pow_reservoir_step, sq_md, step_md, SatScalar};
use fast::{
    apply_power_sparse_fast, build_precomp_ladder, dot_s_cap, finish_single_fir, fir_add_s,
    fir_mul_s, lookup_cached_fir, next_qt_lvl, store_cached_fir, FirCacheKey,
};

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
    for (k, rk) in row.iter().enumerate().filter(|(_, rk)| !rk.is_zero()) {
        let off = k * mat.cols;
        for (c, out_c) in out.iter_mut().enumerate() {
            let mkc = &mat.data[off + c];
            if !mkc.is_zero() {
                out_c.add_assign_owned(&rk.mul_ref(mkc));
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
    sparse: Vec<Vec<(usize, Nat)>>,
    observer_nz: Vec<(usize, Nat)>,
    pub alpha: Vec<Nat>,
    pub offset: usize,
    red_nz: Vec<(usize, Nat)>,
    ladder_u64: Vec<(Vec<u64>, Vec<u64>)>,
}

impl PositiveFirClock {
    /// Number of precompiled companion power-ladder levels cached in this clock.
    #[must_use]
    pub fn precompiled_levels(&self) -> usize {
        self.ladder_u64.len()
    }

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
            let off = i * n;
            for (j, seen) in in_anc.iter_mut().enumerate().take(n) {
                if !mat.data[off + j].is_zero() && !core::mem::replace(seen, true) {
                    pending.push(j);
                }
            }
        }
        let indices: Vec<usize> = (0..n).filter(|&i| in_anc[i]).collect();
        let k = indices.len();
        let dense: Vec<Vec<Nat>> = indices
            .iter()
            .map(|&r| {
                indices
                    .iter()
                    .map(|&c| mat.data[r * n + c].clone())
                    .collect()
            })
            .collect();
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
                for (ri, qi) in r.iter().zip(&q).filter(|(ri, _)| !ri.is_zero()) {
                    for (dst, qij) in nr.iter_mut().zip(qi).filter(|(_, q)| !q.is_zero()) {
                        dst.add_assign_owned(&ri.mul_ref(qij));
                    }
                }
                r = nr;
            }
            while alpha.last().is_some_and(Nat::is_zero) {
                alpha.pop();
            }
            if alpha.len() >= min_order {
                let sparse = dense
                    .iter()
                    .map(|row| {
                        row.iter()
                            .enumerate()
                            .filter(|(_, x)| !x.is_zero())
                            .map(|(c, x)| (c, x.clone()))
                            .collect()
                    })
                    .collect();
                let observer_nz = indices
                    .iter()
                    .enumerate()
                    .filter(|&(_, &c)| !observer_row[c].is_zero())
                    .map(|(lc, &c)| (lc, observer_row[c].clone()))
                    .collect();
                let red_nz = alpha
                    .iter()
                    .rev()
                    .enumerate()
                    .filter(|(_, c)| !c.is_zero())
                    .map(|(i, c)| (i, c.clone()))
                    .collect();
                let ladder_u64 = build_precomp_ladder(&alpha);
                return Some(Self {
                    indices,
                    sparse,
                    observer_nz,
                    offset: k - alpha.len(),
                    alpha,
                    red_nz,
                    ladder_u64,
                });
            }
        }
        None
    }

    fn seeds_gen<T: SatScalar>(&self, values: &[Nat], cap: &T) -> (Vec<T>, Vec<T>) {
        let k = self.indices.len();
        let mut x: Vec<T> = self
            .indices
            .iter()
            .map(|&i| T::from_nat_cap(&values[i], cap))
            .collect();
        let (mut nx, mut out) = (vec![T::ZERO; k], Vec::with_capacity(k));
        for _ in 0..k {
            let mut obs = T::ZERO;
            for &(c, ref w) in &self.observer_nz {
                if x[c] != T::ZERO {
                    obs = obs.add_cap(&T::from_nat_cap(w, cap).mul_cap(&x[c], cap), cap);
                }
            }
            out.push(obs);
            for (dst, srow) in nx.iter_mut().zip(&self.sparse) {
                let mut acc = T::ZERO;
                for &(c, ref w) in srow {
                    if x[c] != T::ZERO {
                        acc = acc.add_cap(&T::from_nat_cap(w, cap).mul_cap(&x[c], cap), cap);
                    }
                }
                *dst = acc;
            }
            core::mem::swap(&mut x, &mut nx);
        }
        let seeds = out.split_off(self.offset);
        (out, seeds)
    }

    fn lvl_s<T: SatScalar>(&self, idx: usize, cap: &T) -> (Vec<T>, Vec<T>) {
        let (ref ql, ref tl) = self.ladder_u64[idx];
        (
            ql.iter().map(|&v| T::from_u64_cap(v, cap)).collect(),
            tl.iter().map(|&v| T::from_u64_cap(v, cap)).collect(),
        )
    }

    fn init_qt<T: SatScalar>(&self, cap: &T) -> (Vec<T>, Vec<T>) {
        let (h, one) = (self.alpha.len(), T::from_u64_cap(1, cap));
        let (mut q, mut t) = (vec![T::ZERO; h], vec![T::ZERO; h]);
        t[0] = one.clone();
        if h == 1 {
            q[0] = T::from_nat_cap(&self.alpha[0], cap);
        } else {
            q[1] = one;
        }
        (q, t)
    }

    fn red_s<T: SatScalar>(&self, cap: &T) -> Vec<(usize, T)> {
        self.red_nz
            .iter()
            .map(|(i, c)| (*i, T::from_nat_cap(c, cap)))
            .collect()
    }

    fn debit_gen<T: SatScalar>(&self, values: &[Nat], count: &Nat, cap: &T, cap_nat: &Nat) -> Nat {
        let (prefix, seeds) = self.seeds_gen(values, cap);
        let mut total = T::ZERO;
        for x in prefix.iter().take(count.to_usize().unwrap_or(prefix.len())) {
            total = total.add_cap(x, cap);
            if &total == cap {
                return cap_nat.clone();
            }
        }
        if let Some(rem) = count
            .sub_u64_checked(prefix.len() as u64)
            .filter(|r| !r.is_zero())
        {
            let extra = if self.alpha.len() == 2 {
                T::from_nat_cap(
                    &positive_deg2_sum_capped(
                        &self.alpha[0],
                        &self.alpha[1],
                        &seeds[0].to_nat(),
                        &seeds[1].to_nat(),
                        &rem,
                        cap_nat,
                    ),
                    cap,
                )
            } else {
                self.sum_after_gen(&seeds, &rem, cap)
            };
            total = total.add_cap(&extra, cap);
        }
        total.to_nat()
    }

    fn sum_after_gen<T: SatScalar>(&self, seeds: &[T], rem: &Nat, cap: &T) -> T {
        let (h, red, pre) = (self.alpha.len(), self.red_s(cap), self.ladder_u64.len());
        let (mut p, mut s) = (vec![T::ZERO; h], vec![T::ZERO; h]);
        p[0] = T::from_u64_cap(1, cap);
        let (mut q, mut t) = if pre == 0 {
            self.init_qt(cap)
        } else {
            (Vec::new(), Vec::new())
        };
        let mut live_ready = pre == 0;
        let (bytes, bits) = (rem.to_le_bytes(), rem.bit_len());
        for bi in 0..bits {
            let bit = ((bytes[(bi / 8) as usize] >> (bi % 8)) & 1) == 1;
            let idx = bi as usize;
            if idx < pre {
                if bit {
                    let (ql, tl) = self.lvl_s(idx, cap);
                    s = fir_add_s(&s, &fir_mul_s(&p, &tl, &red, cap, h), cap);
                    p = fir_mul_s(&p, &ql, &red, cap, h);
                }
                continue;
            }
            if !live_ready {
                let (ql, tl) = self.lvl_s(pre - 1, cap);
                (q, t) = next_qt_lvl(&ql, &tl, &red, cap, h);
                live_ready = true;
            }
            if bit {
                s = fir_add_s(&s, &fir_mul_s(&p, &t, &red, cap, h), cap);
                p = fir_mul_s(&p, &q, &red, cap, h);
            }
            if bi + 1 < bits {
                (q, t) = next_qt_lvl(&q, &t, &red, cap, h);
            }
        }
        dot_s_cap(&s, seeds, cap)
    }

    fn crossing_gen<T: SatScalar>(
        &self,
        values: &[Nat],
        fuel: &T,
        fuel_nat: &Nat,
        limit: Option<&Nat>,
    ) -> (Option<Nat>, Option<Nat>) {
        let (prefix, seeds) = self.seeds_gen(values, fuel);
        let mut pref_sum = T::ZERO;
        for (j, x) in prefix.iter().enumerate() {
            let prev = pref_sum.clone();
            pref_sum = pref_sum.add_cap(x, fuel);
            if &pref_sum >= fuel {
                let k = Nat::from_u64((j + 1) as u64);
                return if limit.is_none_or(|l| &k <= l) {
                    (Some(k), Some(prev.to_nat()))
                } else {
                    (None, None)
                };
            }
        }
        if seeds.iter().all(|v| *v == T::ZERO) {
            return (None, None);
        }
        let rem_lim = match limit {
            None => None,
            Some(l) => match l
                .sub_u64_checked(prefix.len() as u64)
                .filter(|r| !r.is_zero())
            {
                Some(r) => Some(r),
                None => return (None, None),
            },
        };
        let need_nat = fuel_nat.sub_checked(&pref_sum.to_nat()).unwrap();
        if self.alpha.len() == 2 {
            let after = positive_deg2_first_sum_ge(
                &self.alpha[0],
                &self.alpha[1],
                &seeds[0].to_nat(),
                &seeds[1].to_nat(),
                &need_nat,
                rem_lim.as_ref(),
            );
            return (after.map(|a| a.add_u64(prefix.len() as u64)), None);
        }
        let need = T::from_nat_cap(&need_nat, fuel);
        let (h, red, pre) = (self.alpha.len(), self.red_s(&need), self.ladder_u64.len());
        let within = |n: &Nat| rem_lim.as_ref().is_none_or(|l| n <= l);
        let mut lvls = Vec::with_capacity(pre.max(1));
        lvls.push(if pre > 0 {
            self.lvl_s(0, &need)
        } else {
            self.init_qt(&need)
        });
        let mut spans = vec![Nat::ONE];
        while dot_s_cap(&lvls.last().unwrap().1, &seeds, &need) < need
            && rem_lim.as_ref().is_none_or(|l| spans.last().unwrap() < l)
        {
            let nxt = if lvls.len() < pre {
                self.lvl_s(lvls.len(), &need)
            } else {
                let (q, t) = lvls.last().unwrap();
                next_qt_lvl(q, t, &red, &need, h)
            };
            lvls.push(nxt);
            spans.push(spans.last().unwrap().mul_ref(&Nat::from_u64(2)));
        }
        if dot_s_cap(&lvls.last().unwrap().1, &seeds, &need) < need {
            return (None, None);
        }
        let (mut cur_p, mut cur_s, mut acc) = (vec![T::ZERO; h], vec![T::ZERO; h], Nat::ZERO);
        cur_p[0] = T::from_u64_cap(1, &need);
        let mut cur_deb = T::ZERO;
        for i in (0..lvls.len()).rev() {
            let cand_n = acc.add_ref(&spans[i]);
            if !within(&cand_n) {
                continue;
            }
            let (ref qi, ref ti) = lvls[i];
            let cand_s = fir_add_s(&cur_s, &fir_mul_s(&cur_p, ti, &red, &need, h), &need);
            let d = dot_s_cap(&cand_s, &seeds, &need);
            if d < need {
                (acc, cur_s, cur_deb) = (cand_n, cand_s, d);
                cur_p = fir_mul_s(&cur_p, qi, &red, &need, h);
            }
        }
        let ans = acc.add_u64(1);
        if within(&ans) {
            let prev_deb = pref_sum.to_nat().add_ref(&cur_deb.to_nat());
            (Some(ans.add_u64(prefix.len() as u64)), Some(prev_deb))
        } else {
            (None, None)
        }
    }

    /// Exact cumulative debit `min(cap, sum_{t=0}^{count-1} y_t)` via companion power ladder.
    #[must_use]
    pub fn debit(&self, values: &[Nat], count: &Nat, cap: &Nat) -> Nat {
        if count.is_zero() || cap.is_zero() {
            return Nat::ZERO;
        }
        cap.to_u64().map_or_else(
            || self.debit_gen(values, count, cap, cap),
            |cu| self.debit_gen(values, count, &cu, cap),
        )
    }

    /// Smallest `k >= 1` (`<= limit` if given) with `sum_{t=0}^{k-1} y_t >= fuel`, else `None`.
    #[must_use]
    pub fn first_crossing(&self, values: &[Nat], fuel: &Nat, limit: Option<&Nat>) -> Option<Nat> {
        self.first_crossing_with_prev(values, fuel, limit).0
    }

    pub(super) fn first_crossing_with_prev(
        &self,
        values: &[Nat],
        fuel: &Nat,
        limit: Option<&Nat>,
    ) -> (Option<Nat>, Option<Nat>) {
        if fuel.is_zero() || limit.is_some_and(Nat::is_zero) {
            return (None, None);
        }
        fuel.to_u64().map_or_else(
            || self.crossing_gen(values, fuel, fuel, limit),
            |fu| self.crossing_gen(values, &fu, fuel, limit),
        )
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
        clock: Arc<PositiveFirClock>,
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
        cache_key: Option<(FirCacheKey, &[Nat])>,
        live_idx: &[usize],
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
        let clock = PositiveFirClock::recognize(m_live, b_live, min_fir)?;
        if let Some((key, orig_row)) = cache_key {
            let mut mapped = clock.clone();
            mapped.indices = clock.indices.iter().map(|&li| live_idx[li]).collect();
            store_cached_fir(key, orig_row, Arc::new(mapped));
        }
        Some(Self::PositiveFir {
            clock: Arc::new(clock),
            u_live: u_live.to_vec(),
        })
    }

    fn first_crossing_prev(&self, fuel: &Nat, limit: Option<&Nat>) -> (Option<Nat>, Option<Nat>) {
        if fuel.is_zero() || limit.is_some_and(Nat::is_zero) {
            return (None, None);
        }
        match self {
            Self::Geometric { d0, .. } if d0.is_zero() => (None, None),
            Self::Geometric { d0, q } if q.is_zero() => (
                (d0 >= fuel && limit.is_none_or(|l| l >= &Nat::ONE)).then_some(Nat::ONE),
                None,
            ),
            Self::Geometric { d0, q } if q.is_one() => {
                let k = ceil_div_nat(fuel, d0);
                (limit.is_none_or(|l| &k <= l).then_some(k), None)
            }
            Self::Geometric { d0, q } => {
                let qm1 = q.sub_u64_checked(1).unwrap();
                let k = ceil_log_nat(q, &Nat::ONE.add_ref(&ceil_div_nat(&fuel.mul_ref(&qm1), d0)));
                (limit.is_none_or(|l| &k <= l).then_some(k), None)
            }
            Self::Nilpotent { coeffs } if !coeffs.is_empty() => {
                let ub = BitBudget::unbounded();
                (
                    bisect_crossing(limit, |k| {
                        eval_nilpotent_budget(coeffs, k, fuel, &ub).unwrap() >= *fuel
                    }),
                    None,
                )
            }
            Self::Nilpotent { .. } => (None, None),
            Self::Functional {
                graph,
                b_live,
                u_live,
            } => (graph.first_crossing(b_live, u_live, fuel, limit), None),
            Self::PositiveFir { clock, u_live } => {
                clock.first_crossing_with_prev(u_live, fuel, limit)
            }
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
    let (w, min_fir) = (m_mat.rows, if m_mat.rows > 16 { 1 } else { 4 });
    let mut live_mask = 0u64;
    if w <= 64 {
        let mut init_m = 0u64;
        for (i, v) in u_state.iter().enumerate() {
            if !v.is_zero() {
                init_m |= 1u64 << i;
            }
        }
        if init_m == 0 {
            return Ok(None);
        }
        live_mask = init_m;
        let mut frontier = init_m;
        while frontier != 0 {
            let c = frontier.trailing_zeros() as usize;
            frontier &= frontier - 1;
            for r in 0..w {
                if ((live_mask >> r) & 1) == 0 && !m_mat.data[r * w + c].is_zero() {
                    live_mask |= 1u64 << r;
                    frontier |= 1u64 << r;
                }
            }
        }
        // Fast path: 1-row cached PositiveFirClock hit skips submatrix + FunctionalCrossing entirely!
        if debit_rows.len() == 1 {
            if let Some(clock) = lookup_cached_fir((m_mat.hash, live_mask, min_fir), &debit_rows[0])
            {
                return finish_single_fir(
                    m_mat,
                    &clock,
                    u_state,
                    &avail[0],
                    &max_deb_stop[0],
                    rem,
                    sv_hit,
                    budget,
                );
            }
        }
    }
    let live_idx: Vec<usize> = if w <= 64 {
        (0..w).filter(|&i| ((live_mask >> i) & 1) != 0).collect()
    } else {
        let mut live: Vec<bool> = u_state.iter().map(|v| !v.is_zero()).collect();
        let mut st: Vec<usize> = (0..w).filter(|&i| live[i]).collect();
        while let Some(c) = st.pop() {
            for (r, seen) in live.iter_mut().enumerate().take(w) {
                if !*seen && !m_mat.data[r * w + c].is_zero() {
                    *seen = true;
                    st.push(r);
                }
            }
        }
        (0..w).filter(|&i| live[i]).collect()
    };
    if live_idx.is_empty() {
        return Ok(None);
    }
    let (m_owned, u_owned) = if live_idx.len() == w {
        (None, None)
    } else {
        (
            Some(m_mat.submatrix(&live_idx)),
            Some(
                live_idx
                    .iter()
                    .map(|&i| u_state[i].clone())
                    .collect::<Vec<_>>(),
            ),
        )
    };
    let m_live = m_owned.as_ref().unwrap_or(m_mat);
    let u_live = u_owned.as_deref().unwrap_or(u_state);
    let func_opt = FunctionalCrossing::from_matrix(m_live);
    let mut shortcuts = Vec::with_capacity(debit_rows.len());
    for row in debit_rows {
        let b_owned;
        let b_live: &[Nat] = if m_owned.is_none() {
            row
        } else {
            b_owned = live_idx.iter().map(|&i| row[i].clone()).collect::<Vec<_>>();
            &b_owned
        };
        let ck = (w <= 64 && debit_rows.len() == 1)
            .then_some(((m_mat.hash, live_mask, min_fir), row.as_slice()));
        let Some(sc) = ShortcutKind::recognize(
            m_live,
            b_live,
            u_live,
            func_opt.as_ref(),
            min_fir,
            ck,
            &live_idx,
        ) else {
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
                next_u: apply_power_sparse_fast(m_mat, u_state, t, budget)?,
                next_debits: debits,
                steps: t.clone(),
            }));
        }
        debits.clear();
    }
    let mut saved_prev = None;
    for (r, sc) in shortcuts.iter().enumerate() {
        let (kc, prev_d) = sc.first_crossing_prev(&avail[r].add_u64(1), Some(&rem_lim));
        if let Some(kc) = kc {
            let ks = kc.sub_u64_checked(1).unwrap();
            if ks < k_safe {
                k_safe = ks;
                saved_prev = (shortcuts.len() == 1).then_some(prev_d).flatten();
            }
        }
    }
    if let (1, Some(pd)) = (shortcuts.len(), saved_prev) {
        debits.push(pd);
    } else {
        for (r, sc) in shortcuts.iter().enumerate() {
            debits.push(sc.cum_debit(&k_safe, &avail[r].add_u64(1), budget)?);
        }
    }
    let next_u = if k_safe.is_zero() {
        u_state.to_vec()
    } else {
        apply_power_sparse_fast(m_mat, u_state, &k_safe, budget)?
    };
    Ok(Some(ReservoirShortcutOutcome::Jumped {
        next_u,
        debits,
        steps: k_safe,
    }))
}
