"""Run directly on Windows after packaging. Uses disposable profiles and no microphone."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
VERSION = (HERE / "VERSION").read_text().strip()
DIST = HERE.parents[1] / "dist"


def desktop(root):
    from PyQt6.QtCore import QSettings, QTimer
    from PyQt6.QtWidgets import QApplication

    folder = root / "tools/jean-desktop"
    sys.path.insert(0, str(folder))
    profile = Path(os.environ["JEAN_DATA_DIR"])
    ini = QSettings(str(profile / "desktop.ini"), QSettings.Format.IniFormat)
    ini.setValue("wake_enabled", False)
    ini.setValue("speak_replies", False)
    ini.sync()
    import PyQt6.QtCore as core
    class TestSettings(QSettings):
        def __init__(self, *args):
            super().__init__(ini.fileName(), QSettings.Format.IniFormat)

    core.QSettings = TestSettings
    import first_guide
    first_guide.maybe_show = lambda window: None

    original = QApplication.exec

    def exercise():
        app = QApplication.instance()
        window = next(w for w in app.topLevelWidgets() if type(w).__name__ == "Overlay")
        assert window.isVisible()
        window.show_settings()
        assert window.settings_dialog.isVisible()
        window.settings_dialog.close()
        window.entry.setText("What time is it?")
        window.submit()
        assert window.title.text() == "Device time", window.title.text()
        assert ":" in window.detail.text()
        print("Settings and clock OK", flush=True)
        (profile / "clock-ok").touch()
        window.close()
        app.quit()

    def start():
        QTimer.singleShot(200, exercise)
        return original()

    QApplication.exec = staticmethod(start)


def smoke():
    prefix = f"J.E.A.N.-{VERSION}"
    artifacts = [DIST / f"{prefix}-portable.zip", DIST / f"{prefix}-setup.exe"]
    expected = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}" for f in artifacts]
    assert (DIST / "SHA256SUMS.txt").read_text().splitlines() == expected
    with tempfile.TemporaryDirectory(prefix="JEAN smoke ") as tmp:
        base = Path(tmp)
        portable, installed = base / "J.E.A.N.", base / "Installed"
        with zipfile.ZipFile(artifacts[0]) as archive:
            assert archive.testzip() is None
            archive.extractall(base)
        subprocess.run([artifacts[1], "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                        "/NOICONS", "/JEANSMOKE=1", f"/DIR={installed}"], check=True, timeout=120)
        for f in portable.rglob("*"):
            if f.is_file():
                assert f.read_bytes() == (installed / f.relative_to(portable)).read_bytes(), f
        for root in (portable, installed):
            print("Testing", root.name, flush=True)
            local = base / (root.name + " profile")
            data = local / "JEAN"
            data.mkdir(parents=True)
            env = dict(os.environ, LOCALAPPDATA=str(local), APPDATA=str(local),
                       JEAN_DATA_DIR=str(data),
                       QT_QPA_PLATFORM="offscreen", JEAN_SETUP_EXTRAS="0")
            env.pop("JEAN_EXE", None)
            for name in ("jean", "jean-tray"):
                assert subprocess.check_output([root / (name + ".exe"), "--version"],
                                               env=env, text=True).strip() == f"{name} {VERSION}"
            # Load the test driver only in the launched Qt process. The real CMD,
            # PowerShell bootstrap, runtime selection and application entry point all run.
            (local / "sitecustomize.py").write_text(
                "import sys, runpy, pathlib\n"
                "if pathlib.Path(sys.argv[0]).name == 'jean-desktop.py':\n"
                f"    runpy.run_path({str(Path(__file__).resolve())!r})['desktop'](pathlib.Path({str(root)!r}))\n"
            )
            env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(local), os.getenv("JEAN_TEST_QT_DIR")]))
            for attempt in (1, 2):
                marker = data / "clock-ok"
                marker.unlink(missing_ok=True)
                subprocess.run(["cmd.exe", "/d", "/c", "call", "Open JEAN Desktop.cmd"],
                               cwd=root, env=env, stdin=subprocess.DEVNULL, check=True, timeout=1200)
                assert marker.is_file(), "desktop did not complete the clock request"
                print("Launch", attempt, "passed", flush=True)


if __name__ == "__main__":
    smoke()
