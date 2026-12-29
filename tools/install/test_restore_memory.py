from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from restore_memory import restore


class RestoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.current = Path(temp.name) / "jean.db"
        self.old = Path(temp.name) / "backup.db"
        for path, version in ((self.current, 9), (self.old, 8)):
            with closing(sqlite3.connect(path)) as db:
                db.executescript(f"""
                    PRAGMA user_version={version};
                    CREATE TABLE tasks(id);
                    CREATE TABLE events(id);
                    INSERT INTO events VALUES ({version});
                """)

    def check(self, path, version):
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (version,))
            self.assertEqual(db.execute("SELECT * FROM events").fetchall(), [(version,)])

    def test_rollback_keeps_both_versions(self):
        archive = restore(self.current, self.old)
        self.check(self.current, 8)
        self.check(self.old, 8)
        self.check(archive, 9)

    def test_reject_same_or_newer_file(self):
        for src in (self.current, self.old):
            with self.assertRaises(ValueError):
                restore(self.old, src)
        self.check(self.old, 8)

    def test_archive_failure_does_not_replace_current(self):
        (self.current.parent / "backups").touch()
        with self.assertRaises(OSError):
            restore(self.current, self.old)
        self.check(self.current, 9)

    def test_corrupt_source_does_not_replace_current(self):
        self.old.write_bytes(b"broken database")
        with self.assertRaises(sqlite3.DatabaseError):
            restore(self.current, self.old)
        self.check(self.current, 9)
