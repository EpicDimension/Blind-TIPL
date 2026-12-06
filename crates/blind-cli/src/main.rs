use blind_bigint::Nat;
use blind_codec::{decode, translate, Limits, Node};
use blind_core::census::{run_census_with_options, QuotientClass};
use blind_core::d0::{
    canonical_search_matrix, canonical_search_signed, compile_leaf_matrix, format_leaf_matrix,
    shortest_matrix_word, synthesize_leaf_matrix, synthesize_matrix, synthesize_signed_matrix,
    MatrixSynthesis, NatMatrix,
};
use blind_core::{CensusReport, Pool, PoolConfig, StopResult};
use blind_ir::{lower_tree, prune_dead_at_cut, CompactOp};
use blind_store::DiskStore;
use clap::{Parser, Subcommand};
use std::io::{self, BufRead, Write};
use std::path::PathBuf;
use std::time::Instant;

#[derive(Parser)]
#[command(
    name = "blind",
    about = "Blind-A4: The Integer Programming Language (TIPL)"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand)]
enum Commands {
    /// Decode a PID into its canonical tree
    Decode {
        pid: String,
        #[arg(long)]
        depth: Option<u64>,
        #[arg(long)]
        deltas: Option<u64>,
        #[arg(long)]
        vars: Option<u64>,
        #[arg(long)]
        children: Option<u64>,
    },
    /// Translate a PID between sublanguage limits without building the full AST
    Translate {
        pid: String,
        #[arg(long)]
        src_depth: Option<u64>,
        #[arg(long)]
        src_deltas: Option<u64>,
        #[arg(long)]
        src_vars: Option<u64>,
        #[arg(long)]
        src_children: Option<u64>,
        #[arg(long)]
        dst_depth: Option<u64>,
        #[arg(long)]
        dst_deltas: Option<u64>,
        #[arg(long)]
        dst_vars: Option<u64>,
        #[arg(long)]
        dst_children: Option<u64>,
    },
    /// Evaluate a PID on a state vector with optional STOP variable and SQLite cache
    Eval {
        pid: String,
        #[arg(long, default_value = "")]
        input: String,
        #[arg(long, default_value = "1")]
        steps: String,
        #[arg(long)]
        stop: Option<usize>,
        #[arg(long)]
        depth: Option<u64>,
        #[arg(long)]
        deltas: Option<u64>,
        #[arg(long)]
        db: Option<PathBuf>,
        #[arg(long, default_value_t = 256)]
        max_ram_mb: usize,
    },
    /// Interactive 0> console supporting ranges (a-b), highlights (x), and KB/ms metrics
    Repl {
        #[arg(long)]
        db: Option<PathBuf>,
        #[arg(long, default_value_t = 256)]
        max_ram_mb: usize,
        #[arg(long)]
        l0: bool,
        #[arg(long)]
        d0: bool,
    },
    /// Run a fast structural engine coverage census over a contiguous PID range
    Census {
        #[arg(long, default_value = "1")]
        start: String,
        #[arg(long, default_value_t = 10_000)]
        count: u64,
        #[arg(long)]
        l0: bool,
        #[arg(long)]
        d0: bool,
        #[arg(long)]
        depth: Option<u64>,
        #[arg(long)]
        deltas: Option<u64>,
        #[arg(long, default_value_t = 5)]
        samples: usize,
        #[arg(long)]
        threads: Option<usize>,
        #[arg(long)]
        quotient: bool,
        #[arg(long)]
        json: bool,
    },
    /// Synthesize a canonical D0/L0 PID realizing an integer transition matrix
    SynthMatrix {
        #[arg(long)]
        matrix: String,
        #[arg(long)]
        shortest: bool,
        #[arg(long)]
        signed: bool,
        #[arg(long)]
        canonical: bool,
        #[arg(long)]
        max_ops: Option<usize>,
        #[arg(long)]
        json: bool,
    },
    /// Compile canonical ROBDD LeafMatrix for a flat D0 PID (and optionally resynthesize)
    LeafMatrix {
        pid: String,
        #[arg(long)]
        l0: bool,
        #[arg(long)]
        d0: bool,
        #[arg(long)]
        depth: Option<u64>,
        #[arg(long)]
        resynth: bool,
        #[arg(long)]
        json: bool,
    },
}

