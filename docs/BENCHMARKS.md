# North Star Benchmarks (`BENCHMARKS.md`)

Blind-A4 replaces synthetic 64-bit PID censuses as an optimization target with **5 reproducible North Star suites** measured on real wall-clock time, throughput, RAM footprint, and SQLite disk roundtrip. Orthogonal engine coverage is tracked separately via `blind census`.

## Suites

1. **`d0_core`**: Uniform D0 matrices, wide functional permutations, Cayley-Hamilton cores (Fibonacci), branching `GuardFlowPlan` cycles at $T = 10^9$, and a 12-variable 3-block SCC D0 system (`d0_scc_12var_T1e9`).
2. **`l0_deltas`**: Nonrenewable/finite-supply transitions to D0 (`pid1771_T1e12_stop`), Type A (`DeltaClosed`: `1879`, `2402`, `2420`), quadratic dynamic induction (`quadratic_induction_T1e6`), and dormant-delta D0 wakeup handoff (`dormant_delta_d0_wake_T5183`).
3. **`hierarchy_xd`**: Multi-level `.xd` workloads (`examples/arithmetic.xd`, `examples/binomial_inverse.xd`, `examples/stern_brocot.xd`, `examples/counter_machine.xd`) including `$divmod`, `$triangular`, `$binomial_inv2`, and full script parse+eval.
4. **`mnemotechnics`**: Cold cook vs warm RAM reuse, SQLite WAL reload (`50_pids_sqlite_wal_reload_eval`), and incremental dirty-only delta persistence (`50_plus_10_incremental_delta_save`) with `tracked_bytes` and payload disk reporting.
5. **`throughput_corpus`**: High-volume `analyze` + `apply` throughput (`200_mixed_pids_analyze_eval_T5`) measured in PIDs/s and retained RAM.

## Running Benchmarks & Census

```powershell
# Build release engine + CLI first
cargo build --release

# Run North Star suites (smoke | quick | full)
$env:PYTHONPATH = "python"
python benchmarks/run.py --mode quick

# Save a baseline and compare against it (prints speedup ratios and dRAM/dDisk KiB)
python benchmarks/run.py --mode full --save benchmarks/results/baseline.json
python benchmarks/run.py --mode quick --compare benchmarks/results/baseline.json

# Run orthogonal structural coverage census (L0 or canonical)
.\target\release\blind.exe census --l0 --start 1 --count 100000
.\target\release\blind.exe census --start 1 --count 100000
```

## Verified v0.3.0 Census & Full Snapshot (Post-Wave-5 Gate 5 Measurement)

Measured on `master` (`blind.exe` release build + `python benchmarks/run.py --mode full`):

### Engine Coverage Census (`1..100,000`, `1,000,000+`, `1,000,000,000+`)

**L0 (`blind.exe census --l0 --start 1 --count 100000`):** 100,000 decoded, 0 errors, 150.52 ms (`664,356 PIDs/s`), **`0 GeneralL0` (`100.00%` static/pair coverage)**:

| Engine Class | Count | Share | Samples |
|---|---:|---:|---|
| NonrenewableL0 | 54796 | 54.80% | 2, 4, 6, 8, 10, 12 |
| FiniteSupplyL0 | 21468 | 21.47% | 691, 697, 727, 733, 763, 769 |
| GuardFlowD0 | 15479 | 15.48% | 3, 5, 9, 11, 15, 17 |
| ResourceLoopDeltaClosed | 4601 | 4.60% | 1771, 1879, 2402, 2420, 2421, 2425 |
| PureD0Unguarded | 3343 | 3.34% | 1, 7, 13, 19, 25, 31 |
| SynchronizedPairL0 | 274 | 0.27% | 4693, 4801, 5991, 6099, 6398, 7289 |
| ResourceLoopAutonomousD0 | 39 | 0.04% | 40633, 40741, 44521, 44629, 48409, 48517 |

- **L0 1M slice (`1,000,000..1,049,999`):** 50,000 decoded, 0 errors, 83.71 ms (`597,304 PIDs/s`) — `99.70%` covered (`150 GeneralL0`, `0.30%`).
- **L0 1B slice (`1,000,000,000..1,000,019,999`):** 20,000 decoded, 0 errors, 48.19 ms (`415,066 PIDs/s`) — `99.16%` covered (`169 GeneralL0`, `0.84%`).

**Canonical (`blind.exe census --start 1 --count 100000`):** 100,000 decoded, 0 errors, 181.94 ms (`549,623 PIDs/s`), **`0 GeneralL0`**:

