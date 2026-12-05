# ADR 0003: Tiered Mnemotechnics (Budgeted RAM LRU + Relational SQLite WAL)

## Context
Earlier SQLite persistence evolved into 50 EAV slots with `substr()` hacks on binary blobs, tightly coupled to transient runtime shortcuts and cross-language serialization.

## Decision
1. Account every cached RAM structure in `Pool::tracked_bytes` and enforce a configurable `max_ram_bytes` ceiling with LRU eviction.
2. Persist **only canonical, expensive-to-recompute facts** (`ir_programs`, `matrices`, `supports`, `summaries`) in 4 explicit relational SQLite WAL tables (`blind-store`).
3. Treat disk cache as disposable across schema changes via `PRAGMA user_version` (no legacy v1/v2/v3 migrators).

## Consequences
- True control over the Speed vs. Memory tradeoff both in RAM and on disk.
- Clean decoupling between execution engine optimizations and disk schema.
