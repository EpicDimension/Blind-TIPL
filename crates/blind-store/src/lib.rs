pub mod codec_bin;
pub mod entries;
pub mod schema;
pub mod select;

use blind_bigint::Nat;
use blind_core::d0::{MatrixHash, NatMatrix, SupportHash};
use blind_core::hierarchy::summary::ChildSummary;
use blind_core::pool::Limits;
use blind_core::Pool;
use blind_ir::{IrHash, RegionIr};
use core::fmt;
use rusqlite::{params, Connection, Transaction};
use std::cell::RefCell;
use std::path::Path;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::codec_bin::{
    decode_matrix, decode_region, decode_summary, encode_matrix, encode_region, encode_summary,
};
use crate::entries::{hydrate_support_with_entries, write_support_rows_incremental, EntryTracker};
use crate::schema::initialize_schema_with_sync;

pub use crate::entries::{DeltaSaveStats, SLOT_FIRST_ZERO, SLOT_LEAF_OR_GUARD, SLOT_SUPPORT_ORBIT};
pub use crate::schema::SyncMode;
pub use crate::select::LoadStats;

#[derive(Debug)]
pub enum StoreError {
    Sqlite(rusqlite::Error),
    Decode(String),
}

impl From<rusqlite::Error> for StoreError {
    fn from(e: rusqlite::Error) -> Self {
        Self::Sqlite(e)
    }
}

impl fmt::Display for StoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Sqlite(e) => write!(f, "SQLite error: {e}"),
            Self::Decode(m) => write!(f, "store decode error: {m}"),
        }
    }
}

impl std::error::Error for StoreError {}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct DiskStats {
    pub ir_rows: usize,
    pub matrix_rows: usize,
    pub support_rows: usize,
    pub summary_rows: usize,
    pub total_payload_bytes: usize,
}

pub(crate) fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs() as i64)
}

pub(crate) fn read_hash16(bytes: &[u8], label: &str) -> Result<[u8; 16], StoreError> {
    if bytes.len() != 16 {
        return Err(StoreError::Decode(format!("invalid {label} length")));
    }
    let mut out = [0u8; 16];
    out.copy_from_slice(bytes);
    Ok(out)
}

fn write_opt_u64(dst: &mut [u8], val: Option<u64>) {
    match val {
        Some(v) => {
            dst[0] = 1;
            dst[1..9].copy_from_slice(&v.to_le_bytes());
        }
        None => {
            dst[0] = 0;
            dst[1..9].fill(0);
        }
    }
}

fn read_opt_u64(src: &[u8]) -> Result<Option<u64>, StoreError> {
    match src[0] {
        0 => Ok(None),
        1 => {
            let mut buf = [0u8; 8];
            buf.copy_from_slice(&src[1..9]);
            Ok(Some(u64::from_le_bytes(buf)))
        }
        _ => Err(StoreError::Decode("invalid limits_key tag".into())),
    }
}

pub(crate) fn encode_limits(limits: &Limits) -> [u8; 36] {
    let mut out = [0u8; 36];
    write_opt_u64(&mut out[0..9], limits.max_depth);
    write_opt_u64(&mut out[9..18], limits.max_deltas);
    write_opt_u64(&mut out[18..27], limits.max_variables);
    write_opt_u64(&mut out[27..36], limits.max_children);
    out
}

fn decode_limits(bytes: &[u8]) -> Result<Limits, StoreError> {
    if bytes.len() != 36 {
        return Err(StoreError::Decode("invalid limits_key length".into()));
    }
    let limits = Limits {
        max_depth: read_opt_u64(&bytes[0..9])?,
        max_deltas: read_opt_u64(&bytes[9..18])?,
        max_variables: read_opt_u64(&bytes[18..27])?,
        max_children: read_opt_u64(&bytes[27..36])?,
    };
    limits
        .validate()
        .map_err(|e| StoreError::Decode(e.to_string()))?;
    Ok(limits)
}

