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

---

## Phase 5+ — Open Frontiers for Future Contributors & AI Models

Future work should pick **one** high-leverage frontier at a time and clear the ROI gate in `AGENTS.md`:

1. **SIMD / Bit-Packed Support & Matrix Kernels:** AVX2/NEON bitset support orbits and small-matrix matvec kernels for `W <= 64`.
2. **Modular `.xd` Compilation (No Destructive Inlining):** Emit reusable `Call` subprograms in `compiler/expressions.py` so `RegionIr` cache hit rates stay near 100% across large scripts, and optimize `.xd` for L0-D0 recognizability rather than minimal PID integer.
3. **Geometric / Exponential Induction (`A + B*k + C*r^k`) & Period-`p` Multi-Level Lifting:** Extend `DynamicInductor` cleanly to pure geometric/periodic sequences via a single unified recurrence verifier.
4. **Adaptive Disk Eviction & Memory-Mapped Matrix Store:** Heat-based promotion/demotion between hot RAM, compressed SQLite WAL, and zero-copy reads when cache grows to gigabytes.
5. **Parallel Component & Independent-Group Execution:** Lock-free / concurrent shared `Pool` (read-mostly interned `Arc` tables) so independent groups execute in parallel without discarding learned facts.
6. **Optional GMP Backend & `wasm32` Target:** Compile `blind-core` to `wasm32` (browser OPFS) or optionally link GMP behind a Cargo feature flag for multi-million-bit arithmetic.
