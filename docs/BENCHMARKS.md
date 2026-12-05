# North Star Benchmarks (`BENCHMARKS.md`)

Blind-A4 replaces synthetic 64-bit PID censuses as an optimization target with **5 reproducible North Star suites** measured on real wall-clock time, throughput, RAM footprint, and SQLite disk roundtrip. Orthogonal engine coverage is tracked separately via `blind census`.

## Suites

1. **`d0_core`**: Uniform D0 matrices, wide functional permutations, Cayley-Hamilton cores (Fibonacci), branching `GuardFlowPlan` cycles at $T = 10^9$, and a 12-variable 3-block SCC D0 system (`d0_scc_12var_T1e9`).
2. **`l0_deltas`**: Nonrenewable/finite-supply transitions to D0 (`pid1771_T1e12_stop`), Type A (`DeltaClosed`: `1879`, `2402`, `2420`), quadratic dynamic induction (`quadratic_induction_T1e6`), dormant-delta D0 wakeup handoff (`dormant_delta_d0_wake_T5183`), and 1M-step multi-stage CRT pulse relay (`dormant_delta_crt_1M_steps`).
3. **`hierarchy_xd`**: Multi-level `.xd` workloads (`examples/arithmetic.xd`, `examples/binomial_inverse.xd`, `examples/stern_brocot.xd`, `examples/counter_machine.xd`) including `$divmod`, `$triangular`, `$binomial_inv2`, and full script parse+eval.
4. **`mnemotechnics`**: Cold cook vs warm RAM reuse, SQLite WAL reload (`50_pids_sqlite_wal_reload_eval`), incremental dirty-only delta persistence (`50_plus_10_incremental_delta_save`), and attached WAL session flushing (`attached_wal_incremental_flush_10`) with `tracked_bytes` and payload disk reporting.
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

