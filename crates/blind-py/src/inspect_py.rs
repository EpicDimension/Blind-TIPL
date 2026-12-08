use blind_core::ProgramCertificate;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyAny, PyDict, PyList};
use serde_json::Value;

pub(crate) fn extract_quotient_budget(val: Option<&Bound<'_, PyAny>>) -> PyResult<Option<usize>> {
    match val.filter(|v| !v.is_none()) {
        None => Ok(None),
        Some(v) => {
            if v.is_instance_of::<pyo3::types::PyBool>() {
                return Err(pyo3::exceptions::PyTypeError::new_err(
                    "quotient_budget must be an integer",
                ));
            }
            let n: i64 = v.extract()?;
            if n < 0 {
                return Err(PyValueError::new_err("quotient_budget must be >= 0"));
            }
            Ok(Some(n as usize))
        }
    }
}

fn json_to_py(py: Python<'_>, v: &Value) -> PyResult<Py<PyAny>> {
    Ok(match v {
        Value::Null => py.None(),
        Value::Bool(b) => (*b).into_pyobject(py)?.to_owned().into_any().unbind(),
        Value::Number(n) => {
            if let Some(u) = n.as_u64() {
                u.into_pyobject(py)?.into_any().unbind()
            } else if let Some(i) = n.as_i64() {
                i.into_pyobject(py)?.into_any().unbind()
            } else {
                n.as_f64()
                    .unwrap_or(0.0)
                    .into_pyobject(py)?
                    .into_any()
                    .unbind()
            }
        }
        Value::String(s) => s.as_str().into_pyobject(py)?.into_any().unbind(),
        Value::Array(arr) => {
            let list = PyList::empty(py);
            for item in arr {
                list.append(json_to_py(py, item)?)?;
            }
            list.into_any().unbind()
        }
        Value::Object(map) => {
            let dict = PyDict::new(py);
            for (k, val) in map {
                dict.set_item(k, json_to_py(py, val)?)?;
            }
            dict.into_any().unbind()
        }
    })
}

pub(crate) fn cert_to_py_dict(py: Python<'_>, cert: &ProgramCertificate) -> PyResult<Py<PyDict>> {
    let val = serde_json::to_value(cert)
        .map_err(|e| PyRuntimeError::new_err(format!("serialize error: {e}")))?;
    let obj = json_to_py(py, &val)?;
    Ok(obj.downcast_bound::<PyDict>(py)?.clone().unbind())
}

pub(crate) fn value_to_py(py: Python<'_>, val: &Value) -> PyResult<Py<PyAny>> {
    json_to_py(py, val)
}

#[pyfunction]
#[pyo3(signature = (pid, initial, stop_variable, *, limits=None, lean4=false))]
pub(crate) fn prove_never(
    py: Python<'_>,
    pid: &Bound<'_, PyAny>,
    initial: &Bound<'_, PyAny>,
    stop_variable: usize,
    limits: Option<&Bound<'_, PyAny>>,
    lean4: bool,
) -> PyResult<Py<PyAny>> {
    let pid_nat = crate::py_to_nat(pid, true, "pid must be >= 1")?;
    if pid_nat.is_zero() {
        return Err(PyValueError::new_err("pid must be >= 1"));
    }
    let lim = crate::extract_limits_arg(limits, "limits must be Limits or None")?;
    let mut init = Vec::new();
    for item in initial.try_iter()? {
        init.push(crate::py_to_nat(
            &item?,
            true,
            "initial values must be >= 0",
        )?);
    }
    let nodes = blind_codec::decode(&pid_nat, &lim, None).map_err(crate::codec_err_to_py)?;
    let ir = blind_ir::lower_tree(&nodes).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let Some(ops) = ir.flat_ops() else {
        return Err(PyValueError::new_err(
            "prove_never requires a flat L0/D0 program",
        ));
    };
    if init.len() > ir.width {
        return Err(PyValueError::new_err(
            "initial length exceeds program width",
        ));
    }
    init.resize(ir.width, blind_bigint::Nat::ZERO);
    let Some(cert) =
        blind_core::prove_never_certificate(ops, ir.width, &init, stop_variable, Some(&pid_nat))
    else {
        return Ok(py.None());
    };
    let lean_src = lean4.then(|| blind_core::export_lean4_theorem(ops, ir.width, &init, &cert));
    let out = serde_json::json!({ "certificate": cert, "lean4": lean_src });
    json_to_py(py, &out)
}

#[pyfunction]
#[pyo3(signature = (sequence, *, max_order=5, max_ops=None))]
pub(crate) fn synthesize_sequence(
    py: Python<'_>,
    sequence: &Bound<'_, PyAny>,
    max_order: usize,
    max_ops: Option<usize>,
) -> PyResult<Py<PyAny>> {
    let mut seq = Vec::new();
    for item in sequence.try_iter()? {
        seq.push(crate::py_to_nat(
            &item?,
            true,
            "sequence terms must be >= 0",
        )?);
    }
    let res = py.allow_threads(|| {
        blind_core::l0::synthesize_program_for_sequence(&seq, max_order, max_ops)
    });
    match res {
        Some(prog) => value_to_py(py, &serde_json::json!(prog)),
        None => Ok(py.None()),
    }
}

#[pyfunction]
#[pyo3(signature = (pid, *, stop_variable=None, limits=None))]
pub(crate) fn cone_densities(
    py: Python<'_>,
    pid: &Bound<'_, PyAny>,
    stop_variable: Option<usize>,
    limits: Option<&Bound<'_, PyAny>>,
) -> PyResult<Py<PyAny>> {
    let pid_nat = crate::py_to_nat(pid, true, "pid must be >= 1")?;
    if pid_nat.is_zero() {
        return Err(PyValueError::new_err("pid must be >= 1"));
    }
    let lim = crate::extract_limits_arg(limits, "limits must be Limits or None")?;
    let nodes = blind_codec::decode(&pid_nat, &lim, None).map_err(crate::codec_err_to_py)?;
    let ir = blind_ir::lower_tree(&nodes).map_err(|e| PyValueError::new_err(e.to_string()))?;
    let Some(ops) = ir.flat_ops() else {
        return Ok(py.None());
    };
    let res =
        py.allow_threads(|| blind_core::l0::compute_cone_densities(ops, ir.width, stop_variable));
    match res {
        Some(rep) => value_to_py(py, &serde_json::json!(rep)),
        None => Ok(py.None()),
    }
}

#[pyfunction]
#[pyo3(signature = (start, count, *, threads=None, collect_frontier=false))]
pub(crate) fn simd_census_l0(
    py: Python<'_>,
    start: u64,
    count: u64,
    threads: Option<usize>,
    collect_frontier: bool,
) -> PyResult<Py<PyAny>> {
    let summary = py.allow_threads(|| {
        blind_core::l0::run_l0_simd_census(start, count, threads, collect_frontier)
    });
    value_to_py(py, &serde_json::json!(summary))
}
