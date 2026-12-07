# Changelog

All notable changes to **Blind-A4** are documented in this file.
Measured gate numbers and head-to-head comparisons are maintained in [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md).

## [1.0.0] — Wave 16: 100k Scale Audit, `blind ui` & Multi-OS Release Packaging

- **100k+ SQLite v5 WAL Scale & Crash Audit:** Added `crates/blind-store/tests/scale_100k.rs` (`scale_10k_wal_v5_fast_smoke` and `#[ignore]` `scale_100k_pids_sqlite_v5_wal_audit`) and `100,000`-PID `--preload-first` support in `benchmarks/console_session.py`, verifying `load_selected` latency, `0` cold-restart misses across v5 caches, `prune_lru` + `checkpoint_truncate` bounds, `SyncMode::Full` rollback + `PRAGMA quick_check = ok`, and `0` written bytes on hot repeats.
- **Zero-Bloat Loopback Workbench (`blind ui`):** Added `crates/blind-cli/src/ui.rs` + embedded `ui.html` (pure `std::net::TcpListener` on `127.0.0.1`, zero external HTTP crates or CDNs) providing matrix synthesis (`POST /api/synth-matrix`), signed synthesis (`POST /api/synth-signed`), `LeafMatrix` ROBDD synthesis (`POST /api/synth-leaf`), and optional `--db` reverse PID lookup (`POST /api/reverse-lookup`), verified by `tests/test_cli_ui.py`.
- **Release Packaging & CI Gates:**
  - Bumped workspace and Python package version to `1.0.0` (`MIT OR Apache-2.0`).
  - Extended [`.github/workflows/ci.yml`](.github/workflows/ci.yml) with `ruff check python tests benchmarks`, `cargo check -p blind-core --target wasm32-unknown-unknown`, PyO3 `_core` release build (`maturin develop --release`), and full Python test parity with and without `BLIND_A4_FORCE_CTYPES=1`.
  - Added [`.github/workflows/release.yml`](.github/workflows/release.yml) building `maturin` `abi3-py310` wheels (`manylinux_2_28_x86_64`, `manylinux_2_28_aarch64`, `win_amd64`, `macosx_universal2`), standalone `blind` CLI binaries, clean-venv wheel smoke runs (`benchmarks/run.py --mode smoke`), and `SHA256SUMS`.
  - Documented Waves 13–16 architecture in [`docs/adr/0010-pyo3-store-v5-l2-hierarchy-and-v1-release.md`](docs/adr/0010-pyo3-store-v5-l2-hierarchy-and-v1-release.md).

## [0.9.0] — Wave 15: L0 32-bit/64-bit Frontier Push

- **Rank-4 Non-Coexistence & `Rate`/`Ladder` Bounds:** Added `crates/blind-ir/src/coexistence.rs` (`cook_coexistence`, `recognize_coexistence`, `prune_coexistence_prefix`, `<= 32` passes), wired into `blind-ir` and `crates/blind-core/src/census.rs`; extended `crates/blind-core/src/l0/bounds.rs` with `BoundKind::Rate`, `BoundKind::Ladder`, and finite core-quotient cycle evaluation (`compute_core_quotient_slice`, `try_eval_core_quotient_first_zero`).
- **Generalized Pair-Phase Compression:** Added `crates/blind-core/src/l0/pair_phases.rs` (wired via `l0/pair.rs`) for gap-signed pair compression with resource debit operators and phase-cycle doubling.
- **`ResourceLoopMixed` Phase-Block & Rate Shortcuts:** Added `crates/blind-core/src/l0/res_fast.rs` (wired via `l0/resources.rs` and `l0/phase.rs`) projecting non-reservoir `u_vars` onto `GuardFlowPlan` phase blocks with `(M_cyc, debit_cyc)` doubling and `CycleRate` mean-rate shortcuts.

## [0.8.0] — Wave 14: Hierarchy L2+/L3+ & Quotient-Indexed Subtree Reuse

- **Alpha-Quotient Subtree & `HierEntry` Reuse:** Added `crates/blind-core/src/hierarchy/quotient.rs` (`alpha_normalize`, `quotient_key`, `QuotientSummary`, `PureD0TreeEntry`, `CachedLowerPlan`, `CachedProjCycle`) wired into `hierarchy/summary.rs` and `pool/evict.rs`.
- **L2+/L3+ Symbolic Composition & Multi-Phase `STOP`:** Added `crates/blind-core/src/hierarchy/l2_compose.rs` (wired into `hierarchy/feedback.rs` and `hierarchy/inductive.rs`) supporting degree `1..=4` `NewtonPoly` replay across nested calls (`sym_eval_call_poly`) and `period = 2..=8` `STOP` evaluation (`try_proj_cycle_multi_phase`).
- **Interacting Non-Identical Siblings:** Added `crates/blind-core/src/hierarchy/siblings.rs` (wired into `hierarchy/{clocks,mod}.rs`) for `2..=8` coupled sibling `CallNode`s sharing coordinates under a flat controller.

## [0.7.0] — Wave 13: PyO3 `_core` Bridge, SQLite WAL v5 & Persistent `blind repl`

