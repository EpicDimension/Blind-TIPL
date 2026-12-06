use blind_bigint::Nat;
use blind_core::d0::NatMatrix;
use rusqlite::{params, Connection, Result, Transaction};

use crate::codec_bin::{encode_matrix, BinReader};

pub const SCHEMA_VERSION: u32 = 4;

/// SQLite WAL durability mode.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Default)]
pub enum SyncMode {
    /// `PRAGMA synchronous = NORMAL` (fast WAL, safe against process crash).
    #[default]
    Normal,
    /// `PRAGMA synchronous = FULL` (fsync on every WAL transaction commit).
    Full,
}

impl SyncMode {
    #[must_use]
    pub const fn as_pragma(self) -> &'static str {
        match self {
            Self::Normal => "NORMAL",
            Self::Full => "FULL",
        }
    }
}

pub fn initialize_schema(conn: &Connection) -> Result<()> {
    initialize_schema_with_sync(conn, SyncMode::Normal)
}

pub fn initialize_schema_with_sync(conn: &Connection, sync_mode: SyncMode) -> Result<()> {
    conn.pragma_update(None, "busy_timeout", 5000)?;
    let journal_mode: String = conn.pragma_query_value(None, "journal_mode", |row| row.get(0))?;
    if !journal_mode.eq_ignore_ascii_case("wal") {
        conn.pragma_update(None, "journal_mode", "WAL")?;
    }
    conn.pragma_update(None, "synchronous", sync_mode.as_pragma())?;
    conn.pragma_update(None, "temp_store", "MEMORY")?;

    let current_ver: u32 = conn.pragma_query_value(None, "user_version", |row| row.get(0))?;
    if current_ver < SCHEMA_VERSION {
        let tx = conn.unchecked_transaction()?;
        tx.execute_batch(
            "
            CREATE TABLE IF NOT EXISTS ir_programs (
                ir_hash BLOB PRIMARY KEY,
                width INTEGER NOT NULL,
                depth INTEGER NOT NULL,
                canonical_blob BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE IF NOT EXISTS matrices (
                mat_hash BLOB PRIMARY KEY,
                rows INTEGER NOT NULL,
                cols INTEGER NOT NULL,
                codec INTEGER NOT NULL,
                data BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE IF NOT EXISTS supports (
                sup_hash BLOB PRIMARY KEY,
                width INTEGER NOT NULL,
                orbits_blob BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE IF NOT EXISTS summaries (
                ir_hash BLOB PRIMARY KEY,
                kind INTEGER NOT NULL,
                payload BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE IF NOT EXISTS d0_links (
                ir_hash BLOB PRIMARY KEY,
                mat_hash BLOB NOT NULL,
                sup_hash BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pid_index (
                pid_dec TEXT NOT NULL,
                limits_key BLOB NOT NULL,
                ir_hash BLOB NOT NULL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (pid_dec, limits_key)
            );

            CREATE TABLE IF NOT EXISTS reverse_pids (
                kind INTEGER NOT NULL,
                hash BLOB NOT NULL,
                min_pid_dec TEXT NOT NULL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (kind, hash)
            );

            CREATE TABLE IF NOT EXISTS d0_entries (
                owner BLOB NOT NULL,
                slot INTEGER NOT NULL,
                entry_key BLOB NOT NULL,
                value BLOB NOT NULL,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (owner, slot, entry_key)
            ) WITHOUT ROWID;
            ",
        )?;

        if current_ver > 0 && current_ver < 4 {
            migrate_matrices_to_v4(&tx)?;
        }

        tx.pragma_update(None, "user_version", SCHEMA_VERSION)?;
        tx.commit()?;
    }

    Ok(())
}

fn migrate_matrices_to_v4(tx: &Transaction<'_>) -> Result<()> {
    let mut updates: Vec<(Vec<u8>, i64, Vec<u8>)> = Vec::new();
    {
        let mut stmt = tx.prepare("SELECT mat_hash, rows, cols, codec, data FROM matrices")?;
        let mut rows = stmt.query([])?;
        while let Some(row) = rows.next()? {
            let mat_hash: Vec<u8> = row.get(0)?;
            let r: i64 = row.get(1)?;
            let c: i64 = row.get(2)?;
            let old_codec: i64 = row.get(3)?;
            let old_data: Vec<u8> = row.get(4)?;
            let mat = decode_matrix_v3(r as usize, c as usize, old_codec as u8, &old_data)
                .map_err(|msg| {
                    rusqlite::Error::FromSqlConversionFailure(
                        4,
                        rusqlite::types::Type::Blob,
                        Box::new(std::io::Error::new(std::io::ErrorKind::InvalidData, msg)),
                    )
                })?;
            let (new_codec, new_data) = encode_matrix(&mat);
            if i64::from(new_codec) != old_codec || new_data != old_data {
                updates.push((mat_hash, i64::from(new_codec), new_data));
            }
        }
    }

    if !updates.is_empty() {
        let mut upd =
            tx.prepare("UPDATE matrices SET codec = ?1, data = ?2 WHERE mat_hash = ?3")?;
        for (mat_hash, new_codec, new_data) in updates {
            upd.execute(params![new_codec, new_data, mat_hash])?;
        }
    }
    Ok(())
}

fn decode_matrix_v3(
    rows: usize,
    cols: usize,
    codec: u8,
    data: &[u8],
) -> std::result::Result<NatMatrix, String> {
    let total = rows
        .checked_mul(cols)
        .ok_or_else(|| "matrix dimensions overflow".to_string())?;
    let vals = match codec {
        0 => vec![Nat::ZERO; total],
        1 => {
            if rows != cols {
                return Err("identity matrix must be square".into());
            }
            return Ok(NatMatrix::identity(rows));
        }
        2 => {
            let mut v = vec![Nat::ZERO; total];
            for (i, slot) in v.iter_mut().enumerate() {
                let byte = *data.get(i / 8).ok_or("truncated bitset matrix")?;
                if ((byte >> (i % 8)) & 1) == 1 {
                    *slot = Nat::ONE;
                }
            }
            v
        }
        3 => {
            let mut r = BinReader::new(data);
            (0..total)
                .map(|_| r.read_uleb().map(Nat::from_u64))
                .collect::<std::result::Result<Vec<_>, _>>()?
        }
        4 => {
            let mut r = BinReader::new(data);
            let nnz = r.read_uleb()? as usize;
            let mut v = vec![Nat::ZERO; total];
            let mut idx = 0usize;
            for _ in 0..nnz {
                idx += r.read_uleb()? as usize;
                let val = r.read_nat()?;
                if idx >= total {
                    return Err("sparse matrix index out of bounds".into());
                }
                v[idx] = val;
            }
            v
        }
        5 => {
            let mut r = BinReader::new(data);
            (0..total)
                .map(|_| r.read_nat())
                .collect::<std::result::Result<Vec<_>, _>>()?
        }
        other => return Err(format!("unknown v3 matrix codec {other}")),
    };
    Ok(NatMatrix::from_dense(rows, cols, vals))
}
