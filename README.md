# Blind-A4

> **The Integer Programming Language (TIPL) — Speed, with Memory as the final word.**

Blind-A4 is a clean-slate, high-performance Rust + Python engine for compiling, analyzing, accelerating, synthesizing, and caching programs encoded under the immutable `pid-tree-v1` bijection and the `.xd` textual language.

Every positive integer $n \in \mathbb{N}^+$ decodes uniquely to an exact counter-machine tree operating on $\mathbb{N}^W$. Blind-A4 executes those programs at astronomical horizons ($T = 10^{12}$ and beyond) without losing exactness, while bounding RAM via content-addressed structural interning and persisting durable mathematical facts to SQLite WAL.

---

## Architecture (5 Clean Layers)

```text
  Hardened .xd RPN Interpreter / Python Binary+Batch FFI / Benchmarks (python/blind_a4)
                       │  C ABI (u64 fast path + single-pass binary BigInt + batch)
                       ▼
  [5] blind-cli & blind-ffi   ── REPL, batch/eval, parallel quotient census,
                                 synth-matrix, leaf-matrix, binary BigInt & batch C ABI
  [4] blind-store             ── Versioned SQLite WAL v4 (pid_index + reverse_pids +
                                 incremental d0_entries + BFS load_selected + SyncMode::Full + LRU)
  [3] blind-core              ── Collaborative L0 phase + bounds/P-saturation + PositiveFIR + finite returns + pair contraction,
                                 D0 unipotent/CH-16/power cache/SCC/GuardFlow/CRT RelayStack/ROBDD LeafMatrix & DP/signed/B&B synthesis,
                                 Projected hierarchy (feedback, bounded macro lowering, O(1) clocks, date-only STOP),
                                 O(log N) EvictHeap LRU Pool
  [2] blind-ir                ── Canonical RegionIr + IrHash + dead-at-cut/post-pass1 + reservoir closure
  [1] blind-codec + bigint    ── Immutable pid-tree-v1 bijection + SmallNat (u64 inline -> BigUint)
```

## Quickstart

### 1. Build the Rust Engine & CLI

```powershell
cargo build --release
cargo test --workspace
```

### 2. Run the CLI

```powershell
# Decode canonical PID 5633207
cargo run --release -p blind-cli -- decode 5633207

# Evaluate a program with RAM budget and SQLite WAL mnemotechnic cache
cargo run --release -p blind-cli -- eval 7 --input "3 4" --steps 2 --stop 0 --db cache.sqlite

# Interactive console (0> prompt, ranges 1-10, highlights (x), KB/ms metrics)
cargo run --release -p blind-cli -- repl --db cache.sqlite --max-ram-mb 128

# Parallel orthogonal engine coverage census over 1,000,000 L0 PIDs with ROBDD quotienting
cargo run --release -p blind-cli -- census --l0 --start 1 --count 1000000 --quotient

# Synthesize a canonical D0 PID from a matrix, a signed L0 matrix, or find a shortest canonical PID
cargo run --release -p blind-cli -- synth-matrix --matrix "[[0,1],[1,1]]"
cargo run --release -p blind-cli -- synth-matrix --matrix "[[1,-1],[-1,1]]" --signed --canonical
cargo run --release -p blind-cli -- synth-matrix --matrix "[[0,1,0],[1,1,1],[0,0,0]]" --shortest

# Compile a guarded D0 PID into its canonical ROBDD LeafMatrix (and resynthesize)
cargo run --release -p blind-cli -- leaf-matrix 3 --l0 --resynth
```

### 3. Run Python Tests, `.xd` Interpreter & North Star Benchmarks

```powershell
$env:PYTHONPATH = "python"
python -m unittest discover -s tests -v
python -m blind_a4.compiler examples/binomial_inverse.xd
python benchmarks/run.py --mode quick --save benchmarks/results/latest.json
python benchmarks/run.py --mode quick --compare benchmarks/results/latest.json
```

In Python, `blind_a4.census(..., threads=..., quotient=True)` runs the parallel structural census and ROBDD quotient analysis, `blind_a4.synthesize_matrix` / `blind_a4.synthesize_signed_matrix` / `blind_a4.leaf_matrix` / `blind_a4.synthesize_leaf_matrix` expose matrix & ROBDD synthesis, `AnalyzedProgram.evaluate_batch` / `apply_batch` batch evaluations across the C ABI (with automatic single-pass binary BigInt fallback), and `Pool.attach_disk(path)` / `Pool.load_selected_disk(path, requests)` / `Pool.flush_disk(full_sync=...)` / `Pool.lookup_matrix_pid(hash)` / `Pool.lookup_leaf_matrix_pid(hash)` / `Pool.prune_disk(path, max_bytes)` manage persistent v4 WAL sessions with incremental `d0_entries`.

## Contributing & AI Benchmark Rules

Blind-A4 is explicitly designed as a **rigorous engineering benchmark for both human contributors and AI models**.
Before writing a single line of code, read [`AGENTS.md`](AGENTS.md), [`ROADMAP.md`](ROADMAP.md), [`docs/ROADMAP_WAVES_13_16.md`](docs/ROADMAP_WAVES_13_16.md), [`docs/adr/0009-l0-bounds-returns-and-matrix-synthesis.md`](docs/adr/0009-l0-bounds-returns-and-matrix-synthesis.md), and [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md).
Every optimization must pass 100% differential oracle verification and clear the quantitative ROI gate on real workloads.