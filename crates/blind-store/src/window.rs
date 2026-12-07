use blind_bigint::Nat;
use blind_core::pool::Limits;
use blind_core::Pool;
use std::path::{Path, PathBuf};

use crate::{DeltaSaveStats, DiskStore, LoadStats, StoreError, SyncMode};

pub const DEFAULT_WINDOW_PIDS: usize = 64;
pub const DEFAULT_WAL_TRUNCATE_BYTES: u64 = 4 * 1024 * 1024;
pub const DEFAULT_CHECKPOINT_BACKOFF: usize = 16;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct DiskWindowStats {
    pub pending_pids: usize,
    pub total_pids: usize,
    pub total_flushes: usize,
    pub total_checkpoints: usize,
    pub total_checkpoint_retries: usize,
    pub last_delta: DeltaSaveStats,
}

/// Windowed WAL persistence driver (`64`-PID delta flush window + non-blocking `>= 4 MiB` WAL truncation).
pub struct DiskWindow {
    store: DiskStore,
    db_path: PathBuf,
    window_size: usize,
    wal_truncate_bytes: u64,
    checkpoint_backoff: usize,
    pending_pids: usize,
    total_pids: usize,
    next_checkpoint_at: usize,
    total_flushes: usize,
    total_checkpoints: usize,
    total_checkpoint_retries: usize,
    last_delta: DeltaSaveStats,
}

impl DiskWindow {
    pub fn open(path: impl AsRef<Path>) -> Result<Self, StoreError> {
        Self::open_with_sync(path, SyncMode::Normal)
    }

    pub fn open_with_sync(path: impl AsRef<Path>, sync_mode: SyncMode) -> Result<Self, StoreError> {
        Self::with_config(
            path,
            sync_mode,
            DEFAULT_WINDOW_PIDS,
            DEFAULT_WAL_TRUNCATE_BYTES,
            DEFAULT_CHECKPOINT_BACKOFF,
        )
    }

    pub fn with_config(
        path: impl AsRef<Path>,
        sync_mode: SyncMode,
        window_size: usize,
        wal_truncate_bytes: u64,
        checkpoint_backoff: usize,
    ) -> Result<Self, StoreError> {
        let db_path = path.as_ref().to_path_buf();
        let store = DiskStore::open_with_sync(&db_path, sync_mode)?;
        Ok(Self {
            store,
            db_path,
            window_size: window_size.max(1),
            wal_truncate_bytes,
            checkpoint_backoff: checkpoint_backoff.max(1),
            pending_pids: 0,
            total_pids: 0,
            next_checkpoint_at: 0,
            total_flushes: 0,
            total_checkpoints: 0,
            total_checkpoint_retries: 0,
            last_delta: DeltaSaveStats::default(),
        })
    }

    #[must_use]
    pub const fn store(&self) -> &DiskStore {
        &self.store
    }

    pub fn store_mut(&mut self) -> &mut DiskStore {
        &mut self.store
    }

    #[must_use]
    pub const fn stats(&self) -> DiskWindowStats {
        DiskWindowStats {
            pending_pids: self.pending_pids,
            total_pids: self.total_pids,
            total_flushes: self.total_flushes,
            total_checkpoints: self.total_checkpoints,
            total_checkpoint_retries: self.total_checkpoint_retries,
            last_delta: self.last_delta,
        }
    }

    #[must_use]
    pub fn wal_bytes(&self) -> u64 {
        let mut wal_os = self.db_path.as_os_str().to_os_string();
        wal_os.push("-wal");
        std::fs::metadata(wal_os).map_or(0, |m| m.len())
    }

    pub fn load_selected(
        &self,
        pool: &mut Pool,
        requests: &[(Nat, Limits)],
    ) -> Result<LoadStats, StoreError> {
        self.store.load_selected(pool, requests)
    }

    pub fn load_into_pool(&self, pool: &mut Pool) -> Result<usize, StoreError> {
        self.store.load_into_pool(pool)
    }

    /// Record one processed PID and perform a delta flush if the window size is reached.
    pub fn record_pid(&mut self, pool: &mut Pool) -> Result<Option<DeltaSaveStats>, StoreError> {
        self.pending_pids += 1;
        self.total_pids += 1;
        if self.pending_pids >= self.window_size {
            return self.flush(pool).map(Some);
        }
        Ok(None)
    }

    /// Flush dirty pool entries incrementally and run non-blocking WAL truncation if thresholded.
    pub fn flush(&mut self, pool: &mut Pool) -> Result<DeltaSaveStats, StoreError> {
        self.pending_pids = 0;
        let delta = self.store.save_pool_delta_stats(pool)?;
        self.last_delta = delta;
        if delta.total_rows > 0 {
            self.total_flushes += 1;
        }
        let _ = self.maybe_checkpoint_wal()?;
        Ok(delta)
    }

    /// Flush any remaining dirty entries at the end of a session or batch.
    pub fn finish(&mut self, pool: &mut Pool) -> Result<DeltaSaveStats, StoreError> {
        if self.pending_pids > 0 || pool.has_dirty() {
            return self.flush(pool);
        }
        let _ = self.maybe_checkpoint_wal()?;
        Ok(DeltaSaveStats::default())
    }

