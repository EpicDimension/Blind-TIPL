use std::cell::RefCell;
use std::sync::Arc;

use blind_bigint::{BitBudget, Nat};
use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::d0::{MatrixHash, NatMatrix};
use crate::l0::positive_fir::{
    bisect_crossing, dot_nat_cap, row_mul_mat, PositiveFirClock, ReservoirShortcutOutcome,
};
use crate::types::EvalError;

pub(super) const PRECOMP_LADDER_LEVELS: usize = 8;

pub(super) type FirCacheKey = (MatrixHash, u64, usize);
type FirCacheVal = (Vec<Nat>, Arc<PositiveFirClock>);

thread_local! {
    static FIR_CLOCK_CACHE: RefCell<FxHashMap<FirCacheKey, FirCacheVal>> =
        RefCell::new(FxHashMap::default());
}

/// Monomorphized saturating scalar (`u64` fast path or exact `Nat` bigint) for FIR ladders.
pub(crate) trait SatScalar: Clone + Ord {
    const ZERO: Self;
    fn from_u64_cap(v: u64, cap: &Self) -> Self;
    fn from_nat_cap(n: &Nat, cap: &Self) -> Self;
    fn to_nat(&self) -> Nat;
    fn add_cap(&self, rhs: &Self, cap: &Self) -> Self;
    fn mul_cap(&self, rhs: &Self, cap: &Self) -> Self;
}

impl SatScalar for u64 {
    const ZERO: Self = 0;
    #[inline]
    fn from_u64_cap(v: u64, cap: &Self) -> Self {
        v.min(*cap)
    }
    #[inline]
    fn from_nat_cap(n: &Nat, cap: &Self) -> Self {
        n.to_u64().map_or(*cap, |v| v.min(*cap))
    }
    #[inline]
    fn to_nat(&self) -> Nat {
        Nat::from_u64(*self)
    }
    #[inline]
    fn add_cap(&self, rhs: &Self, cap: &Self) -> Self {
        (*self as u128 + *rhs as u128).min(*cap as u128) as u64
    }
    #[inline]
    fn mul_cap(&self, rhs: &Self, cap: &Self) -> Self {
        ((*self as u128) * (*rhs as u128)).min(*cap as u128) as u64
    }
}

impl SatScalar for Nat {
    const ZERO: Self = Nat::ZERO;
    #[inline]
    fn from_u64_cap(v: u64, cap: &Self) -> Self {
        Nat::from_u64(v).min_ref(cap).clone()
    }
    #[inline]
    fn from_nat_cap(n: &Nat, cap: &Self) -> Self {
        n.min_ref(cap).clone()
    }
    #[inline]
    fn to_nat(&self) -> Nat {
        self.clone()
    }
    #[inline]
    fn add_cap(&self, rhs: &Self, cap: &Self) -> Self {
        self.add_ref(rhs).min_ref(cap).clone()
    }
    #[inline]
    fn mul_cap(&self, rhs: &Self, cap: &Self) -> Self {
        self.mul_ref(rhs).min_ref(cap).clone()
    }
}

#[inline]
pub(super) fn dot_s_cap<T: SatScalar>(a: &[T], b: &[T], cap: &T) -> T {
    let mut acc = T::ZERO;
    for (x, y) in a.iter().zip(b) {
        if *x != T::ZERO && *y != T::ZERO {
            acc = acc.add_cap(&x.mul_cap(y, cap), cap);
            if &acc == cap {
                return cap.clone();
            }
        }
    }
    acc
}

pub(super) fn fir_add_s<T: SatScalar>(a: &[T], b: &[T], cap: &T) -> Vec<T> {
    a.iter().zip(b).map(|(x, y)| x.add_cap(y, cap)).collect()
}

pub(super) fn fir_mul_s<T: SatScalar>(
    a: &[T],
    b: &[T],
    red: &[(usize, T)],
    cap: &T,
    h: usize,
) -> Vec<T> {
    let mut out = vec![T::ZERO; 2 * h - 1];
    for (i, x) in a.iter().enumerate().filter(|(_, x)| **x != T::ZERO) {
        for (j, y) in b.iter().enumerate().filter(|(_, y)| **y != T::ZERO) {
            out[i + j] = out[i + j].add_cap(&x.mul_cap(y, cap), cap);
        }
    }
    for i in (h..(2 * h - 1)).rev() {
        if out[i] != T::ZERO {
            let x = out[i].clone();
            for &(j, ref y) in red {
                out[i - h + j] = out[i - h + j].add_cap(&x.mul_cap(y, cap), cap);
            }
        }
    }
    out.truncate(h);
    out
}

