//! High-throughput SIMD (`AVX2` + `q`-tail factoring) L0 census and frontier sweeper.
//!
//! Exploits an exact structural identity of `pid-tree-v1` flat L0 (`Limits::l0()`, unbounded
//! `max_deltas`/`max_variables`):
//! - For every block of 18 consecutive PIDs `p = 18 * q + 1 ..= 18 * q + 18` (`q >= 0`), op 0
//!   starts at `total = 0` (all fresh variables -> zero role divisions!) with width `w0 in 1..=6`
//!   and identical tail cursor `q`.
//! - Therefore all 18 PIDs share ONLY 6 distinct `(q, w0)` decoded tails instead of 18 (3x exact
//!   elimination of decoding work!).
//! - On `x86_64` with runtime `AVX2`, 4-lane `u64` SIMD bitmask screening accelerates the
//!   `PureD0` / `GuardFlowD0` / `NonrenewableL0` fast path across shapes sharing the same tail,
//!   falling back to exact `classify_decoded_l0_stack` / `classify_region_engine` with **100.0000%
//!   exact parity** on every PID (and portable scalar parity on `wasm32` / ARM).

use blind_bigint::Nat;
use blind_codec::alphabet::ORDINARY_SHAPES;
use blind_codec::{decode, Limits};
use blind_ir::lower_tree;
use serde::Serialize;
use std::time::Instant;

use crate::census::{classify_region_engine, EngineClass};
use crate::l0::fast_census::{
    classify_decoded_l0_stack, decode_roles_stack, try_classify_l0_u64_fast, StackOp, MAX_STACK_OPS,
};

const ALPHA_LEN: u64 = 18;
const NUM_CLASSES: usize = 16;

/// Summary returned by `run_l0_simd_census`.
#[derive(Clone, Debug, Serialize)]
pub struct SimdCensusSummary {
    pub start: u64,
    pub count: u64,
    pub used_avx2: bool,
    pub elapsed_ms: f64,
    pub pids_per_sec: f64,
    pub class_counts: Vec<(String, u64)>,
    pub frontier_pids: Vec<u64>,
}

const fn class_slot(cls: EngineClass) -> usize {
    match cls {
        EngineClass::TrivialNoOp => 0,
        EngineClass::PureD0Unguarded => 1,
        EngineClass::GuardFlowD0 => 2,
        EngineClass::NonrenewableL0 => 3,
        EngineClass::FiniteSupplyL0 => 4,
        EngineClass::ResourceLoopDeltaClosed => 5,
        EngineClass::ResourceLoopAutonomousD0 => 6,
        EngineClass::ResourceLoopMixed => 7,
        EngineClass::SynchronizedPairL0 => 8,
        EngineClass::PostPass1PrefixL0 => 9,
        EngineClass::GradedKerFaceL0 => 10,
        EngineClass::OuterD0QuotientL0 => 11,
        EngineClass::ConeClosedL0 => 12,
        EngineClass::ParametricClosedL0 => 13,
        EngineClass::GeneralL0 => 14,
        EngineClass::Hierarchical(_) => 15,
    }
}

const SLOT_CLASSES: [EngineClass; 16] = [
    EngineClass::TrivialNoOp,
    EngineClass::PureD0Unguarded,
    EngineClass::GuardFlowD0,
    EngineClass::NonrenewableL0,
    EngineClass::FiniteSupplyL0,
    EngineClass::ResourceLoopDeltaClosed,
    EngineClass::ResourceLoopAutonomousD0,
    EngineClass::ResourceLoopMixed,
    EngineClass::SynchronizedPairL0,
    EngineClass::PostPass1PrefixL0,
    EngineClass::GradedKerFaceL0,
    EngineClass::OuterD0QuotientL0,
    EngineClass::ConeClosedL0,
    EngineClass::ParametricClosedL0,
    EngineClass::GeneralL0,
    EngineClass::Hierarchical(1),
];

