use blind_bigint::{Nat, SignedInt};
use blind_codec::{encode, CodecError, Limits, Node, Row};
use blind_ir::CompactOp;
use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;
use std::collections::{BTreeMap, BTreeSet};

use crate::d0::matrix::NatMatrix;
use crate::types::EvalError;

/// Synthesized D0/L0 program realizing a target matrix or leaf-matrix on `0..n`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MatrixSynthesis {
    pub ops: Vec<CompactOp>,
    pub pid: Nat,
    pub width: usize,
    pub auxiliaries: usize,
    pub indexmap: Vec<u32>,
}

#[inline]
pub(crate) fn make_d0_op(src: u32, guards: &[u32], targets: &[u32]) -> CompactOp {
    make_l0_op(&[src], guards, targets)
}

#[inline]
pub(crate) fn make_l0_op(srcs: &[u32], guards: &[u32], targets: &[u32]) -> CompactOp {
    debug_assert!(!srcs.is_empty() && srcs.len() <= 2 && guards.len() <= 2 && targets.len() <= 2);
    let sort2 = |xs: &[u32]| {
        let mut v = SmallVec::<[u32; 2]>::from_slice(xs);
        if v.len() == 2 && v[0] > v[1] {
            v.swap(0, 1);
        }
        v
    };
    CompactOp::from_slices(&sort2(srcs), &sort2(guards), &sort2(targets))
}

#[inline]
pub(crate) fn nat_bit(v: &Nat, bit: u64) -> bool {
    match v {
        Nat::Small(x) => bit < 64 && ((*x >> bit) & 1) != 0,
        Nat::Big(b) => b.bit(bit),
    }
}

#[inline]
fn nat_shr1(v: &Nat) -> Nat {
    match v {
        Nat::Small(x) => Nat::Small(x >> 1),
        Nat::Big(_) => v.div_rem_u64(2).0,
    }
}

pub(crate) fn encode_with_slots(
    ops: Vec<CompactOp>,
    slots: &[u32],
    width: usize,
    max_ops: Option<usize>,
    limits: &Limits,
) -> Result<MatrixSynthesis, EvalError> {
    if max_ops.is_some_and(|l| ops.len() > l) {
        return Err(EvalError::Codec(CodecError::InstructionLimitExceeded));
    }
    if ops.is_empty() {
        return Err(EvalError::InvalidInput(
            "synthesized program must be nonempty".into(),
        ));
    }
    let nodes: Vec<Node> = ops
        .iter()
        .map(|o| Node::Ordinary(Row::new(o.src_slice(), o.guard_slice(), o.target_slice())))
        .collect();
    let (pid, order) = encode(&nodes, limits)?;
    let mut indexmap = Vec::with_capacity(slots.len());
    for &s in slots {
        let pos = order
            .iter()
            .position(|&o| o == s)
            .ok_or_else(|| EvalError::InvalidInput(format!("coord {s} missing")))?;
        indexmap.push(pos as u32);
    }
    Ok(MatrixSynthesis {
        ops,
        pid,
        width,
        auxiliaries: width - slots.len(),
        indexmap,
    })
}

pub(crate) fn encode_synthesis(
    ops: Vec<CompactOp>,
    principal_dim: usize,
    width: usize,
    max_ops: Option<usize>,
) -> Result<MatrixSynthesis, EvalError> {
    let slots: SmallVec<[u32; 16]> = (0..principal_dim as u32).collect();
    encode_with_slots(ops, &slots, width, max_ops, &Limits::d0())
}

struct Builder {
    n: usize,
    ops: Vec<CompactOp>,
    pool: Vec<u32>,
    work: FxHashSet<u32>,
    next_aux: u32,
}

