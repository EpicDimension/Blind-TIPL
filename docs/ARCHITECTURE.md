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
- **`blind-ir`** (`ir.rs`, `hash.rs`, `lower.rs`, `decompose.rs`): canonical `RegionIr`, 128-bit `IrHash`, Union-Find `decompose_region` with `write_only` sinks, `prune_dead_at_cut` intra-pass and `post_pass1_mz_inv` / `prune_post_pass1` cross-pass dead-op elimination, `strip_readonly_guards` / `is_parametric_guard_covered`, `resolve_unguarded_linear_pass`, `find_synchronized_pair`, and `classify_l0_topology` with exact finite-DAG + monotone reservoir + finite-prefix closure (`has_finite_prefix_to_covered`).
- **`blind-core`**:
  - `d0/` (`matrix.rs`, `scc.rs`, `support.rs`, `guard_flow.rs`, `crt.rs`, `leaf_matrix.rs`, `synthesis.rs`): dense `NatMatrix` engines, `try_apply_scc_power` (Tarjan SCC nilpotency, WCC subblocking, sparse `CsrMatrix` binary power), lazy `SupportGraph`, `GuardFlowPlan` with active-op face deduplication (`active_matrices`) and `evaluate_until_conjunctions`, `ComponentOrbitPlan` CRT dormancy solver + `RelayStack` / `solve_relay_cycles` multi-stage pulse relay compression, canonical ROBDD `LeafMatrix` (`compile_leaf_matrix`, `format_leaf_matrix`, `parse_leaf_matrix`, `synthesize_leaf_matrix`), and exact D0 `MatrixSynthesis` (`synthesize_matrix`, `shortest_matrix_word`).
  - `l0/` (`phase.rs`, `resources.rs`, `dynamic.rs`, `pair.rs`): collaborative phase orchestrator (`eval_l0_collaborative`) with cross-pass `prune_post_pass1`, `resolve_unguarded_linear_pass`, and `strip_readonly_guards`, `Nonrenewable`/`FiniteSupply`/`ResourceLoop` `(M, B)` semigroup solvers, unified `NewtonPoly` + `GeoExpr` dynamic induction, and iterative synchronized pair contraction (`try_eval_synchronized_pair`).
  - `hierarchy/` (`mod.rs`, `summary.rs`, `inductive.rs`, `lift.rs`): `eval_region_with_pool`, `try_eval_autonomous_calls` (with dead-call pruning and read-only guarded call stripping), `ChildSummary` with unipotent order-2/order-3 symbolic composition, `HierarchyClass` + L1 `(M, B)` semigroup lifting (`try_eval_l1_resource_loop`) + depth-2+ `eval_pure_d0_tree_const_timer` folding, `step_flat_delta_call_symbolic` guarded flat-delta child acceleration, stride-1/2 `eval_region_inductive`, and adaptive-backoff Brent core probing with `write_only` linear scaling.
  - `pool.rs`, `census.rs`, `literal.rs`, `types.rs`: LRU-governed `Pool` (with `decomp_cache`, `pid_index`, `leaf_matrices`, `GuardKey::Leaf(LeafMatrixHash)` sharing, and `reverse_matrix_pids`/`reverse_leaf_pids`), parallel orthogonal `run_census_with_options` / `classify_region_engine` (incl. `SynchronizedPairL0`, `PostPass1PrefixL0`, and `QuotientSummary`), and exact literal fallback.
- **`blind-store`** (`lib.rs`, `schema.rs`, `codec_bin.rs`): versioned SQLite WAL `DiskStore` (`SCHEMA_VERSION = 3` with `pid_index`, `reverse_pids`, `save_pool`, `save_pool_delta`, `load_into_pool`, `prune_lru`, `checkpoint_truncate`).
- **`blind-ffi`** (`lib.rs`, `synth.rs`) & **`blind-cli`** (`main.rs`): panic-safe C ABI `cdylib` (`blind_census_json_ext`, `blind_pool_attach_disk`, `blind_pool_flush_disk`, `blind_pool_save_disk`, `blind_pool_load_disk`, `blind_pool_prune_disk`, `blind_synth_matrix_json`, `blind_leaf_matrix_json`, `blind_synth_leaf_matrix_json`, `blind_pool_lookup_reverse_pid`, fast `u64` eval) and single CLI (`decode`, `translate`, `eval`, `repl`, `census`, `synth-matrix`, `leaf-matrix`).

## 2. Key Architectural Decisions

1. **Decoupling `(PID, Limits)` from `RegionIr` (`IrHash`) and ROBDD `LeafMatrixHash`:**
   - `blind-codec` decodes any `(PID, Limits)` into a normalized tree and produces an `IrHash` (128-bit content hash).
   - Two PIDs from different sublanguages (e.g. L0 `343` and canonical `507`) yield the **exact same `IrHash`** and share all analysis, matrices, support orbits, and disk cache entries.
   - Guarded D0 programs with `<= 8` relevant guard variables compile to a canonical ROBDD `LeafMatrix` (`LeafMatrixHash`), allowing distinct syntactic programs with equivalent guarded semantics to share `GuardFlowPlan`s in `Pool` (`GuardKey::Leaf(LeafMatrixHash)`).
   - Child `CALL` bodies are lowered to local normalized coordinates `0..W_child` with their own `IrHash`, making subprogram knowledge reusable across every parent program.
