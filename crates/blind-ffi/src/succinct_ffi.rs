use std::ffi::c_char;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::Path;

use blind_bigint::Nat;
use blind_store::{
    behavioral_hash_program, build_succinct_store_from_range, engine_tag_name, hash16_hex,
    parse_hash16_hex, SuccinctCluster, SuccinctQuotientStore,
};

use crate::{err_json, parse_limits, read_cstr, to_c_string};

/// Opaque C FFI handle wrapping a zero-copy `mmap`-backed `SuccinctQuotientStore`.
pub struct BlindSuccinctStore {
    store: SuccinctQuotientStore,
}

fn cluster_to_json(c: &SuccinctCluster) -> serde_json::Value {
    serde_json::json!({
        "quotient_hash": hash16_hex(&c.quotient_hash),
        "min_pid": c.min_pid,
        "pid_count": c.pid_count,
        "weight_mantissa": c.weight.weight_mantissa.to_string(),
        "weight_exp_shift": c.weight.weight_exp_shift,
        "weight_ratio": c.weight.to_ratio_string(),
        "width": c.width,
        "engine_tag": c.engine_tag,
        "engine_class": engine_tag_name(c.engine_tag),
    })
}

/// Build an immutable `BLNDSUCC` v1 snapshot file from `[start, start + count)`.
///
/// # Safety
/// `path_utf8`, `start_dec`, optional `limits_json`, and optional `mode_utf8` must be valid
/// NUL-terminated UTF-8 C strings. Free the returned C string with `blind_free_cstr`.
#[no_mangle]
pub unsafe extern "C" fn blind_succinct_build(
    path_utf8: *const c_char,
    start_dec: *const c_char,
    count: u64,
    limits_json: *const c_char,
    mode_utf8: *const c_char,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        let path_str = match read_cstr(path_utf8) {
            Ok(s) => s,
            Err(e) => return err_json(e),
        };
        let start_str = match read_cstr(start_dec) {
            Ok(s) => s,
            Err(e) => return err_json(e),
        };
        let start = match Nat::from_decimal_str(start_str) {
            Ok(n) if !n.is_zero() => n,
            Ok(_) => return err_json("start must be >= 1"),
            Err(e) => return err_json(format!("invalid start: {e}")),
        };
        let lim = match parse_limits(limits_json) {
            Ok(l) => l,
            Err(e) => return err_json(e),
        };
        let mode = if mode_utf8.is_null() {
            "behavioral"
        } else {
            match read_cstr(mode_utf8) {
                Ok(s) if !s.trim().is_empty() => s,
                Ok(_) => "behavioral",
                Err(e) => return err_json(e),
            }
        };
        match build_succinct_store_from_range(Path::new(path_str), &start, count, &lim, mode) {
            Ok(stats) => to_c_string(
                serde_json::json!({
                    "ok": true,
                    "path": path_str,
                    "indexed_pids": stats.indexed_pids,
                    "skipped_pids": stats.skipped_pids,
                    "clusters": stats.clusters,
                    "file_bytes": stats.file_bytes,
                    "mode": stats.mode.as_str(),
                })
                .to_string(),
            ),
            Err(e) => err_json(e),
        }
    }))
    .unwrap_or_else(|_| err_json("internal panic in blind_succinct_build"))
}

/// Open an immutable `BLNDSUCC` v1 snapshot via zero-copy `ReadOnlyMmap`.
/// Returns a non-null handle on success, or null on error (storing a message in `*out_err` if non-null).
///
/// # Safety
/// `path_utf8` must be a valid NUL-terminated UTF-8 C string. If `out_err` is non-null, it must be
/// writable; any error string written to `*out_err` must be freed with `blind_free_cstr`.
#[no_mangle]
pub unsafe extern "C" fn blind_succinct_open(
    path_utf8: *const c_char,
    out_err: *mut *mut c_char,
) -> *mut BlindSuccinctStore {
    if !out_err.is_null() {
        *out_err = core::ptr::null_mut();
    }
    let set_err = |msg: String| {
        if !out_err.is_null() {
            *out_err = to_c_string(msg);
        }
    };
    let res = catch_unwind(AssertUnwindSafe(|| {
        let path_str = match read_cstr(path_utf8) {
            Ok(s) => s,
            Err(e) => {
                set_err(e);
                return core::ptr::null_mut();
            }
        };
        match SuccinctQuotientStore::open(Path::new(path_str)) {
            Ok(store) => Box::into_raw(Box::new(BlindSuccinctStore { store })),
            Err(e) => {
                set_err(e.to_string());
                core::ptr::null_mut()
            }
        }
    }));
    match res {
        Ok(ptr) => ptr,
        Err(_) => {
            set_err("internal panic in blind_succinct_open".into());
            core::ptr::null_mut()
        }
    }
}

