use blind_bigint::Nat;
use blind_codec::{encode, Limits, Node, Row};
use blind_core::d0::{compile_leaf_matrix, GuardFlowPlan, MaskKey, MatrixHash, NatMatrix};
use blind_core::literal::eval_region_literal;
use blind_core::{EvalResult, Pool, PoolConfig, StopResult};
use blind_ir::IrHash;
use blind_store::codec_bin::{
    decode_matrix, encode_region, encode_summary, encode_support, BinWriter,
};
use blind_store::{DiskStore, SyncMode, SLOT_SUPPORT_ORBIT};
use rusqlite::{params, Connection};
use smallvec::smallvec;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};

static COUNTER: AtomicU64 = AtomicU64::new(0);

struct TempDb {
    path: PathBuf,
}

impl TempDb {
    fn new(tag: &str) -> Self {
        let mut path = std::env::temp_dir();
        let pid = std::process::id();
        let seq = COUNTER.fetch_add(1, Ordering::Relaxed);
        let stamp = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        path.push(format!("blind_wal_stress_{tag}_{pid}_{seq}_{stamp}.sqlite"));
        Self { path }
    }

    fn path(&self) -> &Path {
        &self.path
    }

    fn wal_path(&self) -> PathBuf {
        PathBuf::from(format!("{}-wal", self.path.display()))
    }
}

impl Drop for TempDb {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.path);
        let _ = std::fs::remove_file(format!("{}-wal", self.path.display()));
        let _ = std::fs::remove_file(format!("{}-shm", self.path.display()));
    }
}

#[derive(Clone)]
struct ProgramCase {
    pid: u64,
    limits: Limits,
    ir_hash: IrHash,
    init: Vec<Nat>,
    steps: Nat,
    sv: Option<usize>,
    expected: EvalResult,
}

fn build_150_diverse_cases() -> Vec<(u64, Limits)> {
    let mut out = Vec::with_capacity(150);
    // 50 D0 PIDs (pure D0 + GuardFlow, ranging from small to wide 64-bit PIDs)
    for p in 1u64..=25 {
        out.push((p * 3 + 1, Limits::d0()));
    }
    for p in 1u64..=25 {
        out.push((p * 104_729 + 50_000, Limits::d0()));
    }
    // 50 L0 PIDs (Nonrenewable, FiniteSupply, ResourceLoop, GeneralL0)
    out.push((1771, Limits::l0()));
    out.push((1879, Limits::l0()));
    out.push((2402, Limits::l0()));
    out.push((2420, Limits::l0()));
    for p in 1u64..=46 {
        out.push((p * 1_000_003 + 200, Limits::l0()));
    }
    // 50 L1 hierarchical PIDs (Calls, timers, guards, counters)
    let l1 = Limits {
        max_depth: Some(1),
        ..Limits::default()
    };
    out.push((19, l1));
    out.push((415, l1));
    out.push((11151, l1));
    for p in 1u64..=47 {
        out.push((p * 1_000_033 + 17, l1));
    }
    assert_eq!(out.len(), 150);
    out
}

