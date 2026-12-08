# Blind-A4

> **The Integer Programming Language (TIPL) — Speed, with Memory as the final word.**

Blind-A4 (`v1.4.0`) is a high-performance `MIT OR Apache-2.0` Rust + Python engine for compiling, analyzing, accelerating, proving, synthesizing, and caching programs encoded under the immutable `pid-tree-v1` bijection and the `.xd` textual language.

Every positive integer $n \in \mathbb{N}^+$ decodes uniquely to an exact counter-machine tree operating on $\mathbb{N}^W$. Blind-A4 executes those programs at astronomical horizons ($T = 10^{12}$ and beyond) without losing exactness, certifies non-termination with standalone zero-`axiom` Lean 4 proofs, bounds RAM via content-addressed structural interning, and persists durable mathematical facts to SQLite WAL v5 and zero-copy `BLNDSUCC` mmap snapshots.

---

## Highlights in `v1.4.0`

- **Deterministic `1..10M` L0 Census & Parametric Axiom Leap (Axioms 8–9):** History-independent `ConeEval` guarantees 100% bit-identical `ST == MT` AVX2 SIMD sweeps (`15.50M PIDs/s` on 4 threads, all `56,966` frontier PIDs). Axioms 8 (`EuclideanDivisibility`) and 9 (`GeometricSaturation`) close `275` `ParametricClosedL0` programs (absorbing `PID 1,223,239`, `PID 2,548,519`, and sole 3-delta `PID 8,847,079`), cutting residual `GeneralL0` by **76.39%** (`360 -> 85`).
- **Zero-`axiom`, Zero-`sorry` Lean 4 Core Proof Compiler:** Self-contained, zero-Mathlib scalar-field Lean 4 exporter (`crates/blind-core/src/lean4_export.rs`) compiles all 7 non-termination proof axioms (`NoReachableConsumer`, `FarkasDual`, `ModularInvariant`, `RecurrentGuardLock`, `OctagonInvariant`, `EuclideanDivisibility`, `GeometricSaturation`) into kernel-checkable `theorem never_zero` modules.
- **Experimental Frontier Science v2 ([`docs/research/TIPL_FRONTIER_V2.md`](docs/research/TIPL_FRONTIER_V2.md)):** Complete 85-PID post-leap `GeneralL0` taxonomy (tri-spectral algebraic exponentials $\{\varphi, 2, 1+\sqrt{2}\}$, exact torus oscillator `PID 7,354,737`, and Pisano epoch-doubler `PID 7,354,741` / `7,401,397`), `Canonical 1..20M` census (`77` `GeneralHierarchical` = `0.0004%`, led by exact hardware `MOD` circuit `PID 7,900,273` verified on `9,360` 4D + `512` 2D states with `0` counterexamples), zero-float `Fraction` $\Omega_{\text{TIPL}}(x_0)$ 2D phase surface (`184,000` queries, `0` undecided, sharp cliffs `0.999986 -> 0.750920 -> 0.550463`), and the 1–23 bit Busy Beaver ladder $BB_{\text{TIPL}}(b)$.
- **`<0.3ms` `BLNDSUCC` `SuccinctStore` & TIPL Molecular Chemistry:** Zero-copy mmap `BLNDSUCC` v1 snapshots (`~0.08 ms` median 10k cold open, O(1) lookup) and canonical 128-bit FNV-1a `behavioral_hash` with bit-for-bit Rust/PyO3/FFI/CLI/MCP/Python parity (`blind store build-succinct`, `blind store lookup-succinct`, MCP `lookup_succinct_store`), paired with `blind_a4.chemistry` (`5` AST combinators: `sequential`, `parallel`, `guarded`, `feedback`, `call_loop`; `7` verified nonlinear targets: `min`, `abs_diff`, `max`, `divmod`, `mod`, `gcd`, `pow2_scale`; and `BidirectionalSynthesizer`).
- **Modular TIPL Observatory v2:** Zero-CDN, zero-`innerHTML` loopback workbench (`python -m blind_a4.observatory`) split into `observatory.py`, `observatory_api.py`, and `static/{observatory.html,observatory.css,observatory_core.js,observatory_v2.js}` with 2D Phase Portrait, TIPL Molecule Composer, Active Scientist Bayesian Challenge, and `.xd` / zero-axiom Lean 4 / JSON export.

---

## Architecture (6 Clean Layers)