impl Builder {
    fn take(&mut self) -> u32 {
        self.pool.pop().unwrap_or_else(|| {
            self.next_aux += 1;
            self.next_aux - 1
        })
    }
    fn emit(&mut self, srcs: &[u32], dsts: &[u32]) {
        self.ops.push(make_l0_op(srcs, &[], dsts));
        for &v in srcs {
            if self.work.remove(&v) {
                self.pool.push(v);
            }
        }
    }
    fn distribute(&mut self, mut src: u32, mut dsts: Vec<u32>) {
        if dsts.len() < 2 {
            self.emit(&[src], &dsts);
            return;
        }
        let last = dsts.len() - 1;
        if let Some(other) = dsts.iter().position(|&d| d != dsts[last]) {
            dsts.swap(other, last - 1);
        }
        let mut j = 0;
        while j < last - 1 || (j == last - 1 && dsts[j] == dsts[last]) {
            let carry = self.take();
            self.work.insert(carry);
            self.emit(&[src], &[dsts[j], carry]);
            j += 1;
            src = carry;
        }
        self.emit(&[src], &dsts[j..]);
    }
    fn scaled(&mut self, mut src: u32, terms: Vec<(u32, Nat)>) {
        if terms.is_empty() {
            self.emit(&[src], &[]);
            return;
        }
        let mut sum = terms.iter().fold(Nat::ZERO, |a, (_, v)| a.add_ref(v));
        let (mut levels, mut weights) = (Vec::new(), terms.clone());
        while !weights.is_empty() {
            let direct = if weights.len() > 1 {
                sum.sub_u64_checked(1).unwrap_or(Nat::ZERO)
            } else {
                sum.clone()
            };
            let odds: Vec<u32> = weights
                .iter()
                .filter(|(_, v)| nat_bit(v, 0))
                .map(|&(d, _)| d)
                .collect();
            sum = nat_shr1(&sum.sub_u64_checked(odds.len() as u64).unwrap_or(Nat::ZERO));
            levels.push((direct, odds, false));
            if sum.is_zero() {
                break;
            }
            weights.retain_mut(|(_, v)| {
                *v = nat_shr1(v);
                !v.is_zero()
            });
        }
        let mut best = levels.last().unwrap().0.clone();
        for k in (0..levels.len().saturating_sub(1)).rev() {
            let fork = best.add_u64(levels[k].1.len() as u64 + 2);
            levels[k].2 = fork < levels[k].0;
            best = if levels[k].2 {
                fork
            } else {
                levels[k].0.clone()
            };
        }
        for (k, (_, odds, double)) in levels.iter().enumerate() {
            if !double {
                let mut list = Vec::new();
                for (dest, v) in &terms {
                    let sh = (0..k).fold(v.clone(), |acc, _| nat_shr1(&acc));
                    list.extend(core::iter::repeat_n(*dest, sh.to_usize().unwrap_or(0)));
                }
                self.distribute(src, list);
                return;
            }
            let (l, r) = (self.take(), self.take());
            self.work.extend([l, r]);
            let mut dsts = odds.clone();
            dsts.extend([l, r]);
            self.distribute(src, dsts);
            self.emit(&[l], &[r]);
            src = r;
        }
    }
    fn construct(
        &mut self,
        base: &[Vec<SignedInt>],
        order: &[usize],
        fold_cols: bool,
        fold_rows: bool,
    ) {
        let n = self.n;
        let (mut m, mut equal) = (base.to_vec(), vec![Vec::new(); n]);
        if fold_rows {
            let mut reps: BTreeMap<Vec<SignedInt>, usize> = BTreeMap::new();
            for &i in order {
                if m[i].iter().all(SignedInt::is_zero) {
                    continue;
                }
                if let Some(&rep) = reps.get(&m[i]) {
                    equal[rep].push(i);
                    m[i].fill(SignedInt::ZERO);
                } else {
                    reps.insert(m[i].clone(), i);
                }
            }
        }
        if fold_cols {
            let mut reps = BTreeMap::new();
            for &j in order {
                let col: Vec<_> = (0..n).map(|r| m[r][j].clone()).collect();
                if col.iter().all(SignedInt::is_zero) {
                    continue;
                }
                if let Some(&rep) = reps.get(&col) {
                    self.emit(&[j as u32], &[rep as u32]);
                    for row in &mut m {
                        row[j] = SignedInt::ZERO;
                    }
                } else {
                    reps.insert(col, j);
                }
            }
        }
        let (mut mate, mut by_row) = (vec![None; n], BTreeMap::<Vec<SignedInt>, Vec<usize>>::new());
        for &i in order {
            if !m[i].iter().any(SignedInt::is_negative) || !m[i].iter().any(SignedInt::is_positive)
            {
                continue;
            }
            let opp: Vec<_> = m[i].iter().map(SignedInt::neg_ref).collect();
            if let Some(j) = by_row.get_mut(&opp).and_then(Vec::pop) {
                (mate[i], mate[j]) = (Some(j), Some(i));
            } else {
                by_row.entry(m[i].clone()).or_default().push(i);
            }
        }
        let (mut ready, mut pending, mut negative) = (vec![false; n], vec![None; n], vec![None; n]);
        for &j in order {
            let (mut terms, existed) = (Vec::new(), pending[j].is_some());
            for &i in order {
                let v = &m[i][j];
                if v.is_positive() {
                    let dst = if ready[i] {
                        i as u32
                    } else {
                        *pending[i].get_or_insert_with(|| self.take())
                    };
                    terms.push((dst, v.to_nat().unwrap()));
                } else if v.is_negative() && mate[i].is_none() {
                    let nr = *negative[i].get_or_insert_with(|| self.take());
                    terms.push((nr, v.neg_ref().to_nat().unwrap()));
                }
            }
            let diag1 =
                terms.len() == 1 && m[j][j] == SignedInt::ONE && pending[j] == Some(terms[0].0);
            if diag1 && !existed {
                pending[j] = None;
            } else if !diag1 {
                self.scaled(j as u32, terms);
            }
            ready[j] = true;
            if let Some(p) = pending[j].take() {
                self.emit(&[p], &[j as u32]);
                self.pool.push(p);
            }
        }
        for &i in order {
            if let Some(mi) = mate[i].filter(|&mi| mi > i) {
                self.emit(&[i as u32, mi as u32], &[]);
            }
            if let Some(neg) = negative[i].take() {
                self.emit(&[i as u32, neg], &[]);
                self.emit(&[neg], &[]);
                self.pool.push(neg);
            }
            if !equal[i].is_empty() {
                let last = self.take();
                let mut dsts: Vec<u32> = equal[i].iter().map(|&j| j as u32).collect();
                dsts.push(last);
                self.distribute(i as u32, dsts);
                self.emit(&[last], &[i as u32]);
                self.pool.push(last);
            }
        }
    }
}

