//! Wave 47 MCP tools (`blind_verify_qdq_int8`, `blind_decide_skolem`).

use blind_core::d0::qdq_int8::{
    export_qdq_smt2, verify_qdq_int8, QdqLayer, QdqLinearClause, QdqNetwork, QdqUnsafeProperty,
    QdqVerdict, INT8_CLAMP_MAX, INT8_CLAMP_MIN,
};
use blind_core::l0::skolem_signed::{
    decide_skolem_lrs, verify_skolem_verdict, SkolemProofKind, SkolemVerdict,
};
use serde_json::{json, Value};

pub(crate) fn v170_tools_schema() -> Vec<Value> {
    vec![
        json!({
            "name": "blind_verify_qdq_int8",
            "description": "Zero-float exact verification of signed INT8 QDQ multi-layer neural networks (IBP + symbolic linear relaxation + FBBT + branch-and-bound) with optional pure QF_LIA SMT-LIB2 export.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "input_bounds": {
                        "type": "array",
                        "items": {
                            "type": "array",
                            "items": { "type": "integer" },
                            "minItems": 2,
                            "maxItems": 2
                        }
                    },
                    "layers": { "type": "array", "items": { "type": "object" } },
                    "network": { "type": "object", "description": "Optional nested {input_bounds, layers} object" },
                    "unsafe_property": { "type": "object", "description": "{clauses: [{coeffs, rhs}]}" },
                    "clauses": { "type": "array", "items": { "type": "object" } },
                    "spec": { "type": "object", "description": "Optional nested full QDQ specification object" },
                    "max_splits": { "type": "integer", "minimum": 1, "default": 256 },
                    "smt2": { "type": "boolean", "default": false }
                }
            }
        }),
        json!({
            "name": "blind_decide_skolem",
            "description": "Certified zero-float Skolem & Positivity decision procedure for signed integer Linear Recurrence Sequences (orders 1..=12) with independent micro-verification and optional pure-LIA SMT-LIB2 certificate.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "coeffs": { "type": "array", "items": { "type": "integer" }, "minItems": 1, "maxItems": 12 },
                    "init": { "type": "array", "items": { "type": "integer" }, "minItems": 1, "maxItems": 12 },
                    "horizon": { "type": "integer", "minimum": 0 },
                    "smt2": { "type": "boolean", "default": false }
                },
                "required": ["coeffs", "init"]
            }
        }),
    ]
}

fn parse_i64_slice_val(v: &Value, ctx: &str) -> Result<Vec<i64>, String> {
    let arr = v
        .as_array()
        .ok_or_else(|| format!("{ctx} must be an array of integers"))?;
    arr.iter()
        .enumerate()
        .map(|(i, x)| {
            x.as_i64()
                .ok_or_else(|| format!("{ctx}[{i}] must be a signed 64-bit integer"))
        })
        .collect()
}

fn parse_qdq_layer_val(v: &Value, idx: usize) -> Result<QdqLayer, String> {
    let w_arr = v
        .get("weights")
        .and_then(Value::as_array)
        .ok_or_else(|| format!("layers[{idx}].weights must be a 2D integer array"))?;
    let mut weights = Vec::with_capacity(w_arr.len());
    for (r, row) in w_arr.iter().enumerate() {
        weights.push(parse_i64_slice_val(row, &format!("layers[{idx}].weights[{r}]"))?);
    }
    let bias = parse_i64_slice_val(
        v.get("bias")
            .ok_or_else(|| format!("layers[{idx}] missing 'bias'"))?,
        &format!("layers[{idx}].bias"),
    )?;
    let shift = v.get("shift").and_then(Value::as_u64).unwrap_or(0);
    if shift > u64::from(u32::MAX) {
        return Err(format!("layers[{idx}].shift exceeds u32"));
    }
    let round_half_up = v
        .get("round_half_up")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let apply_relu = v
        .get("apply_relu")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let clamp_min = v
        .get("clamp_min")
        .and_then(Value::as_i64)
        .unwrap_or(INT8_CLAMP_MIN);
    let clamp_max = v
        .get("clamp_max")
        .and_then(Value::as_i64)
        .unwrap_or(INT8_CLAMP_MAX);
    Ok(QdqLayer::new(
        weights,
        bias,
        shift as u32,
        round_half_up,
        apply_relu,
        clamp_min,
        clamp_max,
    ))
}