```text
  .xd RPN Interpreter / Python Bindings (PyO3 `_core` + `ctypes` fallback) / Observatory v2 / `blind ui`
                       │  PyO3 `abi3-py310` (`blind-py`) + C ABI (`blind-ffi`)
                       ▼
  [6] blind-py & blind-ffi    ── GIL-free PyO3 `_core` (`memoryview`/NumPy batches, `SuccinctStore`, BigInt),
                                 panic-safe C ABI (`cdylib`) fallback (`BLIND_A4_FORCE_CTYPES=1`)
  [5] blind-cli               ── `decode`, `translate`, `eval`, `inspect`, `prove`, `search-seq`, `store`, `mcp` (9 tools),
                                 lazy `DiskWindow` `repl` (`--batch`), parallel/SIMD `census`, `synth-matrix`, `leaf-matrix`, `ui`
  [4] blind-store             ── Versioned SQLite WAL v5 (`pid_index`, `reverse_pids`, `d0_entries`, `hier_entries`, `DiskWindow`),
                                 `SequenceAtlas`, zero-copy mmap `BLNDSUCC` `SuccinctStore` + 128-bit `behavioral_hash`
  [3] blind-core              ── L0 phase/bounds/cone-unroll/parametric Axioms 8–9/octagons/Ehrhart/AVX2 SIMD census,
                                 zero-`axiom`/zero-`sorry` Lean 4 proof compiler, D0 Jordan/CH-16/GuardFlow/CRT/ROBDD/EFMDD,
                                 Hierarchy alpha-quotient/WCC-split/k-idempotent/L2+ replay/date-only `STOP`, `Pool::inspect`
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

# Structural PID radiograph, zero-axiom Lean 4 non-termination proof, BLNDSUCC store, and stdio MCP server
cargo run --release -p blind-cli -- inspect 5633207 --json
cargo run --release -p blind-cli -- prove 1223239 --l0 --input "1,10,3" --stop 2 --lean4
cargo run --release -p blind-cli -- store build-succinct --start 1 --count 10000 --mode behavioral --out idx.blndsucc --json
cargo run --release -p blind-cli -- store lookup-succinct --store idx.blndsucc --pid 7 --json
cargo run --release -p blind-cli -- search-seq --l0 --count 1000 --seed 1,1 --prefix 1,2 --json
cargo run --release -p blind-cli -- mcp --db cache.sqlite --max-ram-mb 256
```

### 3. Run Python Tests, Modular Observatory v2, `.xd` Interpreter & Benchmarks

```powershell
$env:PYTHONPATH = "python"
python -m unittest discover -s tests -v
python -m blind_a4.observatory --port 8788
python -m blind_a4.compiler examples/binomial_inverse.xd
python benchmarks/run.py --mode quick --save benchmarks/results/latest.json
python benchmarks/run.py --mode quick --compare benchmarks/results/latest.json
```

In Python, `blind_a4.simd_census_l0` / `blind_a4.census` run deterministic AVX2 SIMD and structural censuses, `blind_a4.prove_never` emits verified non-termination certificates and zero-`axiom` Lean 4 proofs, `blind_a4.SuccinctStore` / `build_succinct_store` / `behavioral_hash` provide `<0.3 ms` mmap behavioral indexing, `blind_a4.chemistry` exposes 5 sound AST combinators and 7 verified nonlinear synthesis targets (`BidirectionalSynthesizer`), `blind_a4.SequenceAtlas` / `search_sequence` / `synthesize_sequence` / `cone_densities` provide exact zero-float sequence search and Ehrhart densities, `Pool.inspect(pid)` / `AnalyzedProgram.inspect()` emit `ProgramCertificate` radiographs, and `Pool.attach_disk` / `load_selected_disk` / `flush_disk` / `prune_disk` manage persistent SQLite v5 WAL sessions across `_core` (PyO3) and `_bridge` (`ctypes`) with 100% parity.

## Contributing & AI Benchmark Rules

Blind-A4 is designed as a **rigorous engineering benchmark for both human contributors and AI models**.
Before writing a single line of code, read [`AGENTS.md`](AGENTS.md), [`ROADMAP.md`](ROADMAP.md), [`CHANGELOG.md`](CHANGELOG.md), [`docs/adr/0012-engine-composition-structural-inspect-never-and-sequence-search.md`](docs/adr/0012-engine-composition-structural-inspect-never-and-sequence-search.md), [`docs/adr/0011-l0-plan-cache-symbolic-add-and-frontier-engines.md`](docs/adr/0011-l0-plan-cache-symbolic-add-and-frontier-engines.md), and [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md).
Every optimization must pass 100% differential oracle verification and clear the quantitative ROI gate on real workloads.
