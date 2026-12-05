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
- **`blind-ir`** (`ir.rs`, `hash.rs`, `lower.rs`, `decompose.rs`): canonical `RegionIr`, 128-bit `IrHash`, Union-Find `decompose_region` with `write_only` sinks, and `classify_l0_topology` with exact finite-DAG closure.
- **`blind-core`**:
  - `d0/` (`matrix.rs`, `scc.rs`, `support.rs`, `guard_flow.rs`): dense `NatMatrix` engines, `try_apply_scc_power` (Tarjan SCC nilpotency, WCC subblocking, sparse `CsrMatrix` binary power), lazy `SupportGraph`, and `GuardFlowPlan` with same-face run-length batching and `evaluate_until_predicate`.
  - `l0/` (`phase.rs`, `resources.rs`, `dynamic.rs`): collaborative phase orchestrator (`eval_l0_collaborative`), `Nonrenewable`/`FiniteSupply`/`ResourceLoop` `(M, B)` semigroup solvers, and unified `NewtonPoly` + `GeoExpr` dynamic induction.
  - `hierarchy/` (`mod.rs`, `summary.rs`, `inductive.rs`): `eval_region_with_pool`, `try_eval_autonomous_calls`, `ChildSummary` with unipotent order-2/order-3 symbolic composition, guarded flat D0 child acceleration, stride-1/2 `eval_region_inductive`, and Brent core probing with `write_only` linear scaling.
  - `pool.rs`, `census.rs`, `literal.rs`, `types.rs`: LRU-governed `Pool` (with `decomp_cache`), orthogonal `run_census` / `classify_region_engine`, and exact literal fallback.
- **`blind-store`** (`lib.rs`, `schema.rs`, `codec_bin.rs`): versioned SQLite WAL `DiskStore` (`save_pool`, `save_pool_delta`, `load_into_pool`, `prune_lru`, `checkpoint_truncate`).
- **`blind-ffi` & `blind-cli`**: panic-safe C ABI `cdylib` (`blind_census_json`, `blind_pool_save_disk`, `blind_pool_load_disk`, `blind_pool_prune_disk`, fast `u64` eval) and single CLI (`decode`, `translate`, `eval`, `repl`, `census`).

## 2. Key Architectural Decisions

1. **Decoupling `(PID, Limits)` from `RegionIr` (`IrHash`):**
   - `blind-codec` decodes any `(PID, Limits)` into a normalized tree and produces an `IrHash` (128-bit content hash).
   - Two PIDs from different sublanguages (e.g. L0 `343` and canonical `507`) yield the **exact same `IrHash`** and share all analysis, matrices, support orbits, and disk cache entries.
   - Child `CALL` bodies are lowered to local normalized coordinates `0..W_child` with their own `IrHash`, making subprogram knowledge reusable across every parent program.
2. **Collaborative Phase Engines & Exact Topology Closure (`blind-ir`, `blind-core`):**
   - **Exact Finite-DAG Closure:** Acyclic delta targets with at least one finite source propagate bounded lifetime inflows in `classify_l0_topology`, reducing `GeneralL0` in `1..100,000` to `0.58%`.
   - **Collaborative L0 Handoff (`l0/phase.rs`):** Alternates monotone dead-op pruning, `GuardFlowPlan::evaluate_until_predicate` dormancy jumping (with bitwise `u64` mask stepping and homogeneous span batching), topology-specialized `(M, B)` resource loops, and unified polynomial/affine-geometric induction.
   - **Wide Sparse D0 (`d0/scc.rs`):** Prunes unreachable coordinates, short-circuits nilpotent DAGs via Tarjan SCCs, splits weakly-connected subblocks to hit `n <= 4` Cayley-Hamilton, and runs `CsrMatrix` binary powering on sparse components (`n >= 8`, density `< 25%`).
   - **Compositional Multi-Level Hierarchy:** Autonomous disjoint `CALL`s accumulate total payments in a stripped `parent_driver` and run once; `ChildSummary` accelerates `PureD0` children (including unipotent order-2/3 polynomial timers and guarded constant-timer loops) inside `eval_region_inductive`, falling back to Brent core cycle detection + `write_only` linear scaling.
3. **Orthogonal Engine Census (`census.rs` & `blind census`):**
   - `classify_region_engine` classifies any `RegionIr` directly from its IR and topology without matrix compilation, enabling fast coverage audits via `blind census` CLI and `blind_a4.census`.
4. **Tiered Mnemotechnics (`Pool` RAM LRU + `DiskStore` SQLite WAL):**
   - Hot RAM keeps content-addressed interned tables (`ir_cache`, `decomp_cache`, `matrix_cache`, `support_cache`, `guard_flows`, `child_summaries`) with byte accounting and LRU eviction under `max_ram_bytes`.
   - `blind-store` persists canonical artifacts (`ir_programs`, `matrices`, `supports`, `summaries`, `d0_links`) via incremental `save_pool_delta`, enforces disk caps via `prune_lru` + `checkpoint_truncate` (`Pool.prune_disk`), and versions schemas cleanly via `PRAGMA user_version`.