pub(crate) fn handle_verify_qdq_int8(args: &Value) -> Result<Value, String> {
    let emit_smt2 = args.get("smt2").and_then(Value::as_bool).unwrap_or(false);
    let max_splits = args
        .get("max_splits")
        .and_then(Value::as_u64)
        .unwrap_or(256) as usize;
    if max_splits == 0 {
        return Err("max_splits must be >= 1".to_string());
    }
    let spec_val = args.get("spec").unwrap_or(args);
    let net_src = spec_val.get("network").unwrap_or(spec_val);
    let bounds_arr = net_src
        .get("input_bounds")
        .and_then(Value::as_array)
        .ok_or_else(|| "missing required array field 'input_bounds'".to_string())?;
    let mut input_bounds = Vec::with_capacity(bounds_arr.len());
    for (i, pair) in bounds_arr.iter().enumerate() {
        let p = pair
            .as_array()
            .filter(|a| a.len() == 2)
            .ok_or_else(|| format!("input_bounds[{i}] must be [lo, hi]"))?;
        let lo = p[0]
            .as_i64()
            .ok_or_else(|| format!("input_bounds[{i}][0] must be i64"))?;
        let hi = p[1]
            .as_i64()
            .ok_or_else(|| format!("input_bounds[{i}][1] must be i64"))?;
        input_bounds.push((lo, hi));
    }
    let layers_arr = net_src
        .get("layers")
        .and_then(Value::as_array)
        .ok_or_else(|| "missing required array field 'layers'".to_string())?;
    let mut layers = Vec::with_capacity(layers_arr.len());
    for (idx, lv) in layers_arr.iter().enumerate() {
        layers.push(parse_qdq_layer_val(lv, idx)?);
    }
    let net = QdqNetwork {
        input_bounds,
        layers,
    };
    net.validate()?;
    let clauses_arr = spec_val
        .get("unsafe_property")
        .and_then(|p| p.get("clauses"))
        .or_else(|| spec_val.get("clauses"))
        .and_then(Value::as_array)
        .ok_or_else(|| "missing required field 'unsafe_property.clauses' or 'clauses'".to_string())?;
    let mut clauses = Vec::with_capacity(clauses_arr.len());
    for (idx, cv) in clauses_arr.iter().enumerate() {
        let coeffs = parse_i64_slice_val(
            cv.get("coeffs")
                .ok_or_else(|| format!("clauses[{idx}] missing 'coeffs'"))?,
            &format!("clauses[{idx}].coeffs"),
        )?;
        let rhs = cv
            .get("rhs")
            .and_then(Value::as_i64)
            .ok_or_else(|| format!("clauses[{idx}].rhs must be i64"))?;
        clauses.push(QdqLinearClause { coeffs, rhs });
    }
    let unsafe_prop = QdqUnsafeProperty { clauses };
    if unsafe_prop.clauses.is_empty() {
        return Err("unsafe_property must contain at least one clause".to_string());
    }
    let out_dim = net.output_dim();
    for (idx, c) in unsafe_prop.clauses.iter().enumerate() {
        if c.coeffs.len() != out_dim {
            return Err(format!(
                "clause {idx} coeffs len {} != network output_dim {out_dim}",
                c.coeffs.len()
            ));
        }
    }

    let verdict = verify_qdq_int8(&net, &unsafe_prop, max_splits);
    Ok(match verdict {
        QdqVerdict::Safe {
            visited_regions,
            proved_by_intervals,
            smt2,
        } => json!({
            "verdict": "Safe",
            "visited_regions": visited_regions,
            "proved_by_intervals": proved_by_intervals,
            "counterexample": Value::Null,
            "smt2": if emit_smt2 { smt2.or_else(|| Some(export_qdq_smt2(&net, &unsafe_prop))) } else { None },
        }),
        QdqVerdict::Counterexample { input, output } => json!({
            "verdict": "Counterexample",
            "visited_regions": 1usize,
            "proved_by_intervals": false,
            "counterexample": { "input": input, "output": output },
            "smt2": if emit_smt2 { Some(export_qdq_smt2(&net, &unsafe_prop)) } else { None },
        }),
        QdqVerdict::Unknown { visited_regions } => json!({
            "verdict": "Unknown",
            "visited_regions": visited_regions,
            "proved_by_intervals": false,
            "counterexample": Value::Null,
            "smt2": if emit_smt2 { Some(export_qdq_smt2(&net, &unsafe_prop)) } else { None },
        }),
    })
}