fn format_row(r: &blind_codec::Row) -> String {
    let fmt_group =
        |g: &[u32]| -> String { g.iter().map(u32::to_string).collect::<Vec<_>>().join(",") };
    let s = fmt_group(&r.sources);
    let g = fmt_group(&r.guards);
    let t = fmt_group(&r.targets);
    if !t.is_empty() {
        format!("{s}|{g}|{t}")
    } else if !g.is_empty() {
        format!("{s}|{g}")
    } else {
        s
    }
}

fn format_nodes(nodes: &[Node], indent: usize) -> String {
    let mut out = String::new();
    let pad = "\t".repeat(indent);
    for node in nodes {
        match node {
            Node::Ordinary(r) => {
                out.push_str(&format!("{pad}({})\n", format_row(r)));
            }
            Node::Call { header, body } => {
                let has_nested = body.iter().any(|n| matches!(n, Node::Call { .. }));
                if has_nested {
                    out.push_str(&format!("{pad}[{}\n", format_row(header)));
                    let inner = format_nodes(body, indent + 1);
                    let trimmed = inner.trim_end_matches('\n');
                    out.push_str(trimmed);
                    out.push_str("]\n");
                } else {
                    let b: Vec<String> = body
                        .iter()
                        .map(|n| match n {
                            Node::Ordinary(r) => format!("({})", format_row(r)),
                            Node::Call { .. } => unreachable!(),
                        })
                        .collect();
                    out.push_str(&format!("{pad}[{} {}]\n", format_row(header), b.join(" ")));
                }
            }
        }
    }
    out
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let cli = Cli::parse();
    match cli.command {
        Commands::Decode {
            pid,
            depth,
            deltas,
            vars,
            children,
        } => {
            let n = Nat::from_decimal_str(&pid)?;
            let lim = Limits {
                max_depth: depth,
                max_deltas: deltas,
                max_variables: vars,
                max_children: children,
            };
            let tree = decode(&n, &lim, None)?;
            print!("{}", format_nodes(&tree, 0));
        }
        Commands::Translate {
            pid,
            src_depth,
            src_deltas,
            src_vars,
            src_children,
            dst_depth,
            dst_deltas,
            dst_vars,
            dst_children,
        } => {
            let n = Nat::from_decimal_str(&pid)?;
            let src = Limits {
                max_depth: src_depth,
                max_deltas: src_deltas,
                max_variables: src_vars,
                max_children: src_children,
            };
            let dst = Limits {
                max_depth: dst_depth,
                max_deltas: dst_deltas,
                max_variables: dst_vars,
                max_children: dst_children,
            };
            let out = translate(&n, &src, &dst)?;
            println!("{}", out.to_decimal_string());
        }
        Commands::Eval {
            pid,
            input,
            steps,
            stop,
            depth,
            deltas,
            db,
            max_ram_mb,
        } => {
            let cfg = PoolConfig {
                max_ram_bytes: max_ram_mb * 1024 * 1024,
                ..PoolConfig::default()
            };
            let mut pool = Pool::new(cfg);
            if let Some(ref db_path) = db {
                if db_path.exists() {
                    let store = DiskStore::open(db_path)?;
                    let _ = store.load_into_pool(&mut pool)?;
                }
            }
            let n = Nat::from_decimal_str(&pid)?;
            let lim = Limits {
                max_depth: depth,
                max_deltas: deltas,
                ..Limits::default()
            };
            let ir = pool.analyze(&n, &lim, None)?;
            let mut vec_in = vec![Nat::ZERO; ir.width];
            for (i, tok) in input.split_whitespace().take(ir.width).enumerate() {
                vec_in[i] = Nat::from_decimal_str(tok)?;
            }
            let t = Nat::from_decimal_str(&steps)?;
            let res = pool.evaluate(&ir, &vec_in, &t, stop)?;
            let vals: Vec<String> = res.values.iter().map(Nat::to_decimal_string).collect();
            println!("values: {}", vals.join(" "));
            println!("steps: {}", res.steps.to_decimal_string());
            match res.first_zero {
                StopResult::Found(z) => println!("first_zero: FOUND {}", z.to_decimal_string()),
                StopResult::UpTo(h) => println!("first_zero: UP_TO {}", h.to_decimal_string()),
                StopResult::Never => println!("first_zero: NEVER"),
            }
            if let Some(ref db_path) = db {
                let mut store = DiskStore::open(db_path)?;
                let _ = store.save_pool(&mut pool)?;
            }
        }
        Commands::Repl {
            db,
            max_ram_mb,
            l0,
            d0,
        } => {
            run_repl(db, max_ram_mb, l0, d0)?;
        }
        Commands::Census {
            start,
            count,
            l0,
            d0,
            depth,
            deltas,
            samples,
            threads,
            quotient,
            json,
        } => {
            let start_nat = Nat::from_decimal_str(&start)?;
            let lim = Limits {
                max_depth: depth.or_else(|| l0.then_some(0)),
                max_deltas: deltas.or_else(|| d0.then_some(0)),
                ..Limits::default()
            };
            lim.validate()?;
            let report =
                run_census_with_options(&start_nat, count, &lim, samples, threads, quotient);
            if json {
                print_census_json(&report);
            } else {
                print_census_markdown(&report);
            }
        }
        Commands::SynthMatrix {
            matrix,
            shortest,
            signed,
            canonical,
            max_ops,
            json,
        } => {
            let (n, tokens) = parse_matrix_tokens(&matrix, signed)?;
            let (syn, mat_hash, limits, proved) = if signed {
                let data = tokens
                    .iter()
                    .map(|t| t.parse::<i64>())
                    .collect::<Result<Vec<_>, _>>()?;
                if canonical {
                    let res = canonical_search_signed(n, &data, max_ops, 200_000)?;
                    (res.synthesis, None, Limits::l0(), Some(res.proved))
                } else {
                    (
                        synthesize_signed_matrix(n, &data, max_ops)?,
                        None,
                        Limits::l0(),
                        None,
                    )
                }
            } else {
                let data = tokens
                    .iter()
                    .map(|t| Nat::from_decimal_str(t))
                    .collect::<Result<Vec<_>, _>>()?;
                let mat = NatMatrix::from_dense(n, n, data);
                if canonical {
                    let res = canonical_search_matrix(&mat, max_ops, 200_000)?;
                    (
                        res.synthesis,
                        Some(mat.hash.0),
                        Limits::d0(),
                        Some(res.proved),
                    )
                } else {
                    let syn = if shortest {
                        shortest_matrix_word(&mat, 200_000, max_ops)
                    } else {
                        None
                    };
                    let syn = match syn {
                        Some(s) => s,
                        None => synthesize_matrix(&mat, max_ops)?,
                    };
                    (syn, Some(mat.hash.0), Limits::d0(), None)
                }
            };
            if json {
                print_synth_json(&syn, mat_hash.as_ref(), signed, proved);
            } else {
                print_synth_text(&syn, &limits)?;
            }
        }
        Commands::LeafMatrix {
            pid,
            l0,
            d0,
            depth,
            resynth,
            json,
        } => {
            let n = Nat::from_decimal_str(&pid)?;
            let lim = Limits {
                max_depth: depth.or_else(|| l0.then_some(0)),
                max_deltas: d0.then_some(0),
                ..Limits::default()
            };
            lim.validate()?;
            let nodes = decode(&n, &lim, None)?;
            let ir = lower_tree(&nodes)?;
            if ir.depth > 0 || ir.has_calls {
                return Err("leaf-matrix requires a flat depth-0 program without calls".into());
            }
            let raw_ops = ir.flat_ops().unwrap_or(&[]);
            let pruned;
            let ops = if ir.has_deltas {
                pruned = prune_dead_at_cut(raw_ops, ir.width);
                if pruned.iter().any(CompactOp::is_delta) {
                    return Err("leaf-matrix does not support programs with live deltas".into());
                }
                &pruned[..]
            } else {
                raw_ops
            };
            let lm = compile_leaf_matrix(ops, ir.width, 12)
                .ok_or("failed to compile LeafMatrix (too many guard variables)")?;
            let hash_hex = hex16(&lm.hash.0);
            let formatted = format_leaf_matrix(&lm);
            let syn = if resynth {
                Some(synthesize_leaf_matrix(&lm, None)?)
            } else {
                None
            };
            if json {
                print_leaf_matrix_json(
                    lm.width,
                    &hash_hex,
                    lm.nodes.len(),
                    lm.root,
                    &formatted,
                    syn.as_ref(),
                );
            } else {
                println!("hash: {hash_hex}");
                println!("width: {}", lm.width);
                println!("nodes: {}", lm.nodes.len());
                println!("{formatted}");
                if let Some(ref s) = syn {
                    println!("resynth_pid: {}", s.pid.to_decimal_string());
                    println!(
                        "resynth_width: {} (auxiliaries: {})",
                        s.width, s.auxiliaries
                    );
                    println!("indexmap: {:?}", s.indexmap);
                    println!("ops: {}", s.ops.len());
                }
            }
        }
    }
    Ok(())
}

