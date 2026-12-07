use blind_ir::CompactOp;
use smallvec::{smallvec, SmallVec};

use crate::hierarchy::macro_lower::{
    certify_flat_callee_bound_priv_pub, emit_k1_unguarded_prefix, emit_macro_pub, ops_use_ge,
    MacroBound,
};

const MAX_SYM_VARS: usize = 10;
const MAX_SYM_OPS: usize = 24;
const MAX_SYM_CONES: usize = 96;
const MAX_CONSTRAINTS: usize = 12;
const MAX_IDEM_K: usize = 3;

type LinForm = [i64; MAX_SYM_VARS];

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
    let mut flags_s = [0u8; 128];
    let mut flags_v;
    let flags: &mut [u8] = if width <= 128 {
        &mut flags_s[..width]
    } else {
        flags_v = vec![0u8; width];
        &mut flags_v
    };
    for op in ops {
        for &v in op.src_slice() {
            if let Some(f) = flags.get_mut(v as usize) {
                *f |= 3;
            }
        }
        for &v in op.guard_slice() {
            if let Some(f) = flags.get_mut(v as usize) {
                *f |= 2;
            }
        }
        for &v in op.target_slice() {
            if let Some(f) = flags.get_mut(v as usize) {
                *f |= 1;
            }
        }
    }
    let mut par_s = [0usize; 32];
    let mut par_v;
    let parent: &mut [usize] = if n <= 32 {
        for (i, slot) in par_s[..n].iter_mut().enumerate() {
            *slot = i;
        }
        &mut par_s[..n]
    } else {
        par_v = (0..n).collect::<Vec<_>>();
        &mut par_v
    };
    let mut fo_s = [usize::MAX; 128];
    let mut fo_v;
    let first_op: &mut [usize] = if width <= 128 {
        &mut fo_s[..width]
    } else {
        fo_v = vec![usize::MAX; width];
        &mut fo_v
    };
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
                    let (ra, rb) = (find(parent, i), find(parent, first_op[vi]));
                    parent[rb] = ra;
                }
            }
        }
    }
    let r0 = find(parent, 0);
    if (1..n).all(|i| find(parent, i) == r0) {
        let gw = call_guard.and_then(|g| {
            let gi = g as usize;
            (gi < width && flags[gi] == 3 && first_op[gi] != usize::MAX).then_some(0)
        });
        return (vec![ops.to_vec()], gw);
    }
    let (mut r2i, mut wccs) = (vec![usize::MAX; n], Vec::new());
    for (i, &op) in ops.iter().enumerate() {
        let r = find(parent, i);
        if r2i[r] == usize::MAX {
            r2i[r] = wccs.len();
            wccs.push(Vec::new());
        }
        wccs[r2i[r]].push(op);
    }
    let gw = call_guard.and_then(|g| {
        let gi = g as usize;
        (gi < width && flags[gi] == 3 && first_op[gi] != usize::MAX)
            .then(|| r2i[find(parent, first_op[gi])])
    });
    (wccs, gw)
}

#[inline]
fn lin_all(f: &LinForm, w: usize, pred: fn(i64) -> bool) -> bool {
    f[..w].iter().all(|&x| pred(x))
}
#[inline]
fn lin_bin(a: &LinForm, b: &LinForm, w: usize, sign_b: i64) -> Option<LinForm> {
    let mut out = [0i64; MAX_SYM_VARS];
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
    let mut g = 0u64;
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
    let mut out = [0i64; MAX_SYM_VARS];
    for i in 0..w {
        out[i] = f[i] / (g as i64);
    }
    out
}

#[derive(Clone, Debug)]
struct SymCone {
    w: usize,
    st: [LinForm; MAX_SYM_VARS],
    prev: [LinForm; MAX_SYM_VARS],
    ge: SmallVec<[LinForm; 2]>,
    gt: SmallVec<[LinForm; 2]>,
}