fn write_ir_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (&'a IrHash, &'a Arc<RegionIr>)>,
) -> Result<(usize, usize), StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO ir_programs (ir_hash, width, depth, canonical_blob, updated_at)
         VALUES (?1, ?2, ?3, ?4, ?5)
         ON CONFLICT(ir_hash) DO UPDATE SET updated_at = excluded.updated_at",
    )?;
    let (mut written, mut bytes) = (0usize, 0usize);
    for (h, ir) in items {
        let blob = encode_region(ir);
        bytes += blob.len();
        stmt.execute(params![
            h.0.as_slice(),
            ir.width as i64,
            ir.depth as i64,
            blob,
            now
        ])?;
        written += 1;
    }
    Ok((written, bytes))
}

fn write_matrix_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (&'a MatrixHash, &'a Arc<NatMatrix>)>,
) -> Result<(usize, usize), StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO matrices (mat_hash, rows, cols, codec, data, updated_at)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6)
         ON CONFLICT(mat_hash) DO UPDATE SET updated_at = excluded.updated_at",
    )?;
    let (mut written, mut bytes) = (0usize, 0usize);
    for (h, mat) in items {
        let (codec, data) = encode_matrix(mat);
        bytes += data.len();
        stmt.execute(params![
            h.0.as_slice(),
            mat.rows as i64,
            mat.cols as i64,
            i64::from(codec),
            data,
            now
        ])?;
        written += 1;
    }
    Ok((written, bytes))
}

fn write_summary_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (&'a IrHash, &'a ChildSummary)>,
) -> Result<(usize, usize), StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO summaries (ir_hash, kind, payload, updated_at)
         VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(ir_hash) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
    )?;
    let (mut written, mut bytes) = (0usize, 0usize);
    for (h, sum) in items {
        let (kind, payload) = encode_summary(sum);
        bytes += payload.len();
        stmt.execute(params![h.0.as_slice(), i64::from(kind), payload, now])?;
        written += 1;
    }
    Ok((written, bytes))
}

fn write_d0_link_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (&'a IrHash, &'a (MatrixHash, SupportHash))>,
) -> Result<usize, StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO d0_links (ir_hash, mat_hash, sup_hash, updated_at)
         VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(ir_hash) DO UPDATE SET mat_hash = excluded.mat_hash, sup_hash = excluded.sup_hash, updated_at = excluded.updated_at",
    )?;
    let mut written = 0usize;
    for (ih, (mh, sh)) in items {
        stmt.execute(params![
            ih.0.as_slice(),
            mh.0.as_slice(),
            sh.0.as_slice(),
            now
        ])?;
        written += 1;
    }
    Ok(written)
}

fn write_pid_index_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (&'a (Nat, Limits), &'a IrHash)>,
) -> Result<usize, StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO pid_index (pid_dec, limits_key, ir_hash, updated_at)
         VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(pid_dec, limits_key) DO UPDATE SET ir_hash = excluded.ir_hash, updated_at = excluded.updated_at",
    )?;
    let mut written = 0usize;
    for ((pid, limits), ih) in items {
        let pid_dec = pid.to_decimal_string();
        let limits_key = encode_limits(limits);
        stmt.execute(params![
            pid_dec,
            limits_key.as_slice(),
            ih.0.as_slice(),
            now
        ])?;
        written += 1;
    }
    Ok(written)
}

fn write_reverse_pid_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (u8, [u8; 16], &'a Nat)>,
) -> Result<usize, StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO reverse_pids (kind, hash, min_pid_dec, updated_at) VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(kind, hash) DO UPDATE SET min_pid_dec = CASE
             WHEN LENGTH(excluded.min_pid_dec) < LENGTH(reverse_pids.min_pid_dec)
               OR (LENGTH(excluded.min_pid_dec) = LENGTH(reverse_pids.min_pid_dec)
                   AND excluded.min_pid_dec < reverse_pids.min_pid_dec)
             THEN excluded.min_pid_dec ELSE reverse_pids.min_pid_dec END,
             updated_at = excluded.updated_at",
    )?;
    let mut written = 0usize;
    for (kind, hash, pid) in items {
        stmt.execute(params![
            i64::from(kind),
            hash.as_slice(),
            pid.to_decimal_string(),
            now
        ])?;
        written += 1;
    }
    Ok(written)
}