#[test]
fn wal_150_programs_delta_batches_reload_and_concurrency() {
    let db = TempDb::new("batches_concurrent");
    let specs = build_150_diverse_cases();
    let mut cases: Vec<ProgramCase> = Vec::with_capacity(150);
    let sample_matrices: Vec<MatrixHash>;

    {
        let mut pool = Pool::default();
        let mut store = DiskStore::open(db.path()).unwrap();

        // Save in 5 incremental batches of 30 programs each.
        for (batch_idx, chunk) in specs.chunks(30).enumerate() {
            for &(pid, limits) in chunk {
                let ir = pool.analyze(&Nat::from_u64(pid), &limits, None).unwrap();
                let init: Vec<Nat> = (0..ir.width)
                    .map(|i| Nat::from_u64(((i as u64 + pid) % 4) + 1))
                    .collect();
                let steps = Nat::from_u64(15);
                let sv = Some(0);
                let res = pool.evaluate(&ir, &init, &steps, sv).unwrap();
                let lit =
                    eval_region_literal(&ir, &init, &steps, sv, &pool.config().bit_budget).unwrap();
                assert_eq!(res.values, lit.values, "pre-save parity pid={pid}");
                assert_eq!(res.steps, lit.steps);
                assert_eq!(res.terminated, lit.terminated);

                // Exercise child summary persistence on a subset of D0/L0/L1 regions.
                if pid % 5 == 0 {
                    let _ = pool.get_or_build_child_summary(&ir);
                }

                cases.push(ProgramCase {
                    pid,
                    limits,
                    ir_hash: ir.ir_hash,
                    init,
                    steps,
                    sv,
                    expected: res,
                });
            }

            assert!(pool.has_dirty(), "batch {batch_idx} should mark pool dirty");
            let written = store.save_pool_delta(&mut pool).unwrap();
            assert!(written > 0, "batch {batch_idx} delta save wrote 0 rows");
            assert!(
                !pool.has_dirty(),
                "pool must be clean after save_pool_delta"
            );
            assert_eq!(
                store.save_pool_delta(&mut pool).unwrap(),
                0,
                "immediate repeat delta save must write 0 rows"
            );
        }

        sample_matrices = pool.matrix_entries().map(|(h, _)| *h).take(12).collect();
        let ds = store.stats().unwrap();
        assert!(ds.ir_rows >= 100 && ds.ir_rows <= 150);
        assert!(ds.matrix_rows > 0);
        assert!(ds.support_rows > 0);
        assert!(ds.total_payload_bytes > 0);

        store.checkpoint_truncate().unwrap();
    }

    // Cold reload into a fresh Pool via `load_into_pool` and check 100% evaluation parity.
    {
        let store = DiskStore::open(db.path()).unwrap();
        let mut cold_pool = Pool::default();
        let loaded = store.load_into_pool(&mut cold_pool).unwrap();
        assert!(loaded >= 100);
        assert!(!cold_pool.has_dirty());
        assert!(cold_pool.stats().disk_loads >= loaded as u64);

        let misses_before = cold_pool.stats().matrix_misses;
        for c in &cases {
            let ir = cold_pool
                .analyze(&Nat::from_u64(c.pid), &c.limits, None)
                .unwrap();
            assert_eq!(ir.ir_hash, c.ir_hash);
            let res = cold_pool.evaluate(&ir, &c.init, &c.steps, c.sv).unwrap();
            assert_eq!(
                res.values, c.expected.values,
                "cold reload mismatch pid={}",
                c.pid
            );
            assert_eq!(res.steps, c.expected.steps);
            assert_eq!(res.terminated, c.expected.terminated);
        }
        // D0 matrices/links were hydrated from disk, so matrix misses should not jump for D0 entries.
        assert_eq!(cold_pool.stats().matrix_misses, misses_before);
    }

    // Selective `load_ir` / `load_matrix` verification (hits and misses).
    {
        let store = DiskStore::open(db.path()).unwrap();
        let mut selective_pool = Pool::default();
        for c in cases.iter().take(20) {
            assert!(store.load_ir(&mut selective_pool, &c.ir_hash).unwrap());
            let ir = selective_pool.get_ir(&c.ir_hash).unwrap().clone();
            let res = selective_pool
                .evaluate(&ir, &c.init, &c.steps, c.sv)
                .unwrap();
            assert_eq!(res.values, c.expected.values);
        }
        for mhash in &sample_matrices {
            assert!(store.load_matrix(&mut selective_pool, mhash).unwrap());
            assert!(selective_pool.get_matrix(mhash).is_some());
        }
        assert!(!store
            .load_ir(&mut selective_pool, &IrHash([0xFF; 16]))
            .unwrap());
        assert!(!store
            .load_matrix(&mut selective_pool, &MatrixHash([0xEE; 16]))
            .unwrap());
    }

    // Concurrent multi-thread read queries after `save_pool_delta`.
    std::thread::scope(|s| {
        for tid in 0..4usize {
            let db_path = db.path();
            let slice = &cases[tid * 30..(tid + 1) * 30];
            let mats = &sample_matrices;
            s.spawn(move || {
                let reader = DiskStore::open(db_path).unwrap();
                let st = reader.stats().unwrap();
                assert!(st.ir_rows >= 100);

                let mut local_pool = Pool::new(PoolConfig {
                    max_ram_bytes: 1024 * 1024,
                    ..PoolConfig::default()
                });
                let loaded = reader.load_into_pool(&mut local_pool).unwrap();
                assert!(loaded >= 100);

                for mhash in mats {
                    assert!(reader.load_matrix(&mut local_pool, mhash).unwrap());
                }
                for c in slice {
                    assert!(reader.load_ir(&mut local_pool, &c.ir_hash).unwrap());
                    let ir = local_pool.get_ir(&c.ir_hash).unwrap().clone();
                    let res = local_pool.evaluate(&ir, &c.init, &c.steps, c.sv).unwrap();
                    assert_eq!(res.values, c.expected.values, "thread {tid} pid={}", c.pid);
                    assert_eq!(res.steps, c.expected.steps);
                }
            });
        }
    });
}