impl SymCone {
    fn new(w: usize) -> Self {
        let mut st = [[0i64; MAX_SYM_VARS]; MAX_SYM_VARS];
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
        if total == 0 {
            return false;
        }
        let get = |i: usize| -> &LinForm {
            if i < n_ge {
                &self.ge[i]
            } else {
                &self.gt[i - n_ge]
            }
        };
        for i in 0..total {
            let ci = get(i);
            if (0..w).all(|k| f[k] >= ci[k]) {
                return true;
            }
        }
        for i in 0..total {
            let ci = get(i);
            for j in i..total {
                let cj = get(j);
                if (0..w).all(|k| ci[k].checked_add(cj[k]).is_some_and(|s| f[k] >= s)) {
                    return true;
                }
            }
        }
        false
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
            let mut repl = [0i64; MAX_SYM_VARS];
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
    // Test active (guard > 0) leaves first so failing trees abort immediately on leaf #1.
    for (leaf, sf) in leaves.into_iter().rev() {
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

/// Fast zero-alloc concrete counterexample filter (`~50 ns`):
/// returns `false` ONLY when a concrete valid input inside the initial cone provably fails
/// to stop or stabilize within `MAX_IDEM_K` passes (100% sound, zero false rejections).
fn concrete_idem_prefilter(
    active_ops: &[CompactOp],
    active_vars: &[u32],
    writes_sink: &[bool],
    guard_local: Option<usize>,
    priv_base: usize,
) -> bool {
    // Exponentially-spaced & alternating-ratio seeds immediately expose countdown/Euclidean
    // loops (`a -= b` drains in >= 10 passes > MAX_IDEM_K) in ~40 ns with zero false rejections.
    const SEEDS: [[u64; MAX_SYM_VARS]; 4] = [
        [
            1,
            13,
            169,
            2_197,
            28_561,
            371_293,
            4_826_809,
            62_748_517,
            815_730_721,
            10_604_499_373,
        ],
        [
            10_604_499_373,
            815_730_721,
            62_748_517,
            4_826_809,
            371_293,
            28_561,
            2_197,
            169,
            13,
            1,
        ],
        [17, 17_011, 31, 31_013, 53, 53_017, 71, 71_023, 97, 97_039],
        [17_011, 17, 31_013, 31, 53_017, 53, 71_023, 71, 97_039, 97],
    ];
    let w = active_vars.len();
    'seed: for seed in &SEEDS {
        let mut st = [0u64; MAX_SYM_VARS];
        for (li, &pv) in active_vars.iter().enumerate() {
            st[li] = if (pv as usize) >= priv_base {
                u64::from((pv as usize - priv_base).is_multiple_of(4))
            } else {
                seed[li]
            };
        }
        if guard_local.is_some_and(|g| st[g] == 0) {
            continue;
        }
        let mut ok = false;
        for pass in 1..=(MAX_IDEM_K + 1) {
            let before = st;
            let mut sink_fired = false;
            for (op, &ws) in active_ops.iter().zip(writes_sink) {
                if op.guard_slice().iter().any(|&g| st[g as usize] == 0) {
                    continue;
                }
                let amt = if op.is_delta() {
                    let (a, b) = (op.sources[0] as usize, op.sources[1] as usize);
                    let m = st[a].min(st[b]);
                    if m == 0 {
                        continue;
                    }
                    st[a] -= m;
                    st[b] -= m;
                    m
                } else {
                    let s = op.sources[0] as usize;
                    let m = core::mem::replace(&mut st[s], 0);
                    if m == 0 {
                        continue;
                    }
                    m
                };
                sink_fired |= ws;
                for &t in op.target_slice() {
                    let Some(nv) = st[t as usize].checked_add(amt) else {
                        continue 'seed;
                    };
                    st[t as usize] = nv;
                }
            }
            if guard_local.is_some_and(|g| st[g] == 0) {
                if pass <= MAX_IDEM_K {
                    ok = true;
                }
                break;
            }
            if !sink_fired && st[..w] == before[..w] {
                ok = true;
                break;
            }
        }
        if !ok {
            return false;
        }
    }
    true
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
    if !concrete_idem_prefilter(active_ops, active_vars, writes_sink, guard_local, priv_base) {
        return None;
    }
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
#[allow(clippy::too_many_arguments)]
pub(crate) fn certify_wcc_or_state_idempotent<
    F: Fn(&[CompactOp], Option<u32>) -> Option<MacroBound>,
>(
    pruned: &[CompactOp],
    width: usize,
    call_guard: Option<u32>,
    priv_base: usize,
    active_vars: &[u32],
    active_ops: &[CompactOp],
    writes_sink: &[bool],
    gl: Option<usize>,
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
    certify_state_idempotent_bound(active_ops, active_vars, writes_sink, gl, priv_base)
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

/// Fast depth-1 `is_macro_lowerable` check directly on `region.items` without flattening or emit.
#[must_use]
pub(crate) fn is_macro_lowerable_depth1(
    region: &blind_ir::RegionIr,
    max_emitted: usize,
    max_private: usize,
) -> bool {
    let (mut emitted, mut next_priv, mut any_call) = (0usize, region.width as u32, false);
    let priv_lim = (region.width + max_private).min(128);
    for item in &region.items {
        match item {
            blind_ir::RegionItem::FlatBlock(ops) => emitted += ops.len(),
            blind_ir::RegionItem::CallNode {
                timer,
                guard,
                counter,
                child,
                local_to_parent,
            } => {
                let Some(cops) = child.flat_ops() else {
                    return false;
                };
                if local_to_parent.contains(timer)
                    || counter.is_some_and(|c| c == *timer || local_to_parent.contains(&c))
                    || guard.is_some_and(|g| g == *timer || *counter == Some(g))
                {
                    return false;
                }
                let local_guard = guard.and_then(|g| {
                    local_to_parent
                        .iter()
                        .position(|&p| p == g)
                        .map(|i| i as u32)
                });
                let Some((pruned, mb)) =
                    certify_flat_callee_bound_priv_pub(cops, child.width, local_guard, usize::MAX)
                else {
                    return false;
                };
                let (mlen, uses_priv) = if mb.passes == 0 {
                    (1, false)
                } else if mb.passes == 1 && mb.full {
                    let gates = (1u128 << *timer) | guard.map_or(0, |g| 1u128 << g);
                    let direct = pruned.iter().all(|op| {
                        let s = op
                            .src_slice()
                            .iter()
                            .any(|&v| ((gates >> local_to_parent[v as usize]) & 1) != 0);
                        let t = op
                            .target_slice()
                            .iter()
                            .any(|&v| ((gates >> local_to_parent[v as usize]) & 1) != 0);
                        let gm = op
                            .guard_slice()
                            .iter()
                            .fold(0u128, |m, &v| m | (1u128 << local_to_parent[v as usize]));
                        !s && !t && (gates | gm).count_ones() <= 2
                    });
                    if direct {
                        (pruned.len() + 1, false)
                    } else {
                        let gl: usize = pruned
                            .iter()
                            .map(|o| if o.nguard < 2 { 1 } else { 3 })
                            .sum();
                        (gl + 3, true)
                    }
                } else {
                    let gl: usize = pruned
                        .iter()
                        .map(|o| if o.nguard < 2 { 1 } else { 3 })
                        .sum();
                    ((gl + 3) * mb.passes + 1, true)
                };
                if uses_priv {
                    next_priv += 4;
                }
                emitted += mlen;
                if emitted > max_emitted || (next_priv as usize) > priv_lim {
                    return false;
                }
                any_call = true;
            }
        }
        if emitted > max_emitted {
            return false;
        }
    }
    any_call
}