#[inline]
pub(super) fn next_qt_lvl<T: SatScalar>(
    q: &[T],
    t: &[T],
    red: &[(usize, T)],
    cap: &T,
    h: usize,
) -> (Vec<T>, Vec<T>) {
    (
        fir_mul_s(q, q, red, cap, h),
        fir_add_s(t, &fir_mul_s(q, t, red, cap, h), cap),
    )
}

pub(super) fn build_precomp_ladder(alpha: &[Nat]) -> Vec<(Vec<u64>, Vec<u64>)> {
    let h = alpha.len();
    if h == 0 {
        return Vec::new();
    }
    let Some(red_u): Option<Vec<(usize, u64)>> = alpha
        .iter()
        .rev()
        .enumerate()
        .filter(|(_, c)| !c.is_zero())
        .map(|(i, c)| c.to_u64().map(|v| (i, v)))
        .collect()
    else {
        return Vec::new();
    };
    let (mut q, mut t) = (vec![0u64; h], vec![0u64; h]);
    t[0] = 1;
    if h == 1 {
        let Some(a0) = alpha[0].to_u64() else {
            return Vec::new();
        };
        q[0] = a0;
    } else {
        q[1] = 1;
    }
    let cap = u64::MAX;
    let mut ladder = Vec::with_capacity(PRECOMP_LADDER_LEVELS);
    ladder.push((q.clone(), t.clone()));
    for _ in 1..PRECOMP_LADDER_LEVELS {
        let qt = fir_mul_s(&q, &t, &red_u, &cap, h);
        let nt = fir_add_s(&t, &qt, &cap);
        let nq = fir_mul_s(&q, &q, &red_u, &cap, h);
        if nt.iter().chain(&nq).any(|&v| v == cap) {
            break;
        }
        (q, t) = (nq, nt);
        ladder.push((q.clone(), t.clone()));
    }
    ladder
}

pub(super) fn lookup_cached_fir(key: FirCacheKey, row: &[Nat]) -> Option<Arc<PositiveFirClock>> {
    FIR_CLOCK_CACHE.with(|cell| {
        cell.borrow()
            .get(&key)
            .filter(|(saved, _)| saved.as_slice() == row)
            .map(|(_, clk)| Arc::clone(clk))
    })
}

pub(super) fn store_cached_fir(key: FirCacheKey, orig_row: &[Nat], clk: Arc<PositiveFirClock>) {
    FIR_CLOCK_CACHE.with(|cell| {
        let mut map = cell.borrow_mut();
        if map.len() >= 64 {
            map.clear();
        }
        map.insert(key, (orig_row.to_vec(), clk));
    });
}

#[allow(clippy::too_many_arguments)]
pub(super) fn finish_single_fir(
    m_mat: &NatMatrix,
    clock: &PositiveFirClock,
    u_state: &[Nat],
    avail0: &Nat,
    max_stop0: &Nat,
    rem: &Nat,
    sv_hit: Option<&Nat>,
    budget: &BitBudget,
) -> Result<Option<ReservoirShortcutOutcome>, EvalError> {
    if let Some(t) = sv_hit {
        let d = clock.debit(u_state, t, &max_stop0.add_u64(1));
        if d <= *max_stop0 {
            return Ok(Some(ReservoirShortcutOutcome::Stopped {
                next_u: apply_power_sparse_fast(m_mat, u_state, t, budget)?,
                next_debits: vec![d],
                steps: t.clone(),
            }));
        }
    }
    let (fuel, rem_lim) = (avail0.add_u64(1), rem.add_u64(1));
    let (kc, prev_d) = clock.first_crossing_with_prev(u_state, &fuel, Some(&rem_lim));
    let (k_safe, deb0) = match kc {
        Some(k) if k.sub_u64_checked(1).unwrap() < *rem => {
            let ks = k.sub_u64_checked(1).unwrap();
            let d = prev_d.unwrap_or_else(|| clock.debit(u_state, &ks, &fuel));
            (ks, d)
        }
        _ => (rem.clone(), clock.debit(u_state, rem, &fuel)),
    };
    let next_u = if k_safe.is_zero() {
        u_state.to_vec()
    } else {
        apply_power_sparse_fast(m_mat, u_state, &k_safe, budget)?
    };
    Ok(Some(ReservoirShortcutOutcome::Jumped {
        next_u,
        debits: vec![deb0],
        steps: k_safe,
    }))
}

