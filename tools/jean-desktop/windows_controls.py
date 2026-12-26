"""Secret-safe everyday Windows companion controls (media, volume, clipboard, windows)."""

import ctypes
from ctypes import wintypes
import re
from pathlib import Path

KEYEVENTF_KEYUP = 0x0002
SW_MAXIMIZE = 3
SW_MINIMIZE = 6
SW_RESTORE = 9
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
MONITOR_DEFAULTTONEAREST = 2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

MEDIA_KEYS = {
    "play_pause": 0xB3,
    "next": 0xB0,
    "previous": 0xB1,
    "mute": 0xAD,
    "volume_down": 0xAE,
    "volume_up": 0xAF,
}

_SECRET_PATTERNS = (
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{10,}|xox[baprs]-[A-Za-z0-9-]{8,})"),
    re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/-]{8,}=*", re.IGNORECASE),
    re.compile(r"\b(eyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{4,})"),
    re.compile(r"(https?://)([^:/\s@]+):([^@/\s]+)@"),
    re.compile(r"\b(password|passwd|secret|token|api[_-]?key)\b(\s*[:=]\s*)(\S+)", re.IGNORECASE),
)


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def redact_sensitive(text):
    """Scrub likely API tokens, credentials, and password values before showing or logging."""
    if not text:
        return ""
    out = text
    out = _SECRET_PATTERNS[0].sub("[REDACTED]", out)
    out = _SECRET_PATTERNS[1].sub(r"\1[REDACTED]", out)
    out = _SECRET_PATTERNS[2].sub("[REDACTED]", out)
    out = _SECRET_PATTERNS[3].sub(r"\1[REDACTED]@", out)
    out = _SECRET_PATTERNS[4].sub(r"\1\2[REDACTED]", out)
    return out


def send_media_key(action):
    vk = MEDIA_KEYS.get(action)
    if vk is None:
        raise ValueError(f"Unsupported media action: {action}")
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    labels = {
        "play_pause": "Toggled media play/pause.",
        "next": "Skipped to the next track.",
        "previous": "Went to the previous track.",
        "mute": "Toggled mute.",
        "volume_down": "Turned volume down.",
        "volume_up": "Turned volume up.",
    }
    return labels[action]


def _process_name(pid):
    if not pid:
        return ""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(len(buf))
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return Path(buf.value).stem
    finally:
        kernel32.CloseHandle(handle)
    return ""


def find_windows(query=None, *, exclude_hwnd=None):
    """Return visible top-level windows ordered by Z-order as dicts."""
    user32 = ctypes.windll.user32
    exclude_val = int(exclude_hwnd) if exclude_hwnd else None
    results = []
    q = (query or "").strip().casefold()

    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd, _lparam):
        hwnd_val = int(hwnd)
        if exclude_val and hwnd_val == exclude_val:
            return True
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title or title == "Program Manager":
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        proc = _process_name(pid.value)
        if q:
            if q not in title.casefold() and q not in proc.casefold():
                return True
        results.append({
            "hwnd": hwnd_val,
            "pid": int(pid.value),
            "process": proc,
            "title": title,
        })
        return True

    user32.EnumWindows(EnumProc(callback), 0)
    return results


def active_window_info(*, exclude_hwnd=None):
    """Inspect the foreground window (excluding JEAN's own overlay if needed)."""
    user32 = ctypes.windll.user32
    fg = int(user32.GetForegroundWindow() or 0)
    exclude_val = int(exclude_hwnd) if exclude_hwnd else None
    if fg and fg != exclude_val and user32.IsWindowVisible(fg):
        length = user32.GetWindowTextLengthW(fg)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(fg, buf, length + 1)
            title = buf.value.strip()
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            proc = _process_name(pid.value)
            if title:
                return {"hwnd": fg, "pid": int(pid.value), "process": proc, "title": title}
    windows = find_windows(exclude_hwnd=exclude_hwnd)
    return windows[0] if windows else None


