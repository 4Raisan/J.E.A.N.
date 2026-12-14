#!/bin/sh
# Repair J.E.A.N. dependencies with no questions, then check them again.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname "$0")/../.." && pwd)
cd "$ROOT"

# Same uv 0.13.15 archive as tools/install/dependencies.json.
UV_URL="https://github.com/astral-sh/uv/releases/download/0.13.15/uv-x86_64-unknown-linux-gnu.tar.gz"
UV_SHA="0bfe1e1319fcf977189b2cae1e39de6525f9412714a580b5c6d209d03e7dceab"

python_ok() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)'
}

PY=""
if command -v python3 >/dev/null 2>&1 && python_ok python3; then
  PY=$(command -v python3)
elif command -v python >/dev/null 2>&1 && python_ok python; then
  PY=$(command -v python)
fi

if [ -z "$PY" ]; then
  DATA="${XDG_DATA_HOME:-$HOME/.local/share}/JEAN"
  UV="$DATA/bin/uv"
  if [ ! -x "$UV" ]; then
    mkdir -p "$DATA/bin" "$DATA/cache"
    archive="$DATA/cache/uv-x86_64-unknown-linux-gnu.tar.gz"
    if ! command -v curl >/dev/null 2>&1; then
      echo "J.E.A.N. could not repair a required dependency."
      echo
      echo "Python 3.12 or newer"
      echo "  Check still failing: Python 3.12 was not found and curl is not available to fetch uv."
      echo "  What to do: Install Python 3.12 or newer, then start J.E.A.N. again."
      exit 1
    fi
    curl -fsSL -o "$archive" "$UV_URL"
    echo "$UV_SHA  $archive" | sha256sum -c -
    tar -xzf "$archive" -C "$DATA/cache"
    found=$(find "$DATA/cache" -type f -name uv | head -n 1)
    cp "$found" "$UV"
    chmod +x "$UV"
  fi
  "$UV" python install 3.12
  PY=$("$UV" python find 3.12)
fi

exec "$PY" "$ROOT/tools/install/heal.py" --root "$ROOT"
