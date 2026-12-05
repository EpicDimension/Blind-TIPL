pub mod codec_bin;
pub mod schema;

use blind_bigint::Nat;
use blind_core::d0::{MatrixHash, NatMatrix, SupportGraph, SupportHash};
use blind_core::hierarchy::summary::ChildSummary;
use blind_core::pool::Limits;
use blind_core::Pool;
use blind_ir::{IrHash, RegionIr};
use core::fmt;
use rusqlite::{params, Connection, Transaction};
use std::path::Path;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use crate::codec_bin::{
    decode_matrix, decode_region, decode_summary, decode_support, encode_matrix, encode_region,
    encode_summary, encode_support,
};
use crate::schema::initialize_schema;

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

fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs() as i64)
}

fn read_hash16(bytes: &[u8], label: &str) -> Result<[u8; 16], StoreError> {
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

fn encode_limits(limits: &Limits) -> [u8; 36] {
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
) -> Result<usize, StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO ir_programs (ir_hash, width, depth, canonical_blob, updated_at)
         VALUES (?1, ?2, ?3, ?4, ?5)
         ON CONFLICT(ir_hash) DO UPDATE SET updated_at = excluded.updated_at",
    )?;
    let mut written = 0usize;
    for (h, ir) in items {
        let blob = encode_region(ir);
        stmt.execute(params![
            h.0.as_slice(),
            ir.width as i64,
            ir.depth as i64,
            blob,
            now
        ])?;
        written += 1;
    }
    Ok(written)
}

fn write_matrix_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (&'a MatrixHash, &'a Arc<NatMatrix>)>,
) -> Result<usize, StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO matrices (mat_hash, rows, cols, codec, data, updated_at)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6)
         ON CONFLICT(mat_hash) DO UPDATE SET updated_at = excluded.updated_at",
    )?;
    let mut written = 0usize;
    for (h, mat) in items {
        let (codec, data) = encode_matrix(mat);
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
    Ok(written)
}

fn write_support_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (&'a SupportHash, &'a SupportGraph)>,
) -> Result<usize, StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO supports (sup_hash, width, orbits_blob, updated_at)
         VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(sup_hash) DO UPDATE SET orbits_blob = excluded.orbits_blob, updated_at = excluded.updated_at",
    )?;
    let mut written = 0usize;
    for (h, sg) in items {
        let blob = encode_support(sg);
        stmt.execute(params![h.0.as_slice(), sg.matrix.width as i64, blob, now])?;
        written += 1;
    }
    Ok(written)
}

fn write_summary_rows<'a>(
    tx: &Transaction<'_>,
    now: i64,
    items: impl Iterator<Item = (&'a IrHash, &'a ChildSummary)>,
) -> Result<usize, StoreError> {
    let mut stmt = tx.prepare_cached(
        "INSERT INTO summaries (ir_hash, kind, payload, updated_at)
         VALUES (?1, ?2, ?3, ?4)
         ON CONFLICT(ir_hash) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
    )?;
    let mut written = 0usize;
    for (h, sum) in items {
        let (kind, payload) = encode_summary(sum);
        stmt.execute(params![h.0.as_slice(), i64::from(kind), payload, now])?;
        written += 1;
    }
    Ok(written)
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
    conn: Connection,
}

impl DiskStore {
    pub fn open(path: impl AsRef<Path>) -> Result<Self, StoreError> {
        if let Some(parent) = path.as_ref().parent() {
            if !parent.as_os_str().is_empty() {
                let _ = std::fs::create_dir_all(parent);
            }
        }
        let conn = Connection::open(path)?;
        initialize_schema(&conn)?;
        Ok(Self { conn })
    }

    /// Persist all canonical IRs, matrices, support graphs, summaries, and D0 links from `pool` inside one transaction.
    pub fn save_pool(&mut self, pool: &mut Pool) -> Result<usize, StoreError> {
        let now = unix_now();
        let tx = self.conn.transaction()?;
        let mut written = 0usize;

        written += write_ir_rows(&tx, now, pool.ir_entries())?;
        written += write_matrix_rows(&tx, now, pool.matrix_entries())?;
        written += write_support_rows(&tx, now, pool.support_entries())?;
        written += write_summary_rows(&tx, now, pool.summary_entries())?;
        written += write_d0_link_rows(&tx, now, pool.d0_links())?;
        written += write_pid_index_rows(&tx, now, pool.pid_index_entries())?;
        written += write_reverse_pid_rows(&tx, now, pool.reverse_pid_entries())?;

        tx.commit()?;
        pool.clear_dirty();
        pool.note_disk_save(written as u64);
        Ok(written)
    }

