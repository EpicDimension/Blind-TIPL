use blind_ir::CompactOp;
use smallvec::{smallvec, SmallVec};

use crate::hierarchy::macro_lower::{
    emit_k1_unguarded_prefix, emit_macro_pub, ops_use_ge, project_active_pub, MacroBound,
};

const MAX_SYM_VARS: usize = 10;
const MAX_SYM_OPS: usize = 24;
const MAX_SYM_CONES: usize = 96;
const MAX_CONSTRAINTS: usize = 12;
const MAX_IDEM_K: usize = 3;

type LinForm = [i128; MAX_SYM_VARS];

/// Partition a flat callee body `ops` into disjoint inner Weakly Connected Components (WCCs).
/// Two ops are coupled iff they share a variable that is both written and read inside `ops`.
/// Returns `(wccs, guard_wcc)` where `guard_wcc` is the unique WCC modifying `call_guard`.
#[must_use]
pub fn split_flat_call_wccs(
    ops: &[CompactOp],
    width: usize,
    call_guard: Option<u32>,
) -> (Vec<Vec<CompactOp>>, Option<usize>) {
    let n = ops.len();
    if n <= 1 || width == 0 {
        let gw = call_guard
            .filter(|g| ops.iter().any(|o| o.src_slice().contains(g)))
            .map(|_| 0);
        return ((n > 0).then(|| ops.to_vec()).into_iter().collect(), gw);
    }
    let mut flags = vec![0u8; width]; // bit 0 = written, bit 1 = read
    for op in ops {
        for &(sl, m) in [
            (op.src_slice(), 3u8),
            (op.guard_slice(), 2),
            (op.target_slice(), 1),
        ]
        .iter()
        {
            for &v in sl {
                if let Some(f) = flags.get_mut(v as usize) {
                    *f |= m;
                }
            }
        }
    }
    let (mut parent, mut first_op): (Vec<usize>, Vec<usize>) =
        ((0..n).collect(), vec![usize::MAX; width]);
    fn find(p: &mut [usize], mut x: usize) -> usize {
        while p[x] != x {
            (p[x], x) = (p[p[x]], p[x]);
        }
        x
    }
    for (i, op) in ops.iter().enumerate() {
        for &v in op
            .src_slice()
            .iter()
            .chain(op.guard_slice())
            .chain(op.target_slice())
        {
            let vi = v as usize;
            if vi < width && flags[vi] == 3 {
                if first_op[vi] == usize::MAX {
                    first_op[vi] = i;
                } else {
                    let (ra, rb) = (find(&mut parent, i), find(&mut parent, first_op[vi]));
                    parent[rb] = ra;
                }
            }
        }
    }
    let (mut r2i, mut wccs) = (vec![usize::MAX; n], Vec::new());
    for (i, &op) in ops.iter().enumerate() {
        let r = find(&mut parent, i);
        if r2i[r] == usize::MAX {
            r2i[r] = wccs.len();
            wccs.push(Vec::new());
        }
        wccs[r2i[r]].push(op);
    }
    let gw = call_guard.and_then(|g| {
        let gi = g as usize;
        (gi < width && flags[gi] == 3 && first_op[gi] != usize::MAX)
            .then(|| r2i[find(&mut parent, first_op[gi])])
    });
    (wccs, gw)
}