| Engine Class | Count | Share | Samples |
|---|---:|---:|---|
| NonrenewableL0 | 35595 | 35.59% | 2, 4, 6, 8, 10 |
| Hierarchical(1) | 28590 | 28.59% | 19, 20, 21, 22, 41 |
| FiniteSupplyL0 | 13712 | 13.71% | 1019, 1025, 1063, 1069, 1107 |
| GuardFlowD0 | 10398 | 10.40% | 3, 5, 9, 11, 15 |
| Hierarchical(2) | 6008 | 6.01% | 415, 416, 417, 418, 437 |
| ResourceLoopDeltaClosed | 3051 | 3.05% | 2603, 2735, 3550, 3572, 3573 |
| PureD0Unguarded | 1922 | 1.92% | 1, 7, 13, 23, 29 |
| Hierarchical(3) | 544 | 0.54% | 9127, 9129, 9149, 9151, 9171 |
| SynchronizedPairL0 | 170 | 0.17% | 6965, 7097, 8903, 9035, 9490 |
| ResourceLoopAutonomousD0 | 10 | 0.01% | 72277, 72409, 78085, 78217, 83893 |

**Hierarchical Sub-Class Breakdown (`35,142` Hierarchical PIDs in `1..100,000`):**

| Hierarchical Sub-Class | Count | Share (Hier) | Share (Total) | Samples |
|---|---:|---:|---:|---|
| AutonomousCalls | 15776 | 44.89% | 15.78% | 41, 42, 43, 44, 85 |
| PureD0Tree | 10498 | 29.87% | 10.50% | 19, 20, 21, 22, 63 |
| GeneralHierarchical | 8805 | 25.06% | 8.80% | 526, 528, 570, 572, 614 |
| ConstantTimerLinear | 63 | 0.18% | 0.06% | 32364, 41076, 43014, 43018, 44470 |

### North Star `benchmarks/run.py --mode full` (v0.3.0 — `1.271x` Geomean vs v0.2.0)

| Suite | Case | p50 (us) | p95 (us) | Extra |
|---|---|---:|---:|---|
| d0_core | pid7_hot_stop | 2.20 | 3.10 | |
| d0_core | fib_2x2_T200_bigint | 16.30 | 21.50 | |
| d0_core | guard_flow_cycle_T1e9 | 2.60 | 2.90 | |
| d0_core | perm_12_cycle_T1e9 | 2.80 | 9.80 | |
| d0_core | d0_scc_12var_T1e9 | 11.50 | 13.30 | |
| l0_deltas | pid1771_T1e12_stop | 6.40 | 6.60 | |
| l0_deltas | loops_1879_2402_2420_T500 | 20.70 | 21.20 | |
| l0_deltas | quadratic_induction_T1e6 | 10.30 | 10.70 | |
| l0_deltas | dormant_delta_d0_wake_T5183 | 210.70 | 257.20 | |
| l0_deltas | dormant_delta_crt_1M_steps | 181833.60 | 193953.50 | |
| hierarchy_xd | xd_divmod_1e9_7 | 18.40 | 20.10 | |
| hierarchy_xd | script_arithmetic.xd | 498.90 | 650.00 | |
| hierarchy_xd | xd_triangular_100k | 9.30 | 10.30 | |
| hierarchy_xd | xd_binomial_inv2_5e9 | 20.65 | 26.40 | |
| hierarchy_xd | script_binomial_inverse.xd | 586.60 | 764.40 | |
| hierarchy_xd | xd_stern_brocot_1e9_7 | 22.45 | 23.40 | |
| hierarchy_xd | script_stern_brocot.xd | 1584.25 | 1767.10 | |
| hierarchy_xd | script_counter_machine.xd | 396.00 | 494.70 | |
| mnemotechnics | 50_pids_cold_cook_and_save | 22343.50 | 22343.50 | RAM=39.1 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_pids_warm_ram_eval | 169.60 | 174.00 | RAM=39.1 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_pids_sqlite_wal_reload_eval | 1377.20 | 1487.30 | RAM=39.1 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_plus_10_incremental_delta_save | 11004.40 | 13021.90 | RAM=39.1 KiB, Disk=2.3 KiB |
| mnemotechnics | attached_wal_incremental_flush_10 | 10026.00 | 11104.80 | RAM=39.1 KiB, Disk=2.3 KiB |
| throughput_corpus | 200_mixed_pids_analyze_eval_T5 | 637.00 | 698.20 | RAM=158.6 KiB, 313,972 PIDs/s |

## Historical v0.2.0 Snapshot (Post-Wave-3 Gate 3 Measurement)

Measured on `master` (`blind.exe` release build + `python benchmarks/run.py --mode full`):

### North Star `benchmarks/run.py --mode full`