- **PyO3 `abi3-py310` Native Extension (`crates/blind-py`):** Added `blind_a4._core` via `maturin` with GIL-free evaluation (`py.allow_threads`), `num-bigint` conversion, `WeakKeyDictionary` compatibility, and 2D `uint64` `memoryview`/NumPy batching, retaining `blind_a4._bridge` (`ctypes`) fallback and adding `tests/test_py_bridge_parity.py`.
- **SQLite `SCHEMA_VERSION = 5` & `Pool` Persistence:** Added `crates/blind-core/src/pool/persist.rs`, `crates/blind-store/src/power_hier.rs`, and `crates/blind-store/tests/wal_v5_roundtrip.rs`, persisting `MatrixPowerCache` (`d0_entries` slots `1..=4`) and `HierEntry` (`hier_entries` slots `100..=103`) with transitive-closure `DiskStore::load_selected`.
- **`DiskWindow` & Lazy Batch `blind repl`:** Added `crates/blind-store/src/window.rs` (`64`-PID WAL window + `>= 4 MiB` auto-truncate with `+16` backoff), `crates/blind-cli/src/repl.rs` (`--batch`, `--preload-first`, `--sync normal|full`), `blind_pool_attach_disk_ex` in `crates/blind-ffi/src/fast.rs`, and `benchmarks/console_session.py`.

## [0.6.0] — Waves 11–12: L0 Bounds, Finite Returns, Synthesis & WAL Audit

- Added integer-CSP flow/core bounds + `P`-saturation (`l0/bounds.rs`), `PositiveFirClock` + `FunctionalCrossing` (`l0/positive_fir.rs`), and finite-returns `Comparable`/`Monomial`/`Euclid` loops (`l0/{returns,returns_loops}.rs`).
- Reordered hierarchy dispatch in `hierarchy/inductive.rs`, added $O(1)$ `SignedInt::div_floor` clock jumps in `hierarchy/clocks.rs`, and separated `BoundedMacroL0` in `census.rs`.
- Upgraded D0/ROBDD synthesis (`d0/{synthesis,synth_search,leaf_matrix,leaf_synth}.rs`) with DP fanout-vs-doubling, register coalescing, signed-delta synthesis (`--signed`), canonical branch-and-bound (`--canonical`), and `guardDirectly`/`routeProgram` hoisting.
- Added `Pool.load_selected_disk`, `SyncMode::Full` crash/rollback audit (`wal_crash_audit.rs`), and expanded `Blind-A3` parity (`ADR 0009`).

## [0.5.0] — Waves 8–10: D0 Power Cache, WAL v4, Binary BigInt FFI & Projected Hierarchy

- Added `UnipotentPlan`, `CayleyHamiltonPlan` ($n \le 16$), `PreparedMatrix`, `TransientPeelPlan`, `MatrixPowerCache` (`d0/power.rs`), and $O(\log N)$ `EvictHeap` (`pool/evict.rs`).
- Upgraded `blind-store` to `SCHEMA_VERSION = 4` (`d0_entries` incremental slots `5, 6, 80` and BFS `DiskStore::load_selected`).
- Added single-pass binary BigInt & batch `u64` C ABI (`blind-ffi/src/fast.rs`), projected hierarchy feedback/lowering/date-only `STOP` slicing, and hardened `.xd` compiler anti-DoS bounds (`ADR 0008`).

## [0.4.0] — Wave 7: `LeafMatrix` ROBDDs, Matrix Synthesis & Direct `.xd` Interpreter

- Added direct PID-backed `.xd` RPN evaluation (`python/blind_a4/compiler/{expressions,script,programs}.py`).
- Added $O(\log M)$ `synthesize_matrix`, `shortest_matrix_word`, canonical ROBDD `LeafMatrix` (`d0/leaf_matrix.rs`), `GuardKey::Leaf` sharing, SQLite v3 `reverse_pids`, and multi-stage CRT `RelayStack` (`ADR 0007`).

## [0.3.0] — Wave 6: Synchronized Pair Contraction, CRT Dormancy & WAL v2

- Added intra-pass `prune_dead_at_cut`, reservoir closure, iterative `try_eval_synchronized_pair` (`l0/pair.rs`), `ComponentOrbitPlan` CRT dormancy (`d0/crt.rs`), L1 `(M, B)` semigroup lifting (`hierarchy/lift.rs`), and SQLite v2 `pid_index` (`ADR 0006`).

## [0.2.0] — Wave 5: Collaborative Phase Engines, Sparse D0 & Incremental Store

- Added collaborative `l0/phase.rs` handoff, finite-DAG closure (`blind-ir/src/decompose.rs`), Tarjan SCC + sparse `CsrMatrix` powering (`d0/scc.rs`), unified `NewtonPoly` + `GeoExpr` induction (`l0/dynamic.rs`), autonomous child calls, `blind census`, and `save_pool_delta` / `prune_lru` (`ADR 0005`).

## [0.1.0] — Phases 0–4: Foundations, Core Engines & Tiered Mnemotechnics

- Established `blind-bigint` (`SmallNat` + `BitBudget`), immutable `pid-tree-v1` `blind-codec`, content-addressed `blind-ir`, L0/D0/hierarchical engines (`blind-core`), SQLite WAL `blind-store`, panic-safe `blind-ffi` C ABI, `blind-cli`, `.xd` compiler frontend, differential `oracle.py`, and 5 North Star benchmark suites (`ADRs 0001–0004`).