#[inline]
fn lin_all(f: &LinForm, w: usize, pred: fn(i128) -> bool) -> bool {
    f[..w].iter().all(|&x| pred(x))
}
#[inline]
fn lin_bin(a: &LinForm, b: &LinForm, w: usize, sign_b: i128) -> Option<LinForm> {
    let mut out = [0i128; MAX_SYM_VARS];
    for i in 0..w {
        out[i] = if sign_b < 0 {
            a[i].checked_sub(b[i])?
        } else {
            a[i].checked_add(b[i])?
        };
    }
    Some(out)
}
#[inline]
fn lin_neg(a: &LinForm, w: usize) -> Option<LinForm> {
    lin_bin(&[0; MAX_SYM_VARS], a, w, -1)
}
fn lin_norm(f: &LinForm, w: usize) -> LinForm {
    let mut g = 0u128;
    for &x in &f[..w] {
        let (mut a, mut b) = (g, x.unsigned_abs());
        while b != 0 {
            (a, b) = (b, a % b);
        }
        g = a;
        if g == 1 {
            return *f;
        }
    }
    if g <= 1 {
        return *f;
    }
    let mut out = [0i128; MAX_SYM_VARS];
    for i in 0..w {
        out[i] = f[i] / (g as i128);
    }
    out
}

#[derive(Clone, Debug)]
struct SymCone {
    w: usize,
    st: [LinForm; MAX_SYM_VARS],
    prev: [LinForm; MAX_SYM_VARS],
    ge: SmallVec<[LinForm; MAX_CONSTRAINTS]>,
    gt: SmallVec<[LinForm; MAX_CONSTRAINTS]>,
}

impl SymCone {
    fn new(w: usize) -> Self {
        let mut st = [[0i128; MAX_SYM_VARS]; MAX_SYM_VARS];
        for (i, row) in st.iter_mut().enumerate().take(w) {
            row[i] = 1;
        }
        Self {
            w,
            st,
            prev: st,
            ge: SmallVec::new(),
            gt: SmallVec::new(),
        }
    }

    fn proves_nonneg(&self, f: &LinForm) -> bool {
        let w = self.w;
        if lin_all(f, w, |x| x >= 0) {
            return true;
        }
        let n_ge = self.ge.len();
        let total = n_ge + self.gt.len();
        let get = |i: usize| {
            if i < n_ge {
                &self.ge[i]
            } else {
                &self.gt[i - n_ge]
            }
        };
        (0..total).any(|i| {
            lin_bin(f, get(i), w, -1).is_some_and(|d| lin_all(&d, w, |x| x >= 0))
                || (i..total).any(|j| {
                    lin_bin(get(i), get(j), w, 1)
                        .and_then(|s| lin_bin(f, &s, w, -1))
                        .is_some_and(|d| lin_all(&d, w, |x| x >= 0))
                })
        })
    }

    fn proves_pos(&self, f: &LinForm) -> bool {
        !lin_all(f, self.w, |x| x == 0)
            && self
                .gt
                .iter()
                .any(|c| lin_bin(f, c, self.w, -1).is_some_and(|d| self.proves_nonneg(&d)))
    }

    fn consistent(&self) -> bool {
        self.gt.iter().all(|c| !lin_all(c, self.w, |x| x <= 0))
    }

    fn zero_cols(&mut self, f: &LinForm) -> bool {
        let w = self.w;
        for col in (0..w).filter(|&j| f[j] != 0) {
            for r in self.st[..w]
                .iter_mut()
                .chain(&mut self.prev[..w])
                .chain(&mut self.ge)
                .chain(&mut self.gt)
            {
                r[col] = 0;
            }
        }
        self.ge.retain(|c| !lin_all(c, w, |x| x == 0));
        self.consistent()
    }

    fn sub_pivot(&mut self, pivot: usize, repl: &LinForm) -> Option<()> {
        let w = self.w;
        let apply = |row: &mut LinForm| -> Option<()> {
            let k = core::mem::replace(&mut row[pivot], 0);
            if k != 0 {
                for (d, &rc) in row[..w].iter_mut().zip(&repl[..w]) {
                    if rc != 0 {
                        *d = d.checked_add(k.checked_mul(rc)?)?;
                    }
                }
            }
            Some(())
        };
        for r in self.st[..w].iter_mut().chain(&mut self.prev[..w]) {
            apply(r)?;
        }
        for c in self.ge.iter_mut().chain(&mut self.gt) {
            apply(c)?;
            *c = lin_norm(c, w);
        }
        self.ge.retain(|c| !lin_all(c, w, |x| x == 0));
        Some(())
    }

