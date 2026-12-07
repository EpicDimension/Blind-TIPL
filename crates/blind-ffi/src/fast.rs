use blind_bigint::Nat;
use blind_codec::Limits;
use blind_core::{EvalError, EvalResult, StopResult};
use blind_store::{DiskStore, SyncMode};
use core::ffi::{c_char, c_int};
use serde::Deserialize;
use smallvec::SmallVec;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::PathBuf;

use crate::{err_json, read_cstr, to_c_string, BlindPool};

const ERR_KIND_BUDGET: u8 = 1;
const ERR_KIND_CODEC: u8 = 2;
const ERR_KIND_INVALID_INPUT: u8 = 3;
const ERR_KIND_BAD_ARGS: u8 = 4;
const ERR_KIND_PANIC: u8 = 255;

const STOP_STATUS_FOUND: i32 = 0;
const STOP_STATUS_UP_TO: i32 = 1;
const STOP_STATUS_NEVER: i32 = 2;
const STOP_STATUS_OVERFLOW: i32 = 3;
const STOP_STATUS_ERROR: i32 = -1;

#[inline]
fn push_nat(buf: &mut Vec<u8>, n: &Nat) {
    match n {
        Nat::Small(0) => buf.extend_from_slice(&0u32.to_le_bytes()),
        Nat::Small(v) => {
            let bytes = v.to_le_bytes();
            let len = 8 - (v.leading_zeros() as usize / 8);
            buf.extend_from_slice(&(len as u32).to_le_bytes());
            buf.extend_from_slice(&bytes[..len]);
        }
        Nat::Big(_) => {
            let bytes = n.to_le_bytes();
            buf.extend_from_slice(&(bytes.len() as u32).to_le_bytes());
            buf.extend_from_slice(&bytes);
        }
    }
}

#[inline]
fn read_u32(data: &[u8], pos: &mut usize) -> Result<u32, String> {
    if *pos + 4 > data.len() {
        return Err("truncated binary request (u32)".into());
    }
    let val = u32::from_le_bytes([data[*pos], data[*pos + 1], data[*pos + 2], data[*pos + 3]]);
    *pos += 4;
    Ok(val)
}

#[inline]
fn read_nat(data: &[u8], pos: &mut usize) -> Result<Nat, String> {
    let len = read_u32(data, pos)? as usize;
    if *pos + len > data.len() {
        return Err("truncated binary request (nat)".into());
    }
    let nat = Nat::from_le_bytes(&data[*pos..*pos + len]);
    *pos += len;
    Ok(nat)
}

#[inline]
unsafe fn into_raw_bytes(buf: Vec<u8>, out_len: *mut usize) -> *mut u8 {
    let boxed: Box<[u8]> = buf.into_boxed_slice();
    *out_len = boxed.len();
    Box::into_raw(boxed) as *mut u8
}

#[inline]
unsafe fn error_frame(kind: u8, msg: &str, out_len: *mut usize) -> *mut u8 {
    let msg_bytes = msg.as_bytes();
    let mut buf = Vec::with_capacity(7 + msg_bytes.len());
    buf.push(0); // ok = 0
    buf.push(kind);
    buf.push(0); // reserved
    buf.extend_from_slice(&(msg_bytes.len() as u32).to_le_bytes());
    buf.extend_from_slice(msg_bytes);
    into_raw_bytes(buf, out_len)
}

#[inline]
fn eval_error_kind(err: &EvalError) -> u8 {
    match err {
        EvalError::Budget(_) => ERR_KIND_BUDGET,
        EvalError::Codec(_) => ERR_KIND_CODEC,
        EvalError::InvalidInput(_) => ERR_KIND_INVALID_INPUT,
    }
}

fn encode_eval_result(res: &EvalResult) -> Vec<u8> {
    let mut buf = Vec::with_capacity(16 + res.values.len() * 12);
    buf.push(1); // ok = 1
    let (fz_kind, fz_val) = match &res.first_zero {
        StopResult::Found(t) => (0u8, Some(t)),
        StopResult::UpTo(t) => (1u8, Some(t)),
        StopResult::Never => (2u8, None),
    };
    buf.push(fz_kind);
    buf.push(u8::from(res.terminated));
    push_nat(&mut buf, &res.steps);
    match fz_val {
        Some(t) => push_nat(&mut buf, t),
        None => buf.extend_from_slice(&0u32.to_le_bytes()),
    }
    buf.extend_from_slice(&(res.values.len() as u32).to_le_bytes());
    for v in &res.values {
        push_nat(&mut buf, v);
    }
    buf
}