#[test]
fn wal_prune_lru_tight_caps_and_checkpoint_truncate() {
    let db = TempDb::new("prune_caps");
    let specs = build_150_diverse_cases();
    let mut cases = Vec::with_capacity(specs.len());

    {
        let mut pool = Pool::default();
        for &(pid, limits) in &specs {
            let ir = pool.analyze(&Nat::from_u64(pid), &limits, None).unwrap();
            let init: Vec<Nat> = (0..ir.width)
                .map(|i| Nat::from_u64(((i as u64 + pid) % 3) + 1))
                .collect();
            let res = pool
                .evaluate(&ir, &init, &Nat::from_u64(12), Some(0))
                .unwrap();
            let _ = pool.get_or_build_child_summary(&ir);
            cases.push((pid, limits, init, res));
        }

        let mut store = DiskStore::open(db.path()).unwrap();
        let written = store.save_pool(&mut pool).unwrap();
        assert!(written >= 100);
        let initial_bytes = store.stats().unwrap().total_payload_bytes;
        assert!(
            initial_bytes > 10 * 1024,
            "expected >10 KiB payload for 150 programs, got {initial_bytes}"
        );

        // Prune to 10 KiB cap.
        let del_10k = store.prune_lru(10 * 1024).unwrap();
        assert!(del_10k > 0);
        let after_10k = store.stats().unwrap();
        assert!(after_10k.total_payload_bytes <= 10 * 1024);

        // Prune to 5 KiB cap and checkpoint WAL.
        let del_5k = store.prune_lru(5 * 1024).unwrap();
        assert!(del_5k > 0);
        let after_5k = store.stats().unwrap();
        assert!(after_5k.total_payload_bytes <= 5 * 1024);

        store.checkpoint_truncate().unwrap();
        if let Ok(meta) = std::fs::metadata(db.wal_path()) {
            assert_eq!(meta.len(), 0, "WAL should be truncated to 0 bytes");
        }
    }

    // Reopen pruned store into fresh Pool and verify surviving + re-cooked programs match 100%.
    {
        let mut store = DiskStore::open(db.path()).unwrap();
        let mut pool2 = Pool::default();
        let _ = store.load_into_pool(&mut pool2).unwrap();

        for (pid, limits, init, exp) in cases.iter().take(40) {
            let ir = pool2.analyze(&Nat::from_u64(*pid), limits, None).unwrap();
            let got = pool2
                .evaluate(&ir, init, &Nat::from_u64(12), Some(0))
                .unwrap();
            assert_eq!(got.values, exp.values, "post-prune parity pid={pid}");
            assert_eq!(got.steps, exp.steps);
            assert_eq!(got.terminated, exp.terminated);
        }

        // Prune down to 0 clears cleanly without looping.
        let del_zero = store.prune_lru(0).unwrap();
        assert!(del_zero > 0);
        assert_eq!(store.stats().unwrap().total_payload_bytes, 0);
        assert_eq!(store.d0_entry_count(None).unwrap(), 0);
        assert_eq!(store.prune_lru(0).unwrap(), 0);
        store.checkpoint_truncate().unwrap();
    }
}

#[test]
fn wal_v2_pid_index_zero_decode_and_orphan_removal() {
    let db = TempDb::new("v2_pid_index_zero_decode");
    let corpus: Vec<(u64, Limits)> = vec![
        (7, Limits::d0()),
        (1771, Limits::l0()),
        (4693, Limits::l0()),
        (5990, Limits::l0()),
        (1_000_000_870, Limits::l0()),
        (19, Limits::default()),
        (415, Limits::default()),
        (9127, Limits::default()),
    ];
    let mut expected = Vec::with_capacity(corpus.len());

    {
        let mut pool = Pool::default();
        for &(pid, lim) in &corpus {
            let ir = pool.analyze(&Nat::from_u64(pid), &lim, None).unwrap();
            let init: Vec<Nat> = (0..ir.width)
                .map(|i| Nat::from_u64(((i as u64 + pid) % 4) + 1))
                .collect();
            let res = pool
                .evaluate(&ir, &init, &Nat::from_u64(15), Some(0))
                .unwrap();
            expected.push((pid, lim, ir.ir_hash, init, res));
        }

        let mut store = DiskStore::open(db.path()).unwrap();
        let written1 = store.save_pool_delta(&mut pool).unwrap();
        assert!(written1 >= corpus.len());
        assert!(!pool.has_dirty());
        assert_eq!(store.save_pool_delta(&mut pool).unwrap(), 0);
        store.checkpoint_truncate().unwrap();
    }

    // Cold reload into fresh pool: analyze() on all cached (PID, Limits) hits pid_index with 0 ir_misses.
    {
        let mut store = DiskStore::open(db.path()).unwrap();
        let mut cold_pool = Pool::default();
        let loaded = store.load_into_pool(&mut cold_pool).unwrap();
        assert!(loaded >= corpus.len());
        assert!(!cold_pool.has_dirty());

        for (pid, lim, ir_hash, init, exp) in &expected {
            let ir = cold_pool.analyze(&Nat::from_u64(*pid), lim, None).unwrap();
            assert_eq!(ir.ir_hash, *ir_hash);
            let got = cold_pool
                .evaluate(&ir, init, &Nat::from_u64(15), Some(0))
                .unwrap();
            assert_eq!(got.values, exp.values, "v2 zero-decode parity pid={pid}");
            assert_eq!(got.steps, exp.steps);
            assert_eq!(got.terminated, exp.terminated);
        }
        let st = cold_pool.stats();
        assert_eq!(st.ir_hits, corpus.len() as u64);
        assert_eq!(st.ir_misses, 0);
        assert_eq!(store.save_pool_delta(&mut cold_pool).unwrap(), 0);

        // Tight LRU disk prune evicts older IRs and removes orphaned pid_index rows cleanly.
        let before = store.stats().unwrap();
        let deleted = store.prune_lru(before.total_payload_bytes / 3).unwrap();
        assert!(deleted > 0);
        let after = store.stats().unwrap();
        assert!(after.total_payload_bytes <= before.total_payload_bytes / 3);
        assert!(after.ir_rows < before.ir_rows);

        // Re-verify surviving & evicted PIDs in a fresh pool after tight prune: no broken pid_index links.
        let mut post_pool = Pool::default();
        let _ = store.load_into_pool(&mut post_pool).unwrap();
        for (pid, lim, ir_hash, init, exp) in &expected {
            let ir = post_pool.analyze(&Nat::from_u64(*pid), lim, None).unwrap();
            assert_eq!(ir.ir_hash, *ir_hash);
            let got = post_pool
                .evaluate(&ir, init, &Nat::from_u64(15), Some(0))
                .unwrap();
            assert_eq!(got.values, exp.values, "post-prune pid={pid}");
        }
        // Only evicted PIDs became dirty for delta re-save.
        assert!(post_pool.stats().ir_misses > 0);
        assert!(store.save_pool_delta(&mut post_pool).unwrap() > 0);
        store.checkpoint_truncate().unwrap();
    }
}