    fn assume_eq_zero(&mut self, raw: &LinForm) -> Option<bool> {
        let (w, f) = (self.w, lin_norm(raw, self.w));
        if lin_all(&f, w, |x| x == 0) {
            return Some(true);
        }
        if self.proves_pos(&f) || self.proves_pos(&lin_neg(&f, w)?) {
            return Some(false);
        }
        if lin_all(&f, w, |x| x >= 0) || lin_all(&f, w, |x| x <= 0) {
            if !self.zero_cols(&f) {
                return Some(false);
            }
            while let Some(fc) = self
                .ge
                .iter()
                .find(|c| !lin_all(c, w, |x| x == 0) && lin_all(c, w, |x| x <= 0))
                .copied()
            {
                if !self.zero_cols(&fc) {
                    return Some(false);
                }
            }
            return Some(true);
        }
        if let Some(p) = (0..w).find(|&j| f[j].abs() == 1) {
            let mut repl = [0i128; MAX_SYM_VARS];
            for (j, &c) in f[..w].iter().enumerate().filter(|&(j, _)| j != p) {
                repl[j] = if f[p] == 1 { c.checked_neg()? } else { c };
            }
            let rn = lin_norm(&repl, w);
            self.sub_pivot(p, &repl)?;
            return if !self.consistent() {
                Some(false)
            } else {
                self.assume_ge_zero(&rn)
            };
        }
        if self.ge.len() + 2 > MAX_CONSTRAINTS {
            return None;
        }
        self.ge.extend([f, lin_neg(&f, w)?]);
        Some(self.consistent())
    }

    fn assume_ge_zero(&mut self, raw: &LinForm) -> Option<bool> {
        let (w, f) = (self.w, lin_norm(raw, self.w));
        if self.proves_nonneg(&f) {
            return Some(true);
        }
        let nf = lin_neg(&f, w)?;
        if self.proves_pos(&nf) {
            return Some(false);
        }
        if lin_all(&f, w, |x| x <= 0) || self.proves_nonneg(&nf) {
            return self.assume_eq_zero(&f);
        }
        (self.ge.len() < MAX_CONSTRAINTS).then(|| {
            self.ge.push(f);
            true
        })
    }

    fn assume_gt_zero(&mut self, raw: &LinForm) -> Option<bool> {
        let (w, f) = (self.w, lin_norm(raw, self.w));
        if lin_all(&f, w, |x| x <= 0) || self.proves_nonneg(&lin_neg(&f, w)?) {
            return Some(false);
        }
        if self.proves_pos(&f) {
            return Some(true);
        }
        (self.gt.len() < MAX_CONSTRAINTS).then(|| {
            self.gt.push(f);
            true
        })
    }

    fn split_zero_pos(
        self,
        f: &LinForm,
        budget: &mut usize,
    ) -> Option<(Option<Self>, Option<Self>)> {
        if lin_all(f, self.w, |x| x == 0) {
            return Some((Some(self), None));
        }
        if self.proves_pos(f) {
            return Some((None, Some(self)));
        }
        *budget = budget.checked_sub(1)?;
        let mut c0 = self.clone();
        let z = c0.assume_eq_zero(f)?.then_some(c0);
        let mut c1 = self;
        let p = c1.assume_gt_zero(f)?.then_some(c1);
        Some((z, p))
    }
}

type ConeVec = SmallVec<[(SymCone, bool); 4]>;

