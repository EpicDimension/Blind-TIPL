# ADR 0004: Compositional Multi-Level Summaries & Dynamic Induction

## Context
Enumerating syntactic families for `L1, L2, L3...` leads to combinatorial explosion without covering real multi-level programs.

## Decision
1. Treat `CALL` bodies as black boxes exposing only a `PortSignature` (`reads`, `consumes`, `writes`, `write_only`) and lazy regional `ChildSummary` objects keyed by `(child_ir_hash, region_key)`.
2. Unify phase skipping across both L0 and nested `CALL` levels via **Dynamic Finite-Difference Induction**: sample $d+2$ passes, verify 1 symbolic pass over original cuts, bisect the exact earliest boundary/STOP horizon, and jump in $O(1)$.
3. Fall back cleanly to an explicit-stack literal interpreter with Brent cycle detection and idle-call skipping.

## Consequences
- Multi-level programs such as `.xd` triangular loops and nested arithmetic scale logarithmically/constantly without special-casing each depth or pattern.