fn print_census_markdown(report: &CensusReport) {
    println!(
        "Census: start={}, count={}, decoded={}, errors={}, elapsed={:.2} ms ({:.0} PIDs/s)\n",
        report.start.to_decimal_string(),
        report.count,
        report.total_decoded,
        report.decode_errors,
        report.elapsed_ms,
        report.pids_per_sec
    );
    println!("| Engine Class | Count | Share | Samples |");
    println!("|---|---:|---:|---|");
    for entry in &report.classes {
        let samples = entry.samples.join(", ");
        println!(
            "| {} | {} | {:.2}% | {} |",
            entry.label, entry.count, entry.percentage, samples
        );
    }
    if !report.hierarchy_breakdown.is_empty() {
        println!("\n| Hierarchical Sub-Class | Count | Share (Hier) | Share (Total) | Samples |");
        println!("|---|---:|---:|---:|---|");
        for entry in &report.hierarchy_breakdown {
            let samples = entry.samples.join(", ");
            println!(
                "| {} | {} | {:.2}% | {:.2}% | {} |",
                entry.label, entry.count, entry.percentage, entry.total_percentage, samples
            );
        }
    }
    if let Some(ref q) = report.quotient {
        let d0_ratio = quotient_ratio(q.d0_total, q.d0_unique_matrices);
        println!(
            "\nPureD0Unguarded Quotient: total={}, unique={}, compression={:.2}x",
            q.d0_total, q.d0_unique_matrices, d0_ratio
        );
        print_quotient_table("Matrix Hash", "D0", q.d0_total, &q.d0_top_classes);

        let gf_ratio = quotient_ratio(q.guard_flow_total, q.guard_flow_unique_classes);
        println!(
            "\nGuardFlowD0 Quotient: total={}, unique={}, compression={:.2}x",
            q.guard_flow_total, q.guard_flow_unique_classes, gf_ratio
        );
        print_quotient_table(
            "Quotient Hash",
            "GF",
            q.guard_flow_total,
            &q.guard_flow_top_classes,
        );
    }
}