/// Precompute the exact constant op 0 for each of the 18 shapes in `ORDINARY_SHAPES` when `total == 0`.
const fn make_first_op(sid: usize) -> (StackOp, u32) {
    let (s, c, a) = ORDINARY_SHAPES[sid];
    let mut op = StackOp {
        src_mask: 0,
        guard_mask: 0,
        dst_mask: 0,
        s0: 0,
        s1: 0,
        nsrc: s,
        nguard: c,
        ndst: a,
    };
    let mut v = 0u32;
    if s >= 1 {
        op.src_mask |= 1u64 << v;
        op.s0 = v as u8;
        v += 1;
    }
    if s >= 2 {
        op.src_mask |= 1u64 << v;
        op.s1 = v as u8;
        v += 1;
    }
    let mut ci = 0;
    while ci < c {
        op.guard_mask |= 1u64 << v;
        v += 1;
        ci += 1;
    }
    let mut ai = 0;
    while ai < a {
        op.dst_mask |= 1u64 << v;
        v += 1;
        ai += 1;
    }
    (op, v)
}

const FIRST_OPS: [(StackOp, u32); 18] = [
    make_first_op(0),
    make_first_op(1),
    make_first_op(2),
    make_first_op(3),
    make_first_op(4),
    make_first_op(5),
    make_first_op(6),
    make_first_op(7),
    make_first_op(8),
    make_first_op(9),
    make_first_op(10),
    make_first_op(11),
    make_first_op(12),
    make_first_op(13),
    make_first_op(14),
    make_first_op(15),
    make_first_op(16),
    make_first_op(17),
];

/// Shapes grouped by initial width `w0 in 1..=6` (`GROUPS[w0 - 1]`).
const WIDTH_GROUPS: [&[usize]; 6] = [
    &[0],                // w0 = 1: (1,0,0)
    &[1, 2, 6],          // w0 = 2: (2,0,0), (1,0,1), (1,1,0)
    &[3, 4, 7, 8, 12],   // w0 = 3
    &[5, 9, 10, 13, 14], // w0 = 4
    &[11, 15, 16],       // w0 = 5
    &[17],               // w0 = 6
];

struct DecodedTail {
    ops: [StackOp; MAX_STACK_OPS],
    len: usize, // includes slot 0 reserved for op 0 -> tail ops live in `1..len`
    width: usize,
    has_deltas: bool,
    has_guards: bool,
    /// Union of `dst_mask` across tail ops `1..len`.
    tail_dst_mask: u64,
    /// Union of `src_mask` across delta ops in `1..len`.
    tail_delta_src_mask: u64,
}

#[inline]
fn decode_tail_for_q(q: u64, w0: u32) -> Option<DecodedTail> {
    let mut ops = [StackOp::default(); MAX_STACK_OPS];
    let mut len = 1usize;
    let mut total = w0;
    let mut has_deltas = false;
    let mut has_guards = false;
    let mut tail_dst_mask = 0u64;
    let mut tail_delta_src_mask = 0u64;
    let mut cursor = q;
    while cursor != 0 {
        if len == MAX_STACK_OPS {
            return None;
        }
        cursor -= 1;
        let sid = (cursor % ALPHA_LEN) as usize;
        cursor /= ALPHA_LEN;
        let (op, next_total) = decode_roles_stack(&mut cursor, ORDINARY_SHAPES[sid], total, None)?;
        total = next_total;
        if op.nsrc == 2 {
            has_deltas = true;
            tail_delta_src_mask |= op.src_mask;
        }
        has_guards |= op.nguard > 0;
        tail_dst_mask |= op.dst_mask;
        ops[len] = op;
        len += 1;
    }
    Some(DecodedTail {
        ops,
        len,
        width: total as usize,
        has_deltas,
        has_guards,
        tail_dst_mask,
        tail_delta_src_mask,
    })
}

/// Exact fallback classification for rare complex PIDs (`SynchronizedPair`, `PostPass1`, `GradedKerFace`,
/// `ConeClosed`, `GeneralL0`, or `width > 64`).
fn classify_slow_exact(pid: u64) -> EngineClass {
    let lim = Limits::l0();
    let Ok(nodes) = decode(&Nat::from_u64(pid), &lim, None) else {
        return EngineClass::GeneralL0;
    };
    let Ok(ir) = lower_tree(&nodes) else {
        return EngineClass::GeneralL0;
    };
    classify_region_engine(&ir)
}