type StepLoopOut = (Vec<Nat>, Vec<Nat>);

pub(super) fn try_sparse_u64_step_loop(
    m: &NatMatrix,
    d: &[Vec<Nat>],
    s: &[Nat],
    k: usize,
    cap: Option<&Nat>,
    bgt: &BitBudget,
) -> Result<Option<StepLoopOut>, EvalError> {
    let w = m.rows;
    if k == 0 || k > 96 || w == 0 || w > 64 || d.len() > 8 {
        return Ok(None);
    }
    let cap_u = match cap {
        Some(c) => match c.to_u64() {
            Some(v) => Some(v as u128),
            None => return Ok(None),
        },
        None => None,
    };
    let mut nz: SmallVec<[(u8, u8, u64); 64]> = SmallVec::new();
    for r in 0..w {
        let off = r * w;
        for c in 0..w {
            let v = &m.data[off + c];
            if !v.is_zero() {
                let Some(vu) = v.to_u64() else {
                    return Ok(None);
                };
                nz.push((r as u8, c as u8, vu));
            }
        }
    }
    if k * nz.len() > w * w * 3 {
        return Ok(None);
    }
    let mut dnz: SmallVec<[(u8, u8, u64); 32]> = SmallVec::new();
    for (di, row) in d.iter().enumerate() {
        for (c, v) in row.iter().enumerate().filter(|(_, v)| !v.is_zero()) {
            let Some(vu) = v.to_u64() else {
                return Ok(None);
            };
            dnz.push((di as u8, c as u8, vu));
        }
    }
    let (mut cur, mut nxt, mut deb) = ([0u64; 64], [0u128; 64], [0u128; 8]);
    for (i, v) in s.iter().enumerate() {
        let Some(vu) = v.to_u64() else {
            return Ok(None);
        };
        cur[i] = vu;
    }
    for _ in 0..k {
        for &(di, c, wt) in &dnz {
            let xc = cur[c as usize] as u128;
            if xc != 0 {
                let Some(nx) = deb[di as usize].checked_add((wt as u128) * xc) else {
                    return Ok(None);
                };
                deb[di as usize] = cap_u.map_or(nx, |cm| nx.min(cm));
            }
        }
        nxt[..w].fill(0);
        for &(r, c, wt) in &nz {
            let xc = cur[c as usize] as u128;
            if xc != 0 {
                let Some(nx) = nxt[r as usize].checked_add((wt as u128) * xc) else {
                    return Ok(None);
                };
                nxt[r as usize] = cap_u.map_or(nx, |cm| nx.min(cm));
            }
        }
        for i in 0..w {
            let Ok(v64) = u64::try_from(nxt[i]) else {
                return Ok(None);
            };
            cur[i] = v64;
        }
    }
    let out_u: Vec<Nat> = cur[..w].iter().map(|&v| Nat::from_u64(v)).collect();
    crate::literal::check_state_budget(&out_u, bgt)?;
    let mut out_d = Vec::with_capacity(d.len());
    for &v in &deb[..d.len()] {
        let n = Nat::from_u128(v);
        bgt.check_value_bits(n.bit_len())?;
        out_d.push(n);
    }
    Ok(Some((out_u, out_d)))
}

pub(super) fn apply_power_sparse_fast(
    m: &NatMatrix,
    s: &[Nat],
    k: &Nat,
    bgt: &BitBudget,
) -> Result<Vec<Nat>, EvalError> {
    if let Some(ku) = k.to_usize() {
        if let Some((u, _)) = try_sparse_u64_step_loop(m, &[], s, ku, None, bgt)? {
            return Ok(u);
        }
    }
    m.apply_power(s, k, bgt)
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

    pub(super) fn cum_debit(&self, b_row: &[Nat], u_vals: &[Nat], count: &Nat) -> Nat {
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
                c.iter()
                    .for_each(|&v| p.push(p.last().unwrap().add_ref(&sv[v])));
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

    pub(super) fn first_crossing(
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
    if let Some(ku) = k.to_usize() {
        if let Some(res) = try_sparse_u64_step_loop(&pm, &pd, s, ku, cap, bgt)? {
            return Ok(res);
        }
    }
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
