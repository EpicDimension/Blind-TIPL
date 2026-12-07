use crate::ir::CompactOp;
use rustc_hash::FxHashSet;
use smallvec::SmallVec;
use std::cmp::Ordering;

pub const MAX_COEXISTENCE_PASSES: usize = 32;
const MAX_RANK: usize = 4;

/// Rank-4 non-coexistence prefix certificate for an L0 flat region.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CoexistencePrefix {
    /// Number of full original passes required before entering the pruned tail.
    pub steps: usize,
    /// Bitset over instruction indices `0..ops.len()`: bit `pc` is 1 iff `ops[pc]` survives.
    pub keep: Vec<u64>,
}

impl CoexistencePrefix {
    #[must_use]
    pub fn prunes(&self, op_count: usize) -> bool {
        self.retained_count(op_count) < op_count
    }

    #[must_use]
    pub fn retained_count(&self, op_count: usize) -> usize {
        let (full, rem) = (op_count / 64, op_count % 64);
        let s: usize = self
            .keep
            .iter()
            .take(full)
            .map(|w| w.count_ones() as usize)
            .sum();
        let mask = if rem > 0 { (1u64 << rem) - 1 } else { 0 };
        s + self
            .keep
            .get(full)
            .map_or(0, |&w| (w & mask).count_ones() as usize)
    }

    #[must_use]
    pub fn select(&self, ops: &[CompactOp]) -> Vec<CompactOp> {
        ops.iter()
            .enumerate()
            .filter_map(|(pc, &op)| {
                let w = self.keep.get(pc / 64).copied().unwrap_or(0);
                (((w >> (pc % 64)) & 1) != 0).then_some(op)
            })
            .collect()
    }
}

