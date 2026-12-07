use blind_bigint::Nat;
use blind_codec::Limits;
use core::ffi::c_char;
use serde::Serialize;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::Arc;

use crate::{err_json, parse_limits, read_cstr, to_c_string, BlindPool};

#[derive(Serialize)]
struct InspectResp<'a> {
    ok: bool,
    certificate: &'a blind_core::ProgramCertificate,
}

/// Inspect a PID structurally (simulation-free) via a live `BlindPool` handle.
/// `quotient_budget < 0` uses the default guard-relevant ROBDD variable cap (8).
///
/// # Safety
/// `pool_ptr` must be a valid `BlindPool` pointer from `blind_pool_new`.
/// `pid_dec` and optional `limits_json` must be valid NUL-terminated UTF-8 C strings.
#[no_mangle]
pub unsafe extern "C" fn blind_pool_inspect_json(
    pool_ptr: *mut BlindPool,
    pid_dec: *const c_char,
    limits_json: *const c_char,
    quotient_budget: i64,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        if pool_ptr.is_null() {
            return err_json("null pool pointer");
        }
        let pid_str = match read_cstr(pid_dec) {
            Ok(s) => s,
            Err(e) => return err_json(&e),
        };
        let pid = match Nat::from_decimal_str(pid_str) {
            Ok(n) if !n.is_zero() => n,
            Ok(_) => return err_json("pid must be >= 1"),
            Err(e) => return err_json(format!("invalid pid: {e}")),
        };
        let limits: Limits = match parse_limits(limits_json) {
            Ok(l) => l,
            Err(e) => return err_json(&e),
        };
        let qb = (quotient_budget >= 0).then_some(quotient_budget as usize);
        let bp = &mut *pool_ptr;
        match bp.pool.inspect(&pid, &limits, qb) {
            Ok(cert) => {
                let resp = InspectResp {
                    ok: true,
                    certificate: &cert,
                };
                match serde_json::to_string(&resp) {
                    Ok(s) => to_c_string(s),
                    Err(e) => err_json(format!("serialize error: {e}")),
                }
            }
            Err(e) => err_json(e),
        }
    }))
    .unwrap_or_else(|_| err_json("internal panic in blind_pool_inspect_json"))
}

/// Inspect an already-analyzed `program_id` structurally via a live `BlindPool` handle.
///
/// # Safety
/// `pool_ptr` must be a valid `BlindPool` pointer from `blind_pool_new`.
#[no_mangle]
pub unsafe extern "C" fn blind_pool_inspect_program_json(
    pool_ptr: *mut BlindPool,
    program_id: u64,
    quotient_budget: i64,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        if pool_ptr.is_null() {
            return err_json("null pool pointer");
        }
        let bp = &mut *pool_ptr;
        let Some(ir) = bp.programs.get(program_id as usize).map(Arc::clone) else {
            return err_json("unknown program_id");
        };
        let qb = (quotient_budget >= 0).then_some(quotient_budget as usize);
        match bp.pool.inspect_ir(&ir, None, qb) {
            Ok(cert) => {
                let resp = InspectResp {
                    ok: true,
                    certificate: &cert,
                };
                match serde_json::to_string(&resp) {
                    Ok(s) => to_c_string(s),
                    Err(e) => err_json(format!("serialize error: {e}")),
                }
            }
            Err(e) => err_json(e),
        }
    }))
    .unwrap_or_else(|_| err_json("internal panic in blind_pool_inspect_program_json"))
}