fn parse_i64_array(args: &Value, key: &str) -> Result<Vec<i64>, String> {
    let arr = args
        .get(key)
        .and_then(Value::as_array)
        .ok_or_else(|| format!("missing required integer array field '{key}'"))?;
    arr.iter()
        .enumerate()
        .map(|(i, v)| {
            v.as_i64()
                .ok_or_else(|| format!("{key}[{i}] must be a signed 64-bit integer"))
        })
        .collect()
}

pub(crate) fn handle_decide_skolem(args: &Value) -> Result<Value, String> {
    let coeffs = parse_i64_array(args, "coeffs")?;
    let init = parse_i64_array(args, "init")?;
    let k = coeffs.len();
    if k == 0 || k > 12 || init.len() != k {
        return Err(format!(
            "invalid LRS dimensions: order={k}, init_len={} (expected 1..=12 and equal lengths)",
            init.len()
        ));
    }
    let horizon = match args.get("horizon") {
        None | Some(Value::Null) => None,
        Some(v) => Some(
            v.as_u64()
                .ok_or_else(|| "horizon must be a nonnegative integer".to_string())?
                as usize,
        ),
    };
    let emit_smt2 = args.get("smt2").and_then(Value::as_bool).unwrap_or(false);
    let report = decide_skolem_lrs(&coeffs, &init, horizon);
    let verified = verify_skolem_verdict(&coeffs, &init, &report).is_ok();
    let smt2_out = if emit_smt2 {
        report.smt2_certificate.clone()
    } else {
        None
    };
    Ok(match report.verdict {
        SkolemVerdict::ZeroFound { index } => json!({
            "order": report.order,
            "verdict": "ZeroFound",
            "zero_index": index,
            "proof_kind": Value::Null,
            "proof_meta": Value::Null,
            "cutoff_n": Value::Null,
            "checked_horizon": Value::Null,
            "details": Value::Null,
            "verified": verified,
            "smt2": smt2_out,
        }),
        SkolemVerdict::NeverZero {
            method,
            cutoff_n,
            details,
        } => {
            let (kind, meta) = match method {
                SkolemProofKind::PositiveSemigroup => ("PositiveSemigroup", json!({})),
                SkolemProofKind::CyclotomicPeriodic { period } => {
                    ("CyclotomicPeriodic", json!({ "period": period }))
                }
                SkolemProofKind::CyclotomicQuasiPoly { period, degree } => (
                    "CyclotomicQuasiPoly",
                    json!({ "period": period, "degree": degree }),
                ),
                SkolemProofKind::RealDominantRoot {
                    bound_n,
                    root_interval_lo,
                    root_interval_hi,
                } => (
                    "RealDominantRoot",
                    json!({
                        "bound_n": bound_n,
                        "root_interval_lo": root_interval_lo,
                        "root_interval_hi": root_interval_hi,
                    }),
                ),
                SkolemProofKind::ModularNonZero { modulus, period } => (
                    "ModularNonZero",
                    json!({ "modulus": modulus, "period": period }),
                ),
                SkolemProofKind::ComplexConjugateDominant { bound_n } => {
                    ("ComplexConjugateDominant", json!({ "bound_n": bound_n }))
                }
            };
            json!({
                "order": report.order,
                "verdict": "NeverZero",
                "zero_index": Value::Null,
                "proof_kind": kind,
                "proof_meta": meta,
                "cutoff_n": cutoff_n,
                "checked_horizon": Value::Null,
                "details": details,
                "verified": verified,
                "smt2": smt2_out,
            })
        }
        SkolemVerdict::UndecidedUpTo {
            checked_horizon,
            reason,
        } => json!({
            "order": report.order,
            "verdict": "UndecidedUpTo",
            "zero_index": Value::Null,
            "proof_kind": Value::Null,
            "proof_meta": Value::Null,
            "cutoff_n": Value::Null,
            "checked_horizon": checked_horizon,
            "details": reason,
            "verified": verified,
            "smt2": smt2_out,
        }),
    })
}