    /// Incrementally upsert only dirty entries in `pool` inside a single transaction.
    pub fn save_pool_delta(&mut self, pool: &mut Pool) -> Result<usize, StoreError> {
        if !pool.has_dirty() {
            pool.note_disk_save(0);
            return Ok(0);
        }
        let now = unix_now();
        let tx = self.conn.transaction()?;
        let mut written = 0usize;

        written += write_ir_rows(
            &tx,
            now,
            pool.dirty_ir_hashes()
                .filter_map(|h| pool.get_ir(h).map(|ir| (h, ir))),
        )?;
        written += write_matrix_rows(
            &tx,
            now,
            pool.dirty_matrix_hashes()
                .filter_map(|h| pool.get_matrix(h).map(|m| (h, m))),
        )?;
        written += write_support_rows(
            &tx,
            now,
            pool.dirty_support_hashes()
                .filter_map(|h| pool.get_support(h).map(|s| (h, s))),
        )?;
        written += write_summary_rows(
            &tx,
            now,
            pool.dirty_summary_hashes()
                .filter_map(|h| pool.get_summary(h).map(|s| (h, s))),
        )?;
        written += write_d0_link_rows(
            &tx,
            now,
            pool.dirty_d0_link_hashes()
                .filter_map(|h| pool.get_d0_link(h).map(|pair| (h, pair))),
        )?;
        written += write_pid_index_rows(&tx, now, pool.dirty_pid_index_entries())?;
        written += write_reverse_pid_rows(&tx, now, pool.dirty_reverse_pid_entries())?;

        tx.commit()?;
        pool.clear_dirty();
        pool.note_disk_save(written as u64);
        Ok(written)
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
            let mut stmt = self
                .conn
                .prepare("SELECT sup_hash, orbits_blob FROM supports ORDER BY updated_at DESC")?;
            let mut rows = stmt.query([])?;
            while let Some(row) = rows.next()? {
                let hb: Vec<u8> = row.get(0)?;
                if hb.len() != 16 {
                    return Err(StoreError::Decode("invalid support hash length".into()));
                }
                let mut sh = [0u8; 16];
                sh.copy_from_slice(&hb);
                let blob: Vec<u8> = row.get(1)?;
                let sg = decode_support(SupportHash(sh), &blob).map_err(StoreError::Decode)?;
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
               COALESCE((SELECT SUM(LENGTH(payload)) FROM summaries), 0)",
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
    /// Also removes any orphaned `d0_links` whose `ir_hash` was deleted from `ir_programs`.
    pub fn prune_lru(&mut self, max_payload_bytes: usize) -> Result<usize, StoreError> {
        const BATCH_SIZE: usize = 64;
        let mut total_deleted = 0usize;

        loop {
            let current_bytes = self.stats()?.total_payload_bytes;
            if current_bytes <= max_payload_bytes {
                break;
            }
            let excess = current_bytes - max_payload_bytes;

            let candidates: Vec<(i64, Vec<u8>, usize)> = {
                let mut stmt = self.conn.prepare(
                    "SELECT tbl, key_hash, payload_len FROM (
                        SELECT 0 AS tbl, ir_hash AS key_hash, LENGTH(canonical_blob) AS payload_len, updated_at FROM ir_programs
                        UNION ALL
                        SELECT 1 AS tbl, mat_hash AS key_hash, LENGTH(data) AS payload_len, updated_at FROM matrices
                        UNION ALL
                        SELECT 2 AS tbl, sup_hash AS key_hash, LENGTH(orbits_blob) AS payload_len, updated_at FROM supports
                        UNION ALL
                        SELECT 3 AS tbl, ir_hash AS key_hash, LENGTH(payload) AS payload_len, updated_at FROM summaries
                    )
                    ORDER BY updated_at ASC
                    LIMIT ?1",
                )?;
                let mut rows = stmt.query([BATCH_SIZE as i64])?;
                let mut out = Vec::new();
                while let Some(row) = rows.next()? {
                    let tbl: i64 = row.get(0)?;
                    let key_hash: Vec<u8> = row.get(1)?;
                    let payload_len: i64 = row.get(2)?;
                    out.push((tbl, key_hash, payload_len.max(0) as usize));
                }
                out
            };

            if candidates.is_empty() {
                break;
            }

            let tx = self.conn.transaction()?;
            let mut freed = 0usize;
            let mut round_deleted = 0usize;
            for (tbl, key_hash, payload_len) in candidates {
                let sql = match tbl {
                    0 => "DELETE FROM ir_programs WHERE ir_hash = ?1",
                    1 => "DELETE FROM matrices WHERE mat_hash = ?1",
                    2 => "DELETE FROM supports WHERE sup_hash = ?1",
                    3 => "DELETE FROM summaries WHERE ir_hash = ?1",
                    _ => continue,
                };
                let n = tx.execute(sql, [key_hash.as_slice()])?;
                round_deleted += n;
                freed += payload_len;
                if freed >= excess && round_deleted > 0 {
                    break;
                }
            }
            let orphan_d0_deleted = tx.execute(
                "DELETE FROM d0_links WHERE ir_hash NOT IN (SELECT ir_hash FROM ir_programs)",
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

            total_deleted +=
                round_deleted + orphan_d0_deleted + orphan_pid_deleted + orphan_rev_deleted;
            if round_deleted == 0 {
                break;
            }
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
    use std::time::{SystemTime, UNIX_EPOCH};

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
            let loaded = store.load_into_pool(&mut pool2).unwrap();
            assert!(loaded >= 3);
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
            let saved1 = store.save_pool_delta(&mut pool).unwrap();
            assert!(saved1 >= 4, "expected ir, matrix, support, and d0_link");
            assert!(!pool.has_dirty());

            // Immediate second delta save must write 0 rows.
            let saved2 = store.save_pool_delta(&mut pool).unwrap();
            assert_eq!(saved2, 0);
        }

        {
            let mut store = DiskStore::open(&path).unwrap();
            let mut pool2 = Pool::default();
            let loaded = store.load_into_pool(&mut pool2).unwrap();
            assert!(loaded >= 4);
            assert!(!pool2.has_dirty());

            // Reloaded pool resolves PID 7 from pid_index + d0_link without dirtying or recomputing.
            let ir7 = pool2
                .analyze(&Nat::from_u64(7), &Limits::default(), None)
                .unwrap();
            assert!(!pool2.has_dirty());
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

            // Analyze & evaluate a brand new PID: delta save writes only the new entries.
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
            assert!(pool2.has_dirty());
            let saved3 = store.save_pool_delta(&mut pool2).unwrap();
            assert!(saved3 >= 1);
            assert_eq!(store.save_pool_delta(&mut pool2).unwrap(), 0);
        }

        rm_db(&path);
    }

    #[test]
    fn sqlite_wal_prune_lru_and_checkpoint_truncate() {
        let path = tmp_db("prune_test");

        let mut store = DiskStore::open(&path).unwrap();
        let mut pool = Pool::default();
        for pid in [7u64, 1771, 1879, 2402, 2420] {
            let ir = pool
                .analyze(&Nat::from_u64(pid), &Limits::l0(), None)
                .unwrap();
            let init = vec![Nat::from_u64(2); ir.width];
            let _ = pool
                .evaluate(&ir, &init, &Nat::from_u64(10), Some(0))
                .unwrap();
        }
        store.save_pool_delta(&mut pool).unwrap();

        let before = store.stats().unwrap();
        assert!(before.total_payload_bytes > 0);
        assert!(before.ir_rows >= 5);

        let target = before.total_payload_bytes / 2;
        let deleted = store.prune_lru(target).unwrap();
        assert!(deleted > 0);
        let after = store.stats().unwrap();
        assert!(after.total_payload_bytes <= target);

        // Verify no orphaned d0_links or pid_index rows remain.
        let orphan_count: i64 = store
            .conn
            .query_row(
                "SELECT COUNT(*) FROM d0_links WHERE ir_hash NOT IN (SELECT ir_hash FROM ir_programs)",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(orphan_count, 0);
        let orphan_pid_count: i64 = store
            .conn
            .query_row(
                "SELECT COUNT(*) FROM pid_index WHERE ir_hash NOT IN (SELECT ir_hash FROM ir_programs)",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(orphan_pid_count, 0);

        // Pruning down to 0 clears all tables cleanly and stops without infinite looping.
        let deleted_rest = store.prune_lru(0).unwrap();
        assert!(deleted_rest > 0);
        assert_eq!(store.stats().unwrap().total_payload_bytes, 0);
        assert_eq!(store.prune_lru(0).unwrap(), 0);

        store.checkpoint_truncate().unwrap();

        drop(store);
        rm_db(&path);
    }

    #[test]
    fn sqlite_wal_pid_index_zero_decode_reload() {
        let path = tmp_db("pid_index_test");

        let expected_values;
        {
            let mut pool = Pool::default();
            let ir = pool
                .analyze(&Nat::from_u64(1771), &Limits::l0(), None)
                .unwrap();
            let res = pool
                .evaluate(
                    &ir,
                    &[Nat::from_u64(1), Nat::from_u64(3), Nat::from_u64(10)],
                    &Nat::from_u64(10),
                    Some(0),
                )
                .unwrap();
            expected_values = res.values;

            let mut store = DiskStore::open(&path).unwrap();
            let written = store.save_pool_delta(&mut pool).unwrap();
            assert!(written >= 2);
            assert!(!pool.has_dirty());
        }

        {
            let store = DiskStore::open(&path).unwrap();
            let mut pool2 = Pool::default();
            let tracked_before = pool2.stats().tracked_bytes;
            let loaded = store.load_into_pool(&mut pool2).unwrap();
            assert!(loaded >= 2);
            assert!(!pool2.has_dirty());
            assert!(pool2.stats().tracked_bytes > tracked_before);

            let ir = pool2
                .analyze(&Nat::from_u64(1771), &Limits::l0(), None)
                .unwrap();
            let st = pool2.stats();
            assert_eq!(st.ir_hits, 1);
            assert_eq!(st.ir_misses, 0);
            assert!(!pool2.has_dirty());

            let res = pool2
                .evaluate(
                    &ir,
                    &[Nat::from_u64(1), Nat::from_u64(3), Nat::from_u64(10)],
                    &Nat::from_u64(10),
                    Some(0),
                )
                .unwrap();
            assert_eq!(res.values, expected_values);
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
        assert!(pid_small < pid_big);

        let lm_hash = {
            let mut p1 = Pool::default();
            let ir_big = p1.analyze(&pid_big, &Limits::default(), None).unwrap();
            let lm = compile_leaf_matrix(ir_big.flat_ops().unwrap(), ir_big.width, 8).unwrap();
            let ir7 = p1
                .analyze(&Nat::from_u64(7), &Limits::default(), None)
                .unwrap();
            let _ = p1
                .evaluate(
                    &ir7,
                    &[Nat::from_u64(2), Nat::from_u64(3)],
                    &Nat::from_u64(10),
                    Some(0),
                )
                .unwrap();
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
            assert_eq!(p2.lookup_leaf_matrix_pid(&lm_hash), Some(&pid_small));
            assert!(store.save_pool_delta(&mut p2).unwrap() >= 1);
        }
        {
            let mut store = DiskStore::open(&path).unwrap();
            let mut p3 = Pool::default();
            store.load_into_pool(&mut p3).unwrap();
            assert_eq!(p3.lookup_leaf_matrix_pid(&lm_hash), Some(&pid_small));
            let ir7 = p3
                .analyze(&Nat::from_u64(7), &Limits::default(), None)
                .unwrap();
            let mhash = NatMatrix::from_d0_ops(ir7.flat_ops().unwrap(), 2).hash;
            assert_eq!(p3.lookup_matrix_pid(&mhash), Some(&Nat::from_u64(7)));

            let mut p_big = Pool::default();
            p_big.analyze(&pid_big, &Limits::default(), None).unwrap();
            store.save_pool_delta(&mut p_big).unwrap();
            let mut p4 = Pool::default();
            store.load_into_pool(&mut p4).unwrap();
            assert_eq!(p4.lookup_leaf_matrix_pid(&lm_hash), Some(&pid_small));
        }
        rm_db(&path);
    }
}
