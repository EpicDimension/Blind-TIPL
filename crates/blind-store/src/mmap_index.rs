use blind_bigint::Nat;
use blind_core::pool::Limits;
use blind_core::Pool;
use blind_ir::IrHash;
use rustc_hash::FxHashMap;
use std::collections::BTreeMap;
use std::fs::File;
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::codec_bin::decode_region;
use crate::schema::{decode_limits, encode_limits};
use crate::{read_hash16, DiskStore, StoreError};

const MAGIC: &[u8; 8] = b"BLNDMMAP";
const FORMAT_VERSION: u32 = 1;
const HEADER_LEN: usize = 40;
const DIR_ENTRY_LEN: usize = 40;

fn io_err(ctx: &str, err: std::io::Error) -> StoreError {
    StoreError::Decode(format!("{ctx}: {err}"))
}

fn fnv1a_update(mut h: u64, data: &[u8]) -> u64 {
    for &b in data {
        h ^= u64::from(b);
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    h
}

fn compute_checksum(header_prefix: &[u8], body: &[u8]) -> u64 {
    let h = fnv1a_update(0xcbf2_9ce4_8422_2325, header_prefix);
    fnv1a_update(h, body)
}

/// Canonical lexicographically-ordered key bytes for `(Nat, Limits)`.
#[must_use]
pub fn encode_pid_key(pid: &Nat, limits: &Limits) -> Vec<u8> {
    let mut be = pid.to_le_bytes();
    be.reverse();
    let mut out = Vec::with_capacity(4 + be.len() + 36);
    out.extend_from_slice(&(be.len() as u32).to_be_bytes());
    out.extend_from_slice(&be);
    out.extend_from_slice(&encode_limits(limits));
    out
}

/// Zero-dependency read-only memory-mapped file view with deterministic Windows/Unix `Drop`.
pub(crate) struct ReadOnlyMmap {
    #[cfg(any(windows, unix))]
    ptr: *const u8,
    #[cfg(any(windows, unix))]
    len: usize,
    #[cfg(not(any(windows, unix)))]
    buf: Vec<u8>,
}

// Safety: `ReadOnlyMmap` maps strictly immutable read-only pages (or owns an immutable `Vec<u8>`).
unsafe impl Send for ReadOnlyMmap {}
unsafe impl Sync for ReadOnlyMmap {}

#[cfg(windows)]
mod os_mmap {
    use super::{io_err, ReadOnlyMmap, StoreError};
    use core::ffi::c_void;
    use std::fs::File;
    use std::os::windows::io::AsRawHandle;
    use std::path::Path;

    const PAGE_READONLY: u32 = 0x02;
    const FILE_MAP_READ: u32 = 0x04;

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateFileMappingW(
            h_file: *mut c_void,
            lp_attr: *const c_void,
            fl_protect: u32,
            dw_max_high: u32,
            dw_max_low: u32,
            lp_name: *const u16,
        ) -> *mut c_void;
        fn MapViewOfFile(
            h_mapping: *mut c_void,
            dw_access: u32,
            dw_off_high: u32,
            dw_off_low: u32,
            dw_bytes: usize,
        ) -> *mut c_void;
        fn UnmapViewOfFile(lp_base: *const c_void) -> i32;
        fn CloseHandle(h_obj: *mut c_void) -> i32;
    }

    pub(super) fn open_mmap(path: &Path) -> Result<ReadOnlyMmap, StoreError> {
        let file = File::open(path).map_err(|e| io_err("mmap open", e))?;
        let len = file
            .metadata()
            .map_err(|e| io_err("mmap metadata", e))?
            .len() as usize;
        if len == 0 {
            return Ok(ReadOnlyMmap {
                ptr: core::ptr::null(),
                len: 0,
            });
        }
        // Safety: Win32 mapping handle is created read-only, mapped read-only, and immediately closed
        // after `MapViewOfFile` so only `UnmapViewOfFile` is needed on `Drop` (prevents Windows EBUSY).
        unsafe {
            let mapping = CreateFileMappingW(
                file.as_raw_handle().cast(),
                core::ptr::null(),
                PAGE_READONLY,
                0,
                0,
                core::ptr::null(),
            );
            if mapping.is_null() {
                return Err(io_err(
                    "CreateFileMappingW",
                    std::io::Error::last_os_error(),
                ));
            }
            let view = MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, len);
            let _ = CloseHandle(mapping);
            drop(file);
            if view.is_null() {
                return Err(io_err("MapViewOfFile", std::io::Error::last_os_error()));
            }
            Ok(ReadOnlyMmap {
                ptr: view.cast::<u8>(),
                len,
            })
        }
    }

    pub(super) unsafe fn unmap(ptr: *const u8, _len: usize) {
        if !ptr.is_null() {
            let _ = UnmapViewOfFile(ptr.cast::<c_void>());
        }
    }
}