| Suite | Case | p50 (us) | p95 (us) | Extra |
|---|---|---:|---:|---|
| d0_core | pid7_hot_stop | 2.30 | 3.20 | |
| d0_core | fib_2x2_T200_bigint | 15.70 | 18.20 | |
| d0_core | guard_flow_cycle_T1e9 | 3.30 | 3.70 | |
| d0_core | perm_12_cycle_T1e9 | 3.00 | 3.10 | |
| d0_core | d0_scc_12var_T1e9 | 11.50 | 11.70 | |
| l0_deltas | pid1771_T1e12_stop | 38.60 | 39.20 | |
| l0_deltas | loops_1879_2402_2420_T500 | 19.30 | 20.20 | |
| l0_deltas | quadratic_induction_T1e6 | 9.60 | 10.00 | |
| l0_deltas | dormant_delta_d0_wake_T5183 | 849.10 | 968.20 | |
| hierarchy_xd | xd_divmod_1e9_7 | 17.90 | 20.10 | |
| hierarchy_xd | script_arithmetic.xd | 876.75 | 1063.90 | |
| hierarchy_xd | xd_triangular_100k | 9.30 | 10.00 | |
| hierarchy_xd | xd_binomial_inv2_5e9 | 20.20 | 21.40 | |
| hierarchy_xd | script_binomial_inverse.xd | 894.60 | 1067.10 | |
| hierarchy_xd | script_stern_brocot.xd | 1835.05 | 2332.00 | |
| hierarchy_xd | script_counter_machine.xd | 638.70 | 740.00 | |
| mnemotechnics | 50_pids_cold_cook_and_save | 22739.70 | 22739.70 | RAM=36.8 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_pids_warm_ram_eval | 184.50 | 185.60 | RAM=36.8 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_pids_sqlite_wal_reload_eval | 1423.30 | 1568.00 | RAM=36.8 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_plus_10_incremental_delta_save | 10997.00 | 12255.30 | RAM=36.8 KiB, Disk=2.3 KiB |
| throughput_corpus | 200_mixed_pids_analyze_eval_T5 | 618.90 | 625.80 | RAM=157.1 KiB, 323,154 PIDs/s |

### Engine Coverage Census (`1..100,000`)

**L0 (`blind.exe census --l0 --start 1 --count 100000`):** 100,000 decoded, 0 errors, 148.12 ms (`675,105 PIDs/s`):

| Engine Class | Count | Share | Samples |
|---|---:|---:|---|
| NonrenewableL0 | 57019 | 57.02% | 2, 4, 6, 8, 10, 12, 14, 16 |
| FiniteSupplyL0 | 23432 | 23.43% | 691, 697, 727, 733, 763, 769, 799, 805 |
| GuardFlowD0 | 14085 | 14.09% | 3, 5, 9, 11, 15, 17, 21, 23 |
| ResourceLoopDeltaClosed | 4308 | 4.31% | 1771, 1879, 2402, 2420, 2421, 2425, 2510, 2528 |
| GeneralL0 | 579 | 0.58% | 4693, 4801, 5990, 5991, 6098, 6099, 6398, 6416 |
| PureD0Unguarded | 524 | 0.52% | 1, 7, 13, 19, 25, 31, 127, 133 |
| ResourceLoopAutonomousD0 | 53 | 0.05% | 40633, 40741, 44521, 44629, 48409, 48517, 52297, 52405 |

**Canonical (`blind.exe census --start 1 --count 100000`):** 100,000 decoded, 0 errors, 176.05 ms (`568,009 PIDs/s`):

| Engine Class | Count | Share | Samples |
|---|---:|---:|---|
| NonrenewableL0 | 36780 | 36.78% | 2, 4, 6, 8, 10 |
| Hierarchical(1) | 28590 | 28.59% | 19, 20, 21, 22, 41 |
| FiniteSupplyL0 | 14838 | 14.84% | 1019, 1025, 1063, 1069, 1107 |
| GuardFlowD0 | 9659 | 9.66% | 3, 5, 9, 11, 15 |
| Hierarchical(2) | 6008 | 6.01% | 415, 416, 417, 418, 437 |
| ResourceLoopDeltaClosed | 2854 | 2.85% | 2603, 2735, 3550, 3572, 3573 |
| Hierarchical(3) | 544 | 0.54% | 9127, 9129, 9149, 9151, 9171 |
| GeneralL0 | 367 | 0.37% | 6965, 7097, 8902, 8903, 9034 |
| PureD0Unguarded | 350 | 0.35% | 1, 7, 13, 23, 29 |
| ResourceLoopAutonomousD0 | 10 | 0.01% | 72277, 72409, 78085, 78217, 83893 |

## Acceptance Gate (Required by `AGENTS.md`)

Every proposed optimization must pass:
- 100% differential oracle verification (`python -m unittest discover -s tests`)
- `>= 1.20x` suite geomean speedup OR `>= 2.00x` family speedup OR `>= 20%` RAM/disk reduction
- Zero regressions `> 2%` on any North Star suite geomean.