fn coalesce_ops(n: usize, ops: &[CompactOp]) -> Vec<CompactOp> {
    let (mut live, mut places, mut result) = (
        (0..n as u32).collect::<FxHashSet<_>>(),
        FxHashMap::default(),
        Vec::new(),
    );
    let place = |pl: &FxHashMap<u32, u32>, v: u32| pl.get(&v).copied().unwrap_or(v);
    for op in ops {
        let (srcs, tgts) = (op.src_slice(), op.target_slice());
        if srcs.iter().any(|v| !live.contains(v)) {
            continue;
        }
        let from: SmallVec<[u32; 2]> = srcs.iter().map(|&v| place(&places, v)).collect();
        let to: SmallVec<[u32; 2]> = tgts.iter().map(|&v| place(&places, v)).collect();
        if srcs.len() == 1 && tgts.len() == 1 && !live.contains(&tgts[0]) {
            places.insert(srcs[0], to[0]);
            places.insert(tgts[0], from[0]);
        } else {
            result.push(make_l0_op(&from, &[], &to));
        }
        if srcs.len() == 1 {
            live.remove(&srcs[0]);
        }
        live.extend(tgts.iter().copied());
    }
    let (mut occupied, mut moves, mut used) = (
        FxHashSet::default(),
        FxHashMap::default(),
        (0..n as u32).collect::<FxHashSet<_>>(),
    );
    for op in &result {
        used.extend(op.src_slice().iter().chain(op.target_slice()).copied());
    }
    for k in 0..n as u32 {
        if live.contains(&k) {
            let c = place(&places, k);
            occupied.insert(c);
            used.insert(c);
            if c != k {
                moves.insert(k, c);
            }
        }
    }
    let mut temp = None;
    while !moves.is_empty() {
        let ready: Vec<_> = moves
            .iter()
            .filter(|(d, _)| !occupied.contains(d))
            .map(|(&d, &s)| (d, s))
            .collect();
        if !ready.is_empty() {
            for (dest, src) in ready {
                result.push(make_l0_op(&[src], &[], &[dest]));
                occupied.remove(&src);
                occupied.insert(dest);
                moves.remove(&dest);
            }
            continue;
        }
        let t = *temp.get_or_insert_with(|| {
            used.iter()
                .filter(|&&v| (v as usize) >= n && !occupied.contains(&v))
                .min()
                .copied()
                .unwrap_or_else(|| (n as u32..).find(|v| !used.contains(v)).unwrap())
        });
        let (&dest, &src) = moves.iter().min_by_key(|(&d, _)| d).unwrap();
        result.push(make_l0_op(&[src], &[], &[t]));
        occupied.remove(&src);
        occupied.insert(t);
        moves.insert(dest, t);
    }
    result
}