#[cfg(unix)]
mod os_mmap {
    use super::{io_err, ReadOnlyMmap, StoreError};
    use core::ffi::{c_int, c_void};
    use std::fs::File;
    use std::os::unix::io::AsRawFd;
    use std::path::Path;

    const PROT_READ: c_int = 1;
    const MAP_PRIVATE: c_int = 2;

    extern "C" {
        fn mmap(
            addr: *mut c_void,
            length: usize,
            prot: c_int,
            flags: c_int,
            fd: c_int,
            offset: i64,
        ) -> *mut c_void;
        fn munmap(addr: *mut c_void, length: usize) -> c_int;
    }

    pub(super) fn open_mmap(path: &Path) -> Result<ReadOnlyMmap, StoreError> {
        let file = File::open(path).map_err(|e| io_err("mmap open", e))?;
        let len = file
            .metadata()
            .map_err(|e| io_err("mmap metadata", e))?
            .len() as usize;
        if len == 0 {
            return Ok(ReadOnlyMmap {
                ptr: core::ptr::null(),
                len: 0,
            });
        }
        unsafe {
            let view = mmap(
                core::ptr::null_mut(),
                len,
                PROT_READ,
                MAP_PRIVATE,
                file.as_raw_fd(),
                0,
            );
            drop(file);
            if view as isize == -1 {
                return Err(io_err("mmap", std::io::Error::last_os_error()));
            }
            Ok(ReadOnlyMmap {
                ptr: view.cast::<u8>(),
                len,
            })
        }
    }

    pub(super) unsafe fn unmap(ptr: *const u8, len: usize) {
        if !ptr.is_null() && len > 0 {
            let _ = munmap(ptr as *mut c_void, len);
        }
    }
}

impl ReadOnlyMmap {
    pub(crate) fn open(path: &Path) -> Result<Self, StoreError> {
        #[cfg(any(windows, unix))]
        {
            os_mmap::open_mmap(path)
        }
        #[cfg(not(any(windows, unix)))]
        {
            let buf = std::fs::read(path).map_err(|e| io_err("read index", e))?;
            Ok(Self { buf })
        }
    }

    #[inline]
    pub(crate) fn as_slice(&self) -> &[u8] {
        #[cfg(any(windows, unix))]
        {
            if self.len == 0 || self.ptr.is_null() {
                &[]
            } else {
                // Safety: `ptr` is a valid read-only mapping of `len` bytes for `&self`'s lifetime.
                unsafe { core::slice::from_raw_parts(self.ptr, self.len) }
            }
        }
        #[cfg(not(any(windows, unix)))]
        {
            &self.buf
        }
    }
}

#[cfg(any(windows, unix))]
impl Drop for ReadOnlyMmap {
    fn drop(&mut self) {
        // Safety: `self.ptr` was returned by `open_mmap` and is unmapped exactly once here.
        unsafe { os_mmap::unmap(self.ptr, self.len) };
        self.ptr = core::ptr::null();
        self.len = 0;
    }
}

/// Owned entry stored in the mutable delta overlay or passed to snapshot builders.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MmapRecord {
    pub ir_hash: IrHash,
    pub payload: Vec<u8>,
}

/// Zero-copy borrowed lookup result from either the immutable `mmap` base or mutable delta overlay.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MmapEntryRef<'a> {
    pub ir_hash: IrHash,
    pub payload: &'a [u8],
}

#[inline]
fn read_u32_le(slice: &[u8]) -> u32 {
    u32::from_le_bytes([slice[0], slice[1], slice[2], slice[3]])
}

#[inline]
fn read_u64_le(slice: &[u8]) -> u64 {
    u64::from_le_bytes([
        slice[0], slice[1], slice[2], slice[3], slice[4], slice[5], slice[6], slice[7],
    ])
}

/// Immutable read-only memory-mapped sorted PID index with `O(log N)` zero-copy binary search.
pub struct MmapIndex {
    mmap: ReadOnlyMmap,
    entry_count: usize,
}