fn quotient_ratio(total: u64, unique: u64) -> f64 {
    if unique > 0 {
        (total as f64) / (unique as f64)
    } else {
        0.0
    }
}

fn print_quotient_table(hash_col: &str, scope: &str, total: u64, classes: &[QuotientClass]) {
    if classes.is_empty() {
        return;
    }
    let denom = total.max(1) as f64;
    println!("\n| Rank | {hash_col} | Count | Share ({scope}) | Min PID |");
    println!("|---:|---|---:|---:|---|");
    for (idx, c) in classes.iter().enumerate() {
        let share = (c.count as f64) * 100.0 / denom;
        println!(
            "| {} | {} | {} | {:.2}% | {} |",
            idx + 1,
            c.hash_hex,
            c.count,
            share,
            c.min_pid
        );
    }
}

fn print_quotient_classes_json(indent: &str, classes: &[QuotientClass]) {
    for (idx, c) in classes.iter().enumerate() {
        let comma = if idx + 1 < classes.len() { "," } else { "" };
        println!(
            "{indent}{{\"hash_hex\": \"{}\", \"count\": {}, \"min_pid\": \"{}\"}}{comma}",
            c.hash_hex, c.count, c.min_pid
        );
    }
}

fn print_census_json(report: &CensusReport) {
    println!("{{");
    println!("  \"start\": \"{}\",", report.start.to_decimal_string());
    println!("  \"count\": {},", report.count);
    println!("  \"total_decoded\": {},", report.total_decoded);
    println!("  \"decode_errors\": {},", report.decode_errors);
    println!("  \"elapsed_ms\": {:.3},", report.elapsed_ms);
    println!("  \"pids_per_sec\": {:.2},", report.pids_per_sec);
    println!("  \"classes\": [");
    for (idx, entry) in report.classes.iter().enumerate() {
        let comma = if idx + 1 < report.classes.len() {
            ","
        } else {
            ""
        };
        let samples_json: Vec<String> = entry.samples.iter().map(|s| format!("\"{s}\"")).collect();
        println!(
            "    {{\"class\": \"{}\", \"count\": {}, \"percentage\": {:.4}, \"samples\": [{}]}}{comma}",
            entry.label,
            entry.count,
            entry.percentage,
            samples_json.join(", ")
        );
    }
    let has_hier = !report.hierarchy_breakdown.is_empty();
    let has_quot = report.quotient.is_some();
    println!("  ]{}", if has_hier || has_quot { "," } else { "" });
    if has_hier {
        println!("  \"hierarchy_breakdown\": {{");
        for (idx, entry) in report.hierarchy_breakdown.iter().enumerate() {
            let comma = if idx + 1 < report.hierarchy_breakdown.len() {
                ","
            } else {
                ""
            };
            let samples_json: Vec<String> =
                entry.samples.iter().map(|s| format!("\"{s}\"")).collect();
            println!(
                "    \"{}\": {{\"count\": {}, \"percentage\": {:.4}, \"total_percentage\": {:.4}, \"samples\": [{}]}}{comma}",
                entry.label,
                entry.count,
                entry.percentage,
                entry.total_percentage,
                samples_json.join(", ")
            );
        }
        println!("  }}{}", if has_quot { "," } else { "" });
    }
    if let Some(ref q) = report.quotient {
        let d0_ratio = quotient_ratio(q.d0_total, q.d0_unique_matrices);
        let gf_ratio = quotient_ratio(q.guard_flow_total, q.guard_flow_unique_classes);
        println!("  \"quotient\": {{");
        println!("    \"d0_total\": {},", q.d0_total);
        println!("    \"d0_unique_matrices\": {},", q.d0_unique_matrices);
        println!("    \"d0_compression_ratio\": {:.4},", d0_ratio);
        println!("    \"d0_top_classes\": [");
        print_quotient_classes_json("      ", &q.d0_top_classes);
        println!("    ],");
        println!("    \"guard_flow_total\": {},", q.guard_flow_total);
        println!(
            "    \"guard_flow_unique_classes\": {},",
            q.guard_flow_unique_classes
        );
        println!("    \"guard_flow_compression_ratio\": {:.4},", gf_ratio);
        println!("    \"guard_flow_top_classes\": [");
        print_quotient_classes_json("      ", &q.guard_flow_top_classes);
        println!("    ]");
        println!("  }}");
    }
    println!("}}");
}