fn active_block(a: &[Vec<SignedInt>]) -> Vec<usize> {
    (0..a.len())
        .filter(|&i| {
            (0..a.len()).any(|j| {
                a[i][j]
                    != if i == j {
                        SignedInt::ONE
                    } else {
                        SignedInt::ZERO
                    }
            }) || (0..a.len()).any(|r| r != i && !a[r][i].is_zero())
        })
        .collect()
}

fn symbolic_short_candidates(a: &[Vec<SignedInt>], block: &[usize], out: &mut Vec<Vec<CompactOp>>) {
    let (k, eight) = (block.len(), SignedInt::from_i64(8));
    if k == 0
        || k > 4
        || block.iter().any(|&i| {
            block
                .iter()
                .any(|&j| a[i][j].is_negative() || a[i][j] > eight)
        })
    {
        return;
    }
    let aux_count = if k <= 2 { 2 } else { 1 };
    let names: Vec<u32> = block
        .iter()
        .map(|&i| i as u32)
        .chain((0..aux_count).map(|j| (a.len() + j) as u32))
        .collect();
    let (mut st, mut wanted) = (vec![0u32; k + aux_count], vec![0u32; k + aux_count]);
    for i in 0..k {
        st[i] = 1u32 << (4 * i);
        wanted[i] = block.iter().enumerate().fold(0u32, |acc, (p, &j)| {
            acc + ((a[block[i]][j].to_nat().unwrap().to_u64().unwrap() as u32) << (4 * p))
        });
    }
    fn walk(
        left: usize,
        names: &[u32],
        st: &mut [u32],
        wanted: &[u32],
        path: &mut Vec<CompactOp>,
        found: &mut Vec<Vec<CompactOp>>,
    ) {
        if found.len() >= 32 {
            return;
        }
        if left == 0 {
            if st == wanted {
                found.push(path.clone());
            }
            return;
        }
        for s in 0..names.len() {
            let val = st[s];
            if val == 0 || found.len() >= 32 {
                continue;
            }
            st[s] = 0;
            for d in 0..=names.len() {
                if d == s {
                    continue;
                }
                if d < names.len() {
                    st[d] += val;
                }
                let t1: &[u32] = if d == names.len() { &[] } else { &[names[d]] };
                path.push(make_l0_op(&[names[s]], &[], t1));
                walk(left - 1, names, st, wanted, path, found);
                path.pop();
                if d < names.len() {
                    for e in (d + 1)..names.len() {
                        if e != s && found.len() < 32 {
                            st[e] += val;
                            path.push(make_l0_op(&[names[s]], &[], &[names[d], names[e]]));
                            walk(left - 1, names, st, wanted, path, found);
                            path.pop();
                            st[e] -= val;
                        }
                    }
                    st[d] -= val;
                }
            }
            st[s] = val;
        }
    }
    let (mut path, mut found) = (Vec::new(), Vec::new());
    for depth in 1..=(if k < 4 { 3 } else { 2 }) {
        walk(depth, &names, &mut st, &wanted, &mut path, &mut found);
        if !found.is_empty() {
            break;
        }
    }
    out.extend(found);
}

fn generate_orders(a: &[Vec<SignedInt>]) -> Vec<Vec<usize>> {
    let (n, indices): (_, Vec<usize>) = (a.len(), (0..a.len()).collect());
    let (mut seen, mut orders) = (FxHashSet::default(), Vec::new());
    let mut add = |ord: Vec<usize>| {
        if seen.insert(ord.clone()) {
            orders.push(ord);
        }
    };
    add(indices.clone());
    add(indices.iter().copied().rev().collect());
    let mut block = active_block(a);
    if block.len() <= 3 {
        let rest: Vec<usize> = indices.into_iter().filter(|i| !block.contains(i)).collect();
        fn perm(k: usize, b: &mut [usize], rest: &[usize], add: &mut impl FnMut(Vec<usize>)) {
            if k == b.len() {
                add([b, rest].concat());
                return;
            }
            for i in k..b.len() {
                b.swap(k, i);
                perm(k + 1, b, rest, add);
                b.swap(k, i);
            }
        }
        perm(0, &mut block, &rest, &mut add);
    } else {
        let (mut waiting, mut ordered): (FxHashSet<usize>, _) =
            (indices.into_iter().collect(), Vec::with_capacity(n));
        while !waiting.is_empty() {
            let mut cand: Vec<usize> = waiting.iter().copied().collect();
            cand.sort_unstable();
            let best = *cand
                .iter()
                .max_by_key(|&&i| {
                    cand.iter()
                        .filter(|&&j| j != i)
                        .map(|&j| i64::from(!a[i][j].is_zero()) - i64::from(!a[j][i].is_zero()))
                        .sum::<i64>()
                })
                .unwrap();
            waiting.remove(&best);
            ordered.push(best);
        }
        add(ordered);
    }
    orders
}

