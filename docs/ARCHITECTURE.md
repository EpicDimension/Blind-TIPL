# Architecture (`ARCHITECTURE.md`)

Blind-A4 separates **Syntax & Encoding** from **Canonical IR**, **Exact Execution & Algebraic Acceleration**, and **Tiered Mnemotechnics (RAM + Disk)**.

## 1. Crate & Module Layout

```text
blind-cli ──┐
            ├──▶ blind-store ──▶ blind-core ──▶ blind-ir ──▶ blind-codec ──▶ blind-bigint
blind-ffi ──┘          ▲              ▲             ▲
                       └──────────────┴─────────────┘
```

No source file exceeds 1,000 LOC; no cyclic dependencies exist.

- **`blind-bigint`** (`nat.rs`, `signed.rs`, `limits.rs`): `Nat` (`Small(u64)` inline SVO + `Box<BigUint>` overflow), exact `SignedInt` Newton evaluation, and preventive `BitBudget`.
- **`blind-codec`** (`codec.rs`, `alphabet.rs`): immutable `pid-tree-v1` bijection (`decode`, `encode`, `translate`).
- **`blind-ir`** (`ir.rs`, `hash.rs`, `lower.rs`, `decompose.rs`): canonical `RegionIr`, 128-bit `IrHash`, Union-Find `decompose_region` with `write_only` sinks, `prune_dead_at_cut` intra-pass dead-op elimination, `find_synchronized_pair`, and `classify_l0_topology` with exact finite-DAG + monotone reservoir closure.
- **`blind-core`**:
  - `d0/` (`matrix.rs`, `scc.rs`, `support.rs`, `guard_flow.rs`, `crt.rs`): dense `NatMatrix` engines, `try_apply_scc_power` (Tarjan SCC nilpotency, WCC subblocking, sparse `CsrMatrix` binary power), lazy `SupportGraph`, `GuardFlowPlan` with active-op face deduplication (`active_matrices`) and `evaluate_until_conjunctions`, and `ComponentOrbitPlan` CRT dormancy solver.
  - `l0/` (`phase.rs`, `resources.rs`, `dynamic.rs`, `pair.rs`): collaborative phase orchestrator (`eval_l0_collaborative`), `Nonrenewable`/`FiniteSupply`/`ResourceLoop` `(M, B)` semigroup solvers, unified `NewtonPoly` + `GeoExpr` dynamic induction, and iterative synchronized pair contraction (`try_eval_synchronized_pair`).
  - `hierarchy/` (`mod.rs`, `summary.rs`, `inductive.rs`, `lift.rs`): `eval_region_with_pool`, `try_eval_autonomous_calls` (with read-only guarded call stripping), `ChildSummary` with unipotent order-2/order-3 symbolic composition, `HierarchyClass` + L1 `(M, B)` semigroup lifting (`try_eval_l1_resource_loop`), stride-1/2 `eval_region_inductive`, and adaptive-backoff Brent core probing with `write_only` linear scaling.
  - `pool.rs`, `census.rs`, `literal.rs`, `types.rs`: LRU-governed `Pool` (with `decomp_cache` and `pid_index`), orthogonal `run_census` / `classify_region_engine` (incl. `SynchronizedPairL0`), and exact literal fallback.
- **`blind-store`** (`lib.rs`, `schema.rs`, `codec_bin.rs`): versioned SQLite WAL `DiskStore` (`SCHEMA_VERSION = 2` with `pid_index`, `save_pool`, `save_pool_delta`, `load_into_pool`, `prune_lru`, `checkpoint_truncate`).
- **`blind-ffi` & `blind-cli`**: panic-safe C ABI `cdylib` (`blind_census_json`, `blind_pool_attach_disk`, `blind_pool_flush_disk`, `blind_pool_save_disk`, `blind_pool_load_disk`, `blind_pool_prune_disk`, fast `u64` eval) and single CLI (`decode`, `translate`, `eval`, `repl`, `census`).

## 2. Key Architectural Decisions

1. **Decoupling `(PID, Limits)` from `RegionIr` (`IrHash`):**
   - `blind-codec` decodes any `(PID, Limits)` into a normalized tree and produces an `IrHash` (128-bit content hash).
   - Two PIDs from different sublanguages (e.g. L0 `343` and canonical `507`) yield the **exact same `IrHash`** and share all analysis, matrices, support orbits, and disk cache entries.
   - Child `CALL` bodies are lowered to local normalized coordinates `0..W_child` with their own `IrHash`, making subprogram knowledge reusable across every parent program.
2. **Collaborative Phase Engines, Exact Topology Closure & CRT Dormancy (`blind-ir`, `blind-core`):**
   - **Dead-at-Cut Pruning & Monotone Reservoir Closure:** `prune_dead_at_cut` eliminates statically unreachable intra-pass ops, and `classify_l0_topology` propagates bounded inflows across both acyclic DAGs and cyclic finite-cut reservoirs.
   - **Iterative Synchronized Pair Contraction (`l0/pair.rs`):** Collapses balanced `u - v` difference-preserving delta pairs into unary D0 transfers on `lo`, eliminating **100% of `GeneralL0` in `1..100,000`** (`0 GeneralL0`).
   - **Collaborative L0 Handoff (`l0/phase.rs`, `GuardFlowPlan`, `d0/crt.rs`):** Alternates dead-op pruning, `GuardFlowPlan` dormancy jumping (with bitwise `u64` stepping, active-op `active_matrices` deduplication, and `ComponentOrbitPlan` non-coprime CRT alignment), `(M, B)` resource loops, and unified polynomial/affine-geometric induction.
   - **Wide Sparse D0 (`d0/scc.rs`):** Prunes unreachable coordinates, short-circuits nilpotent DAGs via Tarjan SCCs, splits weakly-connected subblocks to hit `n <= 4` Cayley-Hamilton, and runs `CsrMatrix` binary powering on sparse components (`n >= 8`, density `< 25%`).
   - **Compositional Multi-Level Hierarchy (`hierarchy/`):** Strips read-only guarded calls (`try_eval_autonomous_calls`), lifts constant/parameter-timer `ConstantTimerLinear` L1 loops into `(M, debit_rows)` semigroups (`hierarchy/lift.rs`), accelerates `PureD0` children via `ChildSummary` (including unipotent order-2/3 polynomial timers and guarded constant-timer loops), and falls back to adaptive-backoff Brent core probing + `write_only` linear scaling.
3. **Orthogonal Engine Census (`census.rs` & `blind census`):**
   - `classify_region_engine` classifies any `RegionIr` directly from its IR and topology (including `SynchronizedPairL0`) without matrix compilation, enabling fast coverage audits via `blind census` CLI and `blind_a4.census`.
4. **Tiered Mnemotechnics (`Pool` RAM LRU + `DiskStore` SQLite WAL v2):**
   - Hot RAM keeps content-addressed interned tables (`ir_cache`, `decomp_cache`, `matrix_cache`, `support_cache`, `guard_flows`, `child_summaries`) plus `pid_index` with byte accounting and LRU eviction under `max_ram_bytes`.
   - `blind-store` (`SCHEMA_VERSION = 2`) persists canonical artifacts (`ir_programs`, `matrices`, `supports`, `summaries`, `d0_links`, `pid_index`) via incremental `save_pool_delta`, supports persistent attached sessions (`Pool.attach_disk` / `Pool.flush_disk`) with zero-decode cold reloads, enforces disk caps via `prune_lru` (cleaning orphaned `d0_links` & `pid_index` rows) + `checkpoint_truncate`, and versions schemas via `PRAGMA user_version`.