#[test]
fn wal_load_selected_transitive_closure_only_zero_misses() {
    let db = TempDb::new("load_selected_closure");
    let l1 = Limits {
        max_depth: Some(1),
        ..Limits::default()
    };
    let r = |s, g: &[u32], t: &[u32]| Node::Ordinary(Row::new(smallvec![s], g, t));
    let (l1_with_d0_child, _) = encode(
        &[
            Node::Call {
                header: Row::new(smallvec![3], &[] as &[u32], &[4u32] as &[u32]),
                body: vec![r(1, &[], &[2]), r(2, &[], &[1])],
            },
            r(1, &[], &[3]),
        ],
        &Limits::default(),
    )
    .unwrap();
    let (multi_d0_pid, _) = encode(
        &[
            r(1, &[], &[2]),
            r(2, &[], &[1]),
            r(3, &[], &[4]),
            r(4, &[], &[3]),
            r(5, &[], &[6]),
        ],
        &Limits::d0(),
    )
    .unwrap();
    let targets: Vec<(Nat, Limits)> = vec![
        (Nat::from_u64(7), Limits::d0()),
        (Nat::from_u64(1771), Limits::l0()),
        (multi_d0_pid, Limits::d0()),
        (l1_with_d0_child, Limits::default()),
    ];
    let mut unrelated: Vec<(Nat, Limits)> = Vec::new();
    for p in 1u64..=10 {
        unrelated.push((Nat::from_u64(p * 104_729 + 50_000), Limits::d0()));
        unrelated.push((Nat::from_u64(p * 1_000_003 + 200), Limits::l0()));
        unrelated.push((Nat::from_u64(p * 1_000_033 + 17), l1));
    }

    let mut expected: Vec<(Nat, Limits, IrHash, Vec<Nat>, EvalResult)> = Vec::new();
    let total_db_irs;
    let total_db_mats;
    {
        let mut pool = Pool::default();
        for (pid, lim) in targets.iter().chain(unrelated.iter()) {
            let ir = pool.analyze(pid, lim, None).unwrap();
            let init = vec![Nat::from_u64(3); ir.width];
            let res = pool
                .evaluate(&ir, &init, &Nat::from_u64(15), Some(0))
                .unwrap();
            let _ = pool.get_or_build_child_summary(&ir);
            if targets.iter().any(|(tp, tl)| tp == pid && tl == lim) {
                expected.push((pid.clone(), *lim, ir.ir_hash, init, res));
            }
        }
        let mut store = DiskStore::open(db.path()).unwrap();
        let delta = store.save_pool_delta_stats(&mut pool).unwrap();
        assert!(delta.total_rows > 30);
        let ds = store.stats().unwrap();
        total_db_irs = ds.ir_rows;
        total_db_mats = ds.matrix_rows;
        assert!(total_db_irs >= 25);
        store.checkpoint_truncate().unwrap();
    }

    {
        let mut store = DiskStore::open(db.path()).unwrap();
        let mut sel_pool = Pool::default();
        let load_stats = store.load_selected(&mut sel_pool, &targets).unwrap();
        assert_eq!(load_stats.matched_pids, targets.len());
        assert!(!sel_pool.has_dirty());
        assert_eq!(sel_pool.pid_index().len(), targets.len());
        assert!(sel_pool.ir_entries().count() < total_db_irs);
        assert!(sel_pool.matrix_entries().count() < total_db_mats);
        for (up, ul) in &unrelated {
            assert!(!sel_pool.pid_index().contains_key(&(up.clone(), *ul)));
        }

        let m_miss0 = sel_pool.stats().matrix_misses;
        let s_miss0 = sel_pool.stats().support_misses;
        let sum_miss0 = sel_pool.stats().summary_misses;
        for (pid, lim, ih, init, exp) in &expected {
            let ir = sel_pool.analyze(pid, lim, None).unwrap();
            assert_eq!(ir.ir_hash, *ih);
            let got = sel_pool
                .evaluate(&ir, init, &Nat::from_u64(15), Some(0))
                .unwrap();
            assert_eq!(got.values, exp.values);
            assert_eq!(got.steps, exp.steps);
            assert_eq!(got.first_zero, exp.first_zero);
            assert_eq!(got.terminated, exp.terminated);
            let _ = sel_pool.get_or_build_child_summary(&ir);
            assert_eq!(
                sel_pool.stats().matrix_misses,
                m_miss0,
                "matrix miss on pid={pid}"
            );
        }
        let st = sel_pool.stats();
        assert_eq!(st.ir_misses, 0);
        assert_eq!(st.matrix_misses, m_miss0);
        assert_eq!(st.support_misses, s_miss0);
        assert_eq!(st.summary_misses, sum_miss0);
        let repeat = store.save_pool_delta_stats(&mut sel_pool).unwrap();
        assert_eq!(repeat.total_rows, 0);
        assert_eq!(repeat.d0_entry_rows, 0);
        assert_eq!(repeat.written_bytes, 0);
    }
}