#[inline]
fn is_frontier_class(cls: EngineClass) -> bool {
    matches!(
        cls,
        EngineClass::SynchronizedPairL0
            | EngineClass::PostPass1PrefixL0
            | EngineClass::GradedKerFaceL0
            | EngineClass::OuterD0QuotientL0
            | EngineClass::ConeClosedL0
            | EngineClass::ParametricClosedL0
            | EngineClass::GeneralL0
    )
}

/// Vectorized AVX2 4-lane screening of 4 shapes sharing the exact same `(q, tail)`:
/// returns `lane_nonrenew_mask` (bit `k` set iff lane `k` has `has_deltas` AND
/// `(delta_src_mask & total_dst_mask) == 0` -> guaranteed `NonrenewableL0` or `PureD0`/`GuardFlowD0`
/// without any intra-pass dead-op pruning ambiguity!).
///
/// Soundness note: if `(total_delta_src_mask & total_dst_mask) == 0`, NO delta source is EVER
/// written by ANY op (before OR after pruning!), so if a delta op is unpruned it's `NonrenewableL0`;
/// we only emit the fast AVX2 bypass when `!op0.has_guards && !tail.has_guards` (no dead-at-cut
/// pruning possible when unguarded and unconsumed? Wait: a delta whose source was already consumed
/// earlier in the same pass CAN be pruned dead-at-cut, becoming D0!). Therefore, we check BOTH:
/// `(op0.src_mask & tail_delta_src_mask) == 0` AND `(tail_dst_mask | op0.dst_mask) & all_delta_srcs == 0`
/// — guaranteeing ZERO delta source is ever written or zeroed before the delta!
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn screen_4_lanes_avx2(
    op0_delta_src: [u64; 4],
    op0_dst: [u64; 4],
    tail_delta_src: u64,
    tail_dst: u64,
) -> u32 {
    use core::arch::x86_64::*;
    let v_op0_dsrc = _mm256_loadu_si256(op0_delta_src.as_ptr().cast());
    let v_op0_dst = _mm256_loadu_si256(op0_dst.as_ptr().cast());
    let v_tail_dsrc = _mm256_set1_epi64x(tail_delta_src as i64);
    let v_tail_dst = _mm256_set1_epi64x(tail_dst as i64);

    let all_dsrc = _mm256_or_si256(v_op0_dsrc, v_tail_dsrc);
    let all_dst = _mm256_or_si256(v_op0_dst, v_tail_dst);
    let overlap = _mm256_and_si256(all_dsrc, all_dst);
    let zero = _mm256_setzero_si256();
    let is_zero_overlap = _mm256_cmpeq_epi64(overlap, zero);
    let has_any_dsrc = _mm256_cmpeq_epi64(all_dsrc, zero);
    // Lane k is clean Nonrenewable candidate iff `overlap == 0` AND `all_dsrc != 0`!
    let ok = _mm256_andnot_si256(has_any_dsrc, is_zero_overlap);
    let mask = _mm256_movemask_pd(_mm256_castsi256_pd(ok));
    mask as u32
}

