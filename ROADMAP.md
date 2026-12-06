# Blind-A4 Roadmap

Each phase is gated on 100% differential oracle verification and `docs/BENCHMARKS.md` measurements.

## Phase 0 — Foundations & Sacred Contracts (Completed in v0.1.0)
- Normative specs: `FORMAT.md`, `SEMANTICS.md`, `XD_LANGUAGE.md`, `ARCHITECTURE.md`, `BENCHMARKS.md`.
- `blind-bigint`: `SmallNat` (`u64` inline SVO + `Box<BigUint>` overflow) & preventive `BitBudget`.
- `blind-codec`: immutable `pid-tree-v1` (`decode`, `encode`, `translate`) with 100% parity.
- Minimal pure-Python differential oracle (`python/blind_a4/oracle.py`).

## Phase 1 — Canonical IR & Core L0-D0 Engine (Completed in v0.1.0)
- `blind-ir`: `RegionIr` decoupled from `(PID, Limits)` via structural `IrHash`, port signatures, and Union-Find component partitioning with write-only accumulators.
- `blind-core` D0: `NatMatrix`, 4 clean power engines (zero/id peeling, functional graph cycles, Cayley-Hamilton minimal polynomial for small cores, binary exp), lazy `SupportGraph` with canonical cycle rotation, lazy `GuardFlow` DAG.

## Phase 2 — L0 Deltas, Resources & Dynamic Induction (Completed in v0.1.0)
- Topology classifier: `PureD0`, `Nonrenewable`, `FiniteSupply`, `ResourceLoop` (`DeltaClosed` Type A vs `AutonomousD0` Type B), `GeneralL0`.
- `(M, B)` debit-operator semigroup for finite-supply resource loops + potential saturation for `STOP`.
- `DynamicInductor`: finite-difference polynomial induction ($d = 1..4$) with exact symbolic verification and exact root/cutoff bisection on original instruction cuts.

## Phase 3 — Compositional Multi-Level Hierarchy (Completed in v0.1.0)
- `ChildSummary`: regional port signatures + closed-form affine/polynomial summaries keyed by child `IrHash`.
- Multi-level `InductiveLoop`: accelerates `CALL` bodies and parent loops in $O(1)$ per phase without enumerating syntactic templates.
- Exact explicit-stack fallback with idle-call skipping and Brent cycle detection.

## Phase 4 — Tiered Mnemotechnics (RAM LRU + SQLite WAL) & Interfaces (Completed in v0.1.0)
- `Pool` memory accounting (`tracked_bytes`) with configurable `max_ram_bytes` LRU eviction.
- `blind-store`: versioned relational SQLite WAL store for IR, matrices, support orbits, and regional summaries.
- `blind-ffi` (C ABI `cdylib`), `blind-cli` (single REPL + batch/eval), `blind_a4.compiler` (`.xd`), and 5 North Star benchmark suites.

## Phase 5 — Collaborative Phase Engines, Sparse D0 & Incremental Mnemotechnics (Completed in v0.2.0)
- **Collaborative L0 Phase Handoff (`l0/phase.rs` & `GuardFlowPlan`)**: monotone positivity dead-op pruning, bitwise `u64` same-face run-length batching in `GuardFlowPlan`, dormant-delta D0 dormancy jumping (`evaluate_until_predicate`), and bidirectional handoff with `Nonrenewable`/`FiniteSupply`/`ResourceLoop` (`O(1)` stationary + doubling `(M, B)`) and unified `GeneralL0` dynamic induction.
- **Exact Finite-DAG Closure (`blind-ir/src/decompose.rs`)**: acyclic delta targets with at least one finite source propagate bounded lifetime inflows, reducing `GeneralL0` in `1..100,000` to `0.58%` (579 PIDs).
- **Tarjan SCC & Sparse CSR Matrix Powering (`d0/scc.rs`)**: unreachable coordinate pruning, Tarjan SCC nilpotency short-circuit, weakly-connected subblock splitting, and sparse `CsrMatrix` binary powering for `n >= 8`, density `< 25%`.
- **Unified Dynamic Induction (`l0/dynamic.rs`)**: period-1 (`deg 1..4`), period-2/3 (`deg 1..3`), and exact affine-geometric `GeoExpr` (`r_coeff * r^k + k_coeff * k + const_coeff`) leaps.
- **Hierarchical Scaling v2 (`hierarchy/`)**: autonomous disjoint `CALL` payment accumulation (`try_eval_autonomous_calls`), unipotent order-2/order-3 symbolic child composition (`apply_unipotent_poly_timer`), guarded flat D0 child acceleration, period-2 induction, and Brent core probing + `write_only` linear scaling.
- **Orthogonal Census & Incremental Mnemotechnics**: `blind census` CLI + `ba.census` API, `Pool.decomp_cache`, `DiskStore::save_pool_delta`, `prune_lru` + `checkpoint_truncate`, and `Pool.prune_disk`.

