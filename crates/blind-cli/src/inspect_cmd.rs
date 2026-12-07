use blind_bigint::Nat;
use blind_codec::Limits;
use blind_core::{Pool, ProgramCertificate};
use clap::Args;

#[derive(Args)]
pub(crate) struct InspectArgs {
    /// Decimal Program ID to inspect
    pid: String,
    /// Restrict sublanguage to flat L0 (max_depth = 0)
    #[arg(long)]
    l0: bool,
    /// Restrict sublanguage to flat D0 (max_depth = 0, max_deltas = 0)
    #[arg(long)]
    d0: bool,
    #[arg(long)]
    depth: Option<u64>,
    #[arg(long)]
    deltas: Option<u64>,
    #[arg(long)]
    vars: Option<u64>,
    #[arg(long)]
    children: Option<u64>,
    /// Maximum guard-relevant variables for LeafMatrix ROBDD quotient hashing (default 8)
    #[arg(long)]
    quotient_budget: Option<usize>,
    /// Emit machine-readable JSON certificate
    #[arg(long)]
    json: bool,
}

pub(crate) fn run_inspect(a: InspectArgs) -> Result<(), Box<dyn std::error::Error>> {
    let lim = Limits {
        max_depth: a.depth.or_else(|| (a.l0 || a.d0).then_some(0)),
        max_deltas: a.deltas.or_else(|| a.d0.then_some(0)),
        max_variables: a.vars,
        max_children: a.children,
    };
    lim.validate()?;
    let pid = Nat::from_decimal_str(&a.pid)?;
    let mut pool = Pool::default();
    let cert = pool.inspect(&pid, &lim, a.quotient_budget)?;
    if a.json {
        println!("{}", serde_json::to_string_pretty(&cert)?);
    } else {
        print_certificate_human(&cert);
    }
    Ok(())
}

fn print_certificate_human(c: &ProgramCertificate) {
    println!(
        "PID {} (canonical={}, sublanguage={:?})",
        c.canonical_pid, c.is_canonical, c.minimal_sublanguage
    );
    println!(
        "  width={} depth={} ops={} ir_hash={} quotient_hash={}",
        c.width, c.depth, c.op_count, c.ir_hash, c.quotient_hash
    );
    if let Some(ref mp) = c.min_known_pid {
        println!("  min_known_pid={mp}");
    }
    println!("  solver_recipe: {}", c.solver_recipe.join(" -> "));
    println!(
        "  mortality: immortal={:?} mortal={:?} conditional={:?}",
        c.immortal_never_vars, c.finite_mortal_vars, c.conditional_stop_vars
    );
    if !c.var_roles.is_empty() {
        println!("  var_roles:");
        for vr in &c.var_roles {
            println!(
                "    v{}: {:?} (r={} w={} c={} g={} d={} hdr={})",
                vr.var,
                vr.role,
                u8::from(vr.reads),
                u8::from(vr.writes),
                u8::from(vr.consumes),
                u8::from(vr.in_guard),
                u8::from(vr.in_delta),
                u8::from(vr.in_call_header),
            );
        }
    }
    if !c.components.is_empty() {
        println!("  components ({} SCCs):", c.components.len());
        for comp in &c.components {
            println!(
                "    scc{}: vars={:?} up={:?} down={:?} engine={} sub={:?} growth={:?} guards={:?}",
                comp.scc_id,
                comp.vars,
                comp.upstream_sccs,
                comp.downstream_sccs,
                comp.engine_class,
                comp.sub_class,
                comp.growth_law,
                comp.essential_guards,
            );
        }
    }
}
