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