pub(crate) fn raw_matrix_candidates(
    n: usize,
    data: &[SignedInt],
    allow_symbolic: bool,
) -> Vec<Vec<CompactOp>> {
    let mut a: Vec<Vec<SignedInt>> = (0..n).map(|r| data[r * n..(r + 1) * n].to_vec()).collect();
    for row in &mut a {
        if !row.iter().any(SignedInt::is_positive) {
            row.fill(SignedInt::ZERO);
        }
    }
    let (mut sr, mut sc) = (BTreeSet::new(), BTreeSet::new());
    let dup_rows = a
        .iter()
        .any(|r| !r.iter().all(SignedInt::is_zero) && !sr.insert(r.as_slice()));
    let dup_cols = (0..n).any(|j| {
        let c: Vec<_> = (0..n).map(|r| a[r][j].clone()).collect();
        !c.iter().all(SignedInt::is_zero) && !sc.insert(c)
    });
    let (mut seen_b, mut candidates) = (FxHashSet::default(), Vec::new());
    let mut keep = |ops: Vec<CompactOp>| {
        if seen_b.insert(ops.clone()) {
            candidates.push(ops);
        }
    };
    for order in &generate_orders(&a) {
        for &fc in &[false, true][..1 + usize::from(dup_cols)] {
            for &fr in &[false, true][..1 + usize::from(dup_rows)] {
                let mut b = Builder {
                    n,
                    ops: Vec::new(),
                    pool: Vec::new(),
                    work: FxHashSet::default(),
                    next_aux: n as u32,
                };
                b.construct(&a, order, fc, fr);
                keep(coalesce_ops(n, &b.ops));
                keep(b.ops);
            }
        }
    }
    if allow_symbolic {
        let mut sym = Vec::new();
        symbolic_short_candidates(&a, &active_block(&a), &mut sym);
        for ops in sym {
            keep(ops);
        }
    }
    candidates.sort_by_key(Vec::len);
    candidates
}

pub(crate) fn finalize_ops_with_clear_and_pad(
    ops: &[CompactOp],
    n: usize,
) -> (Vec<CompactOp>, usize) {
    let (mut used_aux, mut touched) = (Vec::new(), vec![false; n]);
    for op in ops {
        for &v in op
            .src_slice()
            .iter()
            .chain(op.guard_slice())
            .chain(op.target_slice())
        {
            if (v as usize) < n {
                touched[v as usize] = true;
            } else if !used_aux.contains(&v) {
                used_aux.push(v);
            }
        }
    }
    used_aux.sort_unstable();
    let aux_remap: FxHashMap<u32, u32> = used_aux
        .iter()
        .enumerate()
        .map(|(i, &o)| (o, (n + i) as u32))
        .collect();
    let untouched: Vec<u32> = (0..n).filter(|&k| !touched[k]).map(|k| k as u32).collect();
    let num_aux = used_aux.len().max(usize::from(!untouched.is_empty()));
    let width = n + num_aux;
    let mut out: Vec<CompactOp> = ((n as u32)..(width as u32))
        .map(|a| make_d0_op(a, &[], &[]))
        .collect();
    out.extend(
        untouched
            .chunks(2)
            .map(|chunk| make_d0_op(n as u32, &[], chunk)),
    );
    let remap = |xs: &[u32]| {
        xs.iter()
            .map(|&v| aux_remap.get(&v).copied().unwrap_or(v))
            .collect::<SmallVec<[u32; 2]>>()
    };
    out.extend(ops.iter().map(|op| {
        make_l0_op(
            &remap(op.src_slice()),
            &remap(op.guard_slice()),
            &remap(op.target_slice()),
        )
    }));
    (out, width)
}