fn decode_bin_request(req: &[u8]) -> Result<(SmallVec<[Nat; 16]>, Nat), String> {
    let mut pos = 0usize;
    let steps = read_nat(req, &mut pos)?;
    let width = read_u32(req, &mut pos)? as usize;
    let mut initial = SmallVec::with_capacity(width.min(64));
    for _ in 0..width {
        initial.push(read_nat(req, &mut pos)?);
    }
    if pos != req.len() {
        return Err("trailing bytes in binary evaluation request".into());
    }
    Ok((initial, steps))
}

/// Free a byte buffer previously returned by `blind_pool_evaluate_bin`.
///
/// # Safety
/// `ptr` must be either null or a pointer returned by `blind_pool_evaluate_bin` with matching `len`
/// and not yet freed.
#[no_mangle]
pub unsafe extern "C" fn blind_free_bytes(ptr: *mut u8, len: usize) {
    if !ptr.is_null() {
        let slice = core::ptr::slice_from_raw_parts_mut(ptr, len);
        let _ = Box::from_raw(slice);
    }
}

/// Single-pass binary buffer evaluation FFI supporting arbitrary-precision inputs, steps, and outputs.
///
/// Request wire layout (all integers little-endian):
/// `[steps_len:u32, steps_le..., width:u32, (val_len:u32, val_le...)...]`
///
/// Response wire layout:
/// - Success: `[ok=1:u8, fz_kind:u8, terminated:u8, steps_len:u32, steps_le..., fz_len:u32, fz_le..., width:u32, (val_len:u32, val_le...)...]`
/// - Error: `[ok=0:u8, err_kind:u8, 0:u8, msg_len:u32, msg_utf8...]`
///
/// Caller must free the returned non-null buffer using `blind_free_bytes(ptr, *out_len)`.
///
/// # Safety
/// `pool_ptr` must be a valid `BlindPool` pointer, `req_ptr` must be valid for `req_len` bytes,
/// and `out_len` must be a valid writable pointer.
#[no_mangle]
pub unsafe extern "C" fn blind_pool_evaluate_bin(
    pool_ptr: *mut BlindPool,
    program_id: u64,
    req_ptr: *const u8,
    req_len: usize,
    stop_var: i64,
    out_len: *mut usize,
) -> *mut u8 {
    if out_len.is_null() {
        return core::ptr::null_mut();
    }
    *out_len = 0;
    catch_unwind(AssertUnwindSafe(|| {
        if pool_ptr.is_null() || (req_len > 0 && req_ptr.is_null()) {
            return error_frame(ERR_KIND_BAD_ARGS, "null pool or request pointer", out_len);
        }
        let bp = &mut *pool_ptr;
        let Some(ir) = bp.programs.get(program_id as usize).cloned() else {
            return error_frame(ERR_KIND_BAD_ARGS, "unknown program_id", out_len);
        };
        let req = if req_len == 0 {
            &[]
        } else {
            core::slice::from_raw_parts(req_ptr, req_len)
        };
        let (initial, steps) = match decode_bin_request(req) {
            Ok(parsed) => parsed,
            Err(msg) => return error_frame(ERR_KIND_BAD_ARGS, &msg, out_len),
        };
        let sv = if stop_var < -1 {
            return error_frame(ERR_KIND_INVALID_INPUT, "negative stop_variable", out_len);
        } else if stop_var == -1 {
            None
        } else {
            Some(stop_var as usize)
        };
        match bp.pool.evaluate(&ir, &initial, &steps, sv) {
            Ok(res) => into_raw_bytes(encode_eval_result(&res), out_len),
            Err(err) => error_frame(eval_error_kind(&err), &err.to_string(), out_len),
        }
    }))
    .unwrap_or_else(|_| error_frame(ERR_KIND_PANIC, "panic in blind_pool_evaluate_bin", out_len))
}

