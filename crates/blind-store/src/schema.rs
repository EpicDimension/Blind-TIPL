use rusqlite::{Connection, Result};

pub const SCHEMA_VERSION: u32 = 1;

pub fn initialize_schema(conn: &Connection) -> Result<()> {
    conn.pragma_update(None, "journal_mode", "WAL")?;
    conn.pragma_update(None, "synchronous", "NORMAL")?;
    conn.pragma_update(None, "temp_store", "MEMORY")?;
    conn.pragma_update(None, "busy_timeout", 5000)?;

    let current_ver: u32 = conn.pragma_query_value(None, "user_version", |row| row.get(0))?;
    if current_ver != SCHEMA_VERSION {
        conn.execute_batch(
            "
            DROP TABLE IF EXISTS d0_links;
            DROP TABLE IF EXISTS summaries;
            DROP TABLE IF EXISTS supports;
            DROP TABLE IF EXISTS matrices;
            DROP TABLE IF EXISTS ir_programs;

            CREATE TABLE ir_programs (
                ir_hash BLOB PRIMARY KEY,
                width INTEGER NOT NULL,
                depth INTEGER NOT NULL,
                canonical_blob BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE matrices (
                mat_hash BLOB PRIMARY KEY,
                rows INTEGER NOT NULL,
                cols INTEGER NOT NULL,
                codec INTEGER NOT NULL,
                data BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE supports (
                sup_hash BLOB PRIMARY KEY,
                width INTEGER NOT NULL,
                orbits_blob BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID;

            CREATE TABLE summaries (
                ir_hash BLOB PRIMARY KEY,
                kind INTEGER NOT NULL,
                payload BLOB NOT NULL,
                updated_at INTEGER NOT NULL
            ) WITHOUT ROWID;
            ",
        )?;
        conn.pragma_update(None, "user_version", SCHEMA_VERSION)?;
    }

    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS d0_links (ir_hash BLOB PRIMARY KEY, mat_hash BLOB NOT NULL, sup_hash BLOB NOT NULL, updated_at INTEGER NOT NULL);",
    )?;
    Ok(())
}
