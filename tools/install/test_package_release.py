from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import package_release as package


class WindowsPackagingTests(unittest.TestCase):
    def test_release_rejects_wrong_tag_before_build(self):
        with patch("sys.argv", ["package_release.py"]), \
             patch("subprocess.check_output", return_value="v0.0.0"), \
             patch("subprocess.run") as build:
            with self.assertRaisesRegex(SystemExit, "clean checkout"):
                package.windows_release()
            build.assert_not_called()

    def test_missing_or_mismatched_binary_stops_packaging(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "release").mkdir()
            with patch("sys.argv", ["package_release.py", "--candidate"]), \
                 patch.dict("os.environ", CARGO_TARGET_DIR=tmp), \
                 patch.object(package, "DIST", root), \
                 patch.object(package, "download"), patch.object(package, "extract_uv"), \
                 patch("subprocess.run"), patch("subprocess.check_output") as version:
                with self.assertRaisesRegex(SystemExit, "jean.exe"):
                    package.windows_release()
                (root / "release/jean.exe").touch()
                version.return_value = "jean old"
                with self.assertRaisesRegex(SystemExit, "jean.exe"):
                    package.windows_release()
                version.return_value = "jean " + package.VERSION
                with self.assertRaisesRegex(SystemExit, "jean-tray.exe"):
                    package.windows_release()
                self.assertFalse(list(root.glob("*.zip")))