/// Evaluate a batch of `count` `u64` queries against a single analyzed program to amortize
/// `ctypes` boundary crossings.
///
/// Returns `0` if every item fits in `u64`, `1` if at least one item overflowed `u64`
/// (marked with `out_stop_status[i] == 3` while non-overflowing items are still populated),
/// or `-1` on invalid arguments / evaluation error.
///
/// # Safety
/// All non-null pointers must be valid for `count` items (`count * width` for `inputs` and `out_values`).
/// `stop_vars` may be null (meaning `None` for all items).
#[no_mangle]
pub unsafe extern "C" fn blind_pool_evaluate_batch_u64(
    pool_ptr: *mut BlindPool,
    program_id: u64,
    count: usize,
    inputs: *const u64,
    width: usize,
    steps: *const u64,
    stop_vars: *const i64,
    out_values: *mut u64,
    out_steps: *mut u64,
    out_stop_status: *mut i32,
    out_first_zero: *mut u64,
) -> i32 {
    catch_unwind(AssertUnwindSafe(|| {
        if count == 0 {
            return if pool_ptr.is_null() { -1 } else { 0 };
        }
        if pool_ptr.is_null()
            || (width > 0 && (inputs.is_null() || out_values.is_null()))
            || steps.is_null()
            || out_steps.is_null()
            || out_stop_status.is_null()
            || out_first_zero.is_null()
        {
            return -1;
        }
        let bp = &mut *pool_ptr;
        let Some(ir) = bp.programs.get(program_id as usize).cloned() else {
            return -1;
        };
        if ir.width != width {
            return -1;
        }

        let mut any_overflow = false;
        let mut initial: SmallVec<[Nat; 16]> = SmallVec::with_capacity(width);

        for i in 0..count {
            initial.clear();
            if width > 0 {
                let row = core::slice::from_raw_parts(inputs.add(i * width), width);
                initial.extend(row.iter().copied().map(Nat::from_u64));
            }
            let st = *steps.add(i);
            let sv = if stop_vars.is_null() {
                None
            } else {
                let raw = *stop_vars.add(i);
                if raw < -1 {
                    *out_stop_status.add(i) = STOP_STATUS_ERROR;
                    return -1;
                }
                (raw >= 0).then_some(raw as usize)
            };

            let Ok(res) = bp.pool.evaluate(&ir, &initial, &Nat::from_u64(st), sv) else {
                *out_stop_status.add(i) = STOP_STATUS_ERROR;
                return -1;
            };

            let mut item_overflow = res.steps.to_u64().is_none();
            if !item_overflow {
                for v in &res.values {
                    if v.to_u64().is_none() {
                        item_overflow = true;
                        break;
                    }
                }
            }
            let stop_pair = if item_overflow {
                None
            } else {
                match &res.first_zero {
                    StopResult::Found(t) => t.to_u64().map(|tu| (STOP_STATUS_FOUND, tu)),
                    StopResult::UpTo(t) => t.to_u64().map(|tu| (STOP_STATUS_UP_TO, tu)),
                    StopResult::Never => Some((STOP_STATUS_NEVER, 0)),
                }
            };

            let (Some(s_u64), Some((status_code, fz_u64))) = (res.steps.to_u64(), stop_pair) else {
                any_overflow = true;
                *out_steps.add(i) = 0;
                *out_stop_status.add(i) = STOP_STATUS_OVERFLOW;
                *out_first_zero.add(i) = 0;
                continue;
            };

            for (j, v) in res.values.iter().enumerate() {
                *out_values.add(i * width + j) = v.to_u64().unwrap_or(0);
            }
            *out_steps.add(i) = s_u64;
            *out_stop_status.add(i) = status_code;
            *out_first_zero.add(i) = fz_u64;
        }

        i32::from(any_overflow)
    }))
    .unwrap_or(-1)
}

#[derive(Deserialize, Default)]
struct LimitsJsonReq {
    max_depth: Option<u64>,
    max_deltas: Option<u64>,
    max_variables: Option<u64>,
    max_children: Option<u64>,
}