2. **Exact D0 & ROBDD Inverse Synthesis (`d0/synthesis.rs`, `d0/leaf_matrix.rs`):**
   - `synthesize_matrix` synthesizes any square `NatMatrix` into a canonical D0 PID in $O(\log M)$ instructions via binary doubling, while `shortest_matrix_word` finds exact 0-auxiliary minimal words for $1 \le n \le 4$.
   - `compile_leaf_matrix`, `format_leaf_matrix`, `parse_leaf_matrix`, and `synthesize_leaf_matrix` define a closed canonical ROBDD language `lm(width=N) { ... }` with zero-constant-1 inverse synthesis back to `pid-tree-v1` (`Limits::d0()`).
3. **Collaborative Phase Engines, Exact Topology Closure & Multi-Stage CRT Relays (`blind-ir`, `blind-core`):**
   - **Intra- & Cross-Pass Pruning, Linear Delta Resolve & Reservoir Closure (`blind-ir`, `l0/`):** `prune_dead_at_cut`, `post_pass1_mz_inv`/`prune_post_pass1`, `strip_readonly_guards`, and `resolve_unguarded_linear_pass` eliminate dead instructions, read-only guards, and comparable linear-pass deltas (e.g. `196501`), while `classify_l0_topology` closes acyclic DAGs, cyclic finite-cut reservoirs, and finite prefixes.
   - **Iterative Synchronized Pair Contraction (`l0/pair.rs`):** Collapses balanced `u - v` difference-preserving delta pairs into unary D0 transfers on `lo`, eliminating **100% of `GeneralL0` in `1..100,000`** (`0 GeneralL0`).
   - **Collaborative L0 Handoff & CRT `RelayStack` (`l0/phase.rs`, `d0/guard_flow.rs`, `d0/crt.rs`):** Alternates pruning, `GuardFlowPlan` dormancy jumping (with bitwise `u64` stepping, active-op `active_matrices` deduplication, `ComponentOrbitPlan` non-coprime CRT alignment, and hierarchical `RelayStack` / `solve_relay_cycles` compression for cascaded multi-stage pulse relays), `(M, B)` resource loops, and unified polynomial/affine-geometric induction.
   - **Wide Sparse D0 (`d0/scc.rs`):** Prunes unreachable coordinates, short-circuits nilpotent DAGs via Tarjan SCCs, splits weakly-connected subblocks to hit `n <= 4` Cayley-Hamilton, and runs `CsrMatrix` binary powering on sparse components (`n >= 8`, density `< 25%`).
   - **Compositional Multi-Level Hierarchy (`hierarchy/`):** Prunes dead calls and strips read-only guarded calls (`try_eval_autonomous_calls`), lifts constant/parameter-timer `ConstantTimerLinear` L1 loops into `(M, debit_rows)` semigroups (`hierarchy/lift.rs`), folds depth-2+ `PureD0Tree` calls (`eval_pure_d0_tree_const_timer`), accelerates guarded flat-delta child calls (`step_flat_delta_call_symbolic` for `526`/`528`/`570`), and falls back to adaptive-backoff Brent core probing + `write_only` linear scaling.
4. **Direct `.xd` RPN Interpretation (`python/blind_a4/compiler/`):**
   - `expressions.py` and `script.py` parse `.xd` expressions to RPN actions and evaluate them directly via `Program.evaluate` with a `WeakKeyDictionary` `AnalyzedProgram` cache (`programs.py`), retaining `compile_expression` for explicit monolithic PID compilation.
5. **Parallel Orthogonal Census & Quotienting (`census.rs`, `blind census`):**
   - `run_census_with_options` scans 1M+ PIDs across multi-threaded workers (`--threads`) and computes `QuotientSummary` (`--quotient`) compression ratios over `NatMatrix::hash` (`PureD0Unguarded`) and `LeafMatrixHash` (`GuardFlowD0`).
6. **Tiered Mnemotechnics (`Pool` RAM LRU + `DiskStore` SQLite WAL v3):**
   - Hot RAM keeps content-addressed interned tables (`ir_cache`, `decomp_cache`, `matrix_cache`, `support_cache`, `leaf_matrices`, `guard_flows`, `child_summaries`) plus `pid_index` and reverse PID maps (`reverse_matrix_pids`, `reverse_leaf_pids`) with byte accounting and LRU eviction under `max_ram_bytes`.
   - `blind-store` (`SCHEMA_VERSION = 3`) persists canonical artifacts (`ir_programs`, `matrices`, `supports`, `summaries`, `d0_links`, `pid_index`, `reverse_pids`) via incremental `save_pool_delta`, supports attached sessions (`Pool.attach_disk` / `Pool.flush_disk`) with zero-decode cold reloads, enforces disk caps via `prune_lru` + `checkpoint_truncate`, and versions schemas via `PRAGMA user_version`.
