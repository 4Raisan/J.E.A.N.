"""Build the J.E.A.N. setup and portable packages for this version.

Windows executables are not produced here. The Windows files are the Inno
script plus the payload. The Linux file is a setup script.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSTALL = Path(__file__).resolve().parent
DIST = ROOT / "dist"
VERSION = (INSTALL / "VERSION").read_text(encoding="utf-8").strip()
PREFIX = f"J.E.A.N.-{VERSION}"

COPY_FILES = [
    "Open JEAN Desktop.cmd",
    "Open JEAN.cmd",
    "config/defaults.toml",
    "config/tools.example.toml",
    "bundled/README.txt",
]
COPY_DIRS = [
    "tools/install",
    "tools/jean-desktop",
    "tools/ocr-sidecar",
    "9 - Local Whisper and Windows Speech",
    "2 - Streaming Dictation",
]
SMALL_PACKAGES = ["keyring", "websockets>=14"]


def load_uv_spec():
    manifest = json.loads((INSTALL / "dependencies.json").read_text(encoding="utf-8"))
    dep = next(item for item in manifest["dependencies"] if item["id"] == "uv")
    return dep["repair"]["download"]


def download(url: str, dest: Path, sha256: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "JEAN-setup"})
    with urllib.request.urlopen(request, timeout=300) as response:
        data = response.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        raise SystemExit(f"checksum mismatch for {url}: {digest}")
    dest.write_bytes(data)


def extract_uv(archive: Path, dest_dir: Path) -> Path:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(dest_dir)
    else:
        with tarfile.open(archive, "r:gz") as bundle:
            bundle.extractall(dest_dir, filter="data")
    for path in dest_dir.rglob("*"):
        if path.is_file() and path.name in {"uv", "uv.exe"}:
            return path
    raise SystemExit(f"{archive} did not contain uv")


def skip(path: Path) -> bool:
    if "__pycache__" in path.parts or path.suffix == ".pyc":
        return True
    whisper = "9 - Local Whisper and Windows Speech"
    return whisper in path.parts and "data" in path.parts


def copy_tree(src: Path, dest: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(src):
        current = Path(dirpath)
        dirnames[:] = [name for name in dirnames if not skip(current / name)]
        for name in filenames:
            source = current / name
            if skip(source):
                continue
            target = dest / source.relative_to(src)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def stage_app(platform: str, uv_binary: Path, wheels: Path) -> Path:
    app = DIST / f"stage-{platform}" / "J.E.A.N."
    if app.parent.exists():
        shutil.rmtree(app.parent)
    app.mkdir(parents=True)
    for relative in COPY_FILES:
        source = ROOT / relative
        target = app / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    for relative in COPY_DIRS:
        copy_tree(ROOT / relative, app / relative)
    bundled_uv = app / "bundled" / "uv"
    bundled_uv.mkdir(parents=True)
    shutil.copy2(uv_binary, bundled_uv / uv_binary.name)
    bundled_wheels = app / "bundled" / "wheels"
    if bundled_wheels.exists():
        shutil.rmtree(bundled_wheels)
    shutil.copytree(wheels, bundled_wheels)
    return app


def download_wheels(uv: Path, dest: Path, platform: str) -> None:
    """Resolve wheels for that operating system, then save the files.

    pip's own resolver keeps the Linux keyring backend even when asked for
    Windows. uv's resolver selects pywin32-ctypes on Windows and
    SecretStorage on Linux, which is what each runtime can import offline.
    """
    requirements_in = dest.parent / f"{platform}.in"
    requirements = dest.parent / f"{platform}.txt"
    requirements_in.write_text("keyring\nwebsockets>=14\n", encoding="utf-8")
    subprocess.check_call([
        str(uv), "pip", "compile",
        "--python-platform", platform,
        "--python-version", "3.12",
        "--no-header",
        "-o", str(requirements),
        str(requirements_in),
    ])
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    command = [
        sys.executable, "-m", "pip", "download",
        "--dest", str(dest),
        "--only-binary=:all:",
        "--python-version", "312",
        "--implementation", "cp",
        "-r", str(requirements),
    ]
    if platform == "windows":
        command += ["--platform", "win_amd64"]
    subprocess.check_call(command)
    if not any(dest.glob("*.whl")):
        raise SystemExit(f"no wheels downloaded for {platform}")
    if platform == "windows" and not any(dest.glob("pywin32_ctypes*.whl")):
        raise SystemExit("Windows keyring wheels are missing pywin32-ctypes")
    if platform == "linux" and not any(dest.glob("secretstorage*.whl")):
        raise SystemExit("Linux keyring wheels are missing SecretStorage")


def write_zip(app: Path, dest: Path, extra: dict[str, str]) -> None:
    if dest.exists():
        dest.unlink()
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(app.rglob("*")):
            if path.is_file():
                archive.write(path, Path("J.E.A.N.") / path.relative_to(app))
        for name, text in extra.items():
            archive.writestr(f"J.E.A.N./{name}", text.replace("\n", "\r\n"))


def write_linux_setup(app: Path, dest: Path) -> None:
    header = """#!/bin/sh
