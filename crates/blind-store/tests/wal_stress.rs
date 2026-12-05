use blind_bigint::Nat;
use blind_codec::Limits;
use blind_core::d0::MatrixHash;
use blind_core::literal::eval_region_literal;
use blind_core::{EvalResult, Pool, PoolConfig};
use blind_ir::IrHash;
use blind_store::DiskStore;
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