fn run_repl(
    db: Option<PathBuf>,
    max_ram_mb: usize,
    l0: bool,
    d0: bool,
) -> Result<(), Box<dyn std::error::Error>> {
    let cfg = PoolConfig {
        max_ram_bytes: max_ram_mb * 1024 * 1024,
        ..PoolConfig::default()
    };
    let mut pool = Pool::new(cfg);
    if let Some(ref path) = db {
        if path.exists() {
            let store = DiskStore::open(path)?;
            let _ = store.load_into_pool(&mut pool)?;
        }
    }
    let lim = Limits {
        max_depth: l0.then_some(0),
        max_deltas: d0.then_some(0),
        ..Limits::default()
    };

    let stdin = io::stdin();
    let mut lines = stdin.lock().lines();
    let mut stdout = io::stdout();

    loop {
        print!("0> ");
        stdout.flush()?;
        let Some(Ok(raw)) = lines.next() else {
            break;
        };
        let line = raw.trim();
        if line.is_empty() || line == "0" {
            break;
        }
        let Ok(pid) = Nat::from_decimal_str(line) else {
            continue;
        };
        if pid.is_zero() {
            break;
        }

        let before_bytes = pool.stats().tracked_bytes;
        let t0 = Instant::now();
        let Ok(ir) = pool.analyze(&pid, &lim, None) else {
            continue;
        };
        let elapsed_ms = t0.elapsed().as_secs_f64() * 1000.0;
        let delta_kb = pool.stats().tracked_bytes.saturating_sub(before_bytes) as f64 / 1000.0;
        println!("{delta_kb:.4} KB, {elapsed_ms:.4} ms");

        loop {
            print!("{}> ", ir.width);
            stdout.flush()?;
            let Some(Ok(in_raw)) = lines.next() else {
                if let Some(ref path) = db {
                    let mut store = DiskStore::open(path)?;
                    let _ = store.save_pool(&mut pool)?;
                }
                return Ok(());
            };
            let in_line = in_raw.trim();
            if in_line.is_empty() || in_line == "0" {
                let st0 = Instant::now();
                let saved_bytes = if let Some(ref path) = db {
                    let mut store = DiskStore::open(path)?;
                    let _ = store.save_pool(&mut pool)?;
                    store.stats()?.total_payload_bytes
                } else {
                    0
                };
                let st_ms = if db.is_some() {
                    st0.elapsed().as_secs_f64() * 1000.0
                } else {
                    0.0
                };
                println!("{:.4} KB, {st_ms:.4} ms", saved_bytes as f64 / 1000.0);
                break;
            }

            if let Some(parsed) = parse_repl_vector(in_line, ir.width) {
                let ev_before = pool.stats().tracked_bytes;
                let ev_t0 = Instant::now();
                if let Some((range_idx, lo, hi)) = parsed.range {
                    for rv in lo..=hi {
                        let mut vec_in = parsed.base.clone();
                        vec_in[range_idx] = Nat::from_u64(rv);
                        if vec_in.iter().all(Nat::is_zero) {
                            continue;
                        }
                        if let Ok(res) = pool.evaluate(&ir, &vec_in, &Nat::ONE, None) {
                            println!("{}", format_highlighted(&res.values, &parsed.highlights));
                        }
                    }
                } else if !parsed.base.iter().all(Nat::is_zero) {
                    if let Ok(res) = pool.evaluate(&ir, &parsed.base, &Nat::ONE, None) {
                        println!("{}", format_highlighted(&res.values, &parsed.highlights));
                    }
                }
                let ev_ms = ev_t0.elapsed().as_secs_f64() * 1000.0;
                let ev_kb = pool.stats().tracked_bytes.saturating_sub(ev_before) as f64 / 1000.0;
                println!("{ev_kb:.4} KB, {ev_ms:.4} ms");
            }
        }
    }
    Ok(())
}

