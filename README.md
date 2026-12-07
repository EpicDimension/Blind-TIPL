# Blind-A4

> **The Integer Programming Language (TIPL) — Speed, with Memory as the final word.**

Blind-A4 (`v1.2.1`) is a high-performance `MIT OR Apache-2.0` Rust + Python engine for compiling, analyzing, accelerating, synthesizing, and caching programs encoded under the immutable `pid-tree-v1` bijection and the `.xd` textual language.

Every positive integer $n \in \mathbb{N}^+$ decodes uniquely to an exact counter-machine tree operating on $\mathbb{N}^W$. Blind-A4 executes those programs at astronomical horizons ($T = 10^{12}$ and beyond) without losing exactness, while bounding RAM via content-addressed structural interning and persisting durable mathematical facts to SQLite WAL.

---

## Architecture (6 Clean Layers)

```text
  .xd RPN Interpreter / Python Bindings (PyO3 `_core` + `ctypes` fallback) / `blind ui`
                       │  PyO3 `abi3-py310` (`blind-py`) + C ABI (`blind-ffi`)
                       ▼
  [6] blind-py & blind-ffi    ── GIL-free PyO3 `_core` (`memoryview`/NumPy batches + BigInt),
                                 panic-safe C ABI (`cdylib`) fallback (`BLIND_A4_FORCE_CTYPES=1`)
  [5] blind-cli               ── `decode`, `translate`, `eval`, `inspect`, `search-seq`, `mcp` (JSON-RPC 2.0 stdio),
                                 lazy `DiskWindow` `repl` (`--batch`), parallel `census --quotient`, `synth-matrix`, `leaf-matrix`, `ui`
  [4] blind-store             ── Versioned SQLite WAL v5 (`pid_index`, `reverse_pids`, `d0_entries` slots 1..6/80,
                                 `hier_entries` slots 100..103, `DiskWindow`, `SyncMode::Full`), `SequenceAtlas`
  [3] blind-core              ── L0 phase/bounds/cone-unroll/SCC-DAG/algebraic-ring/`PositiveFIR`/pair-phases/`res_fast`,
                                 D0 Jordan/minimal-poly/CH-16/power cache/SCC/GuardFlow/CRT `RelayStack`/ROBDD `LeafMatrix`,
                                 Hierarchy alpha-quotient/WCC-split/k-idempotent/L2+ replay/date-only `STOP`, `Pool::inspect`,
                                 O(log N) `EvictHeap` LRU Pool
  [2] blind-ir                ── Canonical `RegionIr` + `IrHash`, rank-4 coexistence pruning, dead-at-cut, reservoir closure
  [1] blind-codec + bigint    ── Immutable `pid-tree-v1` bijection + `SmallNat` (`u64` inline -> `BigUint`) + `BitBudget`
```

## Quickstart

### 1. Build the Rust Engine, CLI & PyO3 `_core` Extension

```powershell
# Build Rust workspace, C ABI cdylib, and CLI
cargo build --release
cargo test --workspace

# Optional: build and install the PyO3 `abi3-py310` native extension (`blind_a4._core`)
python -m pip install maturin numpy
maturin develop --release
```

When `blind_a4._core` is not built (or when `BLIND_A4_FORCE_CTYPES=1` is set), `blind_a4` automatically falls back to `blind_a4._bridge` (`ctypes` over `blind-ffi`).

### 2. Run the CLI & Local `blind ui` Workbench

```powershell
# Decode canonical PID 5633207
cargo run --release -p blind-cli -- decode 5633207

# Evaluate a program with RAM budget and SQLite v5 WAL mnemotechnic cache
cargo run --release -p blind-cli -- eval 7 --input "3 4" --steps 2 --stop 0 --db cache.sqlite

# Lazy DiskWindow console (`repl` interactive or `--batch` streaming with `--sync full`)
cargo run --release -p blind-cli -- repl --db cache.sqlite --max-ram-mb 128 --preload-first --sync normal

# Launch loopback-only (127.0.0.1) Matrix -> PID / ROBDD LeafMatrix UI
cargo run --release -p blind-cli -- ui --port 8787 --db cache.sqlite

# Parallel orthogonal engine coverage census over 1,000,000 L0 PIDs with ROBDD quotienting
cargo run --release -p blind-cli -- census --l0 --start 1 --count 1000000 --quotient

# Synthesize a canonical D0/L0 PID from a matrix, or compile a canonical ROBDD LeafMatrix
cargo run --release -p blind-cli -- synth-matrix --matrix "[[0,1],[1,1]]"
cargo run --release -p blind-cli -- synth-matrix --matrix "[[1,-1],[-1,1]]" --signed --canonical
cargo run --release -p blind-cli -- leaf-matrix 3 --l0 --resynth

# Structural PID radiograph, deterministic quotient sequence search, and stdio MCP server
cargo run --release -p blind-cli -- inspect 5633207 --json
cargo run --release -p blind-cli -- search-seq --l0 --count 1000 --seed 1,1 --prefix 1,2 --json
cargo run --release -p blind-cli -- mcp --db cache.sqlite --max-ram-mb 256
```

### 3. Run Python Tests, `.xd` Interpreter & North Star Benchmarks

```powershell
$env:PYTHONPATH = "python"
python -m unittest discover -s tests -v
python -m blind_a4.compiler examples/binomial_inverse.xd
python benchmarks/run.py --mode quick --save benchmarks/results/latest.json
python benchmarks/run.py --mode quick --compare benchmarks/results/latest.json
```

In Python, `blind_a4.census(..., threads=..., quotient=True)` runs the parallel structural census and ROBDD quotient analysis, `blind_a4.SequenceAtlas` / `blind_a4.search_sequence` run exact zero-float dyadic quotient sequence search, `Pool.inspect(pid)` / `AnalyzedProgram.inspect()` emit simulation-free `ProgramCertificate` radiographs, `blind_a4.synthesize_matrix` / `blind_a4.synthesize_signed_matrix` / `blind_a4.leaf_matrix` / `blind_a4.synthesize_leaf_matrix` expose matrix & ROBDD synthesis, `AnalyzedProgram.batch_apply` / `apply_batch` / `evaluate_batch` batch evaluations across `_core` (with `memoryview`/NumPy `uint64` buffer protocol) or `_bridge`, and `Pool.attach_disk(path)` / `Pool.load_selected_disk(path, requests)` / `Pool.flush_disk(full_sync=...)` / `Pool.lookup_matrix_pid(hash)` / `Pool.lookup_leaf_matrix_pid(hash)` / `Pool.prune_disk(path, max_bytes)` manage persistent SQLite v5 WAL sessions.

## Contributing & AI Benchmark Rules

Blind-A4 is designed as a **rigorous engineering benchmark for both human contributors and AI models**.
Before writing a single line of code, read [`AGENTS.md`](AGENTS.md), [`ROADMAP.md`](ROADMAP.md), [`CHANGELOG.md`](CHANGELOG.md), [`docs/adr/0012-engine-composition-structural-inspect-never-and-sequence-search.md`](docs/adr/0012-engine-composition-structural-inspect-never-and-sequence-search.md), [`docs/adr/0011-l0-plan-cache-symbolic-add-and-frontier-engines.md`](docs/adr/0011-l0-plan-cache-symbolic-add-and-frontier-engines.md), and [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md).
Every optimization must pass 100% differential oracle verification and clear the quantitative ROI gate on real workloads.