/// Versioned SQLite WAL disk store for canonical mathematical mnemotechnics.
pub struct DiskStore {
    pub(crate) conn: Connection,
    pub(crate) tracker: RefCell<EntryTracker>,
    last_delta: DeltaSaveStats,
}

impl DiskStore {
    pub fn open(path: impl AsRef<Path>) -> Result<Self, StoreError> {
        Self::open_with_sync(path, SyncMode::Normal)
    }

    pub fn open_with_sync(path: impl AsRef<Path>, sync_mode: SyncMode) -> Result<Self, StoreError> {
        if let Some(parent) = path.as_ref().parent() {
            if !parent.as_os_str().is_empty() {
                let _ = std::fs::create_dir_all(parent);
            }
        }
        let conn = Connection::open(path)?;
        initialize_schema_with_sync(&conn, sync_mode)?;
        Ok(Self {
            conn,
            tracker: RefCell::new(EntryTracker::default()),
            last_delta: DeltaSaveStats::default(),
        })
    }

    #[must_use]
    pub const fn last_delta_stats(&self) -> DeltaSaveStats {
        self.last_delta
    }

    pub fn sync_mode(&self) -> Result<SyncMode, StoreError> {
        let mode: i64 = self
            .conn
            .pragma_query_value(None, "synchronous", |r| r.get(0))?;
        Ok(match mode {
            2 | 3 => SyncMode::Full,
            _ => SyncMode::Normal,
        })
    }

    pub fn schema_version(&self) -> Result<u32, StoreError> {
        let ver: u32 = self
            .conn
            .pragma_query_value(None, "user_version", |r| r.get(0))?;
        Ok(ver)
    }

    /// Persist all canonical IRs, matrices, support graphs, summaries, and D0 links from `pool` inside one transaction.
    pub fn save_pool(&mut self, pool: &mut Pool) -> Result<usize, StoreError> {
        let now = unix_now();
        let tx = self.conn.transaction()?;
        let mut stats = DeltaSaveStats::default();

        let (r_ir, b_ir) = write_ir_rows(&tx, now, pool.ir_entries())?;
        let (r_mat, b_mat) = write_matrix_rows(&tx, now, pool.matrix_entries())?;
        let sup_stats = write_support_rows_incremental(
            &tx,
            now,
            self.tracker.get_mut(),
            pool.support_entries(),
        )?;
        let (r_sum, b_sum) = write_summary_rows(&tx, now, pool.summary_entries())?;
        let r_link = write_d0_link_rows(&tx, now, pool.d0_links())?;
        let r_pid = write_pid_index_rows(&tx, now, pool.pid_index_entries())?;
        let r_rev = write_reverse_pid_rows(&tx, now, pool.reverse_pid_entries())?;

        stats.total_rows = r_ir + r_mat + sup_stats.total_rows + r_sum + r_link + r_pid + r_rev;
        stats.d0_entry_rows = sup_stats.d0_entry_rows;
        stats.written_bytes = b_ir + b_mat + sup_stats.written_bytes + b_sum;

        tx.commit()?;
        pool.clear_dirty();
        pool.note_disk_save(stats.total_rows as u64);
        self.last_delta = stats;
        Ok(stats.total_rows)
    }

    /// Incrementally upsert only dirty entries in `pool` inside a single transaction.
    pub fn save_pool_delta(&mut self, pool: &mut Pool) -> Result<usize, StoreError> {
        Ok(self.save_pool_delta_stats(pool)?.total_rows)
    }