struct ParsedReplInput {
    base: Vec<Nat>,
    highlights: Vec<bool>,
    range: Option<(usize, u64, u64)>,
}

fn parse_repl_vector(line: &str, width: usize) -> Option<ParsedReplInput> {
    let toks: Vec<&str> = line.split_whitespace().collect();
    if toks.len() > width {
        return None;
    }
    let mut base = vec![Nat::ZERO; width];
    let mut highlights = vec![false; width];
    let mut range: Option<(usize, u64, u64)> = None;

    for (i, tok) in toks.iter().enumerate() {
        let inner = if tok.starts_with('(') && tok.ends_with(')') && tok.len() >= 3 {
            highlights[i] = true;
            &tok[1..tok.len() - 1]
        } else {
            *tok
        };
        if let Some((a, b)) = inner.split_once('-') {
            if range.is_some() {
                return None; // at most one range variable
            }
            let lo: u64 = a.parse().ok()?;
            let hi: u64 = b.parse().ok()?;
            if lo > hi {
                return None;
            }
            range = Some((i, lo, hi));
        } else {
            base[i] = Nat::from_decimal_str(inner).ok()?;
        }
    }
    Some(ParsedReplInput {
        base,
        highlights,
        range,
    })
}

fn format_highlighted(vals: &[Nat], highlights: &[bool]) -> String {
    vals.iter()
        .enumerate()
        .map(|(i, v)| {
            if highlights.get(i).copied().unwrap_or(false) {
                format!("({})", v.to_decimal_string())
            } else {
                v.to_decimal_string()
            }
        })
        .collect::<Vec<_>>()
        .join(" ")
}

fn hex16(bytes: &[u8; 16]) -> String {
    let mut s = String::with_capacity(32);
    for b in bytes {
        use core::fmt::Write;
        let _ = write!(s, "{b:02x}");
    }
    s
}

