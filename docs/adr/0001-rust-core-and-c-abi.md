# ADR 0001: Single Native Core in Rust + Thin C ABI (`cdylib`)

## Context
The previous codebase maintained two full engines in parallel (~35k LOC Python + ~36k LOC C++) connected via pipes and custom JSON/binary IPC protocols. Every optimization had to be written twice and kept byte-compatible across SQLite snapshots.

## Decision
- Write **one** production engine in Rust (`crates/`).
- Expose a narrow, panic-safe C ABI via `blind-ffi` (`cdylib`), consumed directly in-process by Python (`ctypes`) with fast `u64` array paths and zero subprocess IPC overhead.
- Keep Python exclusively for bindings, the `.xd` compiler frontend, the benchmark harness, and a minimal (<300 LOC) literal reference oracle for differential testing.

## Consequences
- Cuts engine maintenance cost by >2x and eliminates cross-engine drift.
- Eliminates subprocess pipe serialization tax while retaining full memory safety and clean `cargo test` + `clippy` verification.
