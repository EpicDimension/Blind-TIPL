# Blind-A4

> **The Integer Programming Language (TIPL) — Speed, with Memory as the final word.**

Blind-A4 is a clean-slate, high-performance Rust + Python engine for compiling, analyzing, accelerating, and caching programs encoded under the immutable `pid-tree-v1` bijection and the `.xd` textual language.

Every positive integer $n \in \mathbb{N}^+$ decodes uniquely to an exact counter-machine tree operating on $\mathbb{N}^W$. Blind-A4 executes those programs at astronomical horizons ($T = 10^{12}$ and beyond) without losing exactness, while bounding RAM via content-addressed structural interning and persisting durable mathematical facts to SQLite WAL.

---

## Architecture (5 Clean Layers)

```text
  .xd Compiler / Python API / Benchmarks  (python/blind_a4)
                       │  C ABI (cdylib + ctypes, zero pipe/JSON IPC tax)
                       ▼
  [5] blind-cli & blind-ffi   ── REPL, batch/eval, census, stable C ABI (incl. attach/flush disk)
  [4] blind-store             ── Versioned SQLite WAL v2 (pid_index + delta saves + LRU pruning)
  [3] blind-core              ── Collaborative L0 phase + pair contraction (0 GeneralL0 in 1..100k),
                                 D0 matrix/SCC/GuardFlow/CRT dormancy, L1 (M, B) lifting & summaries
  [2] blind-ir                ── Canonical RegionIr + IrHash + dead-at-cut + reservoir DAG closure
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

# Fast orthogonal engine coverage census over 100,000 L0 PIDs
cargo run --release -p blind-cli -- census --l0 --start 1 --count 100000
```

### 3. Run Python Tests, `.xd` Compiler & North Star Benchmarks

```powershell
$env:PYTHONPATH = "python"
python -m unittest discover -s tests -v
python -m blind_a4.compiler examples/binomial_inverse.xd
python benchmarks/run.py --mode quick --save benchmarks/results/latest.json
python benchmarks/run.py --mode quick --compare benchmarks/results/latest.json
```

In Python, `blind_a4.census(...)` exposes the orthogonal coverage census (`100.00%` static/pair L0 coverage on `1..100,000`), `Pool.attach_disk(path)` / `Pool.flush_disk()` maintain persistent v2 WAL sessions with zero-decode cold reloads, and `Pool.prune_disk(path, max_bytes)` enforces SQLite payload caps.

## Contributing & AI Benchmark Rules

Blind-A4 is explicitly designed as a **rigorous engineering benchmark for both human contributors and AI models**.
Before writing a single line of code, read [`AGENTS.md`](AGENTS.md), [`ROADMAP.md`](ROADMAP.md), and [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md).
Every optimization must pass 100% differential oracle verification and clear the quantitative ROI gate on real workloads.