# Run parallel orthogonal structural coverage census (L0 or canonical) + ROBDD quotienting
.\target\release\blind.exe census --l0 --start 1 --count 1000000 --quotient
.\target\release\blind.exe census --start 1 --count 1000000 --quotient
```

## Verified v0.4.0 Worktree Census & Quick Snapshot (Wave 7)

Measured in the Wave 7 worktree (`blind.exe` release build + `python benchmarks/run.py --mode quick`).
> [!NOTE]
> The final Gate 8 `benchmarks/run.py --mode full` and `Blind-V3` comparison (`compare_v3.py`) tables will be appended by the coordinator after Wave 8 merge.

### Engine Coverage Census (`1..1,000,000`, `32-bit`, `64-bit` & Quotient Compression)

**L0 1M (`blind.exe census --l0 --start 1 --count 1000000 --quotient`):** 1,000,000 decoded, 0 errors, `419.05 ms` (`2,386,369 PIDs/s`), **`99.98%` covered (`242 GeneralL0`, `0.02%`)**:

| Engine Class | Count | Share | Samples |
|---|---:|---:|---|
| NonrenewableL0 | 492969 | 49.30% | 2, 4, 6, 8, 10 |
| FiniteSupplyL0 | 263034 | 26.30% | 691, 697, 727, 733, 763 |
| GuardFlowD0 | 155833 | 15.58% | 3, 5, 9, 11, 15 |
| ResourceLoopDeltaClosed | 50085 | 5.01% | 1771, 1879, 2402, 2420, 2421 |
| PureD0Unguarded | 32629 | 3.26% | 1, 7, 13, 19, 25 |
| SynchronizedPairL0 | 2184 | 0.22% | 4693, 4801, 5991, 6099, 6398 |
| ResourceLoopAutonomousD0 | 2112 | 0.21% | 40633, 40741, 44521, 44629, 48409 |
| PostPass1PrefixL0 | 912 | 0.09% | 154142, 155324, 161918, 166988, 169694 |
| GeneralL0 | 242 | 0.02% | 260084, 271748, 328255, 365299, 376963 |

- **L0 1M Quotient (`PureD0Unguarded`):** `total=32629`, `unique=1710`, **`compression=19.08x`** (top class: `c63c0201b0dff09346ada91c11914ade`, count `1689`, `5.18%`, min PID `649`).
- **L0 1M Quotient (`GuardFlowD0`, canonical `LeafMatrixHash`):** `total=155833`, `unique=80045`, **`compression=1.95x`** (top class: `5873fc93143c0b6a18df10efd359115a`, count `564`, `0.36%`, min PID `631`).

**Canonical 1M (`blind.exe census --start 1 --count 1000000 --quotient`):** 1,000,000 decoded, 0 errors, `432.24 ms` (`2,313,548 PIDs/s`), **`26 GeneralL0` (`0.00%`, `99.9974%` covered)**:

| Engine Class | Count | Share | Samples |
|---|---:|---:|---|
| Hierarchical(1) | 331155 | 33.12% | 19, 20, 21, 22, 41 |
| NonrenewableL0 | 297789 | 29.78% | 2, 4, 6, 8, 10 |
| FiniteSupplyL0 | 145989 | 14.60% | 1019, 1025, 1063, 1069, 1107 |
| GuardFlowD0 | 90139 | 9.01% | 3, 5, 9, 11, 15 |
| Hierarchical(2) | 73312 | 7.33% | 415, 416, 417, 418, 437 |
| ResourceLoopDeltaClosed | 29550 | 2.96% | 2603, 2735, 3550, 3572, 3573 |
| PureD0Unguarded | 19351 | 1.94% | 1, 7, 13, 23, 29 |
| Hierarchical(3) | 9090 | 0.91% | 9127, 9129, 9149, 9151, 9171 |
| SynchronizedPairL0 | 1463 | 0.15% | 6965, 7097, 8903, 9035, 9490 |
| ResourceLoopAutonomousD0 | 992 | 0.10% | 72277, 72409, 78085, 78217, 83893 |
| Hierarchical(4) | 776 | 0.08% | 200791, 200793, 200835, 200837, 201275 |
| PostPass1PrefixL0 | 368 | 0.04% | 276658, 278456, 288274, 295880, 299890 |
| GeneralL0 | 26 | 0.00% | 469768, 487192, 594887, 661811, 679235 |

**Canonical 1M Hierarchical Sub-Class Breakdown (`414,333` Hierarchical PIDs in `1..1,000,000`):**

| Hierarchical Sub-Class | Count | Share (Hier) | Share (Total) | Samples |
|---|---:|---:|---:|---|
| AutonomousCalls | 169963 | 41.02% | 17.00% | 41, 42, 43, 44, 85 |
| GeneralHierarchical | 139786 | 33.74% | 13.98% | 526, 528, 570, 572, 614 |
| PureD0Tree | 102965 | 24.85% | 10.30% | 19, 20, 21, 22, 63 |
| ConstantTimerLinear | 1619 | 0.39% | 0.16% | 32364, 41076, 43014, 43018, 44470 |

- **Canonical 1M Quotient (`PureD0Unguarded`):** `total=19351`, `unique=1229`, **`compression=15.75x`** (top class: `c63c0201b0dff09346ada91c11914ade`, count `1035`, `5.35%`, min PID `881`).
- **Canonical 1M Quotient (`GuardFlowD0`, canonical `LeafMatrixHash`):** `total=90139`, `unique=49864`, **`compression=1.81x`** (top class: `5873fc93143c0b6a18df10efd359115a`, count `396`, `0.44%`, min PID `859`).

**L0 32-bit Frontier (`blind.exe census --l0 --start 4293967296 --count 100000`):** 100,000 decoded, 0 errors, `50.31 ms` (`1,987,803 PIDs/s`), **`99.36%` covered (`636 GeneralL0`, `0.64%`)**:
- `FiniteSupplyL0`: `42716` (`42.72%`), `NonrenewableL0`: `33131` (`33.13%`), `ResourceLoopDeltaClosed`: `10438` (`10.44%`), `GuardFlowD0`: `9922` (`9.92%`), `PureD0Unguarded`: `1600` (`1.60%`), `ResourceLoopAutonomousD0`: `731` (`0.73%`), `GeneralL0`: `636` (`0.64%`), `PostPass1PrefixL0`: `605` (`0.60%`), `SynchronizedPairL0`: `220` (`0.22%`), `ResourceLoopMixed`: `1` (`0.00%`).

**L0 64-bit Frontier (`blind.exe census --l0 --start 18446744073709451616 --count 100000`):** 100,000 decoded, 0 errors, `98.55 ms` (`1,014,752 PIDs/s`), **`97.51%` covered (`2,493 GeneralL0`, `2.49%`)**:
- `FiniteSupplyL0`: `50793` (`50.79%`), `ResourceLoopDeltaClosed`: `21453` (`21.45%`), `NonrenewableL0`: `16190` (`16.19%`), `GuardFlowD0`: `3993` (`3.99%`), `GeneralL0`: `2493` (`2.49%`), `ResourceLoopAutonomousD0`: `2182` (`2.18%`), `PostPass1PrefixL0`: `1792` (`1.79%`), `PureD0Unguarded`: `561` (`0.56%`), `SynchronizedPairL0`: `459` (`0.46%`), `ResourceLoopMixed`: `84` (`0.08%`).

### North Star `benchmarks/run.py --mode quick` (Wave 7 Worktree Snapshot)

| Suite | Case | p50 (us) | p95 (us) | Extra |
|---|---|---:|---:|---|
| d0_core | pid7_hot_stop | 2.60 | 4.60 | |
| d0_core | fib_2x2_T200_bigint | 17.00 | 21.70 | |
| d0_core | guard_flow_cycle_T1e9 | 2.70 | 3.00 | |
| d0_core | perm_12_cycle_T1e9 | 2.80 | 3.00 | |
| d0_core | d0_scc_12var_T1e9 | 11.70 | 11.80 | |
| l0_deltas | pid1771_T1e12_stop | 7.60 | 7.80 | |
| l0_deltas | loops_1879_2402_2420_T500 | 22.00 | 23.10 | |
| l0_deltas | quadratic_induction_T1e6 | 10.20 | 10.60 | |
| l0_deltas | dormant_delta_d0_wake_T5183 | 239.40 | 272.00 | |
| l0_deltas | dormant_delta_crt_1M_steps | 914.10 | 965.70 | |
| hierarchy_xd | xd_divmod_1e9_7 | 15.20 | 18.00 | |
| hierarchy_xd | script_arithmetic.xd | 234.20 | 335.40 | |
| hierarchy_xd | xd_triangular_100k | 8.30 | 8.90 | |
| hierarchy_xd | xd_binomial_inv2_5e9 | 17.20 | 17.70 | |
| hierarchy_xd | script_binomial_inverse.xd | 233.00 | 271.70 | |
| hierarchy_xd | xd_stern_brocot_1e9_7 | 20.30 | 25.20 | |
| hierarchy_xd | script_stern_brocot.xd | 200.10 | 214.10 | |
| hierarchy_xd | script_counter_machine.xd | 192.50 | 299.50 | |
| mnemotechnics | 50_pids_cold_cook_and_save | 21377.50 | 21377.50 | RAM=50.6 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_pids_warm_ram_eval | 197.00 | 202.50 | RAM=50.6 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_pids_sqlite_wal_reload_eval | 1434.90 | 1557.30 | RAM=50.6 KiB, Disk=2.3 KiB |
| mnemotechnics | 50_plus_10_incremental_delta_save | 11942.00 | 12899.10 | RAM=50.6 KiB, Disk=2.3 KiB |
| mnemotechnics | attached_wal_incremental_flush_10 | 10958.80 | 11525.40 | RAM=50.6 KiB, Disk=2.3 KiB |
| throughput_corpus | 200_mixed_pids_analyze_eval_T5 | 646.40 | 683.00 | RAM=227.7 KiB, 309,406 PIDs/s |

## Historical v0.3.0 Census & Full Snapshot (Post-Wave-5 Gate 5 Measurement)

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
| GeneralL0 | 579 | 0.58% | 4693, 4801, 5990, 6098, 6099, 6398, 6416 |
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