def manage_window(action, query, *, exclude_hwnd=None):
    """Perform a clean Win32 window management action on a matching window."""
    matches = find_windows(query, exclude_hwnd=exclude_hwnd)
    if not matches:
        raise LookupError(f'No open visible window matched "{query}".')
    distinct_procs = {(w["process"] or w["title"]).casefold() for w in matches}
    if len(distinct_procs) > 1:
        names = ", ".join(sorted({w["title"][:40] for w in matches})[:4])
        raise LookupError(f'Multiple windows matched "{query}": {names}. Be more specific.')
    target = matches[0]
    hwnd = target["hwnd"]
    user32 = ctypes.windll.user32

    if action == "minimize":
        user32.ShowWindow(hwnd, SW_MINIMIZE)
        return f'Minimized {target["title"]}.'
    if action == "maximize":
        user32.ShowWindow(hwnd, SW_MAXIMIZE)
        user32.SetForegroundWindow(hwnd)
        return f'Maximized {target["title"]}.'
    if action == "restore":
        user32.ShowWindow(hwnd, SW_RESTORE)
        return f'Restored {target["title"]}.'
    if action == "focus":
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return f'Switched to {target["title"]}.'
    if action in ("snap_left", "snap_right"):
        mon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(info)):
            raise OSError("Windows could not read monitor work area.")
        work = info.rcWork
        work_w = max(200, work.right - work.left)
        work_h = max(200, work.bottom - work.top)
        half = work_w // 2
        x = work.left if action == "snap_left" else work.left + half
        w = half if action == "snap_left" else (work_w - half)
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.MoveWindow(hwnd, x, work.top, w, work_h, True)
        user32.SetForegroundWindow(hwnd)
        side = "left" if action == "snap_left" else "right"
        return f'Snapped {target["title"]} to the {side} half.'
    raise ValueError(f"Unsupported window action: {action}")


def parse_companion_command(stripped_text):
    """Parse everyday Windows companion actions from normalized user text."""
    text = " ".join((stripped_text or "").strip().rstrip(".!?").split())
    if not text:
        return None
    lower = text.casefold().replace("’", "'")

    if lower in {
        "pause", "pause music", "pause media", "pause playback",
        "resume", "resume music", "resume media", "play pause", "play/pause",
    }:
        return ("media", "play_pause", None)
    if lower in {"next track", "next song", "skip song", "skip track", "skip this song"}:
        return ("media", "next", None)
    if lower in {"previous track", "previous song", "prev track", "last song", "go back a song"}:
        return ("media", "previous", None)
    if lower in {"volume up", "turn volume up", "turn the volume up", "louder"}:
        return ("media", "volume_up", None)
    if lower in {"volume down", "turn volume down", "turn the volume down", "quieter", "softer"}:
        return ("media", "volume_down", None)
    if lower in {"mute", "mute speakers", "mute speaker", "mute volume", "mute audio"}:
        return ("volume_mute", True, None)
    if lower in {"unmute", "unmute speakers", "unmute speaker", "unmute volume", "unmute audio"}:
        return ("volume_mute", False, None)

    vol_match = re.fullmatch(
        r"(?:set\s+(?:the\s+|speaker\s+)?volume(?:\s+to)?|volume)\s+(\d{1,3})\s*%?(?:\s+percent)?",
        lower,
    )
    if vol_match:
        pct = max(0, min(100, int(vol_match.group(1))))
        return ("volume_set", pct, None)

    if lower in {
        "read clipboard", "read my clipboard", "what's on my clipboard",
        "what is on my clipboard", "whats on my clipboard", "show clipboard", "show my clipboard",
    }:
        return ("clipboard_read", None, None)

    clip_write = re.fullmatch(r"copy\s+(.+?)\s+to\s+(?:my\s+|the\s+)?clipboard", text, re.IGNORECASE)
    if clip_write:
        return ("clipboard_write", clip_write.group(1).strip(), None)

    if lower in {
        "what's on my screen", "what is on my screen", "whats on my screen",
        "can you see what's on my screen", "can you see what is on my screen",
        "describe my screen", "check my active window", "what window is active",
    }:
        return ("screen_ask", None, None)

    for pattern, action in (
        (r"minimize\s+(?:the\s+)?(.+?)(?:\s+window)?", "minimize"),
        (r"maximize\s+(?:the\s+)?(.+?)(?:\s+window)?", "maximize"),
        (r"restore\s+(?:the\s+)?(.+?)(?:\s+window)?", "restore"),
        (r"(?:switch to|bring up)\s+(?:the\s+)?(.+?)(?:\s+window)?", "focus"),
        (r"focus\s+(?:the\s+)?(.+?)\s+window", "focus"),
        (r"(?:snap|tile|move)\s+(?:the\s+)?(.+?)(?:\s+window)?\s+(?:to\s+(?:the\s+)?)?(left|right)(?:\s+half|\s+side)?", "snap"),
    ):
        match = re.fullmatch(pattern, text, re.IGNORECASE)
        if match:
            target = match.group(1).strip().strip('"')
            if not target or target.casefold() in {"file", "folder", "this", "it"}:
                continue
            if action == "snap":
                side = match.group(2).casefold()
                return ("window", f"snap_{side}", target)
            return ("window", action, target)

    return None