## Phase 6 — Synchronized Pair Contraction, CRT Dormancy, L1 Lifting & Persistent WAL v2 (Completed in v0.3.0)
- **Dead-at-Cut Pruning, Reservoir Closure & Iterative Synchronized Pair Contraction (`blind-ir`, `l0/pair.rs`)**: `prune_dead_at_cut` eliminates statically unreachable intra-pass ops, monotone reservoir fixed-point closure classifies finite-cut cyclic reservoirs, and `try_eval_synchronized_pair` contracts $u - v$ invariant delta pairs iteratively to D0 — achieving **100.00% static/pair L0 coverage (`0 GeneralL0`) across `1..100,000`**.
- **Component-Factored Orbit & CRT Dormancy (`d0/crt.rs`, `d0/guard_flow.rs`)**: `ComponentOrbitPlan` solves multi-component non-coprime CRT alignments in $O(1)$ (`earliest_any_event_u128`), wired into `GuardFlowPlan::try_crt_face_step` alongside active-op face matrix deduplication (`active_matrices`).
- **Hierarchical Sub-Classification, Read-Only Guard Stripping & L1 `(M, B)` Lifting (`hierarchy/lift.rs`, `mod.rs`, `inductive.rs`)**: `HierarchyClass` sub-classification, static elimination/stripping of read-only guarded calls, $O(\log T)$ `(M, debit_rows)` semigroup lifting for L1 `ConstantTimerLinear` loops, and adaptive stall backoff (`1..256`) for Brent core probing.
- **Persistent SQLite v2 `pid_index` & Attached Sessions (`blind-store`, `blind-ffi`, `blind_a4`)**: `SCHEMA_VERSION = 2` adds `pid_index` for zero-decode cold reloads (`ir_hits > 0, ir_misses == 0`) with orphan cleanup in `prune_lru`, plus `Pool.attach_disk` / `Pool.flush_disk` FFI session caching.
- **10,000+ Differential Fuzz & Stress Audit**: expanded Python + Rust differential, `BitBudget`, RAM/WAL LRU, and `.xd` large-scale (`10^9..10^12`) verification with 0 mismatches.

## Phase 7 — Canonical `LeafMatrix` ROBDDs, Matrix Synthesis, Direct `.xd` Interpretation & Multi-Stage CRT Relays (Completed in v0.4.0)
- **Direct PID-Backed `.xd` RPN Interpreter (`python/blind_a4/compiler/`)**: `expressions.py` (`evaluate_parsed_expression`, `evaluate_expression`), `script.py` (`run_script`), and `programs.py` (`WeakKeyDictionary` `_ANALYZED_CACHE`) execute `.xd` calls directly against cached per-program PIDs without destructive tree inlining, while preserving `compile_expression`.
- **Exact D0 Matrix Synthesis & Canonical `LeafMatrix` ROBDD (`d0/synthesis.rs`, `d0/leaf_matrix.rs`)**: $O(\log M)$ binary-doubling `synthesize_matrix`, 0-aux exact BFS `shortest_matrix_word` ($1 \le n \le 4$), canonical ROBDD `LeafMatrix` closed language (`lm(width=N) { ... }`), and zero-constant-1 inverse synthesis (`synthesize_leaf_matrix`).
- **ROBDD `Pool` Sharing, SQLite v3 `reverse_pids` & Synthesis Surfaces (`pool.rs`, `blind-store`, `blind-ffi/src/synth.rs`, `blind-cli`, `blind_a4`)**: `GuardKey::Leaf(LeafMatrixHash)` sharing across guarded D0 PIDs, `SCHEMA_VERSION = 3` `reverse_pids` (`MatrixHash` / `LeafMatrixHash -> min PID`), CLI `synth-matrix` / `leaf-matrix`, FFI `blind_*_matrix_json` / `blind_pool_lookup_reverse_pid`, and Python `synthesize_matrix` / `leaf_matrix` / `synthesize_leaf_matrix` / `Pool.lookup_*_pid`.
- **L0 Cross-Pass Pruning, Frontier Linear Resolve, Guarded Hierarchy Dispatch & Multi-Stage CRT `RelayStack`**: cross-pass `post_pass1_mz_inv` / `prune_post_pass1` (`PostPass1PrefixL0`), `resolve_unguarded_linear_pass` (resolving PID `196501` and `32b`/`64b` frontier cases), `strip_readonly_guards` / `is_parametric_guard_covered`, dead-call pruning & depth-2+ `PureD0Tree` folding, `step_flat_delta_call_symbolic` (`526`/`528`/`570`), hierarchical `RelayStack` multi-stage CRT pulse relay compression, and multi-threaded `1M+` census with `--quotient` compression metrics.

