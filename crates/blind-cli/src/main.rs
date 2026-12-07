mod repl;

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
use clap::{Args, Parser, Subcommand};
use std::path::PathBuf;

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
    Decode(DecodeArgs),
    /// Translate a PID between sublanguage limits without building the full AST
    Translate(TranslateArgs),
    /// Evaluate a PID on a state vector with optional STOP variable and SQLite cache
    Eval(EvalArgs),
    /// Interactive 0> console supporting ranges (a-b), highlights (x), and KB/ms metrics
    Repl(repl::ReplArgs),
    /// Run a fast structural engine coverage census over a contiguous PID range
    Census(CensusArgs),
    /// Synthesize a canonical D0/L0 PID realizing an integer transition matrix
    SynthMatrix(SynthMatrixArgs),
    /// Compile canonical ROBDD LeafMatrix for a flat D0 PID (and optionally resynthesize)
    LeafMatrix(LeafMatrixArgs),
}

#[derive(Args)]
struct DecodeArgs {
    pid: String,
    #[arg(long)]
    depth: Option<u64>,
    #[arg(long)]
    deltas: Option<u64>,
    #[arg(long)]
    vars: Option<u64>,
    #[arg(long)]
    children: Option<u64>,
}

#[derive(Args)]
struct TranslateArgs {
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
}

#[derive(Args)]
struct EvalArgs {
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
}

#[derive(Args)]
struct CensusArgs {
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
}

#[derive(Args)]
struct SynthMatrixArgs {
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
}

#[derive(Args)]
struct LeafMatrixArgs {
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
}

fn format_row(r: &blind_codec::Row) -> String {
    let fmt = |g: &[u32]| g.iter().map(u32::to_string).collect::<Vec<_>>().join(",");
    let (s, g, t) = (fmt(&r.sources), fmt(&r.guards), fmt(&r.targets));
    if !t.is_empty() {
        format!("{s}|{g}|{t}")
    } else if !g.is_empty() {
        format!("{s}|{g}")
    } else {
        s
    }
}