fn minimal_antichain<T: Copy + Eq>(
    mut items: Vec<T>,
    rank_fn: impl Fn(&T) -> usize,
    cmp_fn: impl Fn(&T, &T) -> Ordering,
    sub_fn: impl Fn(&T, &T) -> bool,
) -> Vec<T> {
    items.retain(|x| rank_fn(x) <= MAX_RANK);
    items.sort_unstable_by(cmp_fn);
    items.dedup();
    let (mut out, mut start, mut rank) = (Vec::with_capacity(items.len()), 0usize, 0usize);
    for x in items {
        let r = rank_fn(&x);
        if r != rank {
            (rank, start) = (r, out.len());
        }
        if !out[..start].iter().any(|old| sub_fn(old, &x)) {
            out.push(x);
        }
    }
    out
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
struct Inline64 {
    zeros: u64,
    facts: Vec<u64>,
}

fn min_masks(v: Vec<u64>) -> Vec<u64> {
    minimal_antichain(
        v,
        |x| x.count_ones() as usize,
        |a, b| (a.count_ones(), *a).cmp(&(b.count_ones(), *b)),
        |a, b| (b & a) == *a,
    )
}

impl Inline64 {
    fn permits(&self, req: u64) -> bool {
        (self.zeros & req) == 0 && self.facts.iter().all(|&b| (req & b) != b)
    }

    fn transfer(&self, s: u64, g: u64, t: u64) -> Self {
        let r = s | g;
        if !self.permits(r) {
            return self.clone();
        }
        let out_z = (self.zeros & !t) | if g == 0 && s.count_ones() == 1 { s } else { 0 };
        let written = s | t;
        let (mut same, mut a, mut b) = (Vec::new(), Vec::new(), Vec::new());
        for &v in &self.facts {
            let stable = (v & written) == 0;
            if stable {
                same.push(v);
            } else if (v & out_z) == 0 {
                a.push(v);
            }
            if (v & t) == 0 {
                let red = v & !r;
                if (red & out_z) == 0 && !(stable && red == v) {
                    b.push(red);
                }
            }
        }
        let mut tz = self.zeros & t;
        while tz != 0 {
            let lsb = tz.isolate_lowest_one();
            a.push(lsb);
            tz ^= lsb;
        }
        if (r & out_z) == 0 {
            a.push(r);
        }
        if (s & out_z) == 0 {
            b.push(s);
        }
        let (a, b) = (min_masks(a), min_masks(b));
        let lookup = b.len() > 16 && a.iter().any(|&v| v.count_ones() == 4);
        let idx: FxHashSet<u64> = if lookup {
            b.iter().copied().collect()
        } else {
            FxHashSet::default()
        };
        for &left in &a {
            if lookup && left.count_ones() == 4 {
                let (mut found, mut sub) = (idx.contains(&0), left);
                while sub != 0 && !found {
                    (found, sub) = (idx.contains(&sub), (sub - 1) & left);
                }
                if found {
                    same.push(left);
                }
            } else {
                same.extend(
                    b.iter()
                        .map(|&right| left | right)
                        .filter(|&u| u.count_ones() <= 4),
                );
            }
        }
        Self {
            zeros: out_z,
            facts: min_masks(same),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Default)]
struct Clause {
    vars: [u32; MAX_RANK],
    len: u8,
}

impl Clause {
    fn from_slice(xs: &[u32]) -> Option<Self> {
        let (mut vars, mut len) = ([0u32; MAX_RANK], 0usize);
        for &x in xs {
            if !vars[..len].contains(&x) {
                if len == MAX_RANK {
                    return None;
                }
                (vars[len], len) = (x, len + 1);
            }
        }
        vars[..len].sort_unstable();
        Some(Self {
            vars,
            len: len as u8,
        })
    }
    fn sl(&self) -> &[u32] {
        &self.vars[..self.len as usize]
    }
    fn has(&self, v: u32) -> bool {
        self.sl().binary_search(&v).is_ok()
    }
    fn subset_of(&self, other: &Self) -> bool {
        self.sl().iter().all(|&v| other.has(v))
    }
    fn unite(&self, other: &Self) -> Option<Self> {
        let (sa, sb, mut i, mut j, mut out) = (self.sl(), other.sl(), 0, 0, Self::default());
        while i < sa.len() || j < sb.len() {
            let v = if j == sb.len() || (i < sa.len() && sa[i] < sb[j]) {
                i += 1;
                sa[i - 1]
            } else if i == sa.len() || sb[j] < sa[i] {
                j += 1;
                sb[j - 1]
            } else {
                (i, j) = (i + 1, j + 1);
                sa[i - 1]
            };
            if out.len as usize == MAX_RANK {
                return None;
            }
            (out.vars[out.len as usize], out.len) = (v, out.len + 1);
        }
        Some(out)
    }
}

fn min_clauses(cs: Vec<Clause>) -> Vec<Clause> {
    minimal_antichain(
        cs,
        |c| c.len as usize,
        |a, b| a.len.cmp(&b.len).then_with(|| a.sl().cmp(b.sl())),
        |a, b| a.subset_of(b),
    )
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct Large {
    zeros: Vec<u64>,
    facts: Vec<Clause>,
}

impl Large {
    fn is_zero(&self, v: u32) -> bool {
        ((self.zeros[v as usize / 64] >> (v % 64)) & 1) != 0
    }
    fn hits_zero(&self, c: &Clause) -> bool {
        c.sl().iter().any(|&v| self.is_zero(v))
    }
    fn permits(&self, req: &Clause) -> bool {
        !self.hits_zero(req) && self.facts.iter().all(|bad| !bad.subset_of(req))
    }
    fn transfer(&self, s: Clause, g: Clause, t: Clause) -> Self {
        let r = s.unite(&g).expect("disjoint L0 roles <= 4 vars");
        if !self.permits(&r) {
            return self.clone();
        }
        let mut out = Self {
            zeros: self.zeros.clone(),
            facts: Vec::new(),
        };
        for &v in t.sl() {
            out.zeros[v as usize / 64] &= !(1u64 << (v % 64));
        }
        if g.len == 0 && s.len == 1 {
            out.zeros[s.vars[0] as usize / 64] |= 1u64 << (s.vars[0] % 64);
        }
        let written = s.unite(&t).expect("disjoint L0 roles <= 4 vars");
        let (mut same, mut a, mut b) = (Vec::new(), Vec::new(), Vec::new());
        for &bad in &self.facts {
            let stable = !bad.sl().iter().any(|&v| written.has(v));
            if stable {
                same.push(bad);
            } else if !out.hits_zero(&bad) {
                a.push(bad);
            }
            if !bad.sl().iter().any(|&v| t.has(v)) {
                let mut red = Clause::default();
                for &v in bad.sl().iter().filter(|&&v| !r.has(v)) {
                    (red.vars[red.len as usize], red.len) = (v, red.len + 1);
                }
                if !out.hits_zero(&red) && !(stable && red == bad) {
                    b.push(red);
                }
            }
        }
        for &v in t.sl() {
            if self.is_zero(v) {
                a.push(Clause {
                    vars: [v, 0, 0, 0],
                    len: 1,
                });
            }
        }
        if !out.hits_zero(&r) {
            a.push(r);
        }
        if !out.hits_zero(&s) {
            b.push(s);
        }
        let (a, b) = (min_clauses(a), min_clauses(b));
        let lookup = b.len() > 16 && a.iter().any(|c| c.len == 4);
        let idx: FxHashSet<Clause> = if lookup {
            b.iter().copied().collect()
        } else {
            FxHashSet::default()
        };
        for left in &a {
            if lookup && left.len == 4 {
                let hit = (0u8..16).any(|bits| {
                    let mut sub = Clause::default();
                    for i in (0..4).filter(|i| (bits >> i) & 1 != 0) {
                        (sub.vars[sub.len as usize], sub.len) = (left.vars[i], sub.len + 1);
                    }
                    idx.contains(&sub)
                });
                if hit {
                    same.push(*left);
                }
            } else {
                same.extend(b.iter().filter_map(|right| left.unite(right)));
            }
        }
        out.facts = min_clauses(same);
        out
    }
}

fn cook_loop<S: Clone + PartialEq, R>(
    mut state: S,
    rows: &[R],
    mut step: impl FnMut(&S, &R) -> S,
    mut permits: impl FnMut(&S, &R) -> bool,
) -> Option<CoexistencePrefix> {
    let mut steps = 0usize;
    loop {
        let next = rows.iter().fold(state.clone(), |acc, row| step(&acc, row));
        if next == state {
            break;
        }
        if steps == MAX_COEXISTENCE_PASSES {
            return None;
        }
        (state, steps) = (next, steps + 1);
    }
    let mut keep = vec![0u64; rows.len().div_ceil(64).max(1)];
    for (pc, row) in rows.iter().enumerate() {
        if permits(&state, row) {
            keep[pc / 64] |= 1u64 << (pc % 64);
        }
        state = step(&state, row);
    }
    Some(CoexistencePrefix { steps, keep })
}

fn op_vars(op: &CompactOp) -> impl Iterator<Item = u32> + '_ {
    op.src_slice()
        .iter()
        .chain(op.guard_slice())
        .chain(op.target_slice())
        .copied()
}

/// Compute the deterministic rank-4 non-coexistence prefix certificate for `ops`.
#[must_use]
pub fn cook_coexistence(ops: &[CompactOp], width: usize) -> Option<CoexistencePrefix> {
    if ops.is_empty() {
        return Some(CoexistencePrefix {
            steps: 0,
            keep: vec![0u64],
        });
    }
    let mut max_v = 0u32;
    for op in ops {
        if !(1..=2).contains(&op.nsrc) || op.nguard > 2 || op.ntarget > 2 {
            return None;
        }
        let (mut all, mut cnt) = ([0u32; 6], 0usize);
        for v in op_vars(op) {
            (max_v, all[cnt], cnt) = (max_v.max(v), v, cnt + 1);
        }
        all[..cnt].sort_unstable();
        if all[..cnt].windows(2).any(|w| w[0] == w[1]) {
            return None;
        }
    }
    let pack = |list: &[CompactOp]| {
        let m = |xs: &[u32]| xs.iter().fold(0u64, |a, &v| a | (1u64 << v));
        let rows: Vec<_> = list
            .iter()
            .map(|o| (m(o.src_slice()), m(o.guard_slice()), m(o.target_slice())))
            .collect();
        cook_loop(
            Inline64::default(),
            &rows,
            |st, &(s, g, t)| st.transfer(s, g, t),
            |st, &(s, g, _)| st.permits(s | g),
        )
    };
    if width <= 64 && (max_v as usize) < 64 {
        return pack(ops);
    }
    let mut vars: Vec<u32> = ops.iter().flat_map(op_vars).collect();
    vars.sort_unstable();
    vars.dedup();
    let map_sl = |sl: &[u32]| -> SmallVec<[u32; 2]> {
        sl.iter()
            .map(|v| vars.binary_search(v).unwrap() as u32)
            .collect()
    };
    if vars.len() <= 64 {
        let remapped: Vec<CompactOp> = ops
            .iter()
            .map(|o| {
                CompactOp::from_slices(
                    &map_sl(o.src_slice()),
                    &map_sl(o.guard_slice()),
                    &map_sl(o.target_slice()),
                )
            })
            .collect();
        return pack(&remapped);
    }
    let parsed: Vec<_> = ops
        .iter()
        .map(|o| {
            Some((
                Clause::from_slice(&map_sl(o.src_slice()))?,
                Clause::from_slice(&map_sl(o.guard_slice()))?,
                Clause::from_slice(&map_sl(o.target_slice()))?,
            ))
        })
        .collect::<Option<Vec<_>>>()?;
    let init = Large {
        zeros: vec![0u64; vars.len().div_ceil(64).max(1)],
        facts: Vec::new(),
    };
    cook_loop(
        init,
        &parsed,
        |st, &(s, g, t)| st.transfer(s, g, t),
        |st, &(s, g, _)| s.unite(&g).is_some_and(|r| st.permits(&r)),
    )
}

/// Return a rank-4 coexistence prefix certificate iff it prunes at least one instruction.
#[must_use]
pub fn recognize_coexistence(ops: &[CompactOp], width: usize) -> Option<CoexistencePrefix> {
    let cert = cook_coexistence(ops, width)?;
    cert.prunes(ops.len()).then_some(cert)
}

/// Peel `steps` original passes via rank-4 non-coexistence and return `(steps, surviving_ops)`.
#[must_use]
pub fn prune_coexistence_prefix(
    ops: &[CompactOp],
    width: usize,
) -> Option<(usize, Vec<CompactOp>)> {
    let cert = recognize_coexistence(ops, width)?;
    Some((cert.steps, cert.select(ops)))
}
