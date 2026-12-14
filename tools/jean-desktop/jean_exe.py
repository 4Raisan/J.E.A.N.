"""Where the desktop finds the jean executable."""

import os
from pathlib import Path


def find_jean_executable(root):
    """Prefer an executable next to the install, then a release build, then debug.

    The returned path is the debug build when none of those files exist, so a
    missing binary is still named in the error.
    """
    override = os.environ.get("JEAN_EXE")
    if override:
        return Path(override)
    root = Path(root)
    for name in ("jean.exe", "jean"):
        for relative in (name, f"target/release/{name}", f"target/debug/{name}"):
            candidate = root / relative
            if candidate.is_file():
                return candidate
    return root / "target" / "debug" / "jean.exe"
