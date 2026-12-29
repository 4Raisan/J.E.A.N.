"""Exercise the real CLI in a disposable profile. Set JEAN_TEST_EXE to the candidate."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtWidgets import QApplication, QInputDialog, QMessageBox, QWidget
from memory_review import MemoryReview


@unittest.skipUnless(os.getenv("JEAN_TEST_EXE"), "needs a candidate CLI")
class ReviewTest(unittest.TestCase):
    def test_review_lifecycle(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(os.environ["JEAN_TEST_EXE"]).resolve()
            env = dict(os.environ, JEAN_DATA_DIR=folder, LOCALAPPDATA=folder, APPDATA=folder)

            def run(args, timeout=10, **kwargs):
                proc = subprocess.run(args, cwd=folder, env=env, text=True, encoding="utf-8",
                                      capture_output=True, timeout=timeout)
                return proc.stdout, proc.stderr if proc.returncode else ""

            self.assertFalse(run([exe, "memory", "add", "GitHub username is demo-one"])[1])
            parent = QWidget()
            parent._jean = run
            dialog = MemoryReview(parent, exe)
            dialog.show()

            def select(kind):
                deadline = time.monotonic() + 12
                while dialog.busy and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(0.01)
                self.assertFalse(dialog.busy)
                for index, item in enumerate(dialog.rows):
                    if item["kind"] == kind:
                        dialog.table.selectRow(index)
                        return item
                self.fail(dialog.status.text())

            def recall():
                return run([exe, "memory", "recall", "--personal", "--spoken", "GitHub"])[0]

            self.assertIn("demo-one", select("fact")["text"])
            with patch.object(QInputDialog, "getMultiLineText", return_value=("GitHub handle demo-two", True)):
                dialog.actions["correct"].click()
            self.assertIn("demo-two", select("fact")["text"])
            self.assertIn("demo-two", recall())
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                dialog.actions["undo"].click()
                self.assertIn("demo-one", select("fact")["text"])
                dialog.actions["forget"].click()
                select("forgotten fact")
                self.assertNotIn("demo-one", recall())
                dialog.actions["restore"].click()
                self.assertIn("demo-one", select("fact")["text"])
            self.assertEqual(sum(row["kind"] == "audit" for row in dialog.rows), 4)
            dialog.close()
            parent.close()


if __name__ == "__main__":
    unittest.main()
