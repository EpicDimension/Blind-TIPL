"""Create an online, independently reopenable backup of the SQLite queue."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3

from .cache import _backup_live, _connect_live, _install, _stage


def _check_queue(db):
    if db.execute("SELECT type FROM sqlite_master WHERE name='pid_service_requests'").fetchone() != ("table",):
        raise ValueError("source is not a PID service queue")


def backup_queue(source, destination):
    source = Path(source).resolve(strict=True)
    destination = Path(destination).absolute()
    if any(os.path.lexists(str(destination) + suffix) for suffix in ("", "-wal", "-shm", "-journal")):
        raise FileExistsError(destination)
    with _stage(destination.parent) as staged:
        with _connect_live(source) as db, closing(sqlite3.connect(staged)) as output:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            _check_queue(db)
            db.rollback()
            _backup_live(db, output, 10)
            _check_queue(output)
            mode, = output.execute("PRAGMA journal_mode=DELETE").fetchone()
            if mode != "delete" or output.execute("PRAGMA quick_check(1)").fetchall() != [("ok",)]:
                raise ValueError("SQLite backup validation failed")
        with staged.open("rb+") as saved:
            os.fsync(saved.fileno())
        _install(staged, destination)
    return destination