fn parse_matrix_tokens(
    input: &str,
    signed: bool,
) -> Result<(usize, Vec<String>), Box<dyn std::error::Error>> {
    let mut s = input.trim();
    s = s
        .strip_prefix('[')
        .ok_or("matrix must start with '['")?
        .trim_start();
    let mut rows: Vec<Vec<String>> = Vec::new();
    while !s.starts_with(']') {
        if !rows.is_empty() {
            s = s
                .strip_prefix(',')
                .ok_or("expected ',' between rows")?
                .trim_start();
        }
        s = s
            .strip_prefix('[')
            .ok_or("expected '[' for row")?
            .trim_start();
        let mut row = Vec::new();
        while !s.starts_with(']') {
            if !row.is_empty() {
                s = s
                    .strip_prefix(',')
                    .ok_or("expected ',' between entries")?
                    .trim_start();
            }
            let neg = signed && s.starts_with('-');
            let body = if neg { &s[1..] } else { s };
            let digits = body
                .find(|c: char| !c.is_ascii_digit())
                .unwrap_or(body.len());
            if digits == 0 {
                return Err("expected integer in matrix".into());
            }
            let end = digits + usize::from(neg);
            row.push(s[..end].to_string());
            s = s[end..].trim_start();
        }
        s = s.strip_prefix(']').ok_or("expected ']'")?.trim_start();
        rows.push(row);
    }
    s = s.strip_prefix(']').ok_or("expected closing ']'")?.trim();
    if !s.is_empty() {
        return Err("unexpected trailing characters after matrix".into());
    }
    let n = rows.len();
    if n == 0 || rows.iter().any(|r| r.len() != n) {
        return Err("matrix must be nonempty and square".into());
    }
    Ok((n, rows.into_iter().flatten().collect()))
}

fn format_ops_json(ops: &[CompactOp]) -> String {
    let fmt_u32 = |xs: &[u32]| xs.iter().map(u32::to_string).collect::<Vec<_>>().join(",");
    ops.iter()
        .map(|op| {
            format!(
                "[[{}],[{}],[{}]]",
                fmt_u32(op.src_slice()),
                fmt_u32(op.guard_slice()),
                fmt_u32(op.target_slice())
            )
        })
        .collect::<Vec<_>>()
        .join(", ")
}

fn print_synth_json(
    syn: &MatrixSynthesis,
    mat_hash: Option<&[u8; 16]>,
    signed: bool,
    proved: Option<bool>,
) {
    let idx: Vec<String> = syn.indexmap.iter().map(u32::to_string).collect();
    println!("{{");
    println!("  \"pid\": \"{}\",", syn.pid.to_decimal_string());
    println!("  \"width\": {},", syn.width);
    println!("  \"auxiliaries\": {},", syn.auxiliaries);
    println!("  \"indexmap\": [{}],", idx.join(", "));
    let mut extras = Vec::new();
    if let Some(h) = mat_hash {
        extras.push(format!("  \"matrix_hash\": \"{}\"", hex16(h)));
    }
    if signed {
        extras.push("  \"signed\": true,\n  \"limits\": \"l0\"".to_string());
    }
    if let Some(p) = proved {
        extras.push(format!("  \"proved\": {p}"));
    }
    println!(
        "  \"ops\": [{}]{}",
        format_ops_json(&syn.ops),
        if extras.is_empty() { "" } else { "," }
    );
    if !extras.is_empty() {
        println!("{}", extras.join(",\n"));
    }
    println!("}}");
}

fn print_synth_text(
    syn: &MatrixSynthesis,
    limits: &Limits,
) -> Result<(), Box<dyn std::error::Error>> {
    println!("pid: {}", syn.pid.to_decimal_string());
    println!("width: {} (auxiliaries: {})", syn.width, syn.auxiliaries);
    println!("indexmap: {:?}", syn.indexmap);
    println!("ops: {}", syn.ops.len());
    let tree = decode(&syn.pid, limits, None)?;
    print!("{}", format_nodes(&tree, 0));
    Ok(())
}

fn print_leaf_matrix_json(
    width: usize,
    hash_hex: &str,
    node_count: usize,
    root: usize,
    formatted: &str,
    syn: Option<&MatrixSynthesis>,
) {
    println!("{{");
    println!("  \"width\": {width},");
    println!("  \"hash_hex\": \"{hash_hex}\",");
    println!("  \"node_count\": {node_count},");
    println!("  \"root\": {root},");
    let escaped = formatted.replace('\\', "\\\\").replace('"', "\\\"");
    if let Some(s) = syn {
        let idx: Vec<String> = s.indexmap.iter().map(u32::to_string).collect();
        println!("  \"formatted\": \"{escaped}\",");
        println!("  \"synthesis\": {{");
        println!("    \"pid\": \"{}\",", s.pid.to_decimal_string());
        println!("    \"width\": {},", s.width);
        println!("    \"auxiliaries\": {},", s.auxiliaries);
        println!("    \"indexmap\": [{}],", idx.join(", "));
        println!("    \"ops\": [{}]", format_ops_json(&s.ops));
        println!("  }}");
    } else {
        println!("  \"formatted\": \"{escaped}\"");
    }
    println!("}}");
}