impl MmapIndex {
    /// Open and validate a binary `BLNDMMAP` snapshot (verifying magic, version, bounds, checksum).
    pub fn open(path: impl AsRef<Path>) -> Result<Self, StoreError> {
        let mmap = ReadOnlyMmap::open(path.as_ref())?;
        let data = mmap.as_slice();
        if data.len() < HEADER_LEN {
            return Err(StoreError::Decode("mmap index truncated header".into()));
        }
        if &data[0..8] != MAGIC {
            return Err(StoreError::Decode("mmap index invalid magic".into()));
        }
        let ver = read_u32_le(&data[8..12]);
        if ver != FORMAT_VERSION {
            return Err(StoreError::Decode(format!(
                "unsupported mmap index version {ver}"
            )));
        }
        let count_u64 = read_u64_le(&data[16..24]);
        let data_off = read_u64_le(&data[24..32]) as usize;
        let expected_crc = read_u64_le(&data[32..40]);
        let entry_count = usize::try_from(count_u64)
            .map_err(|_| StoreError::Decode("mmap entry_count overflow".into()))?;
        let dir_bytes = entry_count
            .checked_mul(DIR_ENTRY_LEN)
            .and_then(|n| n.checked_add(HEADER_LEN))
            .ok_or_else(|| StoreError::Decode("mmap directory overflow".into()))?;
        if data_off != dir_bytes || data_off > data.len() {
            return Err(StoreError::Decode("mmap invalid data_offset".into()));
        }
        let actual_crc = compute_checksum(&data[0..32], &data[HEADER_LEN..]);
        if actual_crc != expected_crc {
            return Err(StoreError::Decode("mmap index checksum mismatch".into()));
        }
        for i in 0..entry_count {
            let off = HEADER_LEN + i * DIR_ENTRY_LEN;
            let k_off = read_u64_le(&data[off..off + 8]) as usize;
            let k_len = read_u32_le(&data[off + 8..off + 12]) as usize;
            let v_off = read_u64_le(&data[off + 12..off + 20]) as usize;
            let v_len = read_u32_le(&data[off + 20..off + 24]) as usize;
            let k_end = k_off
                .checked_add(k_len)
                .ok_or_else(|| StoreError::Decode("mmap key range overflow".into()))?;
            let v_end = v_off
                .checked_add(v_len)
                .ok_or_else(|| StoreError::Decode("mmap val range overflow".into()))?;
            if k_off < data_off || k_end > data.len() || v_off < data_off || v_end > data.len() {
                return Err(StoreError::Decode(
                    "mmap directory slice out of bounds".into(),
                ));
            }
        }
        Ok(Self { mmap, entry_count })
    }

    #[must_use]
    pub const fn len(&self) -> usize {
        self.entry_count
    }

    #[must_use]
    pub const fn is_empty(&self) -> bool {
        self.entry_count == 0
    }

    fn entry_at(&self, idx: usize) -> (&[u8], IrHash, &[u8]) {
        let data = self.mmap.as_slice();
        let off = HEADER_LEN + idx * DIR_ENTRY_LEN;
        let k_off = read_u64_le(&data[off..off + 8]) as usize;
        let k_len = read_u32_le(&data[off + 8..off + 12]) as usize;
        let v_off = read_u64_le(&data[off + 12..off + 20]) as usize;
        let v_len = read_u32_le(&data[off + 20..off + 24]) as usize;
        let mut h = [0u8; 16];
        h.copy_from_slice(&data[off + 24..off + 40]);
        (
            &data[k_off..k_off + k_len],
            IrHash(h),
            &data[v_off..v_off + v_len],
        )
    }

