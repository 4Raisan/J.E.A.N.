"""Offline rollback. Exit JEAN and its tray before running this command."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import time


def verify(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("database failed SQLite integrity check")
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"tasks", "events"} <= tables:
        raise ValueError("not a JEAN database")
    return db.execute("PRAGMA user_version").fetchone()[0]


def restore(database, backup):
    database = database.resolve(strict=True)
    backup = backup.resolve(strict=True)
    if database.samefile(backup):
        raise ValueError("choose a separate backup")
    with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as old, \
         closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True)) as current:
        original, upgraded = verify(old), verify(current)
        if original >= upgraded:
            raise ValueError("rollback requires an earlier schema")
        archive = database.parent / "backups" / f"before-restore-v{upgraded}-{time.time_ns()}.db"
        archive.parent.mkdir(exist_ok=True)
        archive.touch(exist_ok=False)
        print(f"Saving current database to {archive}", flush=True)
        with closing(sqlite3.connect(archive)) as saved:
            current.backup(saved)
            if verify(saved) != upgraded:
                raise ValueError("archive verification failed")
        old.backup(current)
        if verify(current) != original:
            raise ValueError(f"rollback failed, recover from {archive}")
        print(f"Restored schema {original}. Start the matching older JEAN build.")
        return archive


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("backup", type=Path)
    args = parser.parse_args()
    restore(args.database, args.backup)
