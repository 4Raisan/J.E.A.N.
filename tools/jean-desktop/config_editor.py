"""Safe, validated atomic editor for user-facing sections of jean.toml."""

import os
import re
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import urlsplit


def resolve_config_path(root_dir=None, data_dir=None):
    """Resolve the writable user jean.toml that jean-core layers on top of defaults.toml."""
    root = Path(root_dir) if root_dir is not None else Path.cwd()
    cwd_cfg = root / "jean.toml"
    if cwd_cfg.is_file():
        return cwd_cfg
    if data_dir is not None:
        base = Path(data_dir)
    elif os.environ.get("JEAN_DATA_DIR"):
        base = Path(os.environ["JEAN_DATA_DIR"])
    else:
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "JEAN"
    return base / "jean.toml"


def _deep_merge(base, overlay):
    merged = dict(base)
    for k, v in overlay.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def _read_merged_toml(config_path, root_dir=None):
    data = {}
    root = Path(root_dir) if root_dir is not None else Path(__file__).resolve().parents[2]
    defaults = root / "config" / "defaults.toml"
    if defaults.is_file():
        with defaults.open("rb") as fh:
            data = _deep_merge(data, tomllib.load(fh))
    cfg = Path(config_path)
    if cfg.is_file():
        with cfg.open("rb") as fh:
            data = _deep_merge(data, tomllib.load(fh))
    return data


def validate_origin(raw):
    """Validate and canonicalize an HTTP(S) browser origin (`scheme://host[:port]`)."""
    text = (raw or "").strip()
    if not text or any(ch.isspace() for ch in text):
        raise ValueError("Enter a valid origin URL such as https://www.youtube.com")
    if "://" not in text:
        raise ValueError("Include https:// or http:// in the origin.")
    parsed = urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("Only http:// and https:// origins are supported.")
    if parsed.username or parsed.password:
        raise ValueError("Origin must not include credentials.")
    if parsed.query or parsed.fragment or (parsed.path and parsed.path != "/"):
        raise ValueError("Origin must be scheme://host[:port] without a path, query, or fragment.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Origin must include a valid hostname.")
    port = parsed.port
    rendered_host = f"[{host}]" if ":" in host else host
    default_port = 80 if scheme == "http" else 443
    if port is None or port == default_port:
        return f"{scheme}://{rendered_host}"
    return f"{scheme}://{rendered_host}:{port}"


def load_editable_settings(config_path, *, root_dir=None):
    merged = _read_merged_toml(config_path, root_dir=root_dir)
    desktop = merged.get("desktop", {})
    browser = merged.get("browser", {})
    delegation = merged.get("delegation", {})
    return {
        "config_path": str(config_path),
        "desktop_enabled": bool(desktop.get("enabled", False)),
        "browser_enabled": bool(browser.get("enabled", False)),
        "browser_headless": bool(browser.get("headless", True)),
        "allowed_origins": [str(x) for x in browser.get("allowed_origins", []) if isinstance(x, str)],
        "verify_command": str(delegation.get("verify_command", "")),
    }


def _toml_value(val):
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, str):
        escaped = val.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", "")
        return f'"{escaped}"'
    if isinstance(val, list):
        if not val:
            return "[]"
        items = ", ".join(_toml_value(str(item)) for item in val)
        return f"[{items}]"
    raise TypeError(f"Unsupported TOML value type: {type(val).__name__}")


def _patch_toml_text(text, section_updates):
    lines = text.splitlines(keepends=True) if text else ["config_version = 1\n"]
    has_config_version = any(re.match(r"^\s*config_version\s*=", ln) for ln in lines)
    if not has_config_version:
        lines.insert(0, "config_version = 1\n")

    section_hdr = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")
    assign_re = re.compile(r"^(\s*)([A-Za-z0-9_-]+)\s*=")

    # Parse into (section_name, line_list) blocks; section_name == None is root header.
    blocks = []
    cur_sec = None
    cur_lines = []
    for ln in lines:
        m = section_hdr.match(ln)
        if m:
            blocks.append((cur_sec, cur_lines))
            cur_sec = m.group(1).strip()
            cur_lines = [ln]
        else:
            cur_lines.append(ln)
    blocks.append((cur_sec, cur_lines))

    pending = {sec: dict(vals) for sec, vals in section_updates.items()}
    new_blocks = []
    for sec, sec_lines in blocks:
        if sec in pending:
            kv = pending.pop(sec)
            updated_lines = []
            seen = set()
            i = 0
            while i < len(sec_lines):
                ln = sec_lines[i]
                am = assign_re.match(ln)
                if am and am.group(2) in kv:
                    key = am.group(2)
                    seen.add(key)
                    # Skip multi-line array continuation if original value starts '[' without closing ']' on same line.
                    rhs = ln.split("=", 1)[1].strip()
                    if rhs.startswith("[") and "]" not in rhs:
                        i += 1
                        while i < len(sec_lines) and "]" not in sec_lines[i]:
                            i += 1
                    indent = am.group(1)
                    updated_lines.append(f"{indent}{key} = {_toml_value(kv[key])}\n")
                else:
                    updated_lines.append(ln)
                i += 1
            for key, val in kv.items():
                if key not in seen:
                    if updated_lines and not updated_lines[-1].endswith("\n"):
                        updated_lines[-1] += "\n"
                    updated_lines.append(f"{key} = {_toml_value(val)}\n")
            new_blocks.append((sec, updated_lines))
        else:
            new_blocks.append((sec, sec_lines))

    for sec, kv in pending.items():
        if not kv:
            continue
        block_lines = [f"\n[{sec}]\n"]
        for key, val in kv.items():
            block_lines.append(f"{key} = {_toml_value(val)}\n")
        new_blocks.append((sec, block_lines))

    return "".join("".join(bl) for _, bl in new_blocks)


def save_editable_settings(config_path, updates):
    """Validate and atomically save user-editable settings into jean.toml."""
    origins = [validate_origin(item) for item in updates.get("allowed_origins", [])]
    # Deduplicate preserving order
    deduped_origins = list(dict.fromkeys(origins))
    verify_cmd = str(updates.get("verify_command", "")).strip()

    section_updates = {
        "desktop": {
            "enabled": bool(updates.get("desktop_enabled", False)),
        },
        "browser": {
            "enabled": bool(updates.get("browser_enabled", False)),
            "headless": bool(updates.get("browser_headless", True)),
            "allowed_origins": deduped_origins,
        },
        "delegation": {
            "verify_command": verify_cmd,
        },
    }

    cfg = Path(config_path)
    existing = cfg.read_text(encoding="utf-8") if cfg.is_file() else ""
    patched = _patch_toml_text(existing, section_updates)

    # Validate round-trip TOML syntax before touching disk.
    parsed = tomllib.loads(patched)
    if parsed.get("config_version") != 1:
        raise ValueError("Invalid config_version in jean.toml")

    cfg.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".jean-toml-", suffix=".tmp", dir=str(cfg.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(patched)
        os.replace(tmp_name, cfg)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return cfg