    /// Zero-copy `O(log N)` binary search over canonical key bytes.
    #[must_use]
    pub fn lookup_key(&self, key: &[u8]) -> Option<MmapEntryRef<'_>> {
        let (mut lo, mut hi) = (0usize, self.entry_count);
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let (mk, ir_hash, payload) = self.entry_at(mid);
            match mk.cmp(key) {
                core::cmp::Ordering::Equal => return Some(MmapEntryRef { ir_hash, payload }),
                core::cmp::Ordering::Less => lo = mid + 1,
                core::cmp::Ordering::Greater => hi = mid,
            }
        }
        None
    }

    #[must_use]
    pub fn lookup(&self, pid: &Nat, limits: &Limits) -> Option<MmapEntryRef<'_>> {
        let key = encode_pid_key(pid, limits);
        self.lookup_key(&key)
    }

    /// Write a sorted slice of `(key_bytes, MmapRecord)` to a deterministic checksummed file.
    pub fn write_sorted<'a>(
        path: impl AsRef<Path>,
        entries: &[(&'a [u8], IrHash, &'a [u8])],
    ) -> Result<usize, StoreError> {
        let path = path.as_ref();
        if let Some(parent) = path.parent() {
            if !parent.as_os_str().is_empty() {
                let _ = std::fs::create_dir_all(parent);
            }
        }
        let count = entries.len();
        let data_offset = HEADER_LEN + count * DIR_ENTRY_LEN;
        let payload_total: usize = entries.iter().map(|(k, _, v)| k.len() + v.len()).sum();
        let mut body = Vec::with_capacity(count * DIR_ENTRY_LEN + payload_total);
        let mut cur_off = data_offset as u64;
        for (k, ir_hash, v) in entries {
            let k_off = cur_off;
            cur_off += k.len() as u64;
            let v_off = cur_off;
            cur_off += v.len() as u64;
            body.extend_from_slice(&k_off.to_le_bytes());
            body.extend_from_slice(&(k.len() as u32).to_le_bytes());
            body.extend_from_slice(&v_off.to_le_bytes());
            body.extend_from_slice(&(v.len() as u32).to_le_bytes());
            body.extend_from_slice(&ir_hash.0);
        }
        for (k, _, v) in entries {
            body.extend_from_slice(k);
            body.extend_from_slice(v);
        }
        let mut hdr = [0u8; HEADER_LEN];
        hdr[0..8].copy_from_slice(MAGIC);
        hdr[8..12].copy_from_slice(&FORMAT_VERSION.to_le_bytes());
        hdr[12..16].copy_from_slice(&0u32.to_le_bytes());
        hdr[16..24].copy_from_slice(&(count as u64).to_le_bytes());
        hdr[24..32].copy_from_slice(&(data_offset as u64).to_le_bytes());
        let crc = compute_checksum(&hdr[0..32], &body);
        hdr[32..40].copy_from_slice(&crc.to_le_bytes());

        let mut f = File::create(path).map_err(|e| io_err("mmap create", e))?;
        f.write_all(&hdr)
            .map_err(|e| io_err("mmap write header", e))?;
        f.write_all(&body)
            .map_err(|e| io_err("mmap write body", e))?;
        f.flush().map_err(|e| io_err("mmap flush", e))?;
        Ok(count)
    }
}

/// Stratified index combining an immutable zero-copy read-only `MmapIndex` base with a
/// mutable in-memory delta overlay (reads check delta -> base; supports atomic compaction).
pub struct StratifiedMmapIndex {
    path: Option<PathBuf>,
    base: Option<MmapIndex>,
    delta: FxHashMap<Vec<u8>, Option<MmapRecord>>,
}

impl StratifiedMmapIndex {
    #[must_use]
    pub fn new_in_memory() -> Self {
        Self {
            path: None,
            base: None,
            delta: FxHashMap::default(),
        }
    }

    pub fn open(path: impl AsRef<Path>) -> Result<Self, StoreError> {
        let p = path.as_ref().to_path_buf();
        let base = if p.exists() {
            Some(MmapIndex::open(&p)?)
        } else {
            None
        };
        Ok(Self {
            path: Some(p),
            base,
            delta: FxHashMap::default(),
        })
    }

    #[must_use]
    pub fn base_len(&self) -> usize {
        self.base.as_ref().map_or(0, MmapIndex::len)
    }

    #[must_use]
    pub fn delta_len(&self) -> usize {
        self.delta.len()
    }