fn step_op_in_cone(
    cone: SymCone,
    sink_fired: bool,
    op: &CompactOp,
    ws: bool,
    budget: &mut usize,
) -> Option<ConeVec> {
    let w = cone.w;
    let (mut ready, mut out): (ConeVec, ConeVec) = (smallvec![(cone, sink_fired)], SmallVec::new());
    for &g in op.guard_slice() {
        let mut next = SmallVec::new();
        for (c, sf) in ready {
            let gf = c.st[g as usize];
            let (z, p) = c.split_zero_pos(&gf, budget)?;
            out.extend(z.map(|c0| (c0, sf)));
            next.extend(p.map(|c1| (c1, sf)));
        }
        ready = next;
    }
    let transfer = |c: &mut SymCone, lo: usize, hi: Option<(usize, LinForm)>, sf: &mut bool| {
        let amt = c.st[lo];
        if !lin_all(&amt, w, |x| x == 0) {
            *sf |= ws;
            c.st[lo] = [0; MAX_SYM_VARS];
            if let Some((h, rem)) = hi {
                c.st[h] = rem;
            }
            for &t in op.target_slice() {
                c.st[t as usize] = lin_bin(&c.st[t as usize], &amt, w, 1)?;
            }
        }
        Some(())
    };
    for (mut c, mut sf) in ready {
        if !op.is_delta() {
            transfer(&mut c, op.sources[0] as usize, None, &mut sf)?;
            out.push((c, sf));
            continue;
        }
        let (a, b) = (op.sources[0] as usize, op.sources[1] as usize);
        let diff = lin_bin(&c.st[a], &c.st[b], w, -1)?;
        let ndiff = lin_neg(&diff, w)?;
        let push_delta = |mut c: SymCone, hi: usize, lo: usize, mut sf: bool, out: &mut ConeVec| {
            let rem = lin_bin(&c.st[hi], &c.st[lo], w, -1)?;
            transfer(&mut c, lo, Some((hi, rem)), &mut sf)?;
            out.push((c, sf));
            Some(())
        };
        if c.proves_nonneg(&diff) {
            push_delta(c, a, b, sf, &mut out)?;
        } else if c.proves_nonneg(&ndiff) {
            push_delta(c, b, a, sf, &mut out)?;
        } else {
            *budget = budget.checked_sub(1)?;
            let mut ca = c.clone();
            if ca.assume_ge_zero(&diff)? {
                push_delta(ca, a, b, sf, &mut out)?;
            }
            if c.assume_ge_zero(&ndiff)? {
                push_delta(c, b, a, sf, &mut out)?;
            }
        }
    }
    Some(out)
}

#[allow(clippy::too_many_arguments)]
fn dfs_idem(
    mut cone: SymCone,
    pass: usize,
    ops: &[CompactOp],
    ws: &[bool],
    gl: Option<usize>,
    budget: &mut usize,
    max_p: &mut usize,
    full: &mut bool,
) -> Option<()> {
    let w = cone.w;
    cone.prev = cone.st;
    let mut leaves: SmallVec<[(SymCone, bool); 4]> = smallvec![(cone, false)];
    for (op, &s) in ops.iter().zip(ws) {
        let mut next: SmallVec<[(SymCone, bool); 4]> = SmallVec::new();
        for (c, sf) in leaves {
            next.extend(step_op_in_cone(c, sf, op, s, budget)?);
            if next.len() > MAX_SYM_CONES {
                return None;
            }
        }
        leaves = next;
    }
    for (leaf, sf) in leaves {
        let cont = if let Some(g) = gl {
            let gf = leaf.st[g];
            let (z, p) = leaf.split_zero_pos(&gf, budget)?;
            if z.is_some() {
                (pass <= MAX_IDEM_K).then_some(())?;
                (*max_p, *full) = ((*max_p).max(pass), false);
            }
            p
        } else {
            Some(leaf)
        };
        if let Some(c) = cont {
            if !sf && c.st[..w] == c.prev[..w] {
                *max_p = (*max_p).max(pass - 1);
            } else {
                (pass <= MAX_IDEM_K).then_some(())?;
                dfs_idem(c, pass + 1, ops, ws, gl, budget, max_p, full)?;
            }
        }
    }
    Some(())
}