    /// Attempt a non-blocking `PRAGMA wal_checkpoint(TRUNCATE)` when WAL >= threshold and not backed off.
    pub fn maybe_checkpoint_wal(&mut self) -> Result<bool, StoreError> {
        if self.total_pids < self.next_checkpoint_at {
            return Ok(false);
        }
        if self.wal_bytes() < self.wal_truncate_bytes {
            return Ok(false);
        }

        self.store.conn.pragma_update(None, "busy_timeout", 0)?;
        let res = self
            .store
            .conn
            .query_row("PRAGMA wal_checkpoint(TRUNCATE)", [], |row| {
                let busy: i64 = row.get(0)?;
                Ok(busy)
            });
        let _ = self.store.conn.pragma_update(None, "busy_timeout", 5000);

        match res {
            Ok(0) => {
                self.total_checkpoints += 1;
                self.next_checkpoint_at = self.total_pids;
                Ok(true)
            }
            Ok(_) => {
                self.total_checkpoint_retries += 1;
                self.next_checkpoint_at = self.total_pids + self.checkpoint_backoff;
                Ok(false)
            }
            Err(rusqlite::Error::SqliteFailure(err, _))
                if err.code == rusqlite::ErrorCode::DatabaseBusy =>
            {
                self.total_checkpoint_retries += 1;
                self.next_checkpoint_at = self.total_pids + self.checkpoint_backoff;
                Ok(false)
            }
            Err(e) => Err(StoreError::Sqlite(e)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rusqlite::Connection;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn tmp_win_db(tag: &str) -> PathBuf {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        std::env::temp_dir().join(format!("blind_window_{tag}_{stamp}.sqlite"))
    }

    fn rm_db(path: &Path) {
        for ext in ["", "-wal", "-shm"] {
            let _ = std::fs::remove_file(format!("{}{ext}", path.display()));
        }
    }

    #[test]
    fn disk_window_64_pid_batching_and_hot_repeat() {
        let path = tmp_win_db("batch64");
        {
            let mut win = DiskWindow::open(&path).unwrap();
            let mut pool = Pool::default();
            for p in 1u64..=63 {
                let ir = pool
                    .analyze(&Nat::from_u64(p * 3 + 1), &Limits::d0(), None)
                    .unwrap();
                let init = vec![Nat::from_u64(2); ir.width];
                let _ = pool
                    .evaluate(&ir, &init, &Nat::from_u64(10), Some(0))
                    .unwrap();
                assert!(win.record_pid(&mut pool).unwrap().is_none());
            }
            let ir64 = pool
                .analyze(&Nat::from_u64(64 * 3 + 1), &Limits::d0(), None)
                .unwrap();
            let init64 = vec![Nat::from_u64(2); ir64.width];
            let _ = pool
                .evaluate(&ir64, &init64, &Nat::from_u64(10), Some(0))
                .unwrap();
            let flushed = win.record_pid(&mut pool).unwrap().unwrap();
            assert!(flushed.total_rows >= 64);
            assert!(!pool.has_dirty());
            assert_eq!(win.stats().total_flushes, 1);
            assert_eq!(win.stats().pending_pids, 0);

            // Hot repeat window writes 0 rows/bytes.
            for p in 1u64..=64 {
                let ir = pool
                    .analyze(&Nat::from_u64(p * 3 + 1), &Limits::d0(), None)
                    .unwrap();
                let init = vec![Nat::from_u64(2); ir.width];
                let _ = pool
                    .evaluate(&ir, &init, &Nat::from_u64(10), Some(0))
                    .unwrap();
                let _ = win.record_pid(&mut pool).unwrap();
            }
            assert_eq!(win.stats().last_delta.total_rows, 0);
            assert_eq!(win.stats().last_delta.written_bytes, 0);
        }
        rm_db(&path);
    }

    #[test]
    fn disk_window_non_blocking_checkpoint_backoff_and_truncate() {
        let path = tmp_win_db("backoff");
        {
            let mut win = DiskWindow::with_config(&path, SyncMode::Normal, 8, 1024, 16).unwrap();
            let mut pool = Pool::default();
            for p in 1u64..=16 {
                let ir = pool
                    .analyze(&Nat::from_u64(p * 17 + 5), &Limits::d0(), None)
                    .unwrap();
                let init = vec![Nat::from_u64(3); ir.width];
                let _ = pool
                    .evaluate(&ir, &init, &Nat::from_u64(15), Some(0))
                    .unwrap();
                let _ = win.record_pid(&mut pool).unwrap();
            }
            let _ = win.finish(&mut pool).unwrap();
            assert!(win.wal_bytes() >= 1024 || win.stats().total_checkpoints >= 1);

            // Create a fresh WAL frame while holding an active reader on a second connection.
            let reader = Connection::open(&path).unwrap();
            reader
                .execute_batch("BEGIN; SELECT COUNT(*) FROM ir_programs;")
                .unwrap();

            let ir_extra = pool
                .analyze(&Nat::from_u64(999_983), &Limits::d0(), None)
                .unwrap();
            let _ = pool
                .evaluate(
                    &ir_extra,
                    &vec![Nat::from_u64(3); ir_extra.width],
                    &Nat::from_u64(15),
                    Some(0),
                )
                .unwrap();
            let _ = win.flush(&mut pool).unwrap();

            if win.wal_bytes() >= 1024 {
                let did = win.maybe_checkpoint_wal().unwrap();
                assert!(!did, "active reader must trigger non-blocking busy backoff");
                assert_eq!(win.stats().total_checkpoint_retries, 1);

                // Next 15 PIDs stay backed off (+16 retry backoff).
                for _ in 0..15 {
                    let _ = win.record_pid(&mut pool).unwrap();
                    assert!(!win.maybe_checkpoint_wal().unwrap());
                }
                drop(reader);
                // 16th PID reaches next_checkpoint_at -> triggers truncation!
                let _ = win.record_pid(&mut pool).unwrap();
                assert!(win.maybe_checkpoint_wal().unwrap() || win.wal_bytes() == 0);
                assert!(win.stats().total_checkpoints >= 1);
                assert_eq!(win.wal_bytes(), 0);
            } else {
                drop(reader);
            }
        }
        rm_db(&path);
    }
}
