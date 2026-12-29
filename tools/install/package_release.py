"""Build the Windows installer and ZIP, or the Linux setup script."""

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
    if dest.is_file() and hashlib.sha256(dest.read_bytes()).hexdigest() == sha256:
        return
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


def windows_release():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate", action="store_true", help="allow local untagged builds")
    parser.add_argument("--wheel-cache", type=Path)
    args = parser.parse_args()
    if not args.candidate:
        tag = subprocess.check_output(["git", "describe", "--tags", "--exact-match"], text=True).strip()
        if tag != "v" + VERSION or subprocess.check_output(["git", "status", "--porcelain"]):
            raise SystemExit("release requires a clean checkout of v" + VERSION)
    subprocess.run(["cargo", "build", "--locked", "--release", "-p", "jean-cli",
                    "-p", "jean-tray", "-j", "2"], cwd=ROOT, check=True)
    binaries = Path(os.getenv("CARGO_TARGET_DIR", ROOT / "target")) / "release"
    cache = DIST / "cache"
    spec = load_uv_spec()["windows"]
    archive = cache / "uv-windows.zip"
    download(spec["url"], archive, spec["sha256"])
    uv = extract_uv(archive, cache / "uv-windows-release")
    with tempfile.TemporaryDirectory(dir=DIST) as tmp:
        app = Path(tmp) / "payload"
        app.mkdir()
        for name in ("jean", "jean-tray"):
            exe = binaries / (name + ".exe")
            if not exe.is_file() or subprocess.check_output([exe, "--version"], text=True).strip() != f"{name} {VERSION}":
                raise SystemExit(f"missing or incorrect binary: {exe}")
            shutil.copy2(exe, app)
        tracked = subprocess.check_output(["git", "ls-files", "-z", "--", *COPY_DIRS],
                                          cwd=ROOT).decode().strip("\0").split("\0")
        manifest = json.loads((INSTALL / "dependencies.json").read_text(encoding="utf-8"))
        required = next(d["check"]["paths"] for d in manifest["dependencies"] if d["id"] == "desktop-files")
        for rel in set(COPY_FILES + tracked + ["tools/install/restore_memory.py"]):
            path = Path(rel)
            if rel not in COPY_FILES and (path.suffix.lower() not in {".py", ".cmd", ".ps1", ".png"}
                                          and rel not in {"tools/install/VERSION", "tools/install/dependencies.json",
                                                          "9 - Local Whisper and Windows Speech/LICENSE"}):
                continue
            if skip(path) or path.name.startswith("test_") or path.name == "package_release.py":
                continue
            (app / path.parent).mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, app / path)
        for rel in required + ["tools/install/bootstrap.ps1", "tools/install/heal.py"]:
            if not (app / rel).is_file():
                raise SystemExit(f"missing dependency: {rel}")
        (app / "bundled/uv").mkdir()
        shutil.copy2(uv, app / "bundled/uv/uv.exe")
        wheels = app / "bundled/wheels"
        command = [sys.executable, "-m", "pip", "download", "--require-hashes", "--no-deps",
                   "--only-binary=:all:", "--platform", "win_amd64", "--python-version", "312",
                   "--dest", str(wheels), "-r", str(INSTALL / "windows-wheels.txt")]
        if args.wheel_cache:
            command.extend(["--no-index", "--find-links", str(args.wheel_cache)])
        subprocess.run(command, check=True)
        portable = DIST / f"{PREFIX}-portable.zip"
        installer = DIST / f"{PREFIX}-setup.exe"
        write_zip(app, portable, {})
        iscc = shutil.which("ISCC") or Path(os.environ["LOCALAPPDATA"]) / "Programs/Inno Setup 6/ISCC.exe"
        subprocess.run([iscc, "/Qp", f"/O{DIST}", f"/DReleaseVersion={VERSION}",
                        f"/DPayload={app}", INSTALL / "jean.iss"], check=True)
        sums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
                       for p in (portable, installer))
        (DIST / "SHA256SUMS.txt").write_text(sums, encoding="ascii")
        print(sums)


def main():
    DIST.mkdir(exist_ok=True)
    if sys.platform == "win32":
        return windows_release()
    cache = DIST / "cache"
    spec = load_uv_spec()["linux"]
    archive = cache / "uv-linux.tar.gz"
    download(spec["url"], archive, spec["sha256"])
    uv = extract_uv(archive, cache / "uv-linux")
    wheels = cache / "wheels-linux"
    download_wheels(uv, wheels, "linux")
    write_linux_setup(stage_app("linux", uv, wheels), DIST / f"{PREFIX}-setup.sh")


if __name__ == "__main__":
    main()