/// Close and free a `BlindSuccinctStore` handle previously returned by `blind_succinct_open`.
///
/// # Safety
/// `ptr` must be null or a live pointer returned by `blind_succinct_open` and not yet freed.
#[no_mangle]
pub unsafe extern "C" fn blind_succinct_close(ptr: *mut BlindSuccinctStore) {
    if !ptr.is_null() {
        let _ = Box::from_raw(ptr);
    }
}

/// Return the number of clusters in `ptr` (0 if `ptr` is null).
///
/// # Safety
/// `ptr` must be null or a valid live `BlindSuccinctStore` pointer.
#[no_mangle]
pub unsafe extern "C" fn blind_succinct_len(ptr: *const BlindSuccinctStore) -> u64 {
    if ptr.is_null() {
        return 0;
    }
    (*ptr).store.len() as u64
}

/// Return the total mapped file size in bytes of `ptr` (0 if `ptr` is null).
///
/// # Safety
/// `ptr` must be null or a valid live `BlindSuccinctStore` pointer.
#[no_mangle]
pub unsafe extern "C" fn blind_succinct_file_bytes(ptr: *const BlindSuccinctStore) -> u64 {
    if ptr.is_null() {
        return 0;
    }
    (*ptr).store.file_bytes() as u64
}

/// Read cluster `cid` in `O(1)` as JSON `{"ok": true, "cluster": {...} | null}`.
///
/// # Safety
/// `ptr` must be a valid live `BlindSuccinctStore` pointer. Free returned string with `blind_free_cstr`.
#[no_mangle]
pub unsafe extern "C" fn blind_succinct_get(
    ptr: *const BlindSuccinctStore,
    cid: u64,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        if ptr.is_null() {
            return err_json("SuccinctStore is closed");
        }
        let store = &(*ptr).store;
        let cluster = usize::try_from(cid)
            .ok()
            .and_then(|idx| store.get(idx))
            .map(|c| cluster_to_json(&c));
        to_c_string(serde_json::json!({ "ok": true, "cluster": cluster }).to_string())
    }))
    .unwrap_or_else(|_| err_json("internal panic in blind_succinct_get"))
}

/// Lookup a 128-bit hex hash in `O(1)` via MPHF, returning JSON `{"ok": true, "cluster": {...} | null}`.
///
/// # Safety
/// `ptr` must be a valid live `BlindSuccinctStore` pointer and `hash_hex` a valid UTF-8 C string.
/// Free returned string with `blind_free_cstr`.
#[no_mangle]
pub unsafe extern "C" fn blind_succinct_lookup_hash(
    ptr: *const BlindSuccinctStore,
    hash_hex: *const c_char,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        if ptr.is_null() {
            return err_json("SuccinctStore is closed");
        }
        let hex_str = match read_cstr(hash_hex) {
            Ok(s) => s,
            Err(e) => return err_json(e),
        };
        let key = match parse_hash16_hex(hex_str) {
            Ok(k) => k,
            Err(e) => return err_json(e),
        };
        let cluster = (*ptr).store.lookup_hash(&key).map(|c| cluster_to_json(&c));
        to_c_string(serde_json::json!({ "ok": true, "cluster": cluster }).to_string())
    }))
    .unwrap_or_else(|_| err_json("internal panic in blind_succinct_lookup_hash"))
}

/// Compute the exact 128-bit behavioral hash of `pid_dec` under optional `limits_json`.
///
/// # Safety
/// `pid_dec` and optional `limits_json` must be valid NUL-terminated UTF-8 C strings.
/// Free returned string with `blind_free_cstr`.
#[no_mangle]
pub unsafe extern "C" fn blind_behavioral_hash(
    pid_dec: *const c_char,
    limits_json: *const c_char,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        let pid_str = match read_cstr(pid_dec) {
            Ok(s) => s,
            Err(e) => return err_json(e),
        };
        let pid = match Nat::from_decimal_str(pid_str) {
            Ok(n) if !n.is_zero() => n,
            Ok(_) => return err_json("pid must be >= 1"),
            Err(e) => return err_json(format!("invalid pid: {e}")),
        };
        let lim = match parse_limits(limits_json) {
            Ok(l) => l,
            Err(e) => return err_json(e),
        };
        match behavioral_hash_program(&pid, &lim) {
            Ok(h) => to_c_string(
                serde_json::json!({
                    "ok": true,
                    "hash": hash16_hex(&h),
                })
                .to_string(),
            ),
            Err(e) => err_json(e),
        }
    }))
    .unwrap_or_else(|_| err_json("internal panic in blind_behavioral_hash"))
}
