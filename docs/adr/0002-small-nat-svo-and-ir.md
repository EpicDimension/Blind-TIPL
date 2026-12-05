# ADR 0002: `SmallNat` SVO and Decoupled `RegionIr`

## Context
Wrapping every scalar in a heap-allocated `BigUint` / `mpz_t` turns small-integer matrix construction, instruction stepping, and finite differences into allocator bottlenecks. Additionally, keying caches by `(pid, limits)` prevents sharing across sublanguages and parent trees.

## Decision
1. Represent nonnegative integers as `enum Nat { Small(u64), Big(Box<BigUint>) }`, strictly normalized so any value `<= u64::MAX` is `Small(u64)`.
2. Guard all large allocations up front with `BitBudget`.
3. Decode `(PID, Limits)` into a canonical `RegionIr` keyed by a 128-bit structural `IrHash`, normalizing child `CALL` bodies to local coordinates `0..W_child`.

## Consequences
- Zero heap allocations on >95% of runtime arithmetic and matrix entries.
- Automatic structural sharing across sublanguages (`343` L0 == `507` canonical) and shared child subprograms.