fn select_best_candidate(
    n: usize,
    data: &[SignedInt],
    max_ops: Option<usize>,
    limits: &Limits,
    allow_sym: bool,
) -> Result<MatrixSynthesis, EvalError> {
    let finalized: Vec<_> = raw_matrix_candidates(n, data, allow_sym)
        .into_iter()
        .map(|c| finalize_ops_with_clear_and_pad(&c, n))
        .collect();
    let min_len = finalized
        .iter()
        .map(|(ops, _)| ops.len())
        .min()
        .unwrap_or(usize::MAX);
    let slots: SmallVec<[u32; 16]> = (0..n as u32).collect();
    let mut best: Option<MatrixSynthesis> = None;
    for (ops, width) in finalized {
        if max_ops.is_some_and(|l| ops.len() > l) || ops.len() > min_len + 4 {
            continue;
        }
        if let Ok(syn) = encode_with_slots(ops, &slots, width, max_ops, limits) {
            if best.as_ref().is_none_or(|b| {
                syn.pid < b.pid || (syn.pid == b.pid && syn.ops.len() < b.ops.len())
            }) {
                best = Some(syn);
            }
        }
    }
    best.ok_or(EvalError::Codec(CodecError::InstructionLimitExceeded))
}

pub fn synthesize_matrix(
    mat: &NatMatrix,
    max_ops: Option<usize>,
) -> Result<MatrixSynthesis, EvalError> {
    if mat.rows != mat.cols || mat.rows == 0 {
        return Err(EvalError::InvalidInput(format!(
            "bad shape {}x{}",
            mat.rows, mat.cols
        )));
    }
    select_best_candidate(
        mat.rows,
        &mat.data.iter().map(SignedInt::from_nat).collect::<Vec<_>>(),
        max_ops,
        &Limits::d0(),
        true,
    )
}

pub fn synthesize_signed_matrix(
    n: usize,
    data: &[i64],
    max_ops: Option<usize>,
) -> Result<MatrixSynthesis, EvalError> {
    if n == 0 || data.len() != n * n {
        return Err(EvalError::InvalidInput(format!(
            "bad signed n={n} len={}",
            data.len()
        )));
    }
    select_best_candidate(
        n,
        &data
            .iter()
            .copied()
            .map(SignedInt::from_i64)
            .collect::<Vec<_>>(),
        max_ops,
        &Limits::l0(),
        false,
    )
}

#[derive(Clone, Copy, PartialEq, Eq, Hash)]
struct FlatMat4([u128; 16]);