    /// Incrementally upsert dirty entries and return exact row + logical byte statistics.
    pub fn save_pool_delta_stats(&mut self, pool: &mut Pool) -> Result<DeltaSaveStats, StoreError> {
        if !pool.has_dirty() {
            pool.note_disk_save(0);
            self.last_delta = DeltaSaveStats::default();
            return Ok(DeltaSaveStats::default());
        }
        let now = unix_now();
        let tx = self.conn.transaction()?;
        let mut stats = DeltaSaveStats::default();

        let (r_ir, b_ir) = write_ir_rows(
            &tx,
            now,
            pool.dirty_ir_hashes()
                .filter_map(|h| pool.get_ir(h).map(|ir| (h, ir))),
        )?;
        let (r_mat, b_mat) = write_matrix_rows(
            &tx,
            now,
            pool.dirty_matrix_hashes()
                .filter_map(|h| pool.get_matrix(h).map(|m| (h, m))),
        )?;
        let sup_stats = write_support_rows_incremental(
            &tx,
            now,
            self.tracker.get_mut(),
            pool.dirty_support_hashes()
                .filter_map(|h| pool.get_support(h).map(|s| (h, s))),
        )?;
        let (r_sum, b_sum) = write_summary_rows(
            &tx,
            now,
            pool.dirty_summary_hashes()
                .filter_map(|h| pool.get_summary(h).map(|s| (h, s))),
        )?;
        let r_link = write_d0_link_rows(
            &tx,
            now,
            pool.dirty_d0_link_hashes()
                .filter_map(|h| pool.get_d0_link(h).map(|pair| (h, pair))),
        )?;
        let r_pid = write_pid_index_rows(&tx, now, pool.dirty_pid_index_entries())?;
        let r_rev = write_reverse_pid_rows(&tx, now, pool.dirty_reverse_pid_entries())?;

        stats.total_rows = r_ir + r_mat + sup_stats.total_rows + r_sum + r_link + r_pid + r_rev;
        stats.d0_entry_rows = sup_stats.d0_entry_rows;
        stats.written_bytes = b_ir + b_mat + sup_stats.written_bytes + b_sum;

        tx.commit()?;
        pool.clear_dirty();
        pool.note_disk_save(stats.total_rows as u64);
        self.last_delta = stats;
        Ok(stats)
    }

    /// Hydrate cached matrices, supports, IRs, and summaries into `pool` respecting its RAM budget.
    pub fn load_into_pool(&self, pool: &mut Pool) -> Result<usize, StoreError> {
        let mut loaded = 0usize;

        {
            let mut stmt = self
                .conn
                .prepare("SELECT canonical_blob FROM ir_programs ORDER BY updated_at DESC")?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let blob: Vec<u8> = row.get(0)?;
                let ir = decode_region(&blob).map_err(StoreError::Decode)?;
                pool.insert_loaded_ir(ir);
                loaded += 1;
            }
        }