## Phase 8 — D0 Power Cache, SQLite WAL v4, Binary BigInt FFI, Projected Hierarchy & Compiler Hardening (Completed in v0.5.0)
- **D0 Algebraic Powering & $O(\log N)$ Pool LRU (`d0/power.rs`, `pool/{mod.rs, evict.rs}`)**: `UnipotentPlan` exact binomial powering $(I+N)^T v$ (`T = 2^96+31337`, `2^512+7`), generalized `CayleyHamiltonPlan` up to $n \le 16$, `PreparedMatrix` active-coordinate reduction, `TransientPeelPlan` prefix/suffix peeling, `MatrixPowerCache` ($M^{2^k}$ ladders + materialized products), and `EvictHeap` $O(\log N)$ LRU eviction.
- **SQLite WAL v4 Incremental `d0_entries` & BFS `load_selected` (`blind-store`)**: `SCHEMA_VERSION = 4` adds `d0_entries` (`SLOT_SUPPORT_ORBIT`, `SLOT_FIRST_ZERO`, `SLOT_LEAF_OR_GUARD`) for append-only incremental orbit/stop persistence, v3→v4 matrix codec migration, and transitive-closure `DiskStore::load_selected`.
- **Single-Pass Binary BigInt FFI (`blind-ffi/src/fast.rs`, `python/blind_a4/`)**: `blind_pool_evaluate_bin`, `blind_free_bytes`, and `blind_pool_evaluate_batch_u64` (`evaluate_batch` / `apply_batch`), cached per-width `u64` scratch buffers, and adaptive `_prefer_bin_steps` BigInt routing.
- **Projected Hierarchy, Feedback Coupling & Date-Only `STOP` (`hierarchy/`)**: coupled feedback projection across child calls, bounded-call macro lowering to flat L0, `activation_bound` arrival/recharge `Never` certification, backward `date_slice` isolation for `stop_variable` queries, and cached payment/clock calendars.
- **`.xd` Compiler Anti-DoS Hardening & `optimize=True/False` Parity (`python/blind_a4/compiler/`)**: chunked bounded import reads (`read_source`), `_SOURCE_CHARS_PER_STATEMENT`, `remaining_chars`, `remaining_statements`, `read_program` instruction budgets, `_preflight_lowering` AST size checks, and explicit `optimize=False` execution parity.

---

## Phase 9+ — Open Frontiers for Future Contributors & AI Models (v0.6+)

Future work should pick **one** high-leverage frontier at a time and clear the ROI gate in `AGENTS.md`:

1. **Cross-Depth `ChildSummary` Algebra:** Extend `ChildSummary` beyond `PureD0` to closed-form guarded/affine summaries reusable across `L1 -> L2+` call graphs.
2. **SIMD / Bit-Packed Support & Matrix Kernels:** AVX2/NEON bitset support orbits and small-matrix matvec kernels for `W <= 64`.
3. **Parallel Component & Independent-Group Execution:** Lock-free / concurrent shared `Pool` (read-mostly interned `Arc` tables) so independent groups execute in parallel without discarding learned facts.
4. **Optional GMP Backend & `wasm32` Target:** Compile `blind-core` to `wasm32` (browser OPFS) or optionally link GMP behind a Cargo feature flag for multi-million-bit arithmetic.