/// Exact symbolic `k`-state-idempotence certifier (`F^{k+1}(x) = F^k(x)` for `k <= 3`) over all
/// reachable guard/delta sign cones in `N^W`, supporting deltas, read-only/dynamic guards,
/// internal token circulation (e.g. `v4 -> v1 -> v4`), and nested macro private unit/zero slots.
#[must_use]
pub fn certify_state_idempotent_bound(
    active_ops: &[CompactOp],
    active_vars: &[u32],
    writes_sink: &[bool],
    guard_local: Option<usize>,
    priv_base: usize,
) -> Option<MacroBound> {
    let w = active_vars.len();
    if w == 0 {
        return Some(MacroBound {
            passes: 0,
            full: true,
        });
    }
    (w <= MAX_SYM_VARS && active_ops.len() <= MAX_SYM_OPS).then_some(())?;
    let mut cone = SymCone::new(w);
    for (li, &pv) in active_vars.iter().enumerate() {
        if (pv as usize) >= priv_base {
            let mut uf = [0; MAX_SYM_VARS];
            uf[li] = 1;
            let ok = if (pv as usize - priv_base).is_multiple_of(4) {
                cone.assume_gt_zero(&uf)?
            } else {
                cone.assume_eq_zero(&uf)?
            };
            ok.then_some(())?;
        }
    }
    if let Some(gl) = guard_local {
        let mut gf = [0; MAX_SYM_VARS];
        gf[gl] = 1;
        if !cone.assume_gt_zero(&gf)? {
            return Some(MacroBound {
                passes: 0,
                full: false,
            });
        }
    }
    let (mut budget, mut max_p, mut full) = (MAX_SYM_CONES, 0usize, true);
    dfs_idem(
        cone,
        1,
        active_ops,
        writes_sink,
        guard_local,
        &mut budget,
        &mut max_p,
        &mut full,
    )?;
    Some(MacroBound {
        passes: max_p,
        full,
    })
}

pub(crate) type SplitCall = (u32, Option<u32>, Option<u32>, Vec<CompactOp>);

pub(crate) struct PartialWccSplit {
    pub(crate) prefix_flat: Vec<CompactOp>,
    pub(crate) calls: SmallVec<[SplitCall; 2]>,
    pub(crate) suffix_flat: Vec<CompactOp>,
    pub(crate) next_priv: u32,
}

#[must_use]
pub(crate) fn certify_wcc_or_state_idempotent<
    F: Fn(&[CompactOp], Option<u32>) -> Option<MacroBound>,
>(
    pruned: &[CompactOp],
    width: usize,
    call_guard: Option<u32>,
    priv_base: usize,
    certify_single: F,
) -> Option<MacroBound> {
    let (wccs, guard_wcc) = split_flat_call_wccs(pruned, width, call_guard);
    if wccs.len() >= 2 {
        let (mut max_p, mut full) = (0usize, true);
        for (idx, wcc) in wccs.iter().enumerate() {
            let b = certify_single(
                wcc,
                (guard_wcc == Some(idx)).then_some(call_guard).flatten(),
            )?;
            max_p = max_p.max(b.passes);
            if guard_wcc == Some(idx) {
                full &= b.full;
            }
        }
        return Some(MacroBound {
            passes: max_p,
            full,
        });
    }
    let (active_vars, active_ops, writes_sink) = project_active_pub(pruned, call_guard);
    let gl = call_guard.and_then(|g| active_vars.binary_search(&g).ok());
    certify_state_idempotent_bound(&active_ops, &active_vars, &writes_sink, gl, priv_base)
}

fn alloc_emit(ops: Vec<CompactOp>, next_priv: &mut u32, limit: usize) -> Option<Vec<CompactOp>> {
    if ops_use_ge(&ops, *next_priv) {
        (*next_priv as usize + 4 <= limit).then_some(())?;
        *next_priv += 4;
    }
    Some(ops)
}