set -eu
PAYLOAD_SKIP=000000000000
dest="${JEAN_SETUP_DIR:-$HOME/.local/share/JEAN/app}"
mkdir -p "$dest"
tail -c +"$PAYLOAD_SKIP" "$0" | tar -xzf - -C "$dest"
exec /bin/sh "$dest/tools/install/bootstrap.sh"
"""
    if len("000000000000") != 12:
        raise SystemExit("payload offset width drifted")
    blob = io.BytesIO()
    with tarfile.open(fileobj=blob, mode="w:gz") as archive:
        for path in sorted(app.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=str(path.relative_to(app)), recursive=False)
    payload = blob.getvalue()
    encoded = header.encode("utf-8")
    skip = len(encoded) + 1
    encoded = encoded.replace(b"000000000000", f"{skip:012d}".encode("ascii"), 1)
    if len(encoded) + 1 != skip:
        raise SystemExit("setup script header changed size when the offset was written")
    dest.write_bytes(encoded + payload)
    dest.chmod(0o755)


SETUP_CMD = """@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\\install\\bootstrap.ps1"
exit /b %errorlevel%
"""


def portable_cmd() -> str:
    return (ROOT / "Open JEAN Desktop.cmd").read_text(encoding="utf-8")


def main() -> None:
    DIST.mkdir(parents=True, exist_ok=True)
    cache = DIST / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    specs = load_uv_spec()
    windows_archive = cache / "uv-windows.zip"
    linux_archive = cache / "uv-linux.tar.gz"
    download(specs["windows"]["url"], windows_archive, specs["windows"]["sha256"])
    download(specs["linux"]["url"], linux_archive, specs["linux"]["sha256"])
    windows_uv = extract_uv(windows_archive, cache / "uv-windows")
    linux_uv = extract_uv(linux_archive, cache / "uv-linux")
    windows_wheels = cache / "wheels-windows"
    linux_wheels = cache / "wheels-linux"
    download_wheels(linux_uv, windows_wheels, "windows")
    download_wheels(linux_uv, linux_wheels, "linux")
    windows_app = stage_app("windows", windows_uv, windows_wheels)
    linux_app = stage_app("linux", linux_uv, linux_wheels)
    setup_zip = DIST / f"{PREFIX}-setup.zip"
    portable_zip = DIST / f"{PREFIX}-portable.zip"
    setup_sh = DIST / f"{PREFIX}-setup.sh"
    write_zip(windows_app, setup_zip, {f"{PREFIX}-setup.cmd": SETUP_CMD})
    write_zip(windows_app, portable_zip, {f"{PREFIX}-portable.cmd": portable_cmd()})
    write_linux_setup(linux_app, setup_sh)
    for path in (setup_zip, portable_zip, setup_sh):
        print(f"{path} {path.stat().st_size}")


if __name__ == "__main__":
    main()