impl LimitsJsonReq {
    fn into_limits(self) -> Result<Limits, String> {
        let lim = Limits {
            max_depth: self.max_depth,
            max_deltas: self.max_deltas,
            max_variables: self.max_variables,
            max_children: self.max_children,
        };
        lim.validate().map_err(|e| e.to_string())?;
        Ok(lim)
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum PidAtomJson {
    U64(u64),
    Str(String),
}

impl PidAtomJson {
    fn into_nat(self) -> Result<Nat, String> {
        let nat = match self {
            Self::U64(v) => Nat::from_u64(v),
            Self::Str(s) => Nat::from_decimal_str(&s)?,
        };
        if nat.is_zero() {
            return Err("pid must be >= 1".into());
        }
        Ok(nat)
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum SelectReqJson {
    Obj {
        pid: PidAtomJson,
        #[serde(default)]
        limits: Option<LimitsJsonReq>,
    },
    Pair(PidAtomJson, Option<LimitsJsonReq>),
    Bare(PidAtomJson),
}

fn parse_select_requests(json_str: &str) -> Result<Vec<(Nat, Limits)>, String> {
    let items: Vec<SelectReqJson> =
        serde_json::from_str(json_str).map_err(|e| format!("invalid requests json: {e}"))?;
    let mut out = Vec::with_capacity(items.len());
    for item in items {
        let (pid_atom, lim_opt) = match item {
            SelectReqJson::Obj { pid, limits } => (pid, limits),
            SelectReqJson::Pair(pid, limits) => (pid, limits),
            SelectReqJson::Bare(pid) => (pid, None),
        };
        let pid = pid_atom.into_nat()?;
        let limits = match lim_opt {
            Some(l) => l.into_limits()?,
            None => Limits::default(),
        };
        out.push((pid, limits));
    }
    Ok(out)
}

/// Selectively hydrate ONLY the transitive closure of `pids_limits_json` from a SQLite WAL cache.
///
/// # Safety
/// `pool_ptr` must be a valid `BlindPool` pointer and `db_path` / `pids_limits_json` must be valid
/// null-terminated UTF-8 C strings.
#[no_mangle]
pub unsafe extern "C" fn blind_pool_load_selected_disk(
    pool_ptr: *mut BlindPool,
    db_path: *const c_char,
    pids_limits_json: *const c_char,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        if pool_ptr.is_null() {
            return err_json("null pool pointer");
        }
        let path = match read_cstr(db_path) {
            Ok(s) => s,
            Err(e) => return err_json(e),
        };
        let req_str = match read_cstr(pids_limits_json) {
            Ok(s) => s,
            Err(e) => return err_json(e),
        };
        let requests = match parse_select_requests(req_str) {
            Ok(r) => r,
            Err(e) => return err_json(e),
        };
        let bp = &mut *pool_ptr;
        match DiskStore::open(path).and_then(|st| st.load_selected(&mut bp.pool, &requests)) {
            Ok(st) => to_c_string(
                serde_json::json!({
                    "ok": true,
                    "loaded": st.total_loaded(),
                    "requested_pids": st.requested_pids,
                    "matched_pids": st.matched_pids,
                    "ir_loaded": st.ir_loaded,
                    "summary_loaded": st.summary_loaded,
                    "d0_links_loaded": st.d0_links_loaded,
                    "matrix_loaded": st.matrix_loaded,
                    "support_loaded": st.support_loaded,
                    "entries_loaded": st.entries_loaded,
                })
                .to_string(),
            ),
            Err(e) => err_json(e),
        }
    }))
    .unwrap_or_else(|_| err_json("panic in blind_pool_load_selected_disk"))
}

/// Incrementally persist dirty facts from `pool_ptr` to `db_path` with selectable `SyncMode`.
/// `full_sync != 0` uses `SyncMode::Full` (`PRAGMA synchronous = FULL`), `0` uses `SyncMode::Normal`.
///
/// # Safety
/// `pool_ptr` must be a valid `BlindPool` pointer and `db_path` must be a valid UTF-8 C string.
#[no_mangle]
pub unsafe extern "C" fn blind_pool_save_disk_ex(
    pool_ptr: *mut BlindPool,
    db_path: *const c_char,
    full_sync: i32,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        if pool_ptr.is_null() {
            return err_json("null pool pointer");
        }
        let path = match read_cstr(db_path) {
            Ok(s) => s,
            Err(e) => return err_json(e),
        };
        let sync_mode = if full_sync != 0 {
            SyncMode::Full
        } else {
            SyncMode::Normal
        };
        let bp = &mut *pool_ptr;
        let res = DiskStore::open_with_sync(path, sync_mode).and_then(|mut st| {
            let delta = st.save_pool_delta_stats(&mut bp.pool)?;
            let ds = st.stats()?;
            Ok((delta, ds))
        });
        match res {
            Ok((delta, ds)) => to_c_string(
                serde_json::json!({
                    "ok": true,
                    "written": delta.total_rows,
                    "d0_entry_rows": delta.d0_entry_rows,
                    "written_bytes": delta.written_bytes,
                    "disk_payload_bytes": ds.total_payload_bytes,
                    "sync_mode": if full_sync != 0 { "full" } else { "normal" },
                })
                .to_string(),
            ),
            Err(e) => err_json(e),
        }
    }))
    .unwrap_or_else(|_| err_json("panic in blind_pool_save_disk_ex"))
}

