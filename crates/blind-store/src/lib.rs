pub mod codec_bin;
pub mod schema;

use blind_core::d0::{MatrixHash, SupportHash};
use blind_core::Pool;
use blind_ir::IrHash;
use core::fmt;
use rusqlite::{params, Connection};
use std::path::Path;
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

    /// Persist all canonical IRs, matrices, support graphs, and summaries from `pool` inside one transaction.
    pub fn save_pool(&mut self, pool: &mut Pool) -> Result<usize, StoreError> {
        let now = unix_now();
        let tx = self.conn.transaction()?;
        let mut written = 0usize;

        {
            let mut stmt_ir = tx.prepare_cached(
                "INSERT INTO ir_programs (ir_hash, width, depth, canonical_blob, updated_at)
                 VALUES (?1, ?2, ?3, ?4, ?5)
                 ON CONFLICT(ir_hash) DO UPDATE SET updated_at = excluded.updated_at",
            )?;
            for (h, ir) in pool.ir_entries() {
                let blob = encode_region(ir);
                stmt_ir.execute(params![
                    h.0.as_slice(),
                    ir.width as i64,
                    ir.depth as i64,
                    blob,
                    now
                ])?;
                written += 1;
            }
        }

        {
            let mut stmt_mat = tx.prepare_cached(
                "INSERT INTO matrices (mat_hash, rows, cols, codec, data, updated_at)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)
                 ON CONFLICT(mat_hash) DO UPDATE SET updated_at = excluded.updated_at",
            )?;
            for (h, mat) in pool.matrix_entries() {
                let (codec, data) = encode_matrix(mat);
                stmt_mat.execute(params![
                    h.0.as_slice(),
                    mat.rows as i64,
                    mat.cols as i64,
                    i64::from(codec),
                    data,
                    now
                ])?;
                written += 1;
            }
        }

        {
            let mut stmt_sup = tx.prepare_cached(
                "INSERT INTO supports (sup_hash, width, orbits_blob, updated_at)
                 VALUES (?1, ?2, ?3, ?4)
                 ON CONFLICT(sup_hash) DO UPDATE SET orbits_blob = excluded.orbits_blob, updated_at = excluded.updated_at",
            )?;
            for (h, sg) in pool.support_entries() {
                let blob = encode_support(sg);
                stmt_sup.execute(params![h.0.as_slice(), sg.matrix.width as i64, blob, now])?;
                written += 1;
            }
        }

        {
            let mut stmt_sum = tx.prepare_cached(
                "INSERT INTO summaries (ir_hash, kind, payload, updated_at)
                 VALUES (?1, ?2, ?3, ?4)
                 ON CONFLICT(ir_hash) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at",
            )?;
            for (h, sum) in pool.summary_entries() {
                let (kind, payload) = encode_summary(sum);
                stmt_sum.execute(params![h.0.as_slice(), i64::from(kind), payload, now])?;
                written += 1;
            }
        }

        tx.commit()?;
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
                pool.intern_ir(ir);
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
                if hb.len() != 16 {
                    return Err(StoreError::Decode("invalid ir hash length".into()));
                }
                let mut ih = [0u8; 16];
                ih.copy_from_slice(&hb);
                let kind: i64 = row.get(1)?;
                let payload: Vec<u8> = row.get(2)?;
                let summary = decode_summary(kind as u8, &payload).map_err(StoreError::Decode)?;
                pool.insert_loaded_summary(IrHash(ih), summary);
                loaded += 1;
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
            pool.intern_ir(ir);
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
}

#[cfg(test)]
mod tests {
    use super::*;
    use blind_bigint::Nat;
    use blind_codec::Limits;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn sqlite_wal_save_and_reload_roundtrip() {
        let mut path = std::env::temp_dir();
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        path.push(format!("blind_a4_store_test_{stamp}.sqlite"));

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

        let _ = std::fs::remove_file(&path);
        let _ = std::fs::remove_file(format!("{}-wal", path.display()));
        let _ = std::fs::remove_file(format!("{}-shm", path.display()));
    }
}