fn format_nodes(nodes: &[Node], indent: usize) -> String {
    let (mut out, pad) = (String::new(), "\t".repeat(indent));
    for node in nodes {
        match node {
            Node::Ordinary(r) => out.push_str(&format!("{pad}({})\n", format_row(r))),
            Node::Call { header, body } => {
                if body.iter().any(|n| matches!(n, Node::Call { .. })) {
                    out.push_str(&format!("{pad}[{}\n", format_row(header)));
                    out.push_str(format_nodes(body, indent + 1).trim_end_matches('\n'));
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
    match Cli::parse().command {
        Commands::Decode(a) => {
            let lim = Limits {
                max_depth: a.depth,
                max_deltas: a.deltas,
                max_variables: a.vars,
                max_children: a.children,
            };
            print!(
                "{}",
                format_nodes(&decode(&Nat::from_decimal_str(&a.pid)?, &lim, None)?, 0)
            );
        }
        Commands::Translate(a) => {
            let src = Limits {
                max_depth: a.src_depth,
                max_deltas: a.src_deltas,
                max_variables: a.src_vars,
                max_children: a.src_children,
            };
            let dst = Limits {
                max_depth: a.dst_depth,
                max_deltas: a.dst_deltas,
                max_variables: a.dst_vars,
                max_children: a.dst_children,
            };
            println!(
                "{}",
                translate(&Nat::from_decimal_str(&a.pid)?, &src, &dst)?.to_decimal_string()
            );
        }
        Commands::Eval(a) => run_eval(a)?,
        Commands::Repl(a) => repl::run_repl(a)?,
        Commands::Census(a) => {
            let lim = Limits {
                max_depth: a.depth.or_else(|| a.l0.then_some(0)),
                max_deltas: a.deltas.or_else(|| a.d0.then_some(0)),
                ..Limits::default()
            };
            lim.validate()?;
            let report = run_census_with_options(
                &Nat::from_decimal_str(&a.start)?,
                a.count,
                &lim,
                a.samples,
                a.threads,
                a.quotient,
            );
            if a.json {
                print_census_json(&report);
            } else {
                print_census_markdown(&report);
            }
        }
        Commands::SynthMatrix(a) => run_synth_matrix(a)?,
        Commands::LeafMatrix(a) => run_leaf_matrix(a)?,
    }
    Ok(())
}

fn run_eval(a: EvalArgs) -> Result<(), Box<dyn std::error::Error>> {
    let cfg = PoolConfig {
        max_ram_bytes: a.max_ram_mb * 1024 * 1024,
        ..PoolConfig::default()
    };
    let mut pool = Pool::new(cfg);
    if let Some(ref db_path) = a.db {
        if db_path.exists() {
            let _ = DiskStore::open(db_path)?.load_into_pool(&mut pool)?;
        }
    }
    let lim = Limits {
        max_depth: a.depth,
        max_deltas: a.deltas,
        ..Limits::default()
    };
    let ir = pool.analyze(&Nat::from_decimal_str(&a.pid)?, &lim, None)?;
    let mut vec_in = vec![Nat::ZERO; ir.width];
    for (i, tok) in a.input.split_whitespace().take(ir.width).enumerate() {
        vec_in[i] = Nat::from_decimal_str(tok)?;
    }
    let res = pool.evaluate(&ir, &vec_in, &Nat::from_decimal_str(&a.steps)?, a.stop)?;
    let vals: Vec<String> = res.values.iter().map(Nat::to_decimal_string).collect();
    println!(
        "values: {}\nsteps: {}",
        vals.join(" "),
        res.steps.to_decimal_string()
    );
    match res.first_zero {
        StopResult::Found(z) => println!("first_zero: FOUND {}", z.to_decimal_string()),
        StopResult::UpTo(h) => println!("first_zero: UP_TO {}", h.to_decimal_string()),
        StopResult::Never => println!("first_zero: NEVER"),
    }
    if let Some(ref db_path) = a.db {
        let _ = DiskStore::open(db_path)?.save_pool(&mut pool)?;
    }
    Ok(())
}

fn run_synth_matrix(a: SynthMatrixArgs) -> Result<(), Box<dyn std::error::Error>> {
    let (n, tokens) = parse_matrix_tokens(&a.matrix, a.signed)?;
    let (syn, mat_hash, limits, proved) = if a.signed {
        let data = tokens
            .iter()
            .map(|t| t.parse::<i64>())
            .collect::<Result<Vec<_>, _>>()?;
        if a.canonical {
            let res = canonical_search_signed(n, &data, a.max_ops, 200_000)?;
            (res.synthesis, None, Limits::l0(), Some(res.proved))
        } else {
            (
                synthesize_signed_matrix(n, &data, a.max_ops)?,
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
        if a.canonical {
            let res = canonical_search_matrix(&mat, a.max_ops, 200_000)?;
            (
                res.synthesis,
                Some(mat.hash.0),
                Limits::d0(),
                Some(res.proved),
            )
        } else {
            let syn = a
                .shortest
                .then(|| shortest_matrix_word(&mat, 200_000, a.max_ops))
                .flatten();
            let syn = match syn {
                Some(s) => s,
                None => synthesize_matrix(&mat, a.max_ops)?,
            };
            (syn, Some(mat.hash.0), Limits::d0(), None)
        }
    };
    if a.json {
        print_synth_json(&syn, mat_hash.as_ref(), a.signed, proved);
    } else {
        print_synth_text(&syn, &limits)?;
    }
    Ok(())
}

fn run_leaf_matrix(a: LeafMatrixArgs) -> Result<(), Box<dyn std::error::Error>> {
    let lim = Limits {
        max_depth: a.depth.or_else(|| a.l0.then_some(0)),
        max_deltas: a.d0.then_some(0),
        ..Limits::default()
    };
    lim.validate()?;
    let ir = lower_tree(&decode(&Nat::from_decimal_str(&a.pid)?, &lim, None)?)?;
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
    let (hash_hex, formatted) = (hex16(&lm.hash.0), format_leaf_matrix(&lm));
    let syn = a
        .resynth
        .then(|| synthesize_leaf_matrix(&lm, None))
        .transpose()?;
    if a.json {
        print_leaf_matrix_json(
            lm.width,
            &hash_hex,
            lm.nodes.len(),
            lm.root,
            &formatted,
            syn.as_ref(),
        );
    } else {
        println!(
            "hash: {hash_hex}\nwidth: {}\nnodes: {}\n{formatted}",
            lm.width,
            lm.nodes.len()
        );
        if let Some(ref s) = syn {
            println!(
                "resynth_pid: {}\nresynth_width: {} (auxiliaries: {})\nindexmap: {:?}\nops: {}",
                s.pid.to_decimal_string(),
                s.width,
                s.auxiliaries,
                s.indexmap,
                s.ops.len()
            );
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
    println!("| Engine Class | Count | Share | Samples |\n|---|---:|---:|---|");
    for e in &report.classes {
        println!(
            "| {} | {} | {:.2}% | {} |",
            e.label,
            e.count,
            e.percentage,
            e.samples.join(", ")
        );
    }
    if !report.hierarchy_breakdown.is_empty() {
        println!("\n| Hierarchical Sub-Class | Count | Share (Hier) | Share (Total) | Samples |\n|---|---:|---:|---:|---|");
        for e in &report.hierarchy_breakdown {
            println!(
                "| {} | {} | {:.2}% | {:.2}% | {} |",
                e.label,
                e.count,
                e.percentage,
                e.total_percentage,
                e.samples.join(", ")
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
    println!(
        "\n| Rank | {hash_col} | Count | Share ({scope}) | Min PID |\n|---:|---|---:|---:|---|"
    );
    for (idx, c) in classes.iter().enumerate() {
        println!(
            "| {} | {} | {} | {:.2}% | {} |",
            idx + 1,
            c.hash_hex,
            c.count,
            (c.count as f64) * 100.0 / denom,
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
    println!("{{\n  \"start\": \"{}\",\n  \"count\": {},\n  \"total_decoded\": {},\n  \"decode_errors\": {},\n  \"elapsed_ms\": {:.3},\n  \"pids_per_sec\": {:.2},\n  \"classes\": [",
        report.start.to_decimal_string(), report.count, report.total_decoded, report.decode_errors, report.elapsed_ms, report.pids_per_sec);
    for (idx, e) in report.classes.iter().enumerate() {
        let comma = if idx + 1 < report.classes.len() {
            ","
        } else {
            ""
        };
        let samples_json: Vec<String> = e.samples.iter().map(|s| format!("\"{s}\"")).collect();
        println!("    {{\"class\": \"{}\", \"count\": {}, \"percentage\": {:.4}, \"samples\": [{}]}}{comma}", e.label, e.count, e.percentage, samples_json.join(", "));
    }
    let (has_hier, has_quot) = (
        !report.hierarchy_breakdown.is_empty(),
        report.quotient.is_some(),
    );
    println!("  ]{}", if has_hier || has_quot { "," } else { "" });
    if has_hier {
        println!("  \"hierarchy_breakdown\": {{");
        for (idx, e) in report.hierarchy_breakdown.iter().enumerate() {
            let comma = if idx + 1 < report.hierarchy_breakdown.len() {
                ","
            } else {
                ""
            };
            let samples_json: Vec<String> = e.samples.iter().map(|s| format!("\"{s}\"")).collect();
            println!("    \"{}\": {{\"count\": {}, \"percentage\": {:.4}, \"total_percentage\": {:.4}, \"samples\": [{}]}}{comma}", e.label, e.count, e.percentage, e.total_percentage, samples_json.join(", "));
        }
        println!("  }}{}", if has_quot { "," } else { "" });
    }
    if let Some(ref q) = report.quotient {
        let (d0_r, gf_r) = (
            quotient_ratio(q.d0_total, q.d0_unique_matrices),
            quotient_ratio(q.guard_flow_total, q.guard_flow_unique_classes),
        );
        println!("  \"quotient\": {{\n    \"d0_total\": {},\n    \"d0_unique_matrices\": {},\n    \"d0_compression_ratio\": {:.4},\n    \"d0_top_classes\": [", q.d0_total, q.d0_unique_matrices, d0_r);
        print_quotient_classes_json("      ", &q.d0_top_classes);
        println!("    ],\n    \"guard_flow_total\": {},\n    \"guard_flow_unique_classes\": {},\n    \"guard_flow_compression_ratio\": {:.4},\n    \"guard_flow_top_classes\": [", q.guard_flow_total, q.guard_flow_unique_classes, gf_r);
        print_quotient_classes_json("      ", &q.guard_flow_top_classes);
        println!("    ]\n  }}");
    }
    println!("}}");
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
    let mut s = input
        .trim()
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
    if !s
        .strip_prefix(']')
        .ok_or("expected closing ']'")?
        .trim()
        .is_empty()
    {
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
    println!("{{\n  \"pid\": \"{}\",\n  \"width\": {},\n  \"auxiliaries\": {},\n  \"indexmap\": [{}],\n  \"ops\": [{}]{}",
        syn.pid.to_decimal_string(), syn.width, syn.auxiliaries, idx.join(", "), format_ops_json(&syn.ops),
        if extras.is_empty() { "" } else { "," });
    if !extras.is_empty() {
        println!("{}", extras.join(",\n"));
    }
    println!("}}");
}

fn print_synth_text(
    syn: &MatrixSynthesis,
    limits: &Limits,
) -> Result<(), Box<dyn std::error::Error>> {
    println!(
        "pid: {}\nwidth: {} (auxiliaries: {})\nindexmap: {:?}\nops: {}",
        syn.pid.to_decimal_string(),
        syn.width,
        syn.auxiliaries,
        syn.indexmap,
        syn.ops.len()
    );
    print!("{}", format_nodes(&decode(&syn.pid, limits, None)?, 0));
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
    let escaped = formatted.replace('\\', "\\\\").replace('"', "\\\"");
    println!("{{\n  \"width\": {width},\n  \"hash_hex\": \"{hash_hex}\",\n  \"node_count\": {node_count},\n  \"root\": {root},");
    if let Some(s) = syn {
        let idx: Vec<String> = s.indexmap.iter().map(u32::to_string).collect();
        println!("  \"formatted\": \"{escaped}\",\n  \"synthesis\": {{\n    \"pid\": \"{}\",\n    \"width\": {},\n    \"auxiliaries\": {},\n    \"indexmap\": [{}],\n    \"ops\": [{}]\n  }}",
            s.pid.to_decimal_string(), s.width, s.auxiliaries, idx.join(", "), format_ops_json(&s.ops));
    } else {
        println!("  \"formatted\": \"{escaped}\"");
    }
    println!("}}");
}
