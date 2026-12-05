# North Star Benchmarks (`BENCHMARKS.md`)

Blind-A4 replaces synthetic 64-bit PID censuses with **5 reproducible North Star suites** measured on real wall-clock time, throughput, RAM footprint, and SQLite disk roundtrip.

## Suites

1. **`d0_core`**: Uniform D0 matrices, wide functional permutations, Cayley-Hamilton cores (Fibonacci, Jordan-3), and branching `GuardFlow` programs at $T \in [10^3, 10^{12}]$.
2. **`l0_deltas`**: Nonrenewable deltas, finite-supply transitions to D0, Type A (`DeltaClosed`: 1771, 1879, 2402, 2420, multiplier/Fibonacci loops) and Type B (`AutonomousD0`) resource loops, plus polynomial `DynamicInductor` programs.
3. **`hierarchy_xd`**: Multi-level `.xd` workloads (`examples/arithmetic.xd`, `examples/binomial_inverse.xd`, `examples/stern_brocot.xd`, `examples/counter_machine.xd`) plus deep nested `CALL` hierarchies with `STOP` and write-only accumulators.
4. **`mnemotechnics`**: Cold cook vs warm RAM reuse across distinct PIDs sharing matrices/supports/children, RAM ceiling enforcement (`max_ram_bytes`), and SQLite WAL disk save + cold-process reload speedup vs recomputation.
5. **`throughput_corpus`**: High-volume decode/translate/analyze/eval throughput (PIDs/sec) across mixed L0/L1 programs.

## Running Benchmarks

```powershell
$env:PYTHONPATH = "python"
python benchmarks/run.py --mode quick
python benchmarks/run.py --mode full --save benchmarks/results/baseline.json
```

## Acceptance Gate (Required by `AGENTS.md`)

Every proposed optimization must pass:
- 100% differential oracle verification (`python -m unittest discover -s tests`)
- `>= 1.20x` suite geomean speedup OR `>= 2.00x` family speedup OR `>= 20%` RAM/disk reduction
- Zero regressions `> 2%` on any North Star suite geomean.