/// Decouple bounded inner WCCs out of an otherwise unbounded `CallNode`.
#[allow(clippy::too_many_arguments)]
pub(crate) fn try_partial_wcc_split<F: Fn(&[CompactOp], Option<u32>) -> Option<MacroBound>>(
    timer: u32,
    guard: Option<u32>,
    counter: Option<u32>,
    pruned: &[CompactOp],
    mut next_priv: u32,
    limit: usize,
    certify_single: F,
) -> Option<PartialWccSplit> {
    let (wccs, guard_wcc) = split_flat_call_wccs(pruned, next_priv as usize, guard);
    (wccs.len() >= 2).then_some(())?;
    let mk = |prefix_flat, calls, suffix_flat, next_priv| PartialWccSplit {
        prefix_flat,
        calls,
        suffix_flat,
        next_priv,
    };
    if let Some(gi) = guard_wcc {
        (next_priv as usize + 8 <= limit).then_some(())?;
        let g_wcc = &wccs[gi];
        let other: Vec<_> = wccs
            .iter()
            .enumerate()
            .filter(|&(i, _)| i != gi)
            .flat_map(|(_, w)| w.iter().copied())
            .collect();
        let (gb, ob) = (certify_single(g_wcc, guard), certify_single(&other, None));
        (gb.is_some() || ob.is_some()).then_some(())?;
        let p_tmp = next_priv + 1;
        next_priv += 4;
        let (mut pre, mut calls, mut suf) = (Vec::new(), SmallVec::new(), Vec::new());
        if let Some(b) = gb {
            let m = emit_macro_pub(timer, guard, Some(p_tmp), g_wcc, b, next_priv);
            pre.extend(alloc_emit(m, &mut next_priv, limit)?);
            calls.push((p_tmp, None, counter, other));
        } else if let Some(b) = ob {
            calls.push((timer, guard, Some(p_tmp), g_wcc.clone()));
            let m = emit_macro_pub(p_tmp, None, counter, &other, b, next_priv);
            suf.extend(alloc_emit(m, &mut next_priv, limit)?);
        }
        return Some(mk(pre, calls, suf, next_priv));
    }
    let (mut k1, mut khi, mut rem) = (Vec::new(), Vec::new(), Vec::new());
    for wcc in wccs {
        match certify_single(&wcc, None) {
            Some(b) if b.passes == 0 => {}
            Some(b) if b.passes == 1 && b.full => k1.extend(wcc),
            Some(b) if b.full => khi.push((wcc, b)),
            _ => rem.extend(wcc),
        }
    }
    (!rem.is_empty()).then_some(())?;
    if !k1.is_empty() {
        let m = emit_k1_unguarded_prefix(timer, guard, &k1, next_priv);
        let pre = alloc_emit(m, &mut next_priv, limit)?;
        khi.into_iter().for_each(|(ops, _)| rem.extend(ops));
        return Some(mk(
            pre,
            smallvec![(timer, guard, counter, rem)],
            Vec::new(),
            next_priv,
        ));
    }
    (!khi.is_empty() && next_priv as usize + 8 <= limit).then_some(())?;
    let (t_copy, t_rem) = (next_priv + 1, next_priv + 2);
    next_priv += 4;
    let g_sl: SmallVec<[u32; 1]> = guard.into_iter().collect();
    let mut pre = vec![CompactOp::from_slices(&[timer], &g_sl, &[t_copy, t_rem])];
    let (mut b_ops, mut max_p) = (Vec::new(), 0usize);
    for (ops, b) in khi {
        (max_p, _) = (max_p.max(b.passes), b_ops.extend(ops));
    }
    let m = emit_macro_pub(
        t_copy,
        guard,
        None,
        &b_ops,
        MacroBound {
            passes: max_p,
            full: true,
        },
        next_priv,
    );
    pre.extend(alloc_emit(m, &mut next_priv, limit)?);
    Some(mk(
        pre,
        smallvec![(t_rem, guard, counter, rem)],
        Vec::new(),
        next_priv,
    ))
}