    #[must_use]
    pub fn get(&self, pid: &Nat, limits: &Limits) -> Option<MmapEntryRef<'_>> {
        let key = encode_pid_key(pid, limits);
        if let Some(ov) = self.delta.get(&key) {
            return ov.as_ref().map(|r| MmapEntryRef {
                ir_hash: r.ir_hash,
                payload: &r.payload,
            });
        }
        self.base.as_ref()?.lookup_key(&key)
    }

    pub fn put(&mut self, pid: &Nat, limits: &Limits, ir_hash: IrHash, payload: Vec<u8>) {
        let key = encode_pid_key(pid, limits);
        self.delta
            .insert(key, Some(MmapRecord { ir_hash, payload }));
    }

    pub fn delete(&mut self, pid: &Nat, limits: &Limits) {
        let key = encode_pid_key(pid, limits);
        self.delta.insert(key, None);
    }

    /// Compact `base` + `delta` (applying overrides & dropping tombstones) into `out_path`.
    pub fn compact_to(&self, out_path: impl AsRef<Path>) -> Result<usize, StoreError> {
        let mut merged: BTreeMap<Vec<u8>, (IrHash, Vec<u8>)> = BTreeMap::new();
        if let Some(ref base) = self.base {
            for i in 0..base.len() {
                let (k, h, v) = base.entry_at(i);
                merged.insert(k.to_vec(), (h, v.to_vec()));
            }
        }
        for (k, v_opt) in &self.delta {
            match v_opt {
                Some(rec) => {
                    merged.insert(k.clone(), (rec.ir_hash, rec.payload.clone()));
                }
                None => {
                    merged.remove(k);
                }
            }
        }
        let sorted: Vec<(&[u8], IrHash, &[u8])> = merged
            .iter()
            .map(|(k, (h, v))| (k.as_slice(), *h, v.as_slice()))
            .collect();
        MmapIndex::write_sorted(out_path, &sorted)
    }

    /// Compact `base` + `delta` in place: writes temp file, unmaps old `base` cleanly (Windows-safe),
    /// replaces target file, re-opens `base`, and clears `delta`.
    pub fn compact_in_place(&mut self) -> Result<usize, StoreError> {
        let path = self
            .path
            .clone()
            .ok_or_else(|| StoreError::Decode("in-memory index has no backing path".into()))?;
        let tmp = path.with_extension("mmap.tmp");
        let count = self.compact_to(&tmp)?;
        // Drop old mapping BEFORE replacing file so Windows releases section handles cleanly.
        self.base = None;
        if path.exists() {
            std::fs::remove_file(&path).map_err(|e| io_err("mmap remove old", e))?;
        }
        std::fs::rename(&tmp, &path).map_err(|e| io_err("mmap rename", e))?;
        self.base = Some(MmapIndex::open(&path)?);
        self.delta.clear();
        Ok(count)
    }

    /// Export all `(pid, limits) -> (ir_hash, canonical_blob)` rows from a v5 `DiskStore`
    /// into a deterministic read-only `MmapIndex` snapshot.
    pub fn export_from_disk_store(
        store: &DiskStore,
        out_path: impl AsRef<Path>,
    ) -> Result<usize, StoreError> {
        let mut sorted_map: BTreeMap<Vec<u8>, (IrHash, Vec<u8>)> = BTreeMap::new();
        let mut stmt = store.conn.prepare_cached(
            "SELECT p.pid_dec, p.limits_key, p.ir_hash, i.canonical_blob
             FROM pid_index p
             JOIN ir_programs i ON i.ir_hash = p.ir_hash",
        )?;
        let mut rows = stmt.query([])?;
        while let Some(row) = rows.next()? {
            let pid =
                Nat::from_decimal_str(row.get_ref(0)?.as_str()?).map_err(StoreError::Decode)?;
            let limits = decode_limits(row.get_ref(1)?.as_blob()?)?;
            let ih = IrHash(read_hash16(row.get_ref(2)?.as_blob()?, "ir hash")?);
            let blob = row.get_ref(3)?.as_blob()?.to_vec();
            sorted_map.insert(encode_pid_key(&pid, &limits), (ih, blob));
        }
        let entries: Vec<(&[u8], IrHash, &[u8])> = sorted_map
            .iter()
            .map(|(k, (h, v))| (k.as_slice(), *h, v.as_slice()))
            .collect();
        MmapIndex::write_sorted(out_path, &entries)
    }

    /// Zero-copy `O(log N)` lookup and IR hydration directly into `pool`.
    pub fn hydrate_pid(
        &self,
        pool: &mut Pool,
        pid: &Nat,
        limits: &Limits,
    ) -> Result<bool, StoreError> {
        let Some(entry) = self.get(pid, limits) else {
            return Ok(false);
        };
        let ir = decode_region(entry.payload).map_err(StoreError::Decode)?;
        let ih = entry.ir_hash;
        pool.insert_loaded_ir(ir);
        pool.insert_loaded_pid_index(pid.clone(), *limits, ih);
        Ok(true)
    }
}