#[test]
fn wal_incremental_orbit_entries_hot_repeat_and_single_mask_growth() {
    let db = TempDb::new("incremental_orbit");
    {
        let mut pool = Pool::default();
        let mut store = DiskStore::open(db.path()).unwrap();
        let ir7 = pool
            .analyze(&Nat::from_u64(7), &Limits::default(), None)
            .unwrap();
        let r1 = pool
            .evaluate(
                &ir7,
                &[Nat::from_u64(3), Nat::from_u64(4)],
                &Nat::from_u64(10),
                Some(0),
            )
            .unwrap();
        assert_eq!(r1.values, vec![Nat::from_u64(0), Nat::from_u64(7)]);

        let s1 = store.save_pool_delta_stats(&mut pool).unwrap();
        assert_eq!(s1.d0_entry_rows, 2, "initial orbit inserts 0b11 and 0b10");
        assert!(s1.written_bytes > 0);
        assert!(!pool.has_dirty());

        // (b) Hot-repeat evaluation + delta save writes 0 new d0_entries rows/bytes.
        let _ = pool
            .evaluate(
                &ir7,
                &[Nat::from_u64(3), Nat::from_u64(4)],
                &Nat::from_u64(10),
                Some(0),
            )
            .unwrap();
        let s_hot = store.save_pool_delta_stats(&mut pool).unwrap();
        assert_eq!(s_hot.total_rows, 0);
        assert_eq!(s_hot.d0_entry_rows, 0);
        assert_eq!(s_hot.written_bytes, 0);

        // (c) Adding 1 new orbit mask (0b01 -> 0b10) writes only 1 tiny d0_entries row (<= 32 bytes).
        let r2 = pool
            .evaluate(
                &ir7,
                &[Nat::from_u64(3), Nat::from_u64(0)],
                &Nat::from_u64(10),
                Some(0),
            )
            .unwrap();
        assert_eq!(r2.values, vec![Nat::from_u64(0), Nat::from_u64(3)]);
        let s_one = store.save_pool_delta_stats(&mut pool).unwrap();
        assert_eq!(s_one.total_rows, 1);
        assert_eq!(s_one.d0_entry_rows, 1);
        assert!(
            s_one.written_bytes > 0 && s_one.written_bytes <= 32,
            "expected <= 32 logical bytes for 1 orbit mask, got {}",
            s_one.written_bytes
        );
        assert_eq!(store.d0_entry_count(Some(SLOT_SUPPORT_ORBIT)).unwrap(), 3);

        // Verify supports.orbits_blob stays compact (base SupportMatrix header only, not rewritten).
        let conn = Connection::open(db.path()).unwrap();
        let orbits_len: i64 = conn
            .query_row("SELECT LENGTH(orbits_blob) FROM supports", [], |r| r.get(0))
            .unwrap();
        assert!(
            orbits_len < 16,
            "supports header must stay compact: {orbits_len}"
        );
    }

    // Cold reload via load_selected & load_into_pool reconstructs all 3 orbit nodes + cycle.
    {
        let store = DiskStore::open(db.path()).unwrap();
        let mut pool2 = Pool::default();
        let st_sel = store
            .load_selected(&mut pool2, &[(Nat::from_u64(7), Limits::default())])
            .unwrap();
        assert_eq!(st_sel.entries_loaded, 3);
        let ir7 = pool2
            .analyze(&Nat::from_u64(7), &Limits::default(), None)
            .unwrap();
        let r_a = pool2
            .evaluate(
                &ir7,
                &[Nat::from_u64(3), Nat::from_u64(4)],
                &Nat::from_u64(10),
                Some(0),
            )
            .unwrap();
        let r_b = pool2
            .evaluate(
                &ir7,
                &[Nat::from_u64(3), Nat::from_u64(0)],
                &Nat::from_u64(10),
                Some(0),
            )
            .unwrap();
        assert_eq!(r_a.values, vec![Nat::from_u64(0), Nat::from_u64(7)]);
        assert_eq!(r_b.values, vec![Nat::from_u64(0), Nat::from_u64(3)]);
        assert_eq!(pool2.stats().matrix_misses, 0);
        assert_eq!(pool2.stats().support_misses, 0);
    }
}

