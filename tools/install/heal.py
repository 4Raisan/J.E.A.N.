"""Repair J.E.A.N. dependencies, then check each one again.

A failed check is repaired with no prompt. The same check runs again.
Only a required check that is still failing is printed, with what to do.
Other results are written to the log.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SUCCESS_TEXT = "J.E.A.N. dependencies ready\n"
FAILURE_HEADING = "J.E.A.N. could not repair a required dependency."


class RepairError(Exception):
    pass


def default_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "JEAN"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


class Machine:
    """The computer heal is allowed to touch. Tests replace this."""

    def platform(self) -> str:
        return "windows" if os.name == "nt" else "linux"

    def run(self, argv, cwd=None):
        try:
            return subprocess.run(
                argv,
                cwd=cwd,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=3600,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return subprocess.CompletedProcess(argv, 127, "", str(exc))

    def download(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme == "file":
            shutil.copyfile(urllib.request.url2pathname(parsed.path), dest)
            return
        request = urllib.request.Request(url, headers={"User-Agent": "JEAN-setup"})
        with urllib.request.urlopen(request, timeout=300) as response, dest.open("wb") as out:
            shutil.copyfileobj(response, out)

    def python_version(self):
        for argv in self._python_candidates():
            result = self.run(argv + ["-c", "import sys; print(sys.version_info[0], sys.version_info[1], sys.version_info[2])"])
            if result.returncode != 0:
                continue
            parts = result.stdout.split()
            if len(parts) >= 3 and all(part.isdigit() for part in parts[:3]):
                return tuple(int(part) for part in parts[:3])
        return None

    def _python_candidates(self):
        found = []
        if os.name == "nt":
            local = os.environ.get("LOCALAPPDATA")
            if local:
                installed = Path(local) / "Programs" / "Python" / "Python312" / "python.exe"
                if installed.is_file():
                    found.append([str(installed)])
            py = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "py.exe"
            if py.is_file():
                found.append([str(py), "-3"])
        for name in ("python3", "python"):
            path = shutil.which(name)
            if path:
                found.append([path])
        return found

    def browser_found(self) -> bool:
        if os.name == "nt":
            roots = [
                os.environ.get("PROGRAMFILES", ""),
                os.environ.get("PROGRAMFILES(X86)", ""),
                os.environ.get("LOCALAPPDATA", ""),
            ]
            relative = (
                r"Google\Chrome\Application\chrome.exe",
                r"Microsoft\Edge\Application\msedge.exe",
                r"BraveSoftware\Brave-Browser\Application\brave.exe",
            )
            for root in roots:
                if not root:
                    continue
                for name in relative:
                    if (Path(root) / name).is_file():
                        return True
            return False
        for name in ("google-chrome", "chromium", "microsoft-edge", "brave-browser"):
            if shutil.which(name):
                return True
        return False


@dataclass
class Item:
    id: str
    title: str
    critical: bool
    applicable: bool
    before_ok: bool
    repaired: bool
    after_ok: bool
    detail: str
    recommendation: str


class Context:
    def __init__(self, root: Path, data_dir: Path, machine: Machine):
        self.root = Path(root)
        self.data_dir = Path(data_dir)
        self.machine = machine
        self.platform = machine.platform()
        self.uv_path = None


def load_manifest(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def tail_text(result, limit=500) -> str:
    text = "\n".join(part.strip() for part in (result.stderr or "", result.stdout or "") if part and part.strip())
    text = text.strip()
    if not text:
        return f"exit code {result.returncode}"
    if len(text) > limit:
        return text[-limit:]
    return text


def runtime_python(ctx: Context) -> Path:
    runtime = ctx.data_dir / "runtime"
    if ctx.platform == "windows":
        return runtime / "Scripts" / "python.exe"
    return runtime / "bin" / "python"


def resolve_uv(ctx: Context):
    if ctx.uv_path and Path(ctx.uv_path).is_file():
        return str(ctx.uv_path)
    name = "uv.exe" if ctx.platform == "windows" else "uv"
    local = ctx.data_dir / "bin" / name
    if local.is_file():
        ctx.uv_path = local
        return str(local)
    found = shutil.which("uv")
    if found:
        ctx.uv_path = found
        return found
    return None


def uv_import_argv(uv, packages, statement, offline):
    argv = [uv, "run"]
    if offline:
        argv.append("--offline")
    argv += ["--python", "3.12", "--no-project"]
    for package in packages:
        argv += ["--with", package]
    argv += ["python", "-c", statement]
    return argv


def whisper_model_path(ctx: Context) -> Path:
    return (
        ctx.root
        / "9 - Local Whisper and Windows Speech"
        / "data"
        / "models"
        / "whisper"
        / "base.en"
        / "model.bin"
    )


def check_files(dep, ctx: Context):
    missing = [rel for rel in dep["check"]["paths"] if not (ctx.root / rel).is_file()]
    if missing:
        return False, "missing " + ", ".join(missing)
    return True, "present"


def check_python(dep, ctx: Context):
    found = ctx.machine.python_version()
    need = tuple(dep["check"]["version"])
    if found is None:
        return False, "Python was not found"
    if found < need:
        found_text = ".".join(str(part) for part in found)
        need_text = ".".join(str(part) for part in need)
        return False, f"Python {found_text} is older than {need_text}"
    return True, "Python " + ".".join(str(part) for part in found)


def check_uv(dep, ctx: Context):
    uv = resolve_uv(ctx)
    if not uv:
        return False, "uv was not found"
    result = ctx.machine.run([uv, "--version"])
    if result.returncode != 0:
        return False, tail_text(result)
    return True, (result.stdout or result.stderr or "uv").strip().splitlines()[0]


def check_runtime(dep, ctx: Context):
    python = runtime_python(ctx)
    if not python.is_file():
        return False, f"runtime Python is missing at {python}"
    result = ctx.machine.run([str(python), "-c", "import sys"])
    if result.returncode != 0:
        return False, tail_text(result)
    return True, str(python)


def check_import(dep, ctx: Context):
    python = runtime_python(ctx)
    if not python.is_file():
        return False, f"runtime Python is missing at {python}"
    statement = "import " + ", ".join(dep["check"]["modules"])
    result = ctx.machine.run([str(python), "-c", statement])
    if result.returncode != 0:
        return False, tail_text(result)
    return True, "import ok"


def check_uv_import(dep, ctx: Context):
    uv = resolve_uv(ctx)
    if not uv:
        return False, "uv was not found"
    spec = dep["check"]
    result = ctx.machine.run(uv_import_argv(uv, spec["packages"], spec["statement"], offline=True))
    if result.returncode != 0:
        return False, tail_text(result)
    return True, "import ok"


def check_whisper(dep, ctx: Context):
    path = whisper_model_path(ctx)
    if path.is_file():
        return True, str(path)
    return False, f"{path} does not exist"


def check_groups(dep, ctx: Context):
    missing = []
    for group in dep["check"]["groups"]:
        if not any((ctx.root / rel).is_file() for rel in group):
            missing.append(group[0])
    if missing:
        return False, "missing " + ", ".join(missing)
    return True, "present"


def check_project2(dep, ctx: Context):
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return False, "APPDATA is not set"
    root = Path(appdata) / "VoiceAssistant" / "models"
    for name in ("asr", "asr2"):
        folder = root / name
        tokens = list(folder.rglob("tokens.txt")) if folder.is_dir() else []
        if len(tokens) != 1:
            return False, f"Expected one model under {folder}"
        model_dir = tokens[0].parent
        for key in ("encoder", "decoder", "joiner"):
            if not any(model_dir.glob(f"{key}*.int8.onnx")):
                return False, f"missing {key}*.int8.onnx under {model_dir}"
    return True, str(root)


def check_browser(dep, ctx: Context):
    if ctx.machine.browser_found():
        return True, "installed browser found"
    return False, "Chrome, Edge, and Brave were not found"


CHECKS = {
    "files": check_files,
    "python-at-least": check_python,
    "uv-ready": check_uv,
    "runtime-python": check_runtime,
    "python-import": check_import,
    "uv-import": check_uv_import,
    "whisper-model": check_whisper,
    "all-groups": check_groups,
    "project2-models": check_project2,
    "browser": check_browser,
}


def download_verified(machine: Machine, url: str, dest: Path, sha256: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    try:
        machine.download(url, partial)
        digest = hashlib.sha256(partial.read_bytes()).hexdigest()
        if digest != sha256:
            raise RepairError(f"checksum mismatch for {url}")
        partial.replace(dest)
    except RepairError:
        partial.unlink(missing_ok=True)
        raise
    except Exception as exc:
        partial.unlink(missing_ok=True)
        raise RepairError(str(exc)) from exc


def extract_archive(archive: Path, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    name = archive.name.lower()
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(dest)
        return
    if name.endswith(".tar.gz") or name.endswith(".tgz"):
        with tarfile.open(archive, "r:gz") as bundle:
            bundle.extractall(dest, filter="data")
        return
    raise RepairError(f"cannot unpack {archive.name}")


def find_named(root: Path, names: set[str]):
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if name in names:
                return Path(dirpath) / name
    return None


def repair_python(dep, ctx: Context):
    if ctx.platform == "windows":
        spec = dep["repair"]["windows"]
        dest = ctx.data_dir / "cache" / "python-installer.exe"
        download_verified(ctx.machine, spec["url"], dest, spec["sha256"])
        result = ctx.machine.run([str(dest), *spec["args"]])
        if result.returncode != 0:
            raise RepairError(tail_text(result))
        return
    uv = resolve_uv(ctx)
    if not uv:
        raise RepairError("Python 3.12 was not found and uv is not available to install one")
    result = ctx.machine.run([uv, "python", "install", "3.12"])
    if result.returncode != 0:
        raise RepairError(tail_text(result))


def repair_uv(dep, ctx: Context):
    name = "uv.exe" if ctx.platform == "windows" else "uv"
    dest = ctx.data_dir / "bin" / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    bundle = ctx.root / dep["repair"]["bundle"][ctx.platform]
    if bundle.is_file():
        shutil.copyfile(bundle, dest)
    else:
        spec = dep["repair"]["download"][ctx.platform]
        archive = ctx.data_dir / "cache" / Path(urllib.parse.urlparse(spec["url"]).path).name
        download_verified(ctx.machine, spec["url"], archive, spec["sha256"])
        extract_dir = ctx.data_dir / "cache" / "uv-extract"
        extract_archive(archive, extract_dir)
        found = find_named(extract_dir, {"uv", "uv.exe"})
        if found is None:
            raise RepairError("the uv archive did not contain uv")
        shutil.copyfile(found, dest)
    if ctx.platform != "windows":
        dest.chmod(0o755)
    ctx.uv_path = dest


def repair_venv(dep, ctx: Context):
    uv = resolve_uv(ctx)
    if not uv:
        raise RepairError("uv is not available to create the runtime")
    runtime = ctx.data_dir / "runtime"
    python = runtime_python(ctx)
    if runtime.exists() and not python.is_file():
        shutil.rmtree(runtime)
    result = ctx.machine.run([uv, "venv", "--python", "3.12", str(runtime)])
    if result.returncode != 0:
        raise RepairError(tail_text(result))


def repair_pip(dep, ctx: Context):
    uv = resolve_uv(ctx)
    python = runtime_python(ctx)
    if not uv or not python.is_file():
        raise RepairError("the runtime is not ready")
    packages = dep["repair"]["packages"]
    wheels = dep["repair"].get("wheels")
    wheel_dir = ctx.root / wheels if wheels else None
    bundled = (
        dep["size"] == "small"
        and wheel_dir is not None
        and wheel_dir.is_dir()
        and any(wheel_dir.glob("*.whl"))
    )

    def install(offline):
        argv = [uv, "pip", "install", "--python", str(python)]
        if offline:
            argv += ["--offline", "--find-links", str(wheel_dir)]
        argv += packages
        return ctx.machine.run(argv)

    if bundled:
        result = install(True)
        if result.returncode == 0:
            return
    result = install(False)
    if result.returncode != 0:
        raise RepairError(tail_text(result))


def repair_uv_warm(dep, ctx: Context):
    uv = resolve_uv(ctx)
    if not uv:
        raise RepairError("uv was not found")
    spec = dep["check"]
    result = ctx.machine.run(uv_import_argv(uv, spec["packages"], spec["statement"], offline=False))
    if result.returncode != 0:
        raise RepairError(tail_text(result))


def repair_whisper(dep, ctx: Context):
    uv = resolve_uv(ctx)
    if not uv:
        raise RepairError("uv was not found")
    speech = ctx.root / "9 - Local Whisper and Windows Speech" / "speech.py"
    argv = [uv, "run", "--python", "3.12", "--no-project"]
    for package in dep["repair"]["packages"]:
        argv += ["--with", package]
    argv += ["python", str(speech), "--setup"]
    result = ctx.machine.run(argv, cwd=speech.parent)
    if result.returncode != 0:
        raise RepairError(tail_text(result))


def repair_download_file(dep, ctx: Context):
    spec = dep["repair"]
    download_verified(ctx.machine, spec["url"], ctx.root / spec["dest"], spec["sha256"])


REPAIRS = {
    "none": None,
    "python-installer": repair_python,
    "uv-binary": repair_uv,
    "uv-venv": repair_venv,
    "pip": repair_pip,
    "uv-warm": repair_uv_warm,
    "whisper-setup": repair_whisper,
    "download-file": repair_download_file,
}


def run_heal(manifest: dict, root: Path, data_dir: Path, machine: Machine) -> list[Item]:
    ctx = Context(root, data_dir, machine)
    items = []
    for dep in manifest["dependencies"]:
        applicable = ctx.platform in dep["platforms"]
        if not applicable:
            items.append(Item(
                dep["id"], dep["title"], dep["critical"], False,
                False, False, True, "skipped on this system", dep["recommendation"],
            ))
            continue
        if dep["id"] in {"whisper-packages", "whisper-model", "rapidocr"} and os.getenv("JEAN_SETUP_EXTRAS") != "1":
            items.append(Item(dep["id"], dep["title"], False, False, False, False, True,
                              "set JEAN_SETUP_EXTRAS=1 to install", dep["recommendation"]))
            continue
        before_ok, detail = CHECKS[dep["check"]["kind"]](dep, ctx)
        repaired = False
        repair_error = ""
        if not before_ok and REPAIRS[dep["repair"]["kind"]] is not None:
            try:
                REPAIRS[dep["repair"]["kind"]](dep, ctx)
                repaired = True
            except RepairError as exc:
                repair_error = str(exc)
            after_ok, detail = CHECKS[dep["check"]["kind"]](dep, ctx)
        else:
            after_ok = before_ok
        if not after_ok and repair_error:
            detail = f"{detail} ({repair_error})"
        items.append(Item(
            dep["id"], dep["title"], dep["critical"], True,
            before_ok, repaired, after_ok, detail, dep["recommendation"],
        ))
    return items


def failure_text(items: list[Item], log_path: Path) -> str:
    lines = [FAILURE_HEADING, ""]
    for item in items:
        if not (item.applicable and item.critical and not item.after_ok):
            continue
        lines.append(item.title)
        lines.append(f"  Check still failing: {item.detail}")
        lines.append(f"  What to do: {item.recommendation}")
        lines.append("")
    lines.append(f"Log: {log_path}")
    return "\n".join(lines) + "\n"


def write_log(items: list[Item], log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = [f"{stamp} J.E.A.N. dependency repair"]
    for item in items:
        if not item.applicable:
            state = "skipped"
        elif item.after_ok and item.repaired:
            state = "repaired"
        elif item.after_ok:
            state = "ok"
        elif item.critical:
            state = "failed"
        else:
            state = "optional"
        lines.append(f"[{state}] {item.title} — {item.detail}")
        if not item.after_ok and item.applicable:
            lines.append(f"  what to do: {item.recommendation}")
    lines.append("")
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def critical_failures(items: list[Item]) -> list[Item]:
    return [item for item in items if item.applicable and item.critical and not item.after_ok]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Repair J.E.A.N. dependencies and check them again.")
    parser.add_argument("--root", type=Path, default=repo_root())
    parser.add_argument("--manifest", type=Path, default=Path(__file__).resolve().parent / "dependencies.json")
    parser.add_argument("--data-dir", type=Path, default=default_data_dir())
    parser.add_argument("--log", type=Path)
    args = parser.parse_args(argv)
    log_path = args.log or (args.data_dir / "heal.log")
    error_path = args.data_dir / "heal-error.txt"
    items = run_heal(load_manifest(args.manifest), args.root, args.data_dir, Machine())
    write_log(items, log_path)
    failed = critical_failures(items)
    if not failed:
        error_path.unlink(missing_ok=True)
        sys.stdout.write(SUCCESS_TEXT)
        return 0
    text = failure_text(items, log_path)
    error_path.parent.mkdir(parents=True, exist_ok=True)
    error_path.write_text(text, encoding="utf-8")
    sys.stdout.write(text)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