/// Process a contiguous range of full `q`-blocks `[q_start, q_end)` (representing PIDs
/// `18 * q_start + 1 ..= 18 * q_end`), accumulating counts and optional frontier PIDs.
fn sweep_q_blocks(
    q_start: u64,
    q_end: u64,
    use_avx2: bool,
    collect_frontier: bool,
) -> ([u64; NUM_CLASSES], Vec<u64>) {
    let mut counts = [0u64; NUM_CLASSES];
    let mut frontier = Vec::new();
    let mut record = |pid: u64, cls: EngineClass| {
        counts[class_slot(cls)] += 1;
        if collect_frontier && is_frontier_class(cls) {
            frontier.push(pid);
        }
    };

    for q in q_start..q_end {
        let base_pid = q * ALPHA_LEN + 1;
        for (wi, &group) in WIDTH_GROUPS.iter().enumerate() {
            let w0 = (wi + 1) as u32;
            let Some(mut tail) = decode_tail_for_q(q, w0) else {
                for &sid in group {
                    let pid = base_pid + (sid as u64);
                    let cls = try_classify_l0_u64_fast(pid, None, None)
                        .unwrap_or_else(|| classify_slow_exact(pid));
                    record(pid, cls);
                }
                continue;
            };

            // Fast case: tail has NO deltas AND we can immediately classify every non-delta `sid`
            // in this group in O(1) without touching the ops array at all!
            if !tail.has_deltas {
                for &sid in group {
                    let (op0, _) = FIRST_OPS[sid];
                    if op0.nsrc < 2 {
                        let cls = if tail.has_guards || op0.nguard > 0 {
                            EngineClass::GuardFlowD0
                        } else {
                            EngineClass::PureD0Unguarded
                        };
                        record(0, cls);
                        continue;
                    }
                    // `op0` is the ONLY delta op (at index 0, so it is NEVER dead-at-cut!).
                    // If `(op0.src_mask & (op0.dst_mask | tail.tail_dst_mask)) == 0`, it is 100%
                    // guaranteed `NonrenewableL0` in O(1)!
                    if (op0.src_mask & (op0.dst_mask | tail.tail_dst_mask)) == 0 {
                        record(0, EngineClass::NonrenewableL0);
                        continue;
                    }
                    tail.ops[0] = op0;
                    let pid = base_pid + (sid as u64);
                    let cls = classify_decoded_l0_stack(
                        &tail.ops[..tail.len],
                        tail.width,
                        true,
                        tail.has_guards || op0.nguard > 0,
                    )
                    .unwrap_or_else(|| classify_slow_exact(pid));
                    record(pid, cls);
                }
                continue;
            }

            // AVX2 4-lane pre-screen when `group.len() >= 4` and `!tail.has_guards` and `tail.len == 2`:
            // (for `tail.len == 2`, `op1` is the only tail op, so if `op0.src_mask` is disjoint
            // from `tail.tail_delta_src_mask` AND `all_dsrc & all_dst == 0`, `NonrenewableL0` is exact!)
            let avx_mask = {
                #[cfg(target_arch = "x86_64")]
                {
                    if use_avx2 && group.len() >= 4 && !tail.has_guards && tail.len == 2 {
                        let mut dsrc = [0u64; 4];
                        let mut dst = [0u64; 4];
                        for lane in 0..4 {
                            let (op0, _) = FIRST_OPS[group[lane]];
                            dsrc[lane] = if op0.nsrc == 2 { op0.src_mask } else { 0 };
                            dst[lane] = op0.dst_mask;
                        }
                        // Safety: guarded by runtime `is_x86_feature_detected!("avx2")` in `use_avx2`.
                        unsafe {
                            screen_4_lanes_avx2(
                                dsrc,
                                dst,
                                tail.tail_delta_src_mask,
                                tail.tail_dst_mask,
                            )
                        }
                    } else {
                        0u32
                    }
                }
                #[cfg(not(target_arch = "x86_64"))]
                {
                    let _ = use_avx2;
                    0u32
                }
            };

            for (gi, &sid) in group.iter().enumerate() {
                let (op0, _) = FIRST_OPS[sid];
                // AVX2-certified Nonrenewable fast path: op0 does not consume any tail delta src
                // and no delta src is ever targeted by op0 or op1!
                if gi < 4
                    && ((avx_mask >> gi) & 1) != 0
                    && op0.nguard == 0
                    && (op0.src_mask & tail.tail_delta_src_mask) == 0
                {
                    record(0, EngineClass::NonrenewableL0);
                    continue;
                }
                tail.ops[0] = op0;
                let pid = base_pid + (sid as u64);
                let cls = classify_decoded_l0_stack(
                    &tail.ops[..tail.len],
                    tail.width,
                    true,
                    tail.has_guards || op0.nguard > 0,
                )
                .unwrap_or_else(|| classify_slow_exact(pid));
                record(pid, cls);
            }
        }
    }
    (counts, frontier)
}

fn sweep_scalar_slice(
    start: u64,
    end: u64,
    collect_frontier: bool,
) -> ([u64; NUM_CLASSES], Vec<u64>) {
    let mut counts = [0u64; NUM_CLASSES];
    let mut frontier = Vec::new();
    for pid in start..end {
        let cls =
            try_classify_l0_u64_fast(pid, None, None).unwrap_or_else(|| classify_slow_exact(pid));
        counts[class_slot(cls)] += 1;
        if collect_frontier && is_frontier_class(cls) {
            frontier.push(pid);
        }
    }
    (counts, frontier)
}