        {
            let mut stmt = self
                .conn
                .prepare("SELECT rows, cols, codec, data FROM matrices ORDER BY updated_at DESC")?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let r: i64 = row.get(0)?;
                let c: i64 = row.get(1)?;
                let codec: i64 = row.get(2)?;
                let data: Vec<u8> = row.get(3)?;
                let mat = decode_matrix(r as usize, c as usize, codec as u8, &data)
                    .map_err(StoreError::Decode)?;
                pool.insert_loaded_matrix(mat);
                loaded += 1;
            }
        }

        {
            let mut tracker = self.tracker.borrow_mut();
            let mut stmt = self
                .conn
                .prepare("SELECT sup_hash, orbits_blob FROM supports ORDER BY updated_at DESC")?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let hb: Vec<u8> = row.get(0)?;
                let sh = SupportHash(read_hash16(&hb, "support hash")?);
                let blob: Vec<u8> = row.get(1)?;
                let (sg, _entry_count) =
                    hydrate_support_with_entries(&self.conn, sh, &blob, &mut tracker)?;
                pool.insert_loaded_support(sg);
                loaded += 1;
            }
        }

        {
            let mut stmt = self
                .conn
                .prepare("SELECT ir_hash, kind, payload FROM summaries ORDER BY updated_at DESC")?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let hb: Vec<u8> = row.get(0)?;
                let ih = read_hash16(&hb, "ir hash")?;
                let kind: i64 = row.get(1)?;
                let payload: Vec<u8> = row.get(2)?;
                let summary = decode_summary(kind as u8, &payload).map_err(StoreError::Decode)?;
                pool.insert_loaded_summary(IrHash(ih), summary);
                loaded += 1;
            }
        }

        {
            let mut stmt = self.conn.prepare(
                "SELECT ir_hash, mat_hash, sup_hash FROM d0_links ORDER BY updated_at DESC",
            )?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let ih = read_hash16(&row.get::<_, Vec<u8>>(0)?, "ir hash")?;
                let mh = read_hash16(&row.get::<_, Vec<u8>>(1)?, "matrix hash")?;
                let sh = read_hash16(&row.get::<_, Vec<u8>>(2)?, "support hash")?;
                pool.insert_loaded_d0_link(IrHash(ih), MatrixHash(mh), SupportHash(sh));
                loaded += 1;
            }
        }

        {
            let mut stmt = self.conn.prepare(
                "SELECT pid_dec, limits_key, ir_hash FROM pid_index ORDER BY updated_at DESC",
            )?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let pid_dec: String = row.get(0)?;
                let pid = Nat::from_decimal_str(&pid_dec).map_err(StoreError::Decode)?;
                let lk: Vec<u8> = row.get(1)?;
                let limits = decode_limits(&lk)?;
                let hb: Vec<u8> = row.get(2)?;
                let ih = read_hash16(&hb, "ir hash")?;
                pool.insert_loaded_pid_index(pid, limits, IrHash(ih));
                loaded += 1;
            }
        }

        {
            let mut stmt = self.conn.prepare(
                "SELECT kind, hash, min_pid_dec FROM reverse_pids ORDER BY updated_at DESC",
            )?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let kind: i64 = row.get(0)?;
                let hash = read_hash16(&row.get::<_, Vec<u8>>(1)?, "reverse_pids hash")?;
                let pid =
                    Nat::from_decimal_str(&row.get::<_, String>(2)?).map_err(StoreError::Decode)?;
                if let Ok(k) = u8::try_from(kind) {
                    pool.insert_loaded_reverse_pid(k, hash, pid);
                    loaded += 1;
                }
            }
        }

        pool.enforce_budget();
        Ok(loaded)
    }

    pub fn load_ir(&self, pool: &mut Pool, hash: &IrHash) -> Result<bool, StoreError> {
        let mut stmt = self
            .conn
            .prepare("SELECT canonical_blob FROM ir_programs WHERE ir_hash = ?1")?;
        let mut rows = stmt.query([hash.0.as_slice()])?;
        if let Some(row) = rows.next()? {
            let blob: Vec<u8> = row.get(0)?;
            let ir = decode_region(&blob).map_err(StoreError::Decode)?;
            pool.insert_loaded_ir(ir);
            return Ok(true);
        }
        Ok(false)
    }

    pub fn load_matrix(&self, pool: &mut Pool, hash: &MatrixHash) -> Result<bool, StoreError> {
        let mut stmt = self
            .conn
            .prepare("SELECT rows, cols, codec, data FROM matrices WHERE mat_hash = ?1")?;
        let mut rows = stmt.query([hash.0.as_slice()])?;
        if let Some(row) = rows.next()? {
            let r: i64 = row.get(0)?;
            let c: i64 = row.get(1)?;
            let codec: i64 = row.get(2)?;
            let data: Vec<u8> = row.get(3)?;
            let mat = decode_matrix(r as usize, c as usize, codec as u8, &data)
                .map_err(StoreError::Decode)?;
            pool.insert_loaded_matrix(mat);
            return Ok(true);
        }
        Ok(false)
    }

    pub fn stats(&self) -> Result<DiskStats, StoreError> {
        let ir_rows: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM ir_programs", [], |r| r.get(0))?;
        let matrix_rows: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM matrices", [], |r| r.get(0))?;
        let support_rows: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM supports", [], |r| r.get(0))?;
        let summary_rows: i64 = self
            .conn
            .query_row("SELECT COUNT(*) FROM summaries", [], |r| r.get(0))?;
        let bytes: i64 = self.conn.query_row(
            "SELECT
               COALESCE((SELECT SUM(LENGTH(canonical_blob)) FROM ir_programs), 0) +
               COALESCE((SELECT SUM(LENGTH(data)) FROM matrices), 0) +
               COALESCE((SELECT SUM(LENGTH(orbits_blob)) FROM supports), 0) +
               COALESCE((SELECT SUM(LENGTH(payload)) FROM summaries), 0) +
               COALESCE((SELECT SUM(LENGTH(entry_key) + LENGTH(value)) FROM d0_entries), 0)",
            [],
            |r| r.get(0),
        )?;
        Ok(DiskStats {
            ir_rows: ir_rows as usize,
            matrix_rows: matrix_rows as usize,
            support_rows: support_rows as usize,
            summary_rows: summary_rows as usize,
            total_payload_bytes: bytes as usize,
        })
    }

    /// Evict oldest cached entries across all payload tables until `total_payload_bytes <= max_payload_bytes`.
    /// Also removes orphaned `d0_links`, `pid_index`, `reverse_pids`, and `d0_entries`.
    pub fn prune_lru(&mut self, max_payload_bytes: usize) -> Result<usize, StoreError> {
        const BATCH_SIZE: usize = 64;
        let mut total_deleted = 0usize;

        loop {
            let current_bytes = self.stats()?.total_payload_bytes;
            if current_bytes <= max_payload_bytes {
                break;
            }
            let excess = current_bytes - max_payload_bytes;

            struct PruneCandidate {
                tbl: i64,
                k1: Vec<u8>,
                k2: i64,
                k3: Vec<u8>,
                payload_len: usize,
            }
            let candidates: Vec<PruneCandidate> = {
                let mut stmt = self.conn.prepare(
                    "SELECT tbl, k1, k2, k3, payload_len FROM (
                        SELECT 0 AS tbl, ir_hash AS k1, 0 AS k2, X'' AS k3, LENGTH(canonical_blob) AS payload_len, updated_at FROM ir_programs
                        UNION ALL
                        SELECT 1 AS tbl, mat_hash AS k1, 0 AS k2, X'' AS k3, LENGTH(data) AS payload_len, updated_at FROM matrices
                        UNION ALL
                        SELECT 2 AS tbl, sup_hash AS k1, 0 AS k2, X'' AS k3, LENGTH(orbits_blob) AS payload_len, updated_at FROM supports
                        UNION ALL
                        SELECT 3 AS tbl, ir_hash AS k1, 0 AS k2, X'' AS k3, LENGTH(payload) AS payload_len, updated_at FROM summaries
                        UNION ALL
                        SELECT 4 AS tbl, owner AS k1, slot AS k2, entry_key AS k3, (LENGTH(entry_key) + LENGTH(value)) AS payload_len, updated_at FROM d0_entries
                    )
                    ORDER BY updated_at ASC
                    LIMIT ?1",
                )?;
                let mut rows = stmt.query([BATCH_SIZE as i64])?;
                let mut out = Vec::new();
                while let Some(row) = rows.next()? {
                    let payload_len: i64 = row.get(4)?;
                    out.push(PruneCandidate {
                        tbl: row.get(0)?,
                        k1: row.get(1)?,
                        k2: row.get(2)?,
                        k3: row.get(3)?,
                        payload_len: payload_len.max(0) as usize,
                    });
                }
                out
            };

            if candidates.is_empty() {
                break;
            }

            let tx = self.conn.transaction()?;
            let mut freed = 0usize;
            let mut round_deleted = 0usize;
            for c in candidates {
                let n = match c.tbl {
                    0 => tx.execute(
                        "DELETE FROM ir_programs WHERE ir_hash = ?1",
                        [c.k1.as_slice()],
                    )?,
                    1 => tx.execute(
                        "DELETE FROM matrices WHERE mat_hash = ?1",
                        [c.k1.as_slice()],
                    )?,
                    2 => tx.execute(
                        "DELETE FROM supports WHERE sup_hash = ?1",
                        [c.k1.as_slice()],
                    )?,
                    3 => tx.execute(
                        "DELETE FROM summaries WHERE ir_hash = ?1",
                        [c.k1.as_slice()],
                    )?,
                    4 => tx.execute(
                        "DELETE FROM d0_entries WHERE owner = ?1 AND slot = ?2 AND entry_key = ?3",
                        params![c.k1.as_slice(), c.k2, c.k3.as_slice()],
                    )?,
                    _ => continue,
                };
                round_deleted += n;
                freed += c.payload_len;
                if freed >= excess && round_deleted > 0 {
                    break;
                }
            }
            let orphan_d0_deleted = tx.execute(
                "DELETE FROM d0_links WHERE ir_hash NOT IN (SELECT ir_hash FROM ir_programs)",
                [],
            )?;
            let orphan_entries_deleted = tx.execute(
                "DELETE FROM d0_entries
                 WHERE owner NOT IN (SELECT sup_hash FROM supports)
                   AND owner NOT IN (SELECT ir_hash FROM ir_programs)",
                [],
            )?;
            let orphan_pid_deleted = tx.execute(
                "DELETE FROM pid_index WHERE ir_hash NOT IN (SELECT ir_hash FROM ir_programs)",
                [],
            )?;
            let orphan_rev_deleted = tx.execute(
                "DELETE FROM reverse_pids
                 WHERE (NOT EXISTS (SELECT 1 FROM ir_programs) AND NOT EXISTS (SELECT 1 FROM matrices))
                    OR (kind = 1 AND hash NOT IN (SELECT mat_hash FROM matrices)
                        AND hash NOT IN (SELECT mat_hash FROM d0_links)
                        AND min_pid_dec NOT IN (SELECT pid_dec FROM pid_index))
                    OR (kind = 2 AND min_pid_dec NOT IN (SELECT pid_dec FROM pid_index))",
                [],
            )?;
            tx.commit()?;

            total_deleted += round_deleted
                + orphan_d0_deleted
                + orphan_entries_deleted
                + orphan_pid_deleted
                + orphan_rev_deleted;
            if round_deleted == 0 {
                break;
            }
        }

        if total_deleted > 0 {
            self.tracker.get_mut().clear();
        }
        Ok(total_deleted)
    }

    /// Checkpoint and truncate the SQLite WAL log so reclaimed disk space is released.
    pub fn checkpoint_truncate(&self) -> Result<(), StoreError> {
        self.conn
            .execute_batch("PRAGMA wal_checkpoint(TRUNCATE);")?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    fn tmp_db(tag: &str) -> PathBuf {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        std::env::temp_dir().join(format!("blind_a4_{tag}_{stamp}.sqlite"))
    }

    fn rm_db(path: &Path) {
        for ext in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{ext}", path.display()));
        }
    }

    #[test]
    fn sqlite_wal_save_and_reload_roundtrip() {
        let path = tmp_db("store_test");
        {
            let mut pool = Pool::default();
            let ir = pool
                .analyze(&Nat::from_u64(7), &Limits::default(), None)
                .unwrap();
            let _ = pool
                .evaluate(
                    &ir,
                    &[Nat::from_u64(3), Nat::from_u64(4)],
                    &Nat::from_u64(10),
                    Some(0),
                )
                .unwrap();
            let _ = pool.get_or_build_child_summary(&ir);
            let mut store = DiskStore::open(&path).unwrap();
            let saved = store.save_pool(&mut pool).unwrap();
            assert!(saved >= 3);
            let ds = store.stats().unwrap();
            assert_eq!(ds.ir_rows, 1);
            assert_eq!(ds.matrix_rows, 1);
            assert_eq!(ds.support_rows, 1);
        }
        {
            let store = DiskStore::open(&path).unwrap();
            let mut pool2 = Pool::default();
            assert!(store.load_into_pool(&mut pool2).unwrap() >= 3);
            let ir = pool2
                .analyze(&Nat::from_u64(7), &Limits::default(), None)
                .unwrap();
            let res = pool2
                .evaluate(
                    &ir,
                    &[Nat::from_u64(3), Nat::from_u64(4)],
                    &Nat::from_u64(2),
                    Some(0),
                )
                .unwrap();
            assert_eq!(res.values, vec![Nat::from_u64(0), Nat::from_u64(7)]);
            assert_eq!(res.steps, Nat::from_u64(1));
        }
        rm_db(&path);
    }

    #[test]
    fn sqlite_wal_incremental_delta_save() {
        let path = tmp_db("delta_test");
        {
            let mut pool = Pool::default();
            let ir7 = pool
                .analyze(&Nat::from_u64(7), &Limits::default(), None)
                .unwrap();
            let _ = pool
                .evaluate(
                    &ir7,
                    &[Nat::from_u64(3), Nat::from_u64(4)],
                    &Nat::from_u64(10),
                    Some(0),
                )
                .unwrap();
            let mut store = DiskStore::open(&path).unwrap();
            assert!(store.save_pool_delta(&mut pool).unwrap() >= 4);
            assert!(!pool.has_dirty());
            assert_eq!(store.save_pool_delta(&mut pool).unwrap(), 0);
        }
        {
            let mut store = DiskStore::open(&path).unwrap();
            let mut pool2 = Pool::default();
            assert!(store.load_into_pool(&mut pool2).unwrap() >= 4);
            let ir7 = pool2
                .analyze(&Nat::from_u64(7), &Limits::default(), None)
                .unwrap();
            let misses_before = pool2.stats().matrix_misses;
            let res = pool2
                .evaluate(
                    &ir7,
                    &[Nat::from_u64(3), Nat::from_u64(4)],
                    &Nat::from_u64(2),
                    Some(0),
                )
                .unwrap();
            assert_eq!(res.values, vec![Nat::from_u64(0), Nat::from_u64(7)]);
            assert_eq!(pool2.stats().matrix_misses, misses_before);
            assert_eq!(store.save_pool_delta(&mut pool2).unwrap(), 0);

            let ir1771 = pool2
                .analyze(&Nat::from_u64(1771), &Limits::l0(), None)
                .unwrap();
            let _ = pool2
                .evaluate(
                    &ir1771,
                    &[Nat::from_u64(1), Nat::from_u64(3), Nat::from_u64(10)],
                    &Nat::from_u64(5),
                    Some(2),
                )
                .unwrap();
            assert!(store.save_pool_delta(&mut pool2).unwrap() >= 1);
            assert_eq!(store.save_pool_delta(&mut pool2).unwrap(), 0);
        }
        rm_db(&path);
    }

    #[test]
    fn reverse_pids_roundtrips_keeping_minimum_pid() {
        use blind_codec::{encode, Node, Row};
        use blind_core::d0::compile_leaf_matrix;
        use smallvec::smallvec;
        let path = tmp_db("rev_pids");
        let r = |s, g: &[u32], t: &[u32]| Node::Ordinary(Row::new(smallvec![s], g, t));
        let (pid_small, _) = encode(
            &[r(1, &[0], &[2]), r(2, &[0], &[1]), r(3, &[], &[])],
            &Limits::default(),
        )
        .unwrap();
        let (pid_big, _) = encode(
            &[
                r(1, &[0], &[2]),
                r(1, &[0, 3], &[2]),
                r(2, &[0], &[1]),
                r(3, &[], &[]),
            ],
            &Limits::default(),
        )
        .unwrap();
        let lm_hash = {
            let mut p1 = Pool::default();
            let ir_big = p1.analyze(&pid_big, &Limits::default(), None).unwrap();
            let lm = compile_leaf_matrix(ir_big.flat_ops().unwrap(), ir_big.width, 8).unwrap();
            DiskStore::open(&path)
                .unwrap()
                .save_pool_delta(&mut p1)
                .unwrap();
            lm.hash
        };
        {
            let mut store = DiskStore::open(&path).unwrap();
            let mut p2 = Pool::default();
            store.load_into_pool(&mut p2).unwrap();
            assert_eq!(p2.lookup_leaf_matrix_pid(&lm_hash), Some(&pid_big));
            p2.analyze(&pid_small, &Limits::default(), None).unwrap();
            assert!(store.save_pool_delta(&mut p2).unwrap() >= 1);
        }
        {
            let store = DiskStore::open(&path).unwrap();
            let mut p3 = Pool::default();
            store.load_into_pool(&mut p3).unwrap();
            assert_eq!(p3.lookup_leaf_matrix_pid(&lm_hash), Some(&pid_small));
        }
        rm_db(&path);
    }
}
