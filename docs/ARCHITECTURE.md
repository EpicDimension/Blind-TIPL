# Architecture (`ARCHITECTURE.md`)

Blind-A4 separates **Syntax & Encoding** from **Canonical IR**, **Exact Execution & Algebraic Acceleration**, and **Tiered Mnemotechnics (RAM + Disk)**.

## 1. Crate Dependency DAG

```text
blind-cli ──┐
            ├──▶ blind-store ──▶ blind-core ──▶ blind-ir ──▶ blind-codec ──▶ blind-bigint
blind-ffi ──┘          ▲              ▲             ▲
                       └──────────────┴─────────────┘
```

No crate exceeds ~1,000 LOC per file; no cyclic dependencies exist.

## 2. Key Architectural Decisions

1. **Decoupling `(PID, Limits)` from `RegionIr` (`IrHash`):**
   - `blind-codec` decodes any `(PID, Limits)` into a normalized tree and produces an `IrHash` (128-bit content hash).
   - Two PIDs from different sublanguages (e.g. L0 `343` and canonical `507`) yield the **exact same `IrHash`** and share all analysis, matrices, support orbits, and disk cache entries.
   - Child `CALL` bodies are lowered to local normalized coordinates `0..W_child` with their own `IrHash`, making subprogram knowledge reusable across every parent program.
2. **`SmallNat` Inline Arithmetic (`blind-bigint`):**
   - `Nat::Small(u64)` covers >95% of matrix entries, finite differences, and short runs with zero heap allocations.
   - Overflow promotes smoothly to `Nat::Big(Box<BigUint>)`, guarded preventively by `BitBudget`.
3. **Orthogonal Engine Tiers (`blind-core`):**
   - **Component Partitioning:** Union-Find over variable read/write/delta couplings separates independent components and additive write-only sinks (`writes & !reads`).
   - **D0 Core:** `NatMatrix` (peeling, functional graph cycle decomposition, Cayley-Hamilton minimal polynomial for small cores $n \le 4$, binary exp) + lazy `SupportGraph` with canonical cycle rotation + lazy `GuardFlow` face DAG.
   - **L0 Topology & Resources:** Explicit partition into `PureD0`, `Nonrenewable`, `FiniteSupply`, `ResourceLoop` (`DeltaClosed` Type A vs `AutonomousD0` Type B via `(M, B)` debit-operator semigroup), and `GeneralL0`.
   - **Dynamic Finite-Difference Induction:** Samples $d+2$ passes, fits degree $1..4$ polynomial in exact `SignedInt` Newton basis, symbolically verifies 1 pass over original instruction cuts, and bisects the exact earliest face-exit or `STOP` horizon.
   - **Compositional Multi-Level Hierarchy:** Child bodies expose `ChildSummary` (port signature + closed-form regional formula). Parent levels treat accelerated children as closed-form transitions inside `InductiveLoop`, falling back to an explicit-stack literal interpreter with Brent cycle detection and idle-call skipping.
4. **Tiered Mnemotechnics (`Pool` RAM LRU + `DiskStore` SQLite WAL):**
   - Hot RAM keeps content-addressed interned tables (`ir_cache`, `matrix_cache`, `support_cache`, `summary_cache`) with byte accounting and LRU eviction under `max_ram_bytes`.
   - `blind-store` persists only expensive canonical artifacts (IR, matrices, support orbits, regional summaries) to a clean relational SQLite WAL schema versioned by `PRAGMA user_version`.
