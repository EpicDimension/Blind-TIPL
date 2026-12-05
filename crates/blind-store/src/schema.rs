use rusqlite::{Connection, Result};

pub const SCHEMA_VERSION: u32 = 3;

pub fn initialize_schema(conn: &Connection) -> Result<()> {
    let current_ver: u32 = conn.pragma_query_value(None, "user_version", |row| row.get(0))?;

    conn.pragma_update(None, "journal_mode", "WAL")?;
    conn.pragma_update(None, "synchronous", "NORMAL")?;
    conn.pragma_update(None, "temp_store", "MEMORY")?;
    conn.pragma_update(None, "busy_timeout", 5000)?;

    if current_ver < SCHEMA_VERSION {
        conn.execute_batch(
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
            ",
        )?;
        conn.pragma_update(None, "user_version", SCHEMA_VERSION)?;
    }

    Ok(())
}