#[must_use]
pub fn shortest_matrix_word(
    mat: &NatMatrix,
    max_states: usize,
    max_len: Option<usize>,
) -> Option<MatrixSynthesis> {
    let n = mat.rows;
    if mat.rows != mat.cols
        || n == 0
        || n > 4
        || max_states == 0
        || max_len == Some(0)
        || (0..n).all(|r| (0..n).any(|c| !mat.get(r, c).is_zero()))
    {
        return None;
    }
    let mut target = FlatMat4([0u128; 16]);
    for (r, row) in (0..n).map(|r| (r, 0..n)) {
        for c in row {
            target.0[r * n + c] = mat.get(r, c).to_u128()?;
        }
    }
    if n == 1 {
        return encode_synthesis(vec![make_d0_op(0, &[], &[])], 1, 1, max_len).ok();
    }
    let mut init = FlatMat4([0u128; 16]);
    for i in 0..n {
        init.0[i * n + i] = 1;
    }
    let mut actions = Vec::new();
    for s in 0..n as u32 {
        actions.push(make_d0_op(s, &[], &[]));
        for d in 0..n as u32 {
            if d == s {
                continue;
            }
            actions.push(make_d0_op(s, &[], &[d]));
            for e in (d + 1)..n as u32 {
                if e != s {
                    actions.push(make_d0_op(s, &[], &[d, e]));
                }
            }
        }
    }
    let mut visited = FxHashMap::default();
    visited.insert(init, 0usize);
    let mut nodes = vec![(init, usize::MAX, actions[0], 0usize)];
    let mut head = 0;
    while let Some(&(cur, _, _, depth)) = nodes.get(head) {
        if max_len.is_some_and(|ml| depth >= ml) {
            head += 1;
            continue;
        }
        'op: for &op in &actions {
            let s_off = (op.sources[0] as usize) * n;
            if (0..n).all(|c| cur.0[s_off + c] == 0) {
                continue;
            }
            let mut next = cur;
            for &d in op.target_slice() {
                for c in 0..n {
                    let Some(v) = next.0[(d as usize) * n + c].checked_add(cur.0[s_off + c]) else {
                        continue 'op;
                    };
                    next.0[(d as usize) * n + c] = v;
                }
            }
            next.0[s_off..s_off + n].fill(0);
            if next == target {
                let (mut ops, mut p) = (vec![op], head);
                while p != 0 && p != usize::MAX {
                    ops.push(nodes[p].2);
                    p = nodes[p].1;
                }
                ops.reverse();
                let mut touched = [false; 4];
                for op in &ops {
                    touched[op.sources[0] as usize] = true;
                    for &d in op.target_slice() {
                        touched[d as usize] = true;
                    }
                }
                if let Some(z) = (0..n).find(|&r| (0..n).all(|c| mat.get(r, c).is_zero())) {
                    for (k, &is_t) in touched.iter().enumerate().take(n) {
                        if !is_t {
                            ops.push(make_d0_op(k as u32, &[], &[z as u32]));
                            ops.push(make_d0_op(z as u32, &[], &[k as u32]));
                        }
                    }
                }
                return encode_synthesis(ops, n, n, max_len).ok();
            }
            if let std::collections::hash_map::Entry::Vacant(e) = visited.entry(next) {
                if nodes.len() >= max_states {
                    return None;
                }
                e.insert(nodes.len());
                nodes.push((next, head, op, depth + 1));
            }
        }
        head += 1;
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::literal::eval_region_literal;
    use blind_bigint::BitBudget;
    use blind_codec::decode;
    use blind_ir::lower_tree;

    fn mat_u64(n: usize, e: &[u64]) -> NatMatrix {
        NatMatrix::from_dense(n, n, e.iter().copied().map(Nat::from_u64).collect())
    }
    fn check_eval(n: usize, syn: &MatrixSynthesis, lim: &Limits, inp: &[u64], exp: &[Nat]) {
        let ir = lower_tree(&decode(&syn.pid, lim, None).unwrap()).unwrap();
        let mut st = vec![Nat::from_u64(77); syn.width];
        for k in 0..n {
            st[syn.indexmap[k] as usize] = Nat::from_u64(inp[k]);
        }
        let res = eval_region_literal(&ir, &st, &Nat::ONE, None, &BitBudget::default()).unwrap();
        for (k, e) in exp.iter().enumerate() {
            assert_eq!(&res.values[syn.indexmap[k] as usize], e);
        }
        assert!(res
            .values
            .iter()
            .enumerate()
            .all(|(v, val)| { syn.indexmap.contains(&(v as u32)) || val.is_zero() }));
    }
    fn verify_nat(mat: &NatMatrix, syn: &MatrixSynthesis, inputs: &[&[u64]]) {
        let (n, budget) = (mat.rows, BitBudget::default());
        assert_eq!((syn.indexmap.len(), syn.width), (n, n + syn.auxiliaries));
        let compiled = NatMatrix::from_d0_ops(&syn.ops, syn.width);
        for (r, c) in (0..syn.width).flat_map(|r| (0..syn.width).map(move |c| (r, c))) {
            let want = if r < n && c < n {
                mat.get(r, c)
            } else {
                &Nat::ZERO
            };
            assert_eq!(compiled.get(r, c), want);
        }
        for &inp in inputs {
            let x: Vec<Nat> = inp.iter().copied().map(Nat::from_u64).collect();
            let exp = mat.mul_vec(&x, &budget).unwrap();
            check_eval(n, syn, &Limits::d0(), inp, &exp);
        }
    }
    fn verify_signed(n: usize, d: &[i64], syn: &MatrixSynthesis, inputs: &[&[u64]]) {
        for &inp in inputs {
            let exp: Vec<Nat> = (0..n)
                .map(|r| {
                    let s: i128 = (0..n)
                        .map(|c| (d[r * n + c] as i128) * (inp[c] as i128))
                        .sum();
                    Nat::from_u128(s.max(0) as u128)
                })
                .collect();
            check_eval(n, syn, &Limits::l0(), inp, &exp);
        }
    }

    #[test]
    fn synthesize_natural_1x1_to_5x5_dp_coalescing_and_folding() {
        let z3 = NatMatrix::zeros(3, 3);
        let sz = synthesize_matrix(&z3, None).unwrap();
        assert_eq!(sz.auxiliaries, 0);
        verify_nat(&z3, &sz, &[&[0, 0, 0], &[5, 9, 13]]);
        for n in 1..=5 {
            let id = NatMatrix::identity(n);
            let s: Vec<u64> = (1..=n as u64).map(|k| k * 7).collect();
            verify_nat(&id, &synthesize_matrix(&id, None).unwrap(), &[&s]);
        }
        let d4 = mat_u64(4, &[2, 2, 1, 0, 2, 2, 1, 0, 0, 0, 3, 1, 0, 0, 3, 1]);
        let m4 = mat_u64(4, &[7, 13, 0, 255, 7, 0, 9, 127, 7, 5, 3, 63, 7, 1, 1, 31]);
        let m5 = mat_u64(
            5,
            &[
                0, 3, 0, 1, 0, 1, 0, 2, 0, 0, 0, 0, 0, 0, 5, 0, 3, 0, 1, 0, 2, 0, 4, 0, 1,
            ],
        );
        for (m, inps) in [
            (&d4, &[&[1u64, 2, 3, 4][..], &[5, 0, 7, 2]][..]),
            (&m4, &[&[1, 2, 3, 4], &[10, 0, 5, 2]]),
            (&m5, &[&[1, 2, 3, 4, 5], &[0, 7, 0, 9, 2]]),
        ] {
            verify_nat(m, &synthesize_matrix(m, None).unwrap(), inps);
        }
        let big = mat_u64(2, &[1, 1_000_000, 0, 1]);
        let sb = synthesize_matrix(&big, Some(150)).unwrap();
        assert!(sb.ops.len() < 100);
        verify_nat(&big, &sb, &[&[3, 7], &[0, 1]]);
    }

    #[test]
    fn synthesize_signed_1x1_to_5x5_parity_with_dirty_aux() {
        let diff2 = [1, -1, -1, 1];
        let syn2 = synthesize_signed_matrix(2, &diff2, None).unwrap();
        assert_eq!((syn2.auxiliaries, syn2.ops.len()), (0, 1));
        verify_signed(2, &diff2, &syn2, &[&[0, 0], &[5, 3], &[2, 9]]);
        let s3 = [2, -1, 0, -2, 1, 3, 0, -1, -4];
        let s4 = [3, -2, 1, 0, -3, 2, -1, 0, 1, 1, -2, 4, 0, -1, 2, -1];
        let s5 = [
            1, -1, 0, 2, 0, -1, 1, 0, -2, 0, 0, 2, 3, -1, 1, 0, 0, -3, 1, 2, -1, -2, 0, 0, -1,
        ];
        type SignedCase<'a> = (usize, &'a [i64], &'a [&'a [u64]]);
        let cases: &[SignedCase<'_>] = &[
            (1, &[-3], &[&[0], &[5]]),
            (3, &s3, &[&[1, 2, 3], &[5, 1, 0]]),
            (4, &s4, &[&[2, 3, 1, 5], &[7, 1, 4, 0]]),
            (5, &s5, &[&[4, 2, 1, 3, 5]]),
        ];
        for &(n, d, inps) in cases {
            verify_signed(n, d, &synthesize_signed_matrix(n, d, None).unwrap(), inps);
        }
    }

    #[test]
    fn shortest_matrix_word_finds_exact_minimal_words() {
        assert!(shortest_matrix_word(&mat_u64(2, &[0, 1, 1, 1]), 1000, None).is_none());
        let fib3 = mat_u64(3, &[0, 1, 0, 1, 1, 1, 0, 0, 0]);
        let swap3 = mat_u64(3, &[0, 1, 0, 1, 0, 0, 0, 0, 0]);
        let p = mat_u64(3, &[0, 0, 0, 1, 1, 0, 0, 0, 1]);
        let sf = shortest_matrix_word(&fib3, 10_000, Some(5)).unwrap();
        let ss = shortest_matrix_word(&swap3, 10_000, Some(6)).unwrap();
        assert_eq!((sf.auxiliaries, sf.ops.len()), (0, 3));
        assert_eq!((ss.auxiliaries, ss.ops.len()), (0, 4));
        verify_nat(&fib3, &sf, &[&[3, 5, 0], &[1, 1, 2]]);
        verify_nat(&swap3, &ss, &[&[10, 20, 99]]);
        verify_nat(
            &p,
            &shortest_matrix_word(&p, 5_000, None).unwrap(),
            &[&[4, 7, 19]],
        );
    }
}