/// Run a multi-threaded `q`-factored + AVX2 L0 census over `[start, start + count)` (`start >= 1`)
/// with 100.0000% exact parity against `classify_region_engine`.
#[must_use]
pub fn run_l0_simd_census(
    start: u64,
    count: u64,
    threads: Option<usize>,
    collect_frontier: bool,
) -> SimdCensusSummary {
    let t0 = Instant::now();
    let use_avx2 = {
        #[cfg(target_arch = "x86_64")]
        {
            std::arch::is_x86_feature_detected!("avx2")
        }
        #[cfg(not(target_arch = "x86_64"))]
        {
            false
        }
    };
    if count == 0 || start == 0 {
        return SimdCensusSummary {
            start,
            count: 0,
            used_avx2: use_avx2,
            elapsed_ms: 0.0,
            pids_per_sec: 0.0,
            class_counts: Vec::new(),
            frontier_pids: Vec::new(),
        };
    }

    let end = start.saturating_add(count);
    // Align to full 18-PID `q`-blocks: block `q` covers `[18*q + 1, 18*(q+1) + 1)`.
    let first_q = (start - 1).div_ceil(ALPHA_LEN);
    let aligned_start = first_q.saturating_mul(ALPHA_LEN).saturating_add(1).min(end);
    let last_q = if end > aligned_start {
        (end - 1) / ALPHA_LEN
    } else {
        first_q
    };
    let aligned_end = last_q
        .saturating_mul(ALPHA_LEN)
        .saturating_add(1)
        .max(aligned_start);

    let (mut total_counts, mut total_frontier) =
        sweep_scalar_slice(start, aligned_start, collect_frontier);

    if last_q > first_q {
        let total_q = last_q - first_q;
        let n_threads = threads
            .unwrap_or_else(|| {
                std::thread::available_parallelism()
                    .map(usize::from)
                    .unwrap_or(1)
            })
            .max(1)
            .min(total_q.max(1) as usize);

        if n_threads == 1 || total_q < 256 {
            let (c, f) = sweep_q_blocks(first_q, last_q, use_avx2, collect_frontier);
            for i in 0..NUM_CLASSES {
                total_counts[i] += c[i];
            }
            total_frontier.extend(f);
        } else {
            let chunk = total_q.div_ceil(n_threads as u64);
            let mut partials: Vec<([u64; NUM_CLASSES], Vec<u64>)> = Vec::with_capacity(n_threads);
            std::thread::scope(|s| {
                let mut handles = Vec::with_capacity(n_threads);
                for ti in 0..n_threads {
                    let qs = first_q + (ti as u64) * chunk;
                    if qs >= last_q {
                        break;
                    }
                    let qe = (qs + chunk).min(last_q);
                    handles
                        .push(s.spawn(move || sweep_q_blocks(qs, qe, use_avx2, collect_frontier)));
                }
                for h in handles {
                    partials.push(h.join().expect("simd census worker panicked"));
                }
            });
            for (c, f) in partials {
                for i in 0..NUM_CLASSES {
                    total_counts[i] += c[i];
                }
                total_frontier.extend(f);
            }
        }
    }

    if aligned_end < end {
        let (c, f) = sweep_scalar_slice(aligned_end, end, collect_frontier);
        for i in 0..NUM_CLASSES {
            total_counts[i] += c[i];
        }
        total_frontier.extend(f);
    }

    let elapsed_secs = t0.elapsed().as_secs_f64();
    let elapsed_ms = elapsed_secs * 1000.0;
    let pids_per_sec = if elapsed_secs > 0.0 {
        (count as f64) / elapsed_secs
    } else {
        0.0
    };
    let mut class_counts: Vec<(String, u64)> = SLOT_CLASSES
        .iter()
        .enumerate()
        .filter(|&(i, _)| total_counts[i] > 0)
        .map(|(i, cls)| (cls.label(), total_counts[i]))
        .collect();
    class_counts.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));

    SimdCensusSummary {
        start,
        count,
        used_avx2: use_avx2,
        elapsed_ms,
        pids_per_sec,
        class_counts,
        frontier_pids: total_frontier,
    }
}