#[test]
fn wal_first_zero_never_vs_upto_negative_control_and_slot80() {
    let db = TempDb::new("first_zero_and_slot80");
    let owner = [0xAB; 16];
    let mask_never = MaskKey::from_u64(0b0101);
    let mask_upto = MaskKey::from_u64(0b0111);
    let mask_found = MaskKey::from_u64(0b0011);

    let r = |s, g: &[u32], t: &[u32]| Node::Ordinary(Row::new(smallvec![s], g, t));
    let (guard_pid, _) = encode(
        &[r(1, &[0], &[2]), r(2, &[0], &[1]), r(3, &[], &[])],
        &Limits::default(),
    )
    .unwrap();
    let mut pool = Pool::default();
    let ir_guard = pool.analyze(&guard_pid, &Limits::default(), None).unwrap();
    let ops = ir_guard.flat_ops().unwrap().to_vec();
    let lm = compile_leaf_matrix(&ops, ir_guard.width, 8).unwrap();
    let mut gf = GuardFlowPlan::new(ops, ir_guard.width);
    let gf_init = vec![
        Nat::from_u64(5),
        Nat::from_u64(7),
        Nat::from_u64(0),
        Nat::from_u64(9),
    ];
    let gf_expected = gf
        .evaluate(
            &gf_init,
            &Nat::from_u64(25),
            Some(0),
            &pool.config().bit_budget,
        )
        .unwrap();

    {
        let mut store = DiskStore::open(db.path()).unwrap();
        let s1 = store
            .put_first_zero_fact(&owner, &mask_never, 0, &StopResult::Never)
            .unwrap();
        assert_eq!(s1.d0_entry_rows, 1);
        assert!(s1.written_bytes <= 16);
        let s2 = store
            .put_first_zero_fact(&owner, &mask_upto, 0, &StopResult::UpTo(Nat::from_u64(10)))
            .unwrap();
        assert_eq!(s2.d0_entry_rows, 1);
        let s3 = store
            .put_first_zero_fact(
                &owner,
                &mask_found,
                1,
                &StopResult::Found(Nat::from_u64(42)),
            )
            .unwrap();
        assert_eq!(s3.d0_entry_rows, 1);

        // Hot-repeat identical first_zero fact writes 0 rows/bytes.
        let s_rep = store
            .put_first_zero_fact(&owner, &mask_never, 0, &StopResult::Never)
            .unwrap();
        assert_eq!(s_rep.total_rows, 0);
        assert_eq!(s_rep.written_bytes, 0);

        // Slot 80: LeafMatrix ROBDD + GuardFlowPlan snapshot.
        let slm = store.save_leaf_matrix(&ir_guard.ir_hash, &lm).unwrap();
        assert_eq!(slm.d0_entry_rows, 1);
        assert_eq!(
            store
                .save_leaf_matrix(&ir_guard.ir_hash, &lm)
                .unwrap()
                .total_rows,
            0
        );
        let sgf = store
            .save_guard_flow_snapshot(&ir_guard.ir_hash, &gf)
            .unwrap();
        assert_eq!(sgf.d0_entry_rows, 1);
    }

    // Reopen and verify negative control: NEVER != UP_TO and UP_TO != NEVER.
    {
        let store = DiskStore::open(db.path()).unwrap();
        let got_never = store.get_first_zero_fact(&owner, &mask_never, 0).unwrap();
        let got_upto = store.get_first_zero_fact(&owner, &mask_upto, 0).unwrap();
        let got_found = store.get_first_zero_fact(&owner, &mask_found, 1).unwrap();
        assert_eq!(got_never, Some(StopResult::Never));
        assert_ne!(got_never, Some(StopResult::UpTo(Nat::ZERO)));
        assert_ne!(got_never, Some(StopResult::UpTo(Nat::from_u64(10))));
        assert_eq!(got_upto, Some(StopResult::UpTo(Nat::from_u64(10))));
        assert_ne!(got_upto, Some(StopResult::Never));
        assert_eq!(got_found, Some(StopResult::Found(Nat::from_u64(42))));
        assert_eq!(store.load_first_zero_facts(&owner).unwrap().len(), 3);

        let lm_loaded = store.load_leaf_matrix(&ir_guard.ir_hash).unwrap().unwrap();
        assert_eq!(lm_loaded, lm);
        let mut gf_loaded = store
            .load_guard_flow_snapshot(&ir_guard.ir_hash)
            .unwrap()
            .unwrap();
        assert_eq!(gf_loaded.faces.len(), gf.faces.len());
        let gf_got = gf_loaded
            .evaluate(
                &gf_init,
                &Nat::from_u64(25),
                Some(0),
                &pool.config().bit_budget,
            )
            .unwrap();
        assert_eq!(gf_got, gf_expected);
    }
}