/// Attach a persistent SQLite WAL cache to `pool_ptr` with explicit `sync_mode` (`0 = Normal`, `1 = Full`),
/// hydrate cached entries into RAM, and keep the `DiskStore` connection open for zero-reopen delta flushes.
/// Returns `0` on success, `-1` on null/invalid pointers, invalid `sync_mode`, or panic, `-2` on invalid UTF-8 path,
/// and `-3` on SQLite store errors.
///
/// # Safety
/// `pool_ptr` must be a valid non-null `BlindPool` pointer, `path_utf8` must be a valid
/// null-terminated UTF-8 C string, and `out_loaded` must be a valid writable `u64` pointer.
#[no_mangle]
pub unsafe extern "C" fn blind_pool_attach_disk_ex(
    pool_ptr: *mut BlindPool,
    path_utf8: *const c_char,
    sync_mode: u32,
    out_loaded: *mut u64,
) -> c_int {
    catch_unwind(AssertUnwindSafe(|| {
        if pool_ptr.is_null() || path_utf8.is_null() || out_loaded.is_null() {
            return -1;
        }
        let mode = match sync_mode {
            0 => SyncMode::Normal,
            1 => SyncMode::Full,
            _ => return -1,
        };
        let Ok(path_str) = read_cstr(path_utf8) else {
            return -2;
        };
        let bp = &mut *pool_ptr;
        bp.attached_disk = None;
        let path_buf = PathBuf::from(path_str);
        let Ok(store) = DiskStore::open_with_sync(&path_buf, mode) else {
            return -3;
        };
        let Ok(loaded) = store.load_into_pool(&mut bp.pool) else {
            return -3;
        };
        *out_loaded = loaded as u64;
        bp.attached_disk = Some((path_buf, store));
        0
    }))
    .unwrap_or(-1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{
        blind_free_cstr, blind_pool_analyze, blind_pool_analyze_u64, blind_pool_free,
        blind_pool_new, BlindProgramMetaC,
    };
    use std::ffi::CString;

    fn encode_req(steps: &Nat, vals: &[Nat]) -> Vec<u8> {
        let mut req = Vec::new();
        push_nat(&mut req, steps);
        req.extend_from_slice(&(vals.len() as u32).to_le_bytes());
        for v in vals {
            push_nat(&mut req, v);
        }
        req
    }

    type DecodedResp = Result<(u8, bool, Nat, Option<Nat>, Vec<Nat>), (u8, String)>;

    fn decode_resp(buf: &[u8]) -> DecodedResp {
        let ok = buf[0];
        let kind = buf[1];
        let terminated = buf[2] != 0;
        let mut pos = 3usize;
        if ok == 0 {
            let len = read_u32(buf, &mut pos).unwrap() as usize;
            let msg = String::from_utf8_lossy(&buf[pos..pos + len]).into_owned();
            return Err((kind, msg));
        }
        let steps = read_nat(buf, &mut pos).unwrap();
        let fz_len = read_u32(buf, &mut pos).unwrap() as usize;
        let fz = if kind == 2 {
            assert_eq!(fz_len, 0);
            None
        } else {
            let n = Nat::from_le_bytes(&buf[pos..pos + fz_len]);
            pos += fz_len;
            Some(n)
        };
        let width = read_u32(buf, &mut pos).unwrap() as usize;
        let mut vals = Vec::with_capacity(width);
        for _ in 0..width {
            vals.push(read_nat(buf, &mut pos).unwrap());
        }
        assert_eq!(pos, buf.len());
        Ok((kind, terminated, steps, fz, vals))
    }

    #[test]
    fn bin_eval_bigint_roundtrip_and_errors() {
        unsafe {
            // Doubling loop: (0 -> 1, 2), (1 -> 0), (2 -> 0) => x0' = 2*x0
            let tree = CString::new("[[[0],[],[1,2]],[[1],[],[0]],[[2],[],[0]]]").unwrap();
            let lim = CString::new("null").unwrap();
            let enc = crate::blind_encode_json(tree.as_ptr(), lim.as_ptr());
            let enc_s = std::ffi::CStr::from_ptr(enc).to_str().unwrap().to_owned();
            crate::blind_free_cstr(enc);
            let enc_v: serde_json::Value = serde_json::from_str(&enc_s).unwrap();
            let pid_c = CString::new(enc_v["pid"].as_str().unwrap()).unwrap();

            let pool = blind_pool_new(0, 4096);
            let an_ptr = blind_pool_analyze(pool, pid_c.as_ptr(), lim.as_ptr(), -1);
            let an_s = std::ffi::CStr::from_ptr(an_ptr)
                .to_str()
                .unwrap()
                .to_owned();
            crate::blind_free_cstr(an_ptr);
            let an_v: serde_json::Value = serde_json::from_str(&an_s).unwrap();
            let prog_id = an_v["program_id"].as_u64().unwrap();

            let req = encode_req(&Nat::from_u64(100), &[Nat::ONE, Nat::ZERO, Nat::ZERO]);
            let mut out_len = 0usize;
            let resp_ptr =
                blind_pool_evaluate_bin(pool, prog_id, req.as_ptr(), req.len(), 0, &mut out_len);
            let slice = core::slice::from_raw_parts(resp_ptr, out_len);
            let (kind, term, steps, fz, vals) = decode_resp(slice).unwrap();
            blind_free_bytes(resp_ptr, out_len);
            assert_eq!(kind, 2); // Never
            assert!(!term);
            assert_eq!(steps, Nat::from_u64(100));
            assert_eq!(fz, None);
            assert_eq!(vals[0], Nat::from_u128(1u128 << 100));

            // Budget failure returns ok=0, kind=ERR_KIND_BUDGET
            let big_req = encode_req(&Nat::from_u64(5000), &[Nat::ONE, Nat::ZERO, Nat::ZERO]);
            let err_ptr = blind_pool_evaluate_bin(
                pool,
                prog_id,
                big_req.as_ptr(),
                big_req.len(),
                -1,
                &mut out_len,
            );
            let err_slice = core::slice::from_raw_parts(err_ptr, out_len);
            let (ekind, emsg) = decode_resp(err_slice).unwrap_err();
            blind_free_bytes(err_ptr, out_len);
            assert_eq!(ekind, ERR_KIND_BUDGET);
            assert!(!emsg.is_empty());

            // Unknown program returns ERR_KIND_BAD_ARGS
            let bad_ptr =
                blind_pool_evaluate_bin(pool, 999, req.as_ptr(), req.len(), -1, &mut out_len);
            let bad_slice = core::slice::from_raw_parts(bad_ptr, out_len);
            let (bkind, _) = decode_resp(bad_slice).unwrap_err();
            blind_free_bytes(bad_ptr, out_len);
            assert_eq!(bkind, ERR_KIND_BAD_ARGS);

            blind_pool_free(pool);
        }
    }

    #[test]
    fn batch_u64_evaluates_and_marks_overflow_per_item() {
        unsafe {
            let pool = blind_pool_new(0, 0);
            let mut meta = BlindProgramMetaC {
                program_id: 0,
                ir_hash_lo: 0,
                ir_hash_hi: 0,
                width: 0,
                depth: 0,
                flags: 0,
            };
            assert_eq!(
                blind_pool_analyze_u64(pool, 7, -1, -1, -1, -1, -1, &mut meta),
                0
            );
            let inputs = [3u64, 4, 0, 5, 10, 1];
            let steps = [1u64, 5, 10];
            let stop_vars = [0i64, 0, -1];
            let mut out_vals = [0u64; 6];
            let mut out_steps = [0u64; 3];
            let mut out_status = [0i32; 3];
            let mut out_fz = [0u64; 3];
            let rc = blind_pool_evaluate_batch_u64(
                pool,
                meta.program_id,
                3,
                inputs.as_ptr(),
                2,
                steps.as_ptr(),
                stop_vars.as_ptr(),
                out_vals.as_mut_ptr(),
                out_steps.as_mut_ptr(),
                out_status.as_mut_ptr(),
                out_fz.as_mut_ptr(),
            );
            assert_eq!(rc, 0);
            assert_eq!(out_vals, [0, 7, 0, 5, 0, 11]);
            assert_eq!(out_steps, [1, 0, 10]);
            assert_eq!(out_status, [0, 0, 2]);
            assert_eq!(out_fz, [1, 0, 0]);

            // Overflow on item 1 using doubling PID
            let tree = CString::new("[[[0],[],[1,2]],[[1],[],[0]],[[2],[],[0]]]").unwrap();
            let lim = CString::new("null").unwrap();
            let enc = crate::blind_encode_json(tree.as_ptr(), lim.as_ptr());
            let enc_s = std::ffi::CStr::from_ptr(enc).to_str().unwrap().to_owned();
            crate::blind_free_cstr(enc);
            let enc_v: serde_json::Value = serde_json::from_str(&enc_s).unwrap();
            let pid_c = CString::new(enc_v["pid"].as_str().unwrap()).unwrap();
            let an_ptr = blind_pool_analyze(pool, pid_c.as_ptr(), lim.as_ptr(), -1);
            let an_s = std::ffi::CStr::from_ptr(an_ptr)
                .to_str()
                .unwrap()
                .to_owned();
            crate::blind_free_cstr(an_ptr);
            let an_v: serde_json::Value = serde_json::from_str(&an_s).unwrap();
            let d_id = an_v["program_id"].as_u64().unwrap();

            let b_in = [1u64, 0, 0, 1, 0, 0];
            let b_st = [5u64, 70];
            let mut b_out = [0u64; 6];
            let mut b_steps = [0u64; 2];
            let mut b_stat = [0i32; 2];
            let mut b_fz = [0u64; 2];
            let rc2 = blind_pool_evaluate_batch_u64(
                pool,
                d_id,
                2,
                b_in.as_ptr(),
                3,
                b_st.as_ptr(),
                core::ptr::null(),
                b_out.as_mut_ptr(),
                b_steps.as_mut_ptr(),
                b_stat.as_mut_ptr(),
                b_fz.as_mut_ptr(),
            );
            assert_eq!(rc2, 1);
            assert_eq!(b_stat, [STOP_STATUS_NEVER, STOP_STATUS_OVERFLOW]);
            assert_eq!(b_out[0], 32);
            blind_pool_free(pool);
        }
    }

    #[test]
    fn disk_save_ex_and_load_selected_roundtrip() {
        use std::ffi::CStr;
        use std::time::{SystemTime, UNIX_EPOCH};

        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!("blind_a4_fast_sel_{stamp}.sqlite"));
        let c_path = CString::new(path.to_str().unwrap()).unwrap();

        unsafe {
            let p1 = blind_pool_new(0, 0);
            let mut meta = BlindProgramMetaC {
                program_id: 0,
                ir_hash_lo: 0,
                ir_hash_hi: 0,
                width: 0,
                depth: 0,
                flags: 0,
            };
            assert_eq!(
                blind_pool_analyze_u64(p1, 7, -1, -1, -1, -1, -1, &mut meta),
                0
            );
            let id7 = meta.program_id;
            let mut out_v = [0u64; 2];
            let mut out_s = 0u64;
            let mut out_st = 0i32;
            let mut out_fz = 0u64;
            assert_eq!(
                crate::blind_pool_evaluate_u64(
                    p1,
                    id7,
                    [3u64, 4].as_ptr(),
                    2,
                    10,
                    0,
                    out_v.as_mut_ptr(),
                    &mut out_s,
                    &mut out_st,
                    &mut out_fz,
                ),
                0
            );

            assert_eq!(
                blind_pool_analyze_u64(p1, 1771, 0, -1, -1, -1, -1, &mut meta),
                0
            );
            assert_eq!(
                blind_pool_analyze_u64(p1, 415, -1, -1, -1, -1, -1, &mut meta),
                0
            );

            let save_ptr = blind_pool_save_disk_ex(p1, c_path.as_ptr(), 1);
            let save_s = CStr::from_ptr(save_ptr).to_str().unwrap().to_owned();
            blind_free_cstr(save_ptr);
            let save_v: serde_json::Value = serde_json::from_str(&save_s).unwrap();
            assert_eq!(save_v["ok"], true);
            assert_eq!(save_v["sync_mode"], "full");
            assert!(save_v["written"].as_u64().unwrap() >= 4);

            // Repeat incremental save_disk_ex writes 0 rows.
            let rep_ptr = blind_pool_save_disk_ex(p1, c_path.as_ptr(), 0);
            let rep_s = CStr::from_ptr(rep_ptr).to_str().unwrap().to_owned();
            blind_free_cstr(rep_ptr);
            let rep_v: serde_json::Value = serde_json::from_str(&rep_s).unwrap();
            assert_eq!(rep_v["written"], 0);
            assert_eq!(rep_v["sync_mode"], "normal");
            blind_pool_free(p1);

            // Selectively load ONLY PID 7 (default limits) and PID 1771 (L0), leaving 415 unhydrated.
            let p2 = blind_pool_new(0, 0);
            let req_c =
                CString::new(r#"[{"pid":"7","limits":null},["1771",{"max_depth":0}]]"#).unwrap();
            let sel_ptr = blind_pool_load_selected_disk(p2, c_path.as_ptr(), req_c.as_ptr());
            let sel_s = CStr::from_ptr(sel_ptr).to_str().unwrap().to_owned();
            blind_free_cstr(sel_ptr);
            let sel_v: serde_json::Value = serde_json::from_str(&sel_s).unwrap();
            assert_eq!(sel_v["ok"], true);
            assert_eq!(sel_v["requested_pids"], 2);
            assert_eq!(sel_v["matched_pids"], 2);
            assert!(sel_v["entries_loaded"].as_u64().unwrap() >= 1);

            assert_eq!(
                blind_pool_analyze_u64(p2, 7, -1, -1, -1, -1, -1, &mut meta),
                0
            );
            assert_eq!(
                crate::blind_pool_evaluate_u64(
                    p2,
                    meta.program_id,
                    [3u64, 4].as_ptr(),
                    2,
                    10,
                    0,
                    out_v.as_mut_ptr(),
                    &mut out_s,
                    &mut out_st,
                    &mut out_fz,
                ),
                0
            );
            assert_eq!(out_v, [0, 7]);
            assert_eq!(out_s, 1);

            assert_eq!(
                blind_pool_analyze_u64(p2, 1771, 0, -1, -1, -1, -1, &mut meta),
                0
            );
            let st_before_415 = (&*p2).pool.stats();
            assert_eq!(st_before_415.ir_misses, 0);
            assert_eq!(st_before_415.matrix_misses, 0);
            assert_eq!(st_before_415.support_misses, 0);

            // Unselected PID 415 triggers an IR miss when analyzed.
            assert_eq!(
                blind_pool_analyze_u64(p2, 415, -1, -1, -1, -1, -1, &mut meta),
                0
            );
            assert_eq!((&*p2).pool.stats().ir_misses, 1);

            // Invalid JSON or null pool cleanly returns {"ok":false,...}.
            let bad_req = CString::new("not-json").unwrap();
            let err_ptr = blind_pool_load_selected_disk(p2, c_path.as_ptr(), bad_req.as_ptr());
            let err_s = CStr::from_ptr(err_ptr).to_str().unwrap().to_owned();
            blind_free_cstr(err_ptr);
            assert!(err_s.contains("\"ok\":false"));

            blind_pool_free(p2);
        }

        for ext in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{ext}", path.display()));
        }
    }

    #[test]
    fn attach_disk_ex_respects_sync_mode_and_validates_args() {
        use std::time::{SystemTime, UNIX_EPOCH};

        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let path = std::env::temp_dir().join(format!("blind_a4_fast_att_ex_{stamp}.sqlite"));
        let c_path = CString::new(path.to_str().unwrap()).unwrap();

        unsafe {
            let p = blind_pool_new(0, 0);
            let mut loaded = 999u64;
            assert_eq!(
                blind_pool_attach_disk_ex(p, c_path.as_ptr(), 2, &mut loaded),
                -1
            );
            assert_eq!(
                blind_pool_attach_disk_ex(p, c_path.as_ptr(), 1, &mut loaded),
                0
            );
            assert_eq!(loaded, 0);
            let store = &(&*p).attached_disk.as_ref().unwrap().1;
            assert_eq!(store.sync_mode().unwrap(), SyncMode::Full);

            let mut meta = BlindProgramMetaC {
                program_id: 0,
                ir_hash_lo: 0,
                ir_hash_hi: 0,
                width: 0,
                depth: 0,
                flags: 0,
            };
            assert_eq!(
                blind_pool_analyze_u64(p, 7, -1, -1, -1, -1, -1, &mut meta),
                0
            );
            let mut written = 0u64;
            assert_eq!(crate::blind_pool_flush_disk(p, &mut written), 0);
            assert!(written >= 2);
            blind_pool_free(p);

            let p2 = blind_pool_new(0, 0);
            assert_eq!(
                blind_pool_attach_disk_ex(p2, c_path.as_ptr(), 0, &mut loaded),
                0
            );
            assert!(loaded >= 2);
            assert_eq!(
                (&*p2)
                    .attached_disk
                    .as_ref()
                    .unwrap()
                    .1
                    .sync_mode()
                    .unwrap(),
                SyncMode::Normal
            );
            blind_pool_free(p2);
        }

        for ext in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{ext}", path.display()));
        }
    }
}
