"""The repair runs before any error is shown, and a passing check is quiet."""

import hashlib
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import heal  # noqa: E402


def completed(argv, code=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(argv, code, stdout, stderr)


class ScriptedMachine(heal.Machine):
    def __init__(self, platform="linux"):
        self.platform_name = platform
        self.calls = []
        self.downloads = []
        self.blobs = {}
        self.version = (3, 12, 3)
        self.browser = False

    def platform(self):
        return self.platform_name

    def run(self, argv, cwd=None):
        self.calls.append(list(argv))
        return completed(argv)

    def download(self, url, dest):
        self.downloads.append(url)
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        Path(dest).write_bytes(self.blobs[url])

    def python_version(self):
        return self.version

    def browser_found(self):
        return self.browser


def dep(**kwargs):
    base = {
        "critical": True,
        "size": "small",
        "platforms": ["linux", "windows"],
        "needed_because": "test",
        "recommendation": "Do the named fix, then start J.E.A.N. again.",
    }
    base.update(kwargs)
    return base


class HealTests(unittest.TestCase):
    def test_a_missing_file_is_downloaded_and_checked_again(self):
        payload = b"ready"
        digest = hashlib.sha256(payload).hexdigest()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "payload.bin"
            source.write_bytes(payload)
            manifest = {"version": "0.1.0-beta.3", "dependencies": [dep(
                id="sample",
                title="Sample file",
                size="large",
                check={"kind": "files", "paths": ["sample.txt"]},
                repair={
                    "kind": "download-file",
                    "url": source.as_uri(),
                    "sha256": digest,
                    "dest": "sample.txt",
                },
            )]}
            machine = heal.Machine()
            items = heal.run_heal(manifest, root, root / "data", machine)
            self.assertTrue((root / "sample.txt").is_file())
            self.assertEqual((root / "sample.txt").read_bytes(), payload)
            self.assertTrue(items[0].repaired)
            self.assertTrue(items[0].after_ok)
            text = heal.failure_text(items, root / "data" / "heal.log")
            self.assertEqual(heal.critical_failures(items), [])
            self.assertNotIn("Sample file", text)

    def test_a_bad_checksum_keeps_the_failure_and_names_the_fix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "payload.bin"
            source.write_bytes(b"not-the-file")
            manifest = {"version": "0.1.0-beta.3", "dependencies": [dep(
                id="sample",
                title="Sample file",
                size="large",
                check={"kind": "files", "paths": ["sample.txt"]},
                repair={
                    "kind": "download-file",
                    "url": source.as_uri(),
                    "sha256": "0" * 64,
                    "dest": "sample.txt",
                },
            )]}
            items = heal.run_heal(manifest, root, root / "data", heal.Machine())
            self.assertFalse((root / "sample.txt").exists())
            self.assertFalse(items[0].after_ok)
            text = heal.failure_text(items, root / "heal.log")
            self.assertIn(heal.FAILURE_HEADING, text)
            self.assertIn("Sample file", text)
            self.assertIn("What to do:", text)
            self.assertIn(items[0].recommendation, text)
            self.assertNotIn("?", text)
            self.assertNotIn("Y/N", text.lower())

    def test_an_optional_failure_is_logged_and_not_shown(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            manifest = {"version": "0.1.0-beta.3", "dependencies": [dep(
                id="extra",
                title="Extra tool",
                critical=False,
                check={"kind": "files", "paths": ["missing.txt"]},
                repair={"kind": "none"},
                recommendation="Install the extra tool if you use that feature.",
            )]}
            items = heal.run_heal(manifest, root, root / "data", heal.Machine())
            log = root / "heal.log"
            heal.write_log(items, log)
            self.assertEqual(heal.critical_failures(items), [])
            self.assertIn("Extra tool", log.read_text(encoding="utf-8"))
            self.assertIn("Install the extra tool", log.read_text(encoding="utf-8"))
            self.assertEqual(heal.SUCCESS_TEXT.strip(), "J.E.A.N. dependencies ready")

    def test_a_windows_only_dependency_is_skipped_on_linux(self):
        manifest = {"version": "0.1.0-beta.3", "dependencies": [dep(
            id="win",
            title="Windows binary",
            platforms=["windows"],
            check={"kind": "files", "paths": ["jean.exe"]},
            repair={"kind": "none"},
        )]}
        machine = ScriptedMachine("linux")
        items = heal.run_heal(manifest, Path("."), Path("."), machine)
        self.assertFalse(items[0].applicable)
        self.assertEqual(heal.critical_failures(items), [])
        self.assertEqual(machine.downloads, [])

    def test_a_file_that_is_already_present_is_not_downloaded_again(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "sample.txt").write_text("here", encoding="utf-8")
            manifest = {"version": "0.1.0-beta.3", "dependencies": [dep(
                id="sample",
                title="Sample file",
                size="large",
                check={"kind": "files", "paths": ["sample.txt"]},
                repair={
                    "kind": "download-file",
                    "url": "file:///does-not-exist",
                    "sha256": "ab" * 32,
                    "dest": "sample.txt",
                },
            )]}
            machine = ScriptedMachine()
            items = heal.run_heal(manifest, root, root / "data", machine)
            self.assertTrue(items[0].before_ok)
            self.assertFalse(items[0].repaired)
            self.assertEqual(machine.downloads, [])

    def test_a_small_package_installs_from_the_bundled_wheels(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wheels = root / "bundled" / "wheels"
            wheels.mkdir(parents=True)
            (wheels / "keyring.whl").write_bytes(b"wheel")
            runtime = root / "data" / "runtime" / "bin"
            runtime.mkdir(parents=True)
            (runtime / "python").write_text("", encoding="utf-8")
            uv_dir = root / "data" / "bin"
            uv_dir.mkdir(parents=True)
            (uv_dir / "uv").write_text("", encoding="utf-8")
            seen = {"installed": False}

            class PipMachine(ScriptedMachine):
                def run(self, argv, cwd=None):
                    self.calls.append(list(argv))
                    if "--offline" in argv:
                        seen["installed"] = True
                        return completed(argv)
                    if argv[-2:] == ["-c", "import keyring"]:
                        code = 0 if seen["installed"] else 1
                        return completed(argv, code, stderr="" if code == 0 else "No module named keyring")
                    if argv[-2:] == ["-c", "import sys"]:
                        return completed(argv)
                    return completed(argv, 1, stderr="unexpected")

            machine = PipMachine()
            manifest = {"version": "0.1.0-beta.3", "dependencies": [dep(
                id="keyring",
                title="keyring",
                check={"kind": "python-import", "modules": ["keyring"]},
                repair={"kind": "pip", "packages": ["keyring"], "wheels": "bundled/wheels"},
            )]}
            items = heal.run_heal(manifest, root, root / "data", machine)
            self.assertTrue(items[0].after_ok)
            offline = [call for call in machine.calls if "--offline" in call]
            self.assertTrue(offline)
            self.assertTrue(any("keyring" in part for part in offline[0]))
            self.assertFalse(any(
                "pip" in call and "--offline" not in call and "install" in call
                for call in machine.calls
            ))

    def test_a_large_package_is_fetched_while_setup_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / "data" / "runtime" / "Scripts"
            runtime.mkdir(parents=True)
            (runtime / "python.exe").write_text("", encoding="utf-8")
            uv_dir = root / "data" / "bin"
            uv_dir.mkdir(parents=True)
            (uv_dir / "uv.exe").write_text("", encoding="utf-8")
            seen = {"installed": False}

            class PipMachine(ScriptedMachine):
                def run(self, argv, cwd=None):
                    self.calls.append(list(argv))
                    if "pip" in argv and "install" in argv:
                        seen["installed"] = True
                        return completed(argv)
                    if argv[-2:] == ["-c", "import PyQt6"]:
                        code = 0 if seen["installed"] else 1
                        return completed(argv, code, stderr="" if code == 0 else "missing")
                    return completed(argv)

            machine = PipMachine("windows")
            manifest = {"version": "0.1.0-beta.3", "dependencies": [dep(
                id="pyqt6",
                title="PyQt6",
                size="large",
                platforms=["windows"],
                check={"kind": "python-import", "modules": ["PyQt6"]},
                repair={"kind": "pip", "packages": ["PyQt6"], "wheels": "bundled/wheels"},
            )]}
            items = heal.run_heal(manifest, root, root / "data", machine)
            self.assertTrue(items[0].after_ok)
            install = next(call for call in machine.calls if "install" in call)
            self.assertNotIn("--offline", install)
            self.assertIn("PyQt6", install)

    def test_an_offline_import_is_warmed_and_then_checked_offline(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            warmed = {"done": False}

            class UvMachine(ScriptedMachine):
                def run(self, argv, cwd=None):
                    self.calls.append(list(argv))
                    if argv[1:2] == ["--version"]:
                        return completed(argv, stdout="uv 0.13.15\n")
                    if "--offline" in argv:
                        code = 0 if warmed["done"] else 1
                        return completed(argv, code, stderr="" if code == 0 else "not cached")
                    warmed["done"] = True
                    return completed(argv)

            machine = UvMachine()
            (root / "data" / "bin").mkdir(parents=True)
            uv = root / "data" / "bin" / "uv"
            uv.write_text("", encoding="utf-8")
            manifest = {"version": "0.1.0-beta.3", "dependencies": [dep(
                id="capture",
                title="Microphone capture packages",
                size="large",
                check={
                    "kind": "uv-import",
                    "packages": ["sounddevice==0.5.6", "numpy==2.5.4"],
                    "statement": "import sounddevice, numpy",
                },
                repair={"kind": "uv-warm"},
            )]}
            items = heal.run_heal(manifest, root, root / "data", machine)
            self.assertTrue(items[0].repaired)
            self.assertTrue(items[0].after_ok)
            offline_at = [index for index, call in enumerate(machine.calls) if "--offline" in call]
            online_at = [
                index for index, call in enumerate(machine.calls)
                if "run" in call and "--offline" not in call
            ]
            self.assertEqual(offline_at, [0, 2])
            self.assertEqual(online_at, [1])

    def test_the_shipped_manifest_covers_every_runtime_dependency(self):
        manifest = json.loads((HERE / "dependencies.json").read_text(encoding="utf-8"))
        version = (HERE / "VERSION").read_text(encoding="utf-8").strip()
        self.assertEqual(manifest["version"], version)
        self.assertEqual(version, "0.1.0-beta.3")
        ids = [dep["id"] for dep in manifest["dependencies"]]
        self.assertEqual(len(ids), len(set(ids)))
        required = {
            "desktop-files", "python", "uv", "runtime", "keyring", "websockets",
            "pyqt6", "voice-capture", "whisper-packages", "whisper-model",
            "rapidocr", "project2-models", "windows-binaries", "installed-browser",
        }
        self.assertEqual(set(ids), required)
        for dep in manifest["dependencies"]:
            self.assertIn(dep["size"], {"small", "large"})
            self.assertTrue(set(dep["platforms"]) <= {"windows", "linux"})
            self.assertIn(dep["check"]["kind"], heal.CHECKS)
            self.assertIn(dep["repair"]["kind"], heal.REPAIRS)
            self.assertNotIn("?", dep["recommendation"])
            self.assertTrue(dep["recommendation"])
        by_id = {dep["id"]: dep for dep in manifest["dependencies"]}
        self.assertEqual(by_id["keyring"]["size"], "small")
        self.assertEqual(by_id["keyring"]["repair"]["wheels"], "bundled/wheels")
        self.assertEqual(by_id["whisper-model"]["size"], "large")
        self.assertEqual(by_id["pyqt6"]["size"], "large")
        self.assertEqual(by_id["pyqt6"]["platforms"], ["windows"])
        self.assertFalse(by_id["installed-browser"]["critical"])
        self.assertEqual(by_id["installed-browser"]["repair"]["kind"], "none")
        self.assertEqual(by_id["windows-binaries"]["repair"]["kind"], "none")
        self.assertTrue(by_id["windows-binaries"]["critical"])
        self.assertEqual(by_id["project2-models"]["repair"]["kind"], "none")
        capture = by_id["voice-capture"]["check"]["packages"]
        self.assertEqual(capture, ["sounddevice==0.5.6", "numpy==2.5.4"])
        whisper = by_id["whisper-packages"]["check"]["packages"]
        self.assertEqual(whisper, ["faster-whisper==1.2.1", "scipy", "sounddevice"])
        self.assertNotIn("input(", (HERE / "heal.py").read_text(encoding="utf-8"))

    def test_jean_exe_uses_a_file_that_is_already_there(self):
        spec = importlib.util.spec_from_file_location(
            "jean_exe", HERE.parent / "jean-desktop" / "jean_exe.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            built = root / "target" / "release" / "jean.exe"
            built.parent.mkdir(parents=True)
            built.write_bytes(b"")
            self.assertEqual(module.find_jean_executable(root), built)
            beside = root / "jean.exe"
            beside.write_bytes(b"")
            self.assertEqual(module.find_jean_executable(root), beside)
            empty = root / "empty"
            empty.mkdir()
            self.assertEqual(
                module.find_jean_executable(empty),
                empty / "target" / "debug" / "jean.exe",
            )


if __name__ == "__main__":
    unittest.main()