fn encode_matrix_v3_legacy(m: &NatMatrix) -> (u8, Vec<u8>) {
    if m.is_zero() {
        return (0, Vec::new());
    }
    if m.is_identity() {
        return (1, Vec::new());
    }
    let mut w = BinWriter::new();
    let nnz = m.data.iter().filter(|v| !v.is_zero()).count();
    if nnz * 4 < m.data.len() {
        w.write_uleb(nnz as u64);
        let mut prev = 0usize;
        for (i, v) in m.data.iter().enumerate() {
            if !v.is_zero() {
                w.write_uleb((i - prev) as u64);
                prev = i;
                w.write_nat(v);
            }
        }
        return (4, w.buf);
    }
    if m.data.iter().all(|v| v.to_u64().is_some()) {
        for v in &m.data {
            w.write_uleb(v.to_u64().unwrap());
        }
        return (3, w.buf);
    }
    for v in &m.data {
        w.write_nat(v);
    }
    (5, w.buf)
}

#[test]
fn wal_sync_mode_full_and_v3_backward_migration() {
    let db = TempDb::new("v3_migration_and_full_sync");
    let mut pool = Pool::default();
    let ir7 = pool
        .analyze(&Nat::from_u64(7), &Limits::default(), None)
        .unwrap();
    let exp7 = pool
        .evaluate(
            &ir7,
            &[Nat::from_u64(3), Nat::from_u64(4)],
            &Nat::from_u64(10),
            Some(0),
        )
        .unwrap();
    let _ = pool.get_or_build_child_summary(&ir7);

    // Extra dense u8-range matrix encoded with v3 codec 3 (ULEB u64) and sparse matrix with v3 codec 4.
    let v3_u8_mat = NatMatrix::from_dense(
        2,
        2,
        vec![Nat::from_u64(2), Nat::from_u64(200), Nat::ONE, Nat::ZERO],
    );
    let mut sp_vals = vec![Nat::ZERO; 64];
    sp_vals[9] = Nat::from_u64(17);
    let v3_sp_mat = NatMatrix::from_dense(8, 8, sp_vals);

    // Synthesize a legacy v3 SQLite database (no `d0_entries` table, user_version = 3).
    {
        let conn = Connection::open(db.path()).unwrap();
        conn.execute_batch(
            "PRAGMA journal_mode = WAL;
             CREATE TABLE ir_programs (ir_hash BLOB PRIMARY KEY, width INTEGER NOT NULL, depth INTEGER NOT NULL, canonical_blob BLOB NOT NULL, updated_at INTEGER NOT NULL) WITHOUT ROWID;
             CREATE TABLE matrices (mat_hash BLOB PRIMARY KEY, rows INTEGER NOT NULL, cols INTEGER NOT NULL, codec INTEGER NOT NULL, data BLOB NOT NULL, updated_at INTEGER NOT NULL) WITHOUT ROWID;
             CREATE TABLE supports (sup_hash BLOB PRIMARY KEY, width INTEGER NOT NULL, orbits_blob BLOB NOT NULL, updated_at INTEGER NOT NULL) WITHOUT ROWID;
             CREATE TABLE summaries (ir_hash BLOB PRIMARY KEY, kind INTEGER NOT NULL, payload BLOB NOT NULL, updated_at INTEGER NOT NULL) WITHOUT ROWID;
             CREATE TABLE d0_links (ir_hash BLOB PRIMARY KEY, mat_hash BLOB NOT NULL, sup_hash BLOB NOT NULL, updated_at INTEGER NOT NULL);
             CREATE TABLE pid_index (pid_dec TEXT NOT NULL, limits_key BLOB NOT NULL, ir_hash BLOB NOT NULL, updated_at INTEGER NOT NULL, PRIMARY KEY (pid_dec, limits_key));
             CREATE TABLE reverse_pids (kind INTEGER NOT NULL, hash BLOB NOT NULL, min_pid_dec TEXT NOT NULL, updated_at INTEGER NOT NULL, PRIMARY KEY (kind, hash));
             PRAGMA user_version = 3;",
        )
        .unwrap();

        for (ih, ir) in pool.ir_entries() {
            conn.execute(
                "INSERT INTO ir_programs VALUES (?1, ?2, ?3, ?4, 1)",
                params![
                    ih.0.as_slice(),
                    ir.width as i64,
                    ir.depth as i64,
                    encode_region(ir)
                ],
            )
            .unwrap();
        }
        for mat in pool
            .matrix_entries()
            .map(|(_, m)| m.as_ref())
            .chain([&v3_u8_mat, &v3_sp_mat])
        {
            let (c3, d3) = encode_matrix_v3_legacy(mat);
            conn.execute(
                "INSERT INTO matrices VALUES (?1, ?2, ?3, ?4, ?5, 1)",
                params![
                    mat.hash.0.as_slice(),
                    mat.rows as i64,
                    mat.cols as i64,
                    i64::from(c3),
                    d3
                ],
            )
            .unwrap();
        }
        for (sh, sg) in pool.support_entries() {
            conn.execute(
                "INSERT INTO supports VALUES (?1, ?2, ?3, 1)",
                params![sh.0.as_slice(), sg.matrix.width as i64, encode_support(sg)],
            )
            .unwrap();
        }
        for (ih, sum) in pool.summary_entries() {
            let (k, p) = encode_summary(sum);
            conn.execute(
                "INSERT INTO summaries VALUES (?1, ?2, ?3, 1)",
                params![ih.0.as_slice(), i64::from(k), p],
            )
            .unwrap();
        }
        for (ih, (mh, sh)) in pool.d0_links() {
            conn.execute(
                "INSERT INTO d0_links VALUES (?1, ?2, ?3, 1)",
                params![ih.0.as_slice(), mh.0.as_slice(), sh.0.as_slice()],
            )
            .unwrap();
        }
        for ((pid, _lim), ih) in pool.pid_index_entries() {
            conn.execute(
                "INSERT INTO pid_index VALUES (?1, ?2, ?3, 1)",
                params![
                    pid.to_decimal_string(),
                    [0u8; 36].as_slice(),
                    ih.0.as_slice()
                ],
            )
            .unwrap();
        }
    }

    // Open migrated v3 DB with SyncMode::Full -> upgrades to v4 & migrates matrices seamlessly.
    {
        let mut store = DiskStore::open_with_sync(db.path(), SyncMode::Full).unwrap();
        assert_eq!(store.sync_mode().unwrap(), SyncMode::Full);
        assert_eq!(store.schema_version().unwrap(), 4);
        assert_eq!(store.d0_entry_count(None).unwrap(), 0);

        let mut pool2 = Pool::default();
        store.load_into_pool(&mut pool2).unwrap();
        assert_eq!(
            pool2.get_matrix(&v3_u8_mat.hash).unwrap().as_ref(),
            &v3_u8_mat
        );
        assert_eq!(
            pool2.get_matrix(&v3_sp_mat.hash).unwrap().as_ref(),
            &v3_sp_mat
        );

        // Verify v3 codec=3/4 rows were re-encoded as v4 canonical codecs (3=u8, 8=sparse).
        let conn = Connection::open(db.path()).unwrap();
        let (r_u8, cols_u8, c_u8, d_u8): (i64, i64, i64, Vec<u8>) = conn
            .query_row(
                "SELECT rows, cols, codec, data FROM matrices WHERE mat_hash = ?1",
                [v3_u8_mat.hash.0.as_slice()],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .unwrap();
        let c_sp: i64 = conn
            .query_row(
                "SELECT codec FROM matrices WHERE mat_hash = ?1",
                [v3_sp_mat.hash.0.as_slice()],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!((c_u8, c_sp), (3, 8));
        assert_eq!(
            decode_matrix(r_u8 as usize, cols_u8 as usize, c_u8 as u8, &d_u8).unwrap(),
            v3_u8_mat
        );

        let ir_loaded = pool2
            .analyze(&Nat::from_u64(7), &Limits::default(), None)
            .unwrap();
        let got7 = pool2
            .evaluate(
                &ir_loaded,
                &[Nat::from_u64(3), Nat::from_u64(4)],
                &Nat::from_u64(10),
                Some(0),
            )
            .unwrap();
        assert_eq!(got7, exp7);

        // Adding 1 new orbit mask on the migrated v3 SupportGraph appends only 1 row to d0_entries.
        let _ = pool2
            .evaluate(
                &ir_loaded,
                &[Nat::from_u64(3), Nat::from_u64(0)],
                &Nat::from_u64(10),
                Some(0),
            )
            .unwrap();
        let d_migrated = store.save_pool_delta_stats(&mut pool2).unwrap();
        assert_eq!(d_migrated.d0_entry_rows, 1);
        assert!(d_migrated.written_bytes <= 32);
        store.checkpoint_truncate().unwrap();
    }
}
