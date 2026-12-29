"""JEAN desktop overlay — voice slice.

Project 3's cyan ring and particle field sit at the centre, rendered
with QPainter. Microphone RMS drives it during Talk. The Windows playback
meter drives it when audio plays through the default output device.

Voice in: push Talk, speak, push Talk again (or stay silent past the
endpoint). The captured 16 kHz WAV is decoded by the selected backend —
project 9's Faster-Whisper base.en by default, or project 2's
Zipformer+Parakeet hybrid. Gemini Live streams PCM during capture. The
transcript is then routed automatically in Smart mode:

  * Chat  → `jean chat <text>`        (read-only conversation, escalating to task when needed)
  * Task  → the Rust desktop request router

Chat replies are spoken verbatim. Long task results are shortened by
the Rust `jean speak --task-result` command before Windows Speech plays them. Stop halts
playback; provider/playback failures are surfaced in the status line.
"""
from collections import deque
import ctypes
from ctypes import wintypes
import json
import math
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from voice_picker import VoicePicker, available_voices
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import first_guide
import barge_in
import config_editor
import voice_bench
import gemini_listening
import jean_exe
import model_settings
import windows_controls
from desktop_panels import (
    AudioControls, LAYOUT_KEY, LayoutEditor, SettingsDialog,
    enforce_positive_fonts, read_layout, repair_font,
)
from audio_meter import PlaybackMeter
from workspace_trash import WorkspaceTrash

from PyQt6.QtCore import (Qt, QTimer, QPoint, QPointF, QRect, QRectF, QObject, QProcess, QProcessEnvironment, QSettings, QSignalBlocker, QUrl,
                          QAbstractNativeEventFilter, pyqtSignal)
from PyQt6.QtGui import (QBrush, QColor, QIcon, QPainter, QPainterPath, QPixmap,
                         QRadialGradient, QPen, QDesktopServices)
from PyQt6.QtWidgets import (QApplication, QWidget, QVBoxLayout, QHBoxLayout,
                             QLabel, QPushButton, QLineEdit, QFrame,
                             QComboBox, QFileDialog, QSizePolicy, QSystemTrayIcon,
                             QMessageBox, QDialog, QInputDialog, QMenu, QPlainTextEdit)

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
EXE = jean_exe.find_jean_executable(ROOT)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TALK_HOTKEY_ID = 1
WM_HOTKEY = 0x0312
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
VK_CAPITAL = 0x14
PROVIDER_NONE_MARKER = 'model.provider = "none"'
CHAT_SETUP_TITLE = "Chat needs a model provider"
CHAT_SETUP_HINT = (
    "Open Models → Main brain to choose a provider, model, URL and credential. "
    "Tool and delegated worker tasks "
    "run without a provider; natural-language planning needs one."
)

WAKE_NAME = r"(?:j\.?\s*e\.?\s*a\.?\s*n\.?|gene|dean|jain|gee|g)"
WAKE_ADDRESS = re.compile(
    rf"^(?:hey\s+)?(?:{WAKE_NAME}(?:[\s,.:!?]+|$)|jin?[,.:!?]+\s*)", re.IGNORECASE
)
REQUEST_PREFIX = re.compile(
    r"^(?:(?:please|can you|could you|would you|"
    r"i want you to|i need you to|i would like you to|i'd like you to)[, ]+)+",
    re.IGNORECASE,
)
ACTION_REQUEST = re.compile(
    r"(?:open|browse|navigate|go to|visit|search|look up|run|execute|build|test|"
    r"create|make|add|write|edit|fix|update|install|remove|delete|move|copy|launch|start|"
    r"check|implement|find|delegate|play|watch|put on|clean|empty|restore|"
    r"switch to|focus|pause|resume|skip|summarize|list|show|recall|forget|undo|dream|consolidate)\b",
    re.IGNORECASE,
)
STANDBY_PHRASES = {
    "stop jean", "close jean", "stop gene", "close gene",
    "jean stop", "jean close", "gene stop", "gene close",
    "stop", "close", "stand by", "standby", "go to sleep", "sleep",
    "thanks", "thank you", "thanks jean", "thank you jean",
    "that s all", "thats all", "all good", "goodbye", "bye",
    "never mind", "nevermind", "dismissed",
}
SLST = timezone(timedelta(hours=5, minutes=30))
EXPLICIT_APPROVAL_OPERATIONS = (
    "desktop_goal_observation",
    "workspace_goal_access",
    "browser_origin_access",
    "browser_goal_observation",
)
BROWSER_PHRASE = (
    r"\s+(?:(?:in|on|using|with)\s+)?(?:(?:my|the)\s+)?"
    r"(?:default\s+)?(?:web\s+)?browser"
)
SITE_REQUEST = re.compile(
    r"(?:open|launch|visit|go to|navigate to|play|watch)\s+(?:up\s+)?(?:the\s+)?"
    r"(?P<destination>.+?)(?P<browser>" + BROWSER_PHRASE + r")?"
    r"(?:\s+for me)?(?:,?\s+please)?\.?",
    re.IGNORECASE,
)


def site_request_text(text):
    return REQUEST_PREFIX.sub("", WAKE_ADDRESS.sub("", text.strip())).rstrip("?!")


def web_request(text):
    text = site_request_text(text)
    text = re.sub(r"\byou\s+tube\b", "YouTube", text, flags=re.IGNORECASE)
    if re.fullmatch(
        r"play (?:anything|any video) on (?:my |the )?youtube(?:\.com)?"
        r"(?:[?.!]\s+open (?:that|it) on the browser(?: as well)?)?[.?!]?",
        text, re.IGNORECASE,
    ):
        return "https://www.youtube.com/"
    if re.fullmatch(r"YouTube(?: please)?\.?", text, re.IGNORECASE):
        return "https://www.youtube.com/"
    match = SITE_REQUEST.fullmatch(text)
    if match:
        address = match["destination"]
        if re.fullmatch(r"https?://\S+", address, re.IGNORECASE):
            return address
        if (re.fullmatch(r"youtube|your dip|your ear to me|your u[ -]d", address, re.IGNORECASE)
                or (match["browser"] and re.fullmatch(
                    r"(?:your\s+)?dear[ -]?bun", address, re.IGNORECASE
                ))):
            return "https://www.youtube.com/"
        if match["browser"]:
            return None
    match = re.fullmatch(
        r"(?:play|watch|put on)(?:\s+me)?\s+(.+?)(?:\s+on\s+youtube)?\.?",
        text, re.IGNORECASE,
    )
    if not match:
        match = re.fullmatch(r"(?:search|look)\s+(?:up\s+|for\s+)?(.+?)\s+on\s+youtube\.?",
                             text, re.IGNORECASE)
    if match:
        return "https://www.youtube.com/results?" + urlencode({"search_query": match[1]})
    return None


def gmail_request(text):
    text = REQUEST_PREFIX.sub("", WAKE_ADDRESS.sub("", text.strip())).rstrip(".?!")
    return bool(re.fullmatch(
        r"(?:open|launch|check|show(?: me)?|read)\s+(?:up\s+)?"
        r"(?:(?:my|the|installed|unread)\s+)*(?:g\s*mail|e[ -]?mails?|mails?|inbox)"
        r"(?:\s+app)?(?:\s+for me)?",
        text, re.IGNORECASE,
    ))


def clock_request(text):
    text = REQUEST_PREFIX.sub("", WAKE_ADDRESS.sub("", text.strip()))
    text = " ".join(text.casefold().replace("’", "'").rstrip(".?!").split())
    place = r"sri lanka|colombo"
    match = re.fullmatch(
        r"(?:/time|what time is it|"
        r"(?:(?:what(?:'s| is)|tell me|show me|give me|check|get|i need|i want) )?"
        rf"(?:(?:the|my|current|local|device|system|computer|windows|laptop|{place}) )*"
        r"(?:time|clock))"
        rf"(?:(?: (?:right )?now)|(?: (?:in|on|from|for) (?:{place}|"
        r"(?:my|this|the) (?:device|pc|computer|laptop|windows laptop))))*",
        text,
    )
    if match is None:
        return None
    return "sri-lanka" if re.search(rf"\b(?:{place})\b", text) else "device"


def clock_answer(scope):
    if scope == "sri-lanka":
        now_sl = datetime.now(SLST)
        return f"It's {now_sl.strftime('%I:%M %p').lstrip('0')} in Sri Lanka."
    return f"It's {datetime.now().astimezone().strftime('%I:%M %p').lstrip('0')}."


WORKFLOW_NAME = r"[\w][\w -]{0,47}"
WORKFLOW_TEACH = re.compile(rf"remember workflow (?P<name>{WORKFLOW_NAME}?) as (?P<steps>.+)",
                            re.IGNORECASE)
WORKFLOW_COMMAND = re.compile(rf"(?P<verb>run|forget|undo|show) workflow (?P<name>{WORKFLOW_NAME}?)"
                               r"(?: with (?P<input>query|url) (?P<value>.+))?",
                               re.IGNORECASE)
WORKFLOW_TEMPLATES = {
    "open {url}": "url",
    "search {query} on youtube": "query",
}


def workflow_step(text):
    slot = WORKFLOW_TEMPLATES.get(text.casefold())
    if slot:
        return ["input", slot]
    scope = clock_request(text)
    if scope:
        return ["clock", scope]
    if gmail_request(text):
        return ["gmail", ""]
    address = web_request(text)
    if address and valid_web_url(address):
        return ["browser", address]
    return None


def valid_web_url(address):
    if not isinstance(address, str):
        return False
    url = QUrl(address)
    return url.isValid() and url.scheme() in {"https", "http"} and bool(url.host()) and not url.userInfo()


def valid_workflow_step(step):
    if not isinstance(step, list) or len(step) != 2:
        return False
    kind, value = step
    return ((kind == "clock" and value in ("device", "sri-lanka"))
            or (kind == "gmail" and value == "")
            or (kind == "input" and value in ("query", "url"))
            or (kind == "browser" and valid_web_url(value)))


def valid_workflow(steps):
    return (isinstance(steps, list) and 1 <= len(steps) <= 5
            and all(map(valid_workflow_step, steps))
            and len({value for kind, value in steps if kind == "input"}) <= 1)


def workflow_revisions(raw):
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if valid_workflow(data):
        return [data]
    if isinstance(data, dict) and data.get("version") == 1:
        revisions = data.get("revisions")
        if isinstance(revisions, list) and 1 <= len(revisions) <= 8 and all(map(valid_workflow, revisions)):
            return revisions
    return []


def bind_workflow(steps, supplied, value):
    slot = next((value for kind, value in steps if kind == "input"), None)
    if slot is None:
        if supplied:
            raise ValueError("This workflow takes no input.")
        return steps
    if not supplied or supplied.casefold() != slot or not value.strip():
        raise ValueError(f"This workflow needs “with {slot} …”.")
    value = value.strip()
    if slot == "query":
        if len(value) > 250:
            raise ValueError("Use a search query of 250 characters or fewer.")
        value = "https://www.youtube.com/results?" + urlencode({"search_query": value})
    if not valid_web_url(value):
        raise ValueError("Enter a valid HTTP or HTTPS URL.")
    return [["browser", value] if kind == "input" else [kind, argument] for kind, argument in steps]


def trash_request(text):
    text = REQUEST_PREFIX.sub("", WAKE_ADDRESS.sub("", text.strip()))
    command = text.rstrip(".?!").casefold()
    if command in {"/trash", "/trash list", "show trash", "list trash", "show the trash",
                   "what is in the trash", "what's in the trash"}:
        return "list", ""
    if command in {"/trash clean", "clean trash", "empty trash", "clean the trash",
                   "empty the trash"}:
        return "clean", ""
    for pattern, action in (
        (r"/trash restore\s+(.+)", "restore"),
        (r"/trash put\s+(.+)", "put"),
        (r"delete\s+(?:the\s+)?(?:file|folder)\s+(.+)", "put"),
    ):
        match = re.fullmatch(pattern, text, re.IGNORECASE)
        if match:
            return action, match[1].strip().strip('"')
    return None


def request_mode(mode, text):
    if mode != "smart":
        return mode
    return ("task" if text.startswith("/") or web_request(text) or gmail_request(text)
            or youtube_tab_playback(text) or controlled_browser_task_request(text)
            or ACTION_REQUEST.match(REQUEST_PREFIX.sub("", WAKE_ADDRESS.sub("", text)))
            or trash_request(text) else "chat")


def youtube_tab_playback(text):
    return bool(re.search(
        r"\b(?:youtube|you tube)\b.*\bplay\b.*\b(?:open |current |that )?tab\b"
        r"|\bplay\b.*\b(?:youtube|you tube)\b.*\btab\b", text, re.IGNORECASE
    ))


def split_speakable_sentences(buffer, *, min_chars=18):
    """Extract complete spoken sentences from an incremental streaming reply."""
    sentences = []
    pos = 0
    for match in re.finditer(r"(?:[.!?]+(?:\s+|$)|\n{2,})", buffer):
        end = match.end()
        candidate = buffer[pos:end].strip()
        if len(candidate) >= min_chars or match.group(0).startswith("\n"):
            if candidate:
                sentences.append(candidate)
            pos = end
    return sentences, buffer[pos:]


def valid_youtube_watch_url(url):
    """Allow only canonical verified https://www.youtube.com/watch?v=... URLs."""
    if not isinstance(url, str):
        return None
    cleaned = url.strip()
    parsed = urlsplit(cleaned)
    host = (parsed.hostname or "").lower()
    if (parsed.scheme == "https" and host in {"www.youtube.com", "youtube.com", "m.youtube.com"}
            and parsed.path == "/watch" and "v=" in parsed.query):
        return cleaned
    return None


def parse_reminder_request(text):
    """Parse natural reminder/timer commands into `[subcommand, args...]` for `jean remind`."""
    cleaned = REQUEST_PREFIX.sub("", WAKE_ADDRESS.sub("", (text or "").strip())).strip().rstrip(".!?")
    if not cleaned:
        return None
    lower = cleaned.casefold()
    if lower in {
        "list reminders", "show reminders", "show my reminders",
        "what are my reminders", "list timers", "show timers", "show my timers",
    }:
        return ["list"]
    cancel_m = re.fullmatch(
        r"(?:cancel|delete|remove|clear|stop)\s+(?:the\s+|my\s+)?(reminder|timer)(?:\s+(?:for|about|called|named)?\s*(.+))?",
        cleaned, re.IGNORECASE,
    )
    if cancel_m:
        target = (cancel_m.group(2) or "").strip() or cancel_m.group(1).lower()
        return ["cancel", "--", target]

    timer_m = re.fullmatch(
        r"(?:set\s+(?:a\s+)?timer\s+(?:for\s+)?|timer\s+(?:for\s+)?)(?P<dur>\d+\s*(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|hr|h)|half\s+an\s+hour|an\s+hour|a\s+minute)(?:\s+(?:called|named|for|to)\s+(?P<msg>.+))?",
        cleaned, re.IGNORECASE,
    )
    if timer_m:
        dur = timer_m.group("dur").strip()
        msg = (timer_m.group("msg") or f"{dur} timer").strip()
        return ["add", msg, "--in", dur, "--kind", "timer"]

    every_m = re.fullmatch(
        r"remind\s+me\s+every\s+(?P<dur>.+?)\s+(?:to|that|about)\s+(?P<msg>.+)",
        cleaned, re.IGNORECASE,
    )
    if every_m:
        return ["add", every_m.group("msg").strip(), "--every", every_m.group("dur").strip(), "--kind", "recurring"]

    in_m1 = re.fullmatch(
        r"remind\s+me\s+in\s+(?P<dur>.+?)\s+(?:to|that|about)\s+(?P<msg>.+)",
        cleaned, re.IGNORECASE,
    )
    if in_m1:
        return ["add", in_m1.group("msg").strip(), "--in", in_m1.group("dur").strip(), "--kind", "reminder"]

    in_m2 = re.fullmatch(
        r"remind\s+me\s+(?:to|that|about)\s+(?P<msg>.+?)\s+in\s+(?P<dur>\d+\s*(?:seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|hr|h|days?|d)|half\s+an\s+hour|an\s+hour|a\s+minute)",
        cleaned, re.IGNORECASE,
    )
    if in_m2:
        return ["add", in_m2.group("msg").strip(), "--in", in_m2.group("dur").strip(), "--kind", "reminder"]

    at_m1 = re.fullmatch(
        r"remind\s+me\s+at\s+(?P<clock>\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?)\s+(?:to|that|about)\s+(?P<msg>.+)",
        cleaned, re.IGNORECASE,
    )
    if at_m1:
        return ["add", at_m1.group("msg").strip(), "--at", at_m1.group("clock").strip(), "--kind", "reminder"]

    at_m2 = re.fullmatch(
        r"remind\s+me\s+(?:to|that|about)\s+(?P<msg>.+?)\s+at\s+(?P<clock>\d{1,2}(?::\d{2})?\s*(?:a\.?m\.?|p\.?m\.?)?)",
        cleaned, re.IGNORECASE,
    )
    if at_m2:
        return ["add", at_m2.group("msg").strip(), "--at", at_m2.group("clock").strip(), "--kind", "reminder"]

    return None


def controlled_browser_task_request(text):
    """Requests that must run through JEAN's controlled browser with per-origin approval,
    redirect enforcement, and independent verification (YouTube video playback, Bing search)."""
    cleaned = site_request_text(text).rstrip(".!?").strip()
    cleaned = re.sub(r"\byou\s+tube\b", "YouTube", cleaned, flags=re.IGNORECASE)
    if re.search(r"https?://(?:www\.|m\.)?youtube\.com/\S+", cleaned, re.IGNORECASE):
        return bool(re.search(r"\b(?:play|watch|verify)\b", cleaned, re.IGNORECASE))
    if re.fullmatch(
        r"(?:play|watch|put on)(?:\s+me)?\s+.+?\s+(?:on|in)\s+(?:my\s+|the\s+)?youtube(?:\.com)?",
        cleaned, re.IGNORECASE,
    ):
        return True
    if re.fullmatch(
        r"(?:open|go to)\s+youtube(?:\.com)?\s+and\s+(?:play|watch)\s+.+",
        cleaned, re.IGNORECASE,
    ):
        return True
    if re.fullmatch(
        r"(?:search(?:\s+for)?|look\s+up|find)\s+.+?\s+(?:on|in|using|with)\s+bing(?:\.com)?"
        r"|(?:open|go to)\s+bing(?:\.com)?(?:\s+and\s+(?:search(?:\s+for)?|look\s+up)\s+.+)?"
        r"|bing\s+(?:search(?:\s+for)?\s+)?.+",
        cleaned, re.IGNORECASE,
    ):
        return True
    return False

@dataclass
class VoiceTurn:
    mode: str
    backend: str
    task: object
    directory: tempfile.TemporaryDirectory
    released_at: float | None = None
    conversational: bool = False
    heard_speech: bool = False
    abandoned: bool = False
    asr_fallback: bool = False
    approval: object = None
    live: gemini_listening.Listening | None = None
    opening_at: float = field(default_factory=time.monotonic)


class Bridge(QObject):
    task_retry = pyqtSignal(str)
    task_auto_escalate = pyqtSignal(str)
    dream_done = pyqtSignal(bool, str, int)
    result = pyqtSignal(str, str)      # title, detail
    transcript = pyqtSignal(str)       # heard / reply / task text
    level = pyqtSignal(float)          # measured mic level 0..1
    capture_ready = pyqtSignal(object)
    capture_finished = pyqtSignal(object, str, float)
    decoded = pyqtSignal(object, str, str, int)
    speak_requested = pyqtSignal(str, bool)  # text, task result
    enqueue_speech_requested = pyqtSignal(str, bool)  # streaming sentence / alert
    work_finished = pyqtSignal()
    playback_finished = pyqtSignal(object, str)  # process, error text
    task_status = pyqtSignal(str, str)
    latest_task = pyqtSignal(str)
    chat_setup = pyqtSignal(str)     # full provider diagnostic; empty = configured
    chat_delta = pyqtSignal(str)
    gmail_discovered = pyqtSignal(list, str, str, object)
    barge_in_heard = pyqtSignal(float, str)
    reminders_due = pyqtSignal(list)
    screen_observed = pyqtSignal(object, str)


class TalkHotkey(QAbstractNativeEventFilter):
    def __init__(self, activate):
        super().__init__()
        self.activate = activate

    def nativeEventFilter(self, event_type, message):
        if event_type in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY and msg.wParam == TALK_HOTKEY_ID:
                QTimer.singleShot(0, self.activate)
                return True, 0
        return False, 0


class Reactor(QWidget):
    """Native rendering of Project 3's ring, sweep, and dust."""

    toggle_message_requested = pyqtSignal()
    ACCENT = (0, 229, 255)

    def __init__(self):
        super().__init__()
        self.phase = 0.0
        self.level = 0.0
        self.target = 0.0
        self.setFixedSize(200, 200)
        self.honeycomb = self._honeycomb()
        self.traces = QPainterPath()
        self.contacts = []
        for x, y, direction in ((11, -21, 1), (-16, 7, -1), (6, 17, 1), (-10, -6, -1)):
            end = x + 21 * direction
            self.traces.moveTo(x, y)
            self.traces.lineTo(x + 8 * direction, y)
            self.traces.lineTo(x + 13 * direction, y + 5)
            self.traces.lineTo(end, y + 5)
            self.contacts.append(QPointF(end, y + 5))
        import random
        rng = random.Random(20261111)
        # Particles cluster around the rim and thin toward the edge, as in
        # Core.tsx. A second population drifts through the surrounding field.
        self.dust = [
            (rng.uniform(0, math.tau), rng.gauss(3, 6), rng.random(), rng.uniform(0.3, 1.15))
            for _ in range(420)
        ]
        self.field = [
            (rng.uniform(0, math.tau), rng.uniform(18, 92), rng.random(), rng.uniform(0.35, 0.8))
            for _ in range(110)
        ]
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.animate)
        self.timer.start(33)

    @staticmethod
    def _honeycomb():
        path = QPainterPath()
        size = 6.5
        row_height = math.sqrt(3) * size
        for column in range(-6, 7):
            for row in range(-5, 6):
                x = column * size * 1.5
                y = (row + 0.5 * (column % 2)) * row_height
                for corner in range(6):
                    angle = corner * math.tau / 6
                    point = QPointF(x + size * math.cos(angle), y + size * math.sin(angle))
                    if corner == 0:
                        path.moveTo(point)
                    else:
                        path.lineTo(point)
                path.closeSubpath()
        return path

    def _paint_inner_plate(self, painter, radius, level):
        r = radius - 10
        bounds = QRectF(-r, -r, 2 * r, 2 * r)
        clip = QPainterPath()
        clip.addEllipse(bounds)
        painter.save()
        painter.setClipPath(clip)

        glass = QRadialGradient(-9, -13, r * 1.35)
        glass.setColorAt(0, QColor(22, 18, 12, 122))
        glass.setColorAt(0.68, QColor(6, 7, 8, 163))
        glass.setColorAt(1, QColor(0, 0, 0, 207))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glass)
        painter.drawEllipse(bounds)

        gold = QRadialGradient(-9, -13, r)
        gold.setColorAt(0, QColor(216, 166, 79, 70 + round(level * 24)))
        gold.setColorAt(0.6, QColor(185, 133, 52, 49))
        gold.setColorAt(1, QColor(145, 99, 32, 7))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QBrush(gold), 0.55))
        painter.drawPath(self.honeycomb)

        painter.setPen(QPen(QColor(223, 169, 72, 82 + round(level * 36)), 0.8))
        painter.drawPath(self.traces)
        for contact in self.contacts:
            painter.drawEllipse(contact, 1.5, 1.5)
        painter.restore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.RightButton:
            self.toggle_message_requested.emit()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self.window().windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
            self.drag_offset = event.globalPosition().toPoint() - self.window().pos()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        offset = getattr(self, "drag_offset", None)
        if offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.window().move(event.globalPosition().toPoint() - offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.drag_offset = None
        super().mouseReleaseEvent(event)

    def animate(self):
        self.phase += 0.055
        breathe = (math.sin(self.phase * 0.9) * 0.5 + 0.5) * 0.12
        want = max(min(1.0, self.target), breathe)
        self.level += (want - self.level) * (0.58 if want > self.level else 0.16)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        center = QPointF(self.width() / 2, self.height() / 2)
        painter.translate(center)
        level = self.level
        radius = 61.0 + level * 14.0
        sweep = self.phase * 0.55

        def color(alpha):
            return QColor(*self.ACCENT, int(alpha))

        def circle(r):
            return QRectF(-r, -r, 2 * r, 2 * r)

        self._paint_inner_plate(painter, radius, level)

        # Teal wash concentrated around the rim.
        glow = QRadialGradient(0.0, 0.0, 99.0)
        for offset, alpha in ((0.0, 0), (28.0, 0), (radius - 13, 18),
                              (radius, 85 + 50 * level), (radius + 9, 42),
                              (radius + 24, 0), (99.0, 0)):
            glow.setColorAt(offset / 99.0, color(alpha))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(circle(99.0))

        # Core.tsx's complete outer ring, recessed inner wall and hairlines.
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for r, alpha, width in ((radius - 16, 26, 0.65), (radius - 9, 47, 0.8),
                                (radius - 4, 98, 1.7), (radius, 125, 2.0),
                                (radius + 2, 67, 0.8)):
            painter.setPen(QPen(color(alpha + level * 35), width))
            painter.drawEllipse(circle(r))

        # Tapered travelling highlight, with a short luminous leading edge.
        for segment in range(24):
            strength = ((segment + 1) / 24) ** 2
            angle = -math.degrees(sweep) + (23 - segment) * 4
            painter.setPen(QPen(QColor(126, 245, 255, int(160 * strength)), 1.5 + strength * 2))
            painter.drawArc(circle(radius), round(angle * 16), 5 * 16)

        painter.setPen(Qt.PenStyle.NoPen)
        for angle, distance, seed, size in self.field:
            angle += self.phase * (0.08 + seed * 0.08)
            r = min(96.0, distance * (1.0 + level * 0.12))
            painter.setBrush(color(18 + seed * 49 + level * 34))
            painter.drawEllipse(QPointF(math.cos(angle) * r, math.sin(angle) * r), size, size)
        for angle, offset, seed, size in self.dust:
            angle += self.phase * (0.045 + seed * 0.045)
            r = radius + offset + math.sin(angle * 8 + self.phase + seed) * 1.8
            ahead = (sweep - angle) % math.tau
            wake = max(0.0, 1.0 - ahead / 1.65)
            flicker = 0.5 + 0.5 * math.sin(self.phase * 2.0 + seed * 37)
            alpha = 24 + seed * 104 + wake * 66 + level * 25 + flicker * 18
            painter.setBrush(QColor(42, 224, 255, int(alpha)))
            painter.drawEllipse(QPointF(math.cos(angle) * r, math.sin(angle) * r), size, size)


class Overlay(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("JEAN")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Window
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(370, 330)
        self.bridge = Bridge()
        self.bridge.result.connect(self.show_result)
        self.bridge.transcript.connect(self.show_transcript)
        self.bridge.level.connect(self.on_level)
        self.bridge.capture_ready.connect(self._on_capture_ready)
        self.bridge.capture_finished.connect(self._on_capture_finished)
        self.bridge.decoded.connect(self._on_decoded)
        self.bridge.speak_requested.connect(lambda txt, tr: self._speak_async(txt, tr))
        self.bridge.enqueue_speech_requested.connect(lambda txt, tr: self._enqueue_speech(txt, tr))
        self.bridge.work_finished.connect(self._finish_busy_ui)
        self.bridge.playback_finished.connect(self._on_playback_finished)
        self.bridge.task_status.connect(self._show_task_status)
        self.bridge.latest_task.connect(self._show_latest_task)
        self.bridge.chat_setup.connect(self._on_chat_setup)
        self.bridge.chat_delta.connect(self._on_chat_delta)
        self.bridge.task_retry.connect(self._offer_task_retry)
        self.bridge.task_auto_escalate.connect(self._auto_escalate_to_task)
        self.bridge.dream_done.connect(self._on_idle_dream_done)
        self.bridge.gmail_discovered.connect(self._on_gmail_discovered)
        self.bridge.barge_in_heard.connect(self._on_barge_in_heard)
        self.bridge.reminders_due.connect(self._on_reminders_due)
        self.bridge.screen_observed.connect(self._on_screen_observed)

        # Voice, conversation, and memory/dreaming state
        self._closing = False
        self._force_quit = False
        self._bg_stop = threading.Event()
        self.repo_root = ROOT
        self.foreground_cancel = None
        self.activity_lines = []
        self.chat_history = []
        self.voice_misses = 0
        self.pending_dream_turns = 0
        self.dream_running = False
        self.dream_retry_at = 0.0
        self.dream_retry_delay = 30.0
        self._reminder_check_running = False
        self.last_request_spoken = False
        self.last_full_spoken_reply = None
        self.wake_error = None
        self.last_local_step = None
        self.last_open_step = None
        data_dir = Path(os.environ.get("JEAN_DATA_DIR") or Path(os.environ["LOCALAPPDATA"]) / "JEAN")
        self.data_dir = data_dir
        self.trash = WorkspaceTrash(data_dir / "workspace-trash")
        self.voice_settings = QSettings("JEAN", "Desktop")
        # A pinned startup choice is independent of temporary changes during this session.
        startup = self.voice_settings.value("startup/smart_wake_yolo", False, type=bool)
        saved_experience = "pro" if startup else self.voice_settings.value("experience", "simple", type=str)
        self.experience = saved_experience if saved_experience in ("simple", "pro") else "simple"
        saved_mode = "smart" if startup else self.voice_settings.value("mode", "smart", type=str)
        self.mode = saved_mode if self.experience == "pro" and saved_mode in ("smart", "task", "chat") else "smart"
        self.speak_replies = self.voice_settings.value("speak_replies", True, type=bool)
        self.brief_speech = self.voice_settings.value("brief_speech", True, type=bool)
        saved_tts_provider = self.voice_settings.value("tts_provider", "edge", type=str)
        self.tts_provider = (
            saved_tts_provider if saved_tts_provider in ("edge", "kokoro", "piper", "sapi") else "edge"
        )
        self.barge_in_enabled = self.voice_settings.value("barge_in_enabled", True, type=bool)
        self.keep_watching_youtube = self.voice_settings.value("keep_watching_youtube", True, type=bool)
        self.close_to_tray = self.voice_settings.value("close_to_tray", True, type=bool)
        self.idle_dream_enabled = self.voice_settings.value("idle_dream", True, type=bool)
        self.always_on_top = self.voice_settings.value("always_on_top", True, type=bool)
        if not self.always_on_top:
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.Window
                | Qt.WindowType.NoDropShadowWindowHint
            )
        self.model_profiles = model_settings.read(self.voice_settings)
        self.model_dialog = None
        self.settings_dialog = None
        self.backend = self.model_profiles["listening"]["backend"]
        self.listening = False
        self.capture_proc = None
        self.voice_turn = None
        self.voice_session = False
        self.voice_reply = None
        self.mic_level = 0.0
        self.speaking_proc = None
        self.speech_queue = deque()
        self.current_spoken_text = ""
        self.speech_started_at = 0.0
        self.barge_in_proc = None
        self._last_barge_in_trigger_at = 0.0
        self._stopped_speech = set()
        self.busy = False
        self.task_proc = None
        self.task_channel = ""
        self.task_output = []
        self.task_error = ""
        self.review_preview = None
        self.active_task_id = ""
        self.approval = None
        self.chat_setup_detail = ""
        self.status_pending = set()
        self.spoken_status = set()
        try:
            self.playback_meter = PlaybackMeter()
        except OSError:
            self.playback_meter = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 4, 20, 18)
        outer.setSpacing(8)
        orbrow = QHBoxLayout()
        orbrow.addStretch()
        self.reactor = Reactor()
        self.reactor.toggle_message_requested.connect(self.toggle_message)
        orbrow.addWidget(self.reactor)
        orbrow.addStretch()
        outer.addLayout(orbrow)
        self.card = QFrame()
        self.card.setObjectName("card")
        self.card.setMinimumWidth(368)
        box = QVBoxLayout(self.card)
        box.setContentsMargins(19, 16, 19, 16)
        box.setSpacing(8)
        top = QHBoxLayout()
        badge = QLabel("✦  JEAN")
        self.badge = badge
        badge.setObjectName("badge")
        top.addWidget(badge)
        top.addStretch()
        self.status = QLabel("●  READY")
        self.status.setObjectName("status")
        top.addWidget(self.status)
        box.addLayout(top)
        self.title = QLabel("Here when you need me")
        self.title.setObjectName("title")
        self.title.setWordWrap(True)
        self.title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        box.addWidget(self.title)
        self.detail = QLabel("Ask a question or tell J.E.A.N. what to do.")
        self.detail.setObjectName("detail")
        self.detail.setWordWrap(True)
        self.detail.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.detail.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.detail)
        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.talk = QPushButton("● Talk")
        self.talk.setObjectName("mini")
        self.talk.setToolTip("Start or stop microphone capture")
        self.talk.clicked.connect(self.toggle_listen)
        controls.addWidget(self.talk)
        self.stop_speech = QPushButton("Stop speech")
        self.stop_speech.setObjectName("mini")
        self.stop_speech.setToolTip("Stop spoken playback")
        self.stop_speech.clicked.connect(self.stop_speech_playback)
        self.stop_speech.setEnabled(False)
        controls.addWidget(self.stop_speech)
        self.experience_btn = QPushButton("Pro")
        self.experience_btn.setObjectName("mini")
        self.experience_btn.clicked.connect(self.toggle_experience)
        controls.addWidget(self.experience_btn)
        self.mode_btn = QPushButton(f"Mode: {self.mode.capitalize()}")
        self.mode_btn.setObjectName("mini")
        self.mode_btn.setToolTip("Switch between Smart, Task, and Chat")
        self.mode_btn.clicked.connect(self.toggle_mode)
        controls.addWidget(self.mode_btn)
        wake_saved = startup or self.voice_settings.value("wake_enabled", True, type=bool)
        self.wake_button = QPushButton("Wake: On" if wake_saved else "Wake: Off")
        self.wake_button.setObjectName("mini")
        self.wake_button.setCheckable(True)
        self.wake_button.setChecked(wake_saved)
        self.wake_button.setToolTip(
            "Local microphone detection while idle. Say Jean, Dean, Gene, or G."
        )
        self.wake_button.toggled.connect(self._set_wake_enabled)
        controls.addWidget(self.wake_button)
        self.backend_btn = QPushButton("Models")
        self.backend_btn.setObjectName("mini")
        self._update_models_tooltip()
        self.backend_btn.clicked.connect(self.show_model_settings)
        self.more_button = QPushButton("More")
        self.more_button.setObjectName("mini")
        self.more_menu = QMenu(self.more_button)
        self.more_button.setMenu(self.more_menu)
        controls.addWidget(self.more_button)
        box.addLayout(controls)
        self.voice_choice = VoicePicker()
        self._load_voices()
        action_row = QHBoxLayout()
        self.yolo = QPushButton("Ask for approval")
        self.yolo.setCheckable(True)
        self.yolo.setChecked(startup or self.voice_settings.value("yolo", True, type=bool))
        if self.yolo.isChecked():
            self.yolo.setText("YOLO: On")
            self.badge.setText("✦  JEAN · YOLO")
        self.yolo.setToolTip("Switch between asking for approval and YOLO")
        self.yolo.setStyleSheet("QPushButton:checked { background: #f0c64d; color: #18150c; }")
        self.yolo.toggled.connect(self._set_yolo)
        action_row.addWidget(self.yolo)
        stop = QPushButton("Terminate")
        stop.clicked.connect(self._terminate)
        action_row.addWidget(stop)
        history = QPushButton("Activity")
        history.clicked.connect(self._show_activity)
        action_row.addWidget(history)
        self.voice_rate = QComboBox()
        self.voice_rate.setToolTip("Speaking pace")
        for label, rate in (("Natural pace", 0), ("Slower pace", -2), ("Faster pace", 2)):
            self.voice_rate.addItem(label, rate)
        saved_rate = self.voice_settings.value("rate", 0, type=int)
        self.voice_rate.setCurrentIndex(max(0, self.voice_rate.findData(saved_rate)))
        self.voice_rate.currentIndexChanged.connect(
            lambda: self.voice_settings.setValue("rate", self.voice_rate.currentData())
        )
        for button in (self.yolo, stop, history):
            button.setObjectName("mini")
        row = QHBoxLayout()
        self.entry = QLineEdit()
        self.entry.setMinimumHeight(38)
        self.entry.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._update_mode_controls()
        self.entry.returnPressed.connect(self.submit)
        row.addWidget(self.entry)
        send = QPushButton("↑")
        send.setObjectName("send")
        send.setToolTip("Send request")
        send.clicked.connect(self.submit)
        row.addWidget(send)
        box.addLayout(row)
        self.task_options = QWidget()
        options = QVBoxLayout(self.task_options)
        options.setContentsMargins(0, 0, 0, 0)
        workspace_row = QHBoxLayout()
        self.workspace = QLineEdit()
        self.workspace.setPlaceholderText("Configured workspace")
        saved_ws = self.voice_settings.value("workspace", "", type=str)
        if saved_ws and Path(saved_ws).is_dir():
            self.workspace.setText(saved_ws)
        self.workspace.editingFinished.connect(
            lambda: self.voice_settings.setValue("workspace", self.workspace.text().strip())
        )
        workspace_row.addWidget(self.workspace)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._choose_workspace)
        workspace_row.addWidget(browse)
        options.addLayout(workspace_row)
        agent_row = QHBoxLayout()
        self.worker = QLineEdit()
        self.worker.setPlaceholderText("Worker (optional)")
        self.worker.setText(self.voice_settings.value("worker", "", type=str))
        self.worker.editingFinished.connect(
            lambda: self.voice_settings.setValue("worker", self.worker.text().strip())
        )
        agent_row.addWidget(self.worker)
        self.profile = QComboBox()
        self.profile.addItem("Default profile", "")
        self.profile.addItem("Quick prototype", "quick-prototype")
        self.profile.addItem("Polished UI", "polished-ui")
        saved_profile = self.voice_settings.value("profile", "", type=str)
        self.profile.setCurrentIndex(max(0, self.profile.findData(saved_profile)))
        self.profile.currentIndexChanged.connect(
            lambda: self.voice_settings.setValue("profile", self.profile.currentData())
        )
        agent_row.addWidget(self.profile)
        options.addLayout(agent_row)
        self.instruction = QLineEdit()
        self.instruction.setPlaceholderText("Task-specific quality instruction")
        options.addWidget(self.instruction)
        task_row = QHBoxLayout()
        self.task_id = QLineEdit()
        self.task_id.setPlaceholderText("Task ID")
        for label, action in (
            ("Status", self._request_task_status),
            ("Resume", self._resume_task),
            ("Review", self._review_task),
            ("Cancel task", self._cancel_task),
        ):
            button = QPushButton(label)
            button.setObjectName("mini")
            button.clicked.connect(lambda checked=False, callback=action: callback())
            task_row.addWidget(button)
            if label == "Cancel task":
                self.cancel_task_button = button
                button.setEnabled(False)
        self.activity = QLabel()
        self.activity.setTextFormat(Qt.TextFormat.PlainText)
        self.activity.setWordWrap(True)
        self.activity.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.activity.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Minimum)
        self.poll_task = QTimer(self)
        self.poll_task.setInterval(1500)
        self.poll_task.timeout.connect(self._request_task_status)
        self.note = QLabel("Task examples: Start with Codex. Fix the test. · /delegate Fix the test")
        self.note.setObjectName("note")
        self.note.setWordWrap(True)
        options.addWidget(self.note)
        task_actions = QWidget()
        task_box = QVBoxLayout(task_actions)
        task_box.setContentsMargins(0, 0, 0, 0)
        task_box.addWidget(self.task_id)
        task_box.addLayout(task_row)
        task_box.addWidget(self.activity)
        actions = QWidget()
        action_row.setContentsMargins(0, 0, 0, 0)
        actions.setLayout(action_row)
        self.sections = {
            "audio": ("Audio", AudioControls(self.playback_meter, self._open_audio_devices,
                                             None, self.voice_choice, self.voice_rate,
                                             self._switch_audio_device, self._test_speaker)),
            "models": ("Models", self.backend_btn),
            "setup": ("Task setup", self.task_options),
            "tasks": ("Task actions", task_actions),
            "activity": ("Activity and safety", actions),
        }
        self.sections_box = QVBoxLayout()
        box.addLayout(self.sections_box)
        self.section_layout = read_layout(self.voice_settings, self.sections)
        self.open_sections = {key for key, pinned in self.section_layout.items() if pinned}
        self._apply_section_layout()
        self._apply_experience()
        outer.addWidget(self.card)
        self.card.hide()
        toggle_row = QHBoxLayout()
        toggle_row.addStretch()
        self.toggle = QPushButton("Message")
        self.toggle.setObjectName("toggle")
        self.toggle.clicked.connect(self.toggle_message)
        toggle_row.addWidget(self.toggle)
        toggle_row.addStretch()
        outer.addLayout(toggle_row)
        self.setStyleSheet("""
            #card { background: rgba(24, 28, 44, 242); border: 1px solid rgba(183, 178, 242, 48); border-radius: 22px; }
            QLabel { background: transparent; color: #f5f4ff; border: none; }
            #badge { color: #c8bfff; font-size: 11pt; font-weight: 700; letter-spacing: 2px; }
            #status { color: #91dfc5; font-size: 10pt; font-weight: 700; }
            #title { font-size: 17pt; font-weight: 700; }
            #detail { color: #adb5cd; font-size: 12pt; }
            #note { color: #8f9ab5; font-size: 10pt; }
            QLineEdit { color: #f8f7ff; background: rgba(255,255,255,14); border: 1px solid rgba(205,200,255,38); border-radius: 14px; padding: 8px 12px; font-size: 12pt; }
            QLineEdit:focus { border: 1px solid #a79aff; }
            #toggle { background: rgba(24,28,44,230); color: #e7e2ff; border: 1px solid rgba(205,200,255,50); border-radius: 15px; padding: 7px 18px; font-size: 11pt; }
            #toggle:hover { background: #403b68; }
            #send { background: #a99aff; color: #17152c; border: none; border-radius: 15px; font-size: 21pt; font-weight: bold; min-width: 38px; min-height: 38px; }
            #send:hover { background: #c3b9ff; }
            #mini { background: rgba(255,255,255,10); color: #cfc9ff; border: 1px solid rgba(205,200,255,40); border-radius: 11px; padding: 4px 9px; font-size: 10pt; }
            #mini:hover { background: #3a3560; }
            #mini:disabled { color: #6d7390; border-color: rgba(205,200,255,18); }
        """)
        enforce_positive_fonts(self)
        self.detail.ensurePolished()
        self.detail.setMaximumHeight(self.detail.fontMetrics().lineSpacing() * 5 + 6)
        self.talk.ensurePolished()
        talk_fm = self.talk.fontMetrics()
        talk_min = max(talk_fm.horizontalAdvance(text) for text in ("● Talk", "Opening mic…", "■ End recording")) + 24
        self.talk.setMinimumWidth(talk_min)
        self.wake_button.ensurePolished()
        wake_fm = self.wake_button.fontMetrics()
        wake_min = max(wake_fm.horizontalAdvance(text) for text in ("Wake: On", "Wake: Off")) + 24
        self.wake_button.setMinimumWidth(wake_min)
        self.anim = QTimer(self)
        self.anim.timeout.connect(self.tick)
        self.anim.start(50)
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.center().x() - self.width() // 2, screen.center().y() - self.height() // 2)
        self.refresh()
        self.wake_proc = None
        self.capture_standby = None
        self.wake_terminate_only = False
        self.wake_approval = None
        self.approval_listener_failed = None
        self.output_level = 0.0
        self.hotkey_window = wintypes.HWND(int(self.winId()))
        self.hotkey_registered = ctypes.windll.user32.RegisterHotKey(
            self.hotkey_window, TALK_HOTKEY_ID, MOD_SHIFT | MOD_NOREPEAT, VK_CAPITAL
        )
        self.hotkey_pressed = False
        self.last_hotkey_at = float("-inf")
        self.hotkey_filter = TalkHotkey(self._activate_hotkey)
        if self.hotkey_registered:
            QApplication.instance().installNativeEventFilter(self.hotkey_filter)
        self.talk.setToolTip(
            "Start or stop microphone capture with Shift + Caps Lock"
        )
        self.hotkey_timer = QTimer(self)
        self.hotkey_timer.timeout.connect(self._check_hotkey)
        # Only poll GetAsyncKeyState as a fallback when OS RegisterHotKey could not bind.
        if not self.hotkey_registered:
            self.hotkey_timer.start(50)
        self.wake_timer = QTimer(self)
        self.wake_timer.timeout.connect(self._sync_wake_listener)
        self.wake_timer.start(250)
        self.trash_timer = QTimer(self)
        self.trash_timer.timeout.connect(self._expire_trash)
        self.trash_timer.start(60 * 60 * 1000)
        QTimer.singleShot(1000, self._expire_trash)
        self.dream_timer = QTimer(self)
        self.dream_timer.timeout.connect(self._maybe_idle_dream)
        self.dream_timer.start(10 * 60 * 1000)
        self.reminder_timer = QTimer(self)
        self.reminder_timer.timeout.connect(self._check_due_reminders)
        self.reminder_timer.start(10 * 1000)
        QTimer.singleShot(2500, self._check_due_reminders)
        self.tray_icon = None
        self.tray_menu = None
        self._setup_system_tray()

    # ---------- reactor drive ----------

    def on_level(self, value):
        self.mic_level = max(0.0, min(1.0, float(value)))

    def tick(self):
        speaking = self.speaking_proc is not None
        self.output_level = self._playback_output_level() if speaking else 0.0
        level = self.mic_level if self.listening else (self.output_level if speaking else 0.0)
        self.reactor.target = min(1.0, math.sqrt(level) * 1.8)

    def _playback_output_level(self):
        if self.playback_meter is None:
            return 0.0
        if hasattr(self.playback_meter, "wake_playback_peak"):
            output = self.playback_meter.wake_playback_peak()
        else:
            output = self.playback_meter.peak()
        return output or 0.0

    # ---------- controls ----------

    def _set_yolo(self, enabled):
        self.yolo.setText("YOLO: On" if enabled else "Ask for approval")
        self.badge.setText("✦  JEAN · YOLO" if enabled else "✦  JEAN")
        self.voice_settings.setValue("yolo", enabled)
        self._log_activity(f"YOLO {'enabled' if enabled else 'disabled'}")
        if (enabled and self.approval is not None
                and self.approval.property("operation") not in EXPLICIT_APPROVAL_OPERATIONS):
            self._answer_approval("task approved", self.approval)

    def set_mode(self, mode):
        if mode not in ("smart", "task", "chat"):
            return
        anchor = self._ring_position() if self.isVisible() else None
        self.mode = mode
        self.voice_settings.setValue("mode", mode)
        self._update_mode_controls()
        self._resize_around_ring(anchor)

    def _update_mode_controls(self):
        self.mode_btn.setText(f"Mode: {self.mode.capitalize()}")
        self.entry.setPlaceholderText({
            "smart": "Ask J.E.A.N. or give it a task…",
            "task": "Tell J.E.A.N. what to do…",
            "chat": "Ask J.E.A.N. a question…",
        }[self.mode])

    def toggle_mode(self):
        self.set_mode({"smart": "task", "task": "chat", "chat": "smart"}[self.mode])

    def toggle_experience(self):
        self.set_experience("pro" if self.experience == "simple" else "simple")

    def set_experience(self, experience):
        if experience not in ("simple", "pro"):
            return
        anchor = self._ring_position() if self.isVisible() else None
        self.experience = experience
        self.voice_settings.setValue("experience", experience)
        self._apply_experience()
        if anchor is not None:
            self._resize_around_ring(anchor)

    def _apply_experience(self):
        pro = self.experience == "pro"
        self.experience_btn.setText("Simple" if pro else "Pro")
        self.experience_btn.setToolTip(
            "Show the few controls" if pro else "Show workspace, models, and task controls"
        )
        self.mode_btn.setVisible(pro)
        if not pro and self.mode != "smart":
            self.set_mode("smart")
        self.more_button.setVisible(pro)
        if pro:
            self._apply_section_layout()
            return
        for _title, widget in self.sections.values():
            widget.setVisible(False)

    def set_workspace_path(self, path):
        self.workspace.setText(path)
        self.voice_settings.setValue("workspace", path)

    def set_speak_replies(self, enabled):
        self.speak_replies = bool(enabled)
        self.voice_settings.setValue("speak_replies", self.speak_replies)
        if not self.speak_replies:
            self.stop_speech_playback()
        if self.settings_dialog is not None:
            self.settings_dialog.brief_check.setEnabled(self.speak_replies)

    def set_brief_speech(self, enabled):
        self.brief_speech = bool(enabled)
        self.voice_settings.setValue("brief_speech", self.brief_speech)

    def set_tts_provider(self, provider):
        key = self.voice_settings.value(f"voices/{provider}", None)
        matches = [i for i, v in enumerate(self.voices) if v.provider == provider]
        if matches:
            self.voice_choice.setCurrentIndex(next((i for i in matches if self.voices[i].key == key), matches[0]))
        self._sync_voice_controls()

    def _sync_voice_controls(self):
        dialog = self.settings_dialog
        if dialog is not None and hasattr(dialog, "tts_engine_label"):
            dialog.sync_voice_controls()

    def set_barge_in_enabled(self, enabled):
        self.barge_in_enabled = bool(enabled)
        self.voice_settings.setValue("barge_in_enabled", self.barge_in_enabled)
        if not self.barge_in_enabled:
            self._stop_barge_in_listener()

    def set_keep_watching_youtube(self, enabled):
        self.keep_watching_youtube = bool(enabled)
        self.voice_settings.setValue("keep_watching_youtube", self.keep_watching_youtube)

    def set_close_to_tray(self, enabled):
        self.close_to_tray = bool(enabled)
        self.voice_settings.setValue("close_to_tray", self.close_to_tray)

    def set_idle_dream_enabled(self, enabled):
        self.idle_dream_enabled = bool(enabled)
        self.voice_settings.setValue("idle_dream", self.idle_dream_enabled)

    def set_always_on_top(self, enabled):
        self.always_on_top = bool(enabled)
        self.voice_settings.setValue("always_on_top", self.always_on_top)
        was_visible = self.isVisible()
        anchor = self._ring_position() if was_visible else None
        flags = (
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Window
            | Qt.WindowType.NoDropShadowWindowHint
        )
        if self.always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)
        if was_visible:
            self.show()
            self._resize_around_ring(anchor)

    def center_on_screen(self):
        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.center().x() - self.width() // 2, screen.center().y() - self.height() // 2)

    def listening_summary(self):
        return model_settings.LISTENERS.get(self.backend, self.backend)

    def show_memory_review(self):
        from memory_review import MemoryReview
        if not getattr(self, "memory_review", None):
            self.memory_review = MemoryReview(self, EXE)
        else:
            self.memory_review.refresh()
        self.memory_review.show()
        self.memory_review.raise_()
        self.memory_review.activateWindow()

    def show_settings(self):
        if self.settings_dialog is None:
            self.settings_dialog = SettingsDialog(self)
        self.settings_dialog.show()
        self.settings_dialog.raise_()
        self.settings_dialog.activateWindow()

    def open_config_folder(self):
        try:
            self.data_dir.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.data_dir)))
        except OSError as exc:
            self.show_result("Config folder unavailable", str(exc))

    def prompt_remember_fact(self):
        if self.busy or self.voice_turn is not None:
            return
        fact, accepted = QInputDialog.getText(
            self, "Remember a local fact", "What should J.E.A.N. remember? (never enter passwords or keys)"
        )
        if accepted and fact.strip():
            self.busy = True
            self._handle_memory("remember that " + fact.strip())

    def load_settings_status(self, callback, *, cancel=None):
        def work():
            sections = []
            for label, argv in (
                ("Model", [str(EXE), "model", "status"]),
                ("Browser", [str(EXE), "browser", "status"]),
                ("Desktop UIA", [str(EXE), "desktop", "status"]),
                ("MCP", [str(EXE), "mcp", "status"]),
            ):
                if self._closing or (cancel is not None and cancel.is_set()):
                    return
                out, err = self._jean(
                    argv, timeout=10, cancel=cancel, use_saved_models=(label == "Model")
                )
                summary_lines = [
                    line.strip()
                    for line in (out or err).splitlines()
                    if line.strip() and not line.startswith(" ")
                ][:4]
                sections.append(f"[{label}]\n" + ("\n".join(summary_lines) or "(unavailable)"))
            if not self._closing and (cancel is None or not cancel.is_set()):
                callback("\n\n".join(sections))

        threading.Thread(target=work, daemon=True).start()

    def load_settings_memory(self, callback, *, cancel=None):
        def work():
            if self._closing or (cancel is not None and cancel.is_set()):
                return
            mem_out, mem_err = self._jean(
                [str(EXE), "memory", "list"], timeout=10, cancel=cancel, use_saved_models=False
            )
            if self._closing or (cancel is not None and cancel.is_set()):
                return
            pb_out, pb_err = self._jean(
                [str(EXE), "playbook", "list"], timeout=10, cancel=cancel, use_saved_models=False
            )
            if self._closing or (cancel is not None and cancel.is_set()):
                return
            text = (
                "=== Saved Memories ===\n"
                + ((mem_out or mem_err).strip() or "No saved memories yet.")
                + "\n\n=== Known Playbooks ===\n"
                + ((pb_out or pb_err).strip() or "No saved playbooks yet.")
            )
            callback(text)

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _parse_tab_rows(raw_text, *, empty_markers=()):
        rows = []
        for line in (raw_text or "").splitlines():
            clean = line.strip()
            if not clean or clean in empty_markers or "\t" not in clean:
                continue
            parts = [p.strip() for p in clean.split("\t")]
            if parts[0]:
                rows.append((parts[0], " · ".join(p for p in parts if p)))
        return rows

    def load_settings_structured_memory(self, callback, *, cancel=None):
        def work():
            if self._closing or (cancel is not None and cancel.is_set()):
                return
            mem_out, _ = self._jean(
                [str(EXE), "memory", "list"], timeout=10, cancel=cancel, use_saved_models=False
            )
            if self._closing or (cancel is not None and cancel.is_set()):
                return
            pb_out, _ = self._jean(
                [str(EXE), "playbook", "list"], timeout=10, cancel=cancel, use_saved_models=False
            )
            if self._closing or (cancel is not None and cancel.is_set()):
                return
            rem_out, _ = self._jean(
                [str(EXE), "remind", "list", "--json"], timeout=10, cancel=cancel, use_saved_models=False
            )
            if self._closing or (cancel is not None and cancel.is_set()):
                return
            sk_out, _ = self._jean(
                [str(EXE), "memory", "skills", "--limit", "30"],
                timeout=10, cancel=cancel, use_saved_models=False,
            )
            if self._closing or (cancel is not None and cancel.is_set()):
                return
            memories = []
            for raw_id, full in self._parse_tab_rows(mem_out):
                text_part = full.split(" · ")[-1]
                memories.append((raw_id, f"{text_part}  ({raw_id})"))
            playbooks = []
            for raw_name, full in self._parse_tab_rows(pb_out):
                playbooks.append((raw_name, full))
            reminders = []
            try:
                rem_items = json.loads(rem_out) if rem_out.strip().startswith("[") else []
            except json.JSONDecodeError:
                rem_items = []
            for item in rem_items:
                if isinstance(item, dict) and item.get("id"):
                    kind = item.get("kind", "reminder")
                    msg = item.get("message", "")
                    reminders.append((item["id"], f"[{kind}] {msg} ({item['id']})"))
            skills = []
            for raw_line in sk_out.splitlines():
                stripped = raw_line.strip()
                if not stripped or stripped.startswith("No transferable skills"):
                    continue
                parts = raw_line.split("\t")
                if len(parts) >= 6 and parts[0].strip():
                    slug = parts[0].strip()
                    domain = parts[1].strip()
                    conf = parts[2].strip()
                    transfers = parts[3].strip()
                    title = parts[5].strip()
                    pattern = parts[6].strip() if len(parts) > 6 else ""
                    label = f"{domain} {title} ({conf}, {transfers})"
                    if pattern:
                        label = f"{label} — {pattern}"
                    skills.append((slug, label))
            callback(memories, playbooks, reminders, skills)

        threading.Thread(target=work, daemon=True).start()

    def forget_memory_by_id(self, mem_id, *, cancel=None):
        out, err = self._jean(
            [str(EXE), "memory", "forget", "--", mem_id], timeout=10, cancel=cancel, use_saved_models=False
        )
        return (err or out.strip() or f"Forgot memory {mem_id}"), not err

    def undo_playbook_by_name(self, name, *, cancel=None):
        out, err = self._jean(
            [str(EXE), "playbook", "undo", "--", name], timeout=10, cancel=cancel, use_saved_models=False
        )
        return (err or out.strip() or f"Restored playbook {name}"), not err

    def forget_playbook_by_name(self, name, *, cancel=None):
        out, err = self._jean(
            [str(EXE), "playbook", "forget", "--", name], timeout=10, cancel=cancel, use_saved_models=False
        )
        return (err or out.strip() or f"Forgot playbook {name}"), not err

    def forget_skill_by_slug(self, slug, *, cancel=None):
        out, err = self._jean(
            [str(EXE), "memory", "forget-skill", "--", slug], timeout=10, cancel=cancel, use_saved_models=False
        )
        return (err or out.strip() or f"Forgot skill {slug}"), not err

    def cancel_reminder_by_id(self, rem_id, *, cancel=None):
        out, err = self._jean(
            [str(EXE), "remind", "cancel", "--", rem_id], timeout=10, cancel=cancel, use_saved_models=False
        )
        return (err or out.strip() or f"Cancelled reminder {rem_id}"), not err

    @staticmethod
    def _make_tray_icon():
        px = QPixmap(32, 32)
        px.fill(Qt.GlobalColor.transparent)
        painter = QPainter(px)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(24, 28, 44, 245))
        painter.drawEllipse(2, 2, 28, 28)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(86, 227, 216), 3.0))
        painter.drawEllipse(5, 5, 22, 22)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(169, 154, 255))
        painter.drawEllipse(12, 12, 8, 8)
        painter.end()
        return QIcon(px)

    def _setup_system_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(self._make_tray_icon(), self)
        tray.setToolTip("J.E.A.N. — AI Companion")
        menu = QMenu(self)
        menu.addAction("Show / Hide J.E.A.N.", self._toggle_overlay_visibility)
        menu.addAction("Talk now", self._activate_talk)
        menu.addAction("Settings…", self.show_settings)
        menu.addAction("Activity log", self._show_activity)
        menu.addSeparator()
        menu.addAction("Quit J.E.A.N.", self._quit_application)
        tray.setContextMenu(menu)
        tray.activated.connect(self._tray_activated)
        tray.show()
        self.tray_icon = tray
        self.tray_menu = menu

    def _tray_activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._toggle_overlay_visibility()

    def _toggle_overlay_visibility(self):
        if self.isVisible():
            self.hide()
        else:
            self.show()
            if not self.card.isVisible():
                self.toggle_message()
            self.raise_()
            self.activateWindow()

    def _notify_tray(self, title, message):
        if (self.tray_icon is not None and not self._closing
                and QSystemTrayIcon.isSystemTrayAvailable()):
            self.tray_icon.showMessage(
                title, message[:200], QSystemTrayIcon.MessageIcon.Information, 5000
            )

    def _quit_application(self):
        self._force_quit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _open_audio_devices(self, capture):
        try:
            subprocess.Popen(["control.exe", f"mmsys.cpl,,{int(capture)}"], creationflags=NO_WINDOW)
        except OSError as exc:
            self.show_result("Windows audio devices unavailable", str(exc))

    def _switch_audio_device(self, capture, endpoint):
        if self.voice_turn is not None:
            raise OSError("Finish the current voice turn before switching audio devices.")
        self._stop_wake_listener()
        try:
            self.playback_meter.set_default_endpoint(capture, endpoint)
        finally:
            self._sync_wake_listener()

    def _apply_section_layout(self):
        self.more_menu.clear()
        for key in self.section_layout:
            title, widget = self.sections[key]
            self.sections_box.removeWidget(widget)
            self.sections_box.addWidget(widget)
            widget.setVisible(key in self.open_sections)
            if key == "models":
                continue
            action = self.more_menu.addAction(title)
            action.setCheckable(True)
            action.setChecked(key in self.open_sections)
            action.toggled.connect(lambda visible, key=key: self._toggle_section(key, visible))
        self.more_menu.addSeparator()
        self.more_menu.addAction("Work in an app…", self._work_in_app)
        self.more_menu.addAction("Work in a workspace…", self._work_in_workspace)
        self.more_menu.addAction("Memory…", self.show_memory_review)
        self.more_menu.addAction("Dream && consolidate memory", self._trigger_dream_menu)
        self.more_menu.addAction("Known playbooks", self._show_playbooks_menu)
        self.more_menu.addSeparator()
        self.more_menu.addAction("Settings…", self.show_settings)
        self.more_menu.addAction("Models…", self.show_model_settings)
        self.more_menu.addAction("Edit layout…", self._edit_layout)

    def _work_in_app(self):
        if self.busy or self.voice_turn is not None:
            return
        window, accepted = QInputDialog.getText(self, "Work in an app", "Open app or window title")
        if not accepted or not window.strip():
            return
        goal, accepted = QInputDialog.getText(self, "Work in an app", "What should J.E.A.N. do?",
                                              text=self.entry.text())
        if accepted and goal.strip():
            self.entry.clear()
            self.busy = True
            self._run_task("/desktop " + json.dumps({"window": window.strip(), "goal": goal.strip()}))

    def _work_in_workspace(self):
        if self.busy or self.voice_turn is not None:
            return
        goal, accepted = QInputDialog.getText(self, "Work in a workspace",
                                              "What should J.E.A.N. do in the workspace selected with Browse?",
                                              text=self.entry.text())
        if accepted and goal.strip():
            self.entry.clear()
            self.busy = True
            self._run_task("/workspace " + goal.strip())

    def _trigger_dream_menu(self):
        if self.busy or self.voice_turn is not None:
            return
        self.busy = True
        self._handle_memory("dream now")

    def _show_playbooks_menu(self):
        if self.busy or self.voice_turn is not None:
            return
        self.busy = True
        self._handle_workflow("list playbooks")

    def _toggle_section(self, key, visible):
        anchor = self._ring_position()
        if visible:
            self.open_sections.add(key)
        else:
            self.open_sections.discard(key)
        self.sections[key][1].setVisible(visible)
        self._resize_around_ring(anchor)

    def _edit_layout(self):
        editor = LayoutEditor(self, {key: title for key, (title, _) in self.sections.items()},
                              self.section_layout)
        if editor.exec() == QDialog.DialogCode.Accepted:
            anchor = self._ring_position()
            self.section_layout = editor.selection()
            self.open_sections = {key for key, pinned in self.section_layout.items() if pinned}
            self.voice_settings.setValue(LAYOUT_KEY, json.dumps(list(self.section_layout.items())))
            self._apply_section_layout()
            self._resize_around_ring(anchor)
        editor.deleteLater()

    def _log_activity(self, message):
        self.activity_lines.append(f"{time.strftime('%H:%M:%S')}  {message[:1200]}")
        self.activity_lines[:] = self.activity_lines[-200:]
        if hasattr(self, "activity_view"):
            self.activity_view.setPlainText("\n".join(self.activity_lines))
            self.activity_view.verticalScrollBar().setValue(
                self.activity_view.verticalScrollBar().maximum()
            )

    def _show_activity(self):
        if not hasattr(self, "activity_window"):
            self.activity_window = QDialog(self)
            self.activity_window.setWindowTitle("J.E.A.N. activity")
            self.activity_window.resize(650, 380)
            layout = QVBoxLayout(self.activity_window)
            self.activity_view = QPlainTextEdit()
            self.activity_view.setReadOnly(True)
            layout.addWidget(self.activity_view)
        self.activity_view.setPlainText("\n".join(self.activity_lines))
        self.activity_window.show()
        self.activity_window.raise_()

    def _terminate(self):
        self.voice_session = False
        self.stop_speech_playback()
        if self.voice_turn is not None:
            self.voice_turn.abandoned = True
            if self.voice_turn.live:
                self.voice_turn.live.cancelled.set()
            self._stop_capture()
        if self.foreground_cancel is not None:
            self.foreground_cancel.set()
        self._cancel_task()
        self.show_result("Terminate received", "Stopping active J.E.A.N. work.")

    def _update_models_tooltip(self):
        self.backend_btn.setToolTip(
            f'Main brain, decision and listening settings · {model_settings.LISTENERS[self.backend]}'
        )

    def show_model_settings(self):
        if self.model_dialog is None:
            self.model_dialog = model_settings.ModelSettings(self, self.model_profiles)
        self.model_dialog.show()
        self.model_dialog.raise_()
        self.model_dialog.activateWindow()

    def save_model_settings(self, dialog):
        try:
            profiles = {role: dialog.values(role) for role in dialog.fields}
            for role, config in profiles.items():
                key = dialog.keys[role].replacement()
                forget = dialog.forget[role].isChecked()
                if key and forget:
                    raise ValueError("Choose either a replacement key or removal.")
                if key or forget:
                    if not model_settings.origin(role, config):
                        raise ValueError("Enter the endpoint before changing its stored credential.")
                    if key and config["api_key_env"]:
                        raise ValueError("Clear the environment variable field to use a saved key.")
            for role, config in profiles.items():
                key = dialog.keys[role].replacement()
                if key or dialog.forget[role].isChecked():
                    model_settings.store_credential(role, config, key)
            self.voice_settings.setValue("models/v1", json.dumps(profiles))
            self.voice_settings.sync()
            if self.voice_settings.status() != QSettings.Status.NoError:
                raise OSError("Windows could not save the desktop settings.")
        except (OSError, RuntimeError, ValueError) as exc:
            dialog.status.setText(str(exc))
            return
        self.model_profiles = profiles
        self.backend = profiles["listening"]["backend"]
        self._update_models_tooltip()
        if self.settings_dialog is not None:
            self.settings_dialog.sync_from_overlay()
        for role in profiles:
            dialog.refresh_key(role, reset=True)
            dialog.forget[role].setChecked(False)
        dialog.status.setText("Saved. New requests use these settings.")
        self.refresh()

    def test_model_settings(self, dialog):
        role = dialog.selected()
        try:
            config = dialog.values(role)
            key = dialog.keys[role].replacement()
            if key and config["api_key_env"]:
                raise ValueError("Choose either an entered key or an environment variable.")
            if not key and role == "listening" and config["backend"] == model_settings.GEMINI:
                key = model_settings.credential(role, config)
            if role == "main" and not config["provider"] and (key or model_settings.credential(role, config)):
                config["provider"] = "openai_compatible"
                model_settings.validate(role, config)
            profiles = {**self.model_profiles, role: config}
            env = model_settings.cli_environment(profiles, only=role, override=key)
        except (OSError, RuntimeError, ValueError) as exc:
            dialog.status.setText(str(exc))
            return
        dialog.test_button.setEnabled(False)
        dialog.status.setText("Testing with synthetic input…")

        def work():
            try:
                if role == "listening":
                    message = model_settings.probe_listening(config, key)
                else:
                    command = "model" if role == "main" else "decision"
                    output, error = self._jean([str(EXE), command, "ping"], timeout=45,
                                               env=env, use_saved_models=False)
                    if role == "main":
                        _, marker, result = output.partition("\nping ")
                        if marker:
                            lines = result.strip().splitlines()
                            if error:
                                message = "\n".join(line.strip() for line in lines[:3])[:400]
                            else:
                                message = "\n".join(
                                    [lines[0].strip(), *(line for line in lines[1:]
                                                         if line.startswith("reported model"))]
                                )
                        else:
                            message = error or output.strip()
                    else:
                        message = (error or output).strip()
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                message = str(exc)
            dialog.tested.emit(role, message)

        threading.Thread(target=work, daemon=True).start()

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.card.isVisible():
            return
        card_rect = QRectF(self.card.geometry())
        shadow_bounds = card_rect.adjusted(-16, -6, 16, 20)
        if not shadow_bounds.intersects(QRectF(event.rect())):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        # Paint a soft rounded drop shadow directly on the translucent surface
        # instead of QGraphicsDropShadowEffect, which causes offscreen pixmap
        # ghosting/duplication on Windows at fractional DPI during partial repaints.
        for spread, dy, alpha in (
            (12.0, 8.0, 10),
            (9.0, 7.0, 16),
            (6.0, 6.0, 22),
            (3.5, 5.0, 28),
            (1.5, 4.0, 34),
        ):
            rect = card_rect.adjusted(-spread, -spread * 0.35 + dy, spread, spread * 0.65 + dy)
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(rect, 22.0 + spread * 0.5, 22.0 + spread * 0.5)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update()

    def toggle_message(self):
        anchor = self._ring_position()
        visible = self.card.isHidden()
        self.card.setVisible(visible)
        self.toggle.setText("Hide" if visible else "Message")
        self._resize_around_ring(anchor)
        if visible:
            self.entry.setFocus()

    def _ring_position(self):
        return self.reactor.mapToGlobal(self.reactor.rect().center())

    def _fit_card_height(self):
        if not self.card.isVisible():
            return
        self._resize_around_ring(self._ring_position() if self.isVisible() else None)

    def _resize_around_ring(self, anchor=None):
        if anchor is None and self.isVisible():
            anchor = self._ring_position()
        self.sections_box.invalidate()
        card_layout = self.card.layout()
        for index in range(card_layout.count()):
            sub = card_layout.itemAt(index).layout()
            if sub is not None:
                sub.invalidate()
        card_layout.invalidate()
        self.card.updateGeometry()
        self.layout().invalidate()
        self.layout().activate()
        hint = self.sizeHint().expandedTo(self.minimumSizeHint())
        target_w = hint.width()
        if self.card.isVisible():
            margins = self.layout().contentsMargins()
            card_w = max(self.card.minimumWidth(), target_w - margins.left() - margins.right())
            target_w = max(target_w, card_w + margins.left() + margins.right())
        target_h = self.heightForWidth(target_w) if self.hasHeightForWidth() else hint.height()
        target_h = max(target_h, 1)
        if self.isVisible() and anchor is not None:
            ring_center_y = self.reactor.geometry().center().y()
            new_x = anchor.x() - target_w // 2
            new_y = anchor.y() - ring_center_y
            target_rect = QRect(new_x, new_y, target_w, target_h)
            if self.geometry() != target_rect:
                self.setGeometry(target_rect)
                self.layout().activate()
                offset = anchor - self._ring_position()
                if not offset.isNull():
                    self.move(self.pos() + offset)
                self.update()
        else:
            if self.width() != target_w or self.height() != target_h:
                self.resize(target_w, target_h)
                self.layout().activate()
                self.update()

    # ---------- voice in ----------

    def _check_hotkey(self):
        key_state = ctypes.windll.user32.GetAsyncKeyState
        pressed = bool(key_state(0x10) & key_state(VK_CAPITAL) & 0x8000)
        if pressed and not self.hotkey_pressed:
            self._activate_hotkey()
        self.hotkey_pressed = pressed

    def _activate_hotkey(self):
        now = time.monotonic()
        if now - self.last_hotkey_at >= 0.3:
            self.last_hotkey_at = now
            self._activate_talk()

    def _activate_talk(self):
        if not self.card.isVisible():
            self.toggle_message()
        self.raise_()
        if self.talk.isEnabled():
            self.toggle_listen()

    def _wake_idle(self):
        return (self.wake_button.isChecked() and self.voice_turn is None
                and self.voice_reply is None
                and not self.busy and self.task_proc is None
                and self.approval is None and self.speaking_proc is None)

    def _can_listen_for_stop(self):
        return (self.wake_button.isChecked() and not self.listening
                and self.speaking_proc is None)

    def _microphone(self, *, wake=False):
        if self.playback_meter is None:
            raise OSError("Windows could not verify the microphone endpoint.")
        return self.playback_meter.microphone(verify_all_roles=wake)

    def _set_wake_enabled(self, enabled):
        if not enabled:
            self.voice_session = False
            self._release_capture_standby()
        self.voice_settings.setValue("wake_enabled", bool(enabled))
        self.wake_button.setText("Wake: On" if enabled else "Wake: Off")
        if self.settings_dialog is not None and hasattr(self.settings_dialog, "wake_check"):
            with QSignalBlocker(self.settings_dialog.wake_check):
                self.settings_dialog.wake_check.setChecked(bool(enabled))
        self._sync_wake_listener()

    def _sync_wake_listener(self):
        if not self._can_listen_for_stop():
            self._stop_wake_listener()
            return
        terminate_only = not self._wake_idle()
        if self.voice_session and not terminate_only:
            self._stop_wake_listener()
            self._start_capture(conversational=True)
            if self.voice_turn is None:
                self.voice_session = False
            return
        approval = self.approval if self.voice_turn is None else None
        if approval is not None and approval is self.approval_listener_failed:
            approval = None
        if (self.wake_proc is not None and self.wake_terminate_only == terminate_only
                and self.wake_approval is approval):
            return
        self._stop_wake_listener()
        try:
            self._microphone(wake=True)
        except OSError as exc:
            self.wake_button.setChecked(False)
            self._show_wake_error(str(exc))
            return
        self._prepare_capture_standby()
        proc = QProcess(self)
        self.wake_proc = proc
        self.wake_terminate_only = terminate_only
        self.wake_approval = approval
        proc.finished.connect(lambda code, _status: self._wake_finished(proc, code))
        proc.errorOccurred.connect(
            lambda error: self._wake_finished(proc, 1)
            if error == QProcess.ProcessError.FailedToStart else None
        )
        proc.start("powershell.exe", [
            "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-File", str(HERE / ("approval-listener.ps1" if approval else "wake-listener.ps1")),
            *(["-TerminateOnly"] if terminate_only and approval is None else []),
        ])

    def _prepare_capture_standby(self):
        if self._closing:
            return
        if self.capture_standby is not None:
            if self.capture_standby.poll() is None:
                return
            self.capture_standby = None
        try:
            self.capture_standby = subprocess.Popen(
                [*voice_bench.capture_launcher(), "--standby"], cwd=HERE,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        except (RuntimeError, OSError):
            pass  # Normal capture can still start on demand.

    def _release_capture_standby(self):
        proc, self.capture_standby = self.capture_standby, None
        if proc is not None:
            proc.stdin.close()
            threading.Thread(target=proc.wait, daemon=True).start()

    def _stop_wake_listener(self):
        proc = self.wake_proc
        if proc is not None:
            self.wake_proc = None
            for sig in (proc.finished, proc.errorOccurred):
                try:
                    sig.disconnect()
                except (TypeError, RuntimeError):
                    pass
            try:
                if proc.state() != QProcess.ProcessState.NotRunning:
                    proc.kill()
                    proc.waitForFinished(500)
                proc.deleteLater()
            except RuntimeError:
                pass

    def _start_barge_in_listener(self):
        if (not self.barge_in_enabled or self._closing or self.voice_turn is not None
                or self.barge_in_proc is not None):
            return
        try:
            self._microphone(wake=False)
        except OSError:
            return
        argv = [
            "powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass",
            "-File", str(HERE / "wake-listener.ps1"), "-BargeIn",
        ]
        try:
            proc = subprocess.Popen(
                argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
            )
        except OSError:
            return
        self.barge_in_proc = proc

        def reader():
            try:
                if proc.stdout is not None:
                    for raw_line in proc.stdout:
                        if self._closing or self.barge_in_proc is not proc:
                            break
                        parsed = barge_in.parse_barge_in_line(raw_line)
                        if parsed is not None:
                            conf, phrase = parsed
                            self._emit_safe("barge_in_heard", conf, phrase)
            except OSError:
                pass

        threading.Thread(target=reader, daemon=True).start()

    def _stop_barge_in_listener(self):
        proc = self.barge_in_proc
        if proc is not None:
            self.barge_in_proc = None
            try:
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=0.5)
            except (OSError, subprocess.SubprocessError):
                pass
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass

    def _on_barge_in_heard(self, confidence, phrase):
        if self._closing or self.speaking_proc is None or not self.barge_in_enabled:
            return
        now = time.monotonic()
        if now - self._last_barge_in_trigger_at < 0.7:
            return
        speaker_peak = None
        mic_peak = None
        if self.playback_meter is not None:
            try:
                if hasattr(self.playback_meter, "wake_playback_peak"):
                    speaker_peak = self.playback_meter.wake_playback_peak()
                else:
                    speaker_peak = self.playback_meter.peak()
                if hasattr(self.playback_meter, "capture_peak"):
                    mic_peak = self.playback_meter.capture_peak()
            except OSError:
                pass
        elapsed_ms = max(0.0, (now - self.speech_started_at) * 1000.0)
        trigger, reason = barge_in.BargeInGate.should_trigger(
            phrase,
            confidence,
            spoken_text=self.current_spoken_text,
            speaker_peak=speaker_peak,
            mic_peak=mic_peak,
            elapsed_ms=elapsed_ms,
        )
        if not trigger:
            return
        self._last_barge_in_trigger_at = now
        self._log_activity(f'Barge-in triggered on "{phrase}" ({confidence:.2f}; {reason})')
        normalized = barge_in.BargeInGate.normalize_phrase(phrase)
        self.stop_speech_playback()
        if normalized == "jean terminate":
            self._terminate()
            return
        if not self.card.isVisible():
            self.toggle_message()
        self.raise_()
        QTimer.singleShot(180, lambda: self._open_mic_after_barge_in())

    def _open_mic_after_barge_in(self):
        if self._closing or self.voice_turn is not None or self.speaking_proc is not None:
            return
        self.voice_session = True
        self._start_capture(conversational=True)

    def _show_wake_error(self, detail):
        repeated = detail == self.wake_error
        self.wake_error = detail
        self.show_result("Wake listener unavailable", detail, log=not repeated)

    def _wake_finished(self, proc, code):
        if self._closing or self.wake_proc is not proc:
            return
        try:
            output = bytes(proc.readAllStandardOutput()).decode(errors="replace").splitlines()
            error = bytes(proc.readAllStandardError()).decode(errors="replace").strip()
            err_str = proc.errorString()
        except RuntimeError:
            self.wake_proc = None
            return
        approval = self.wake_approval
        self.wake_proc = None
        try:
            proc.deleteLater()
        except RuntimeError:
            pass
        if not code and any(item in output for item in ("WAKE", "TERMINATE", "APPROVE", "DENY")):
            self.wake_error = None
        if approval is not None and ("APPROVE" in output or "DENY" in output):
            if not code and self._can_listen_for_stop():
                self._answer_approval("task approved" if "APPROVE" in output else "deny task", approval)
        elif not code and "TERMINATE" in output:
            if self._can_listen_for_stop():
                self._terminate()
        elif approval is not None:
            if self.approval is approval:
                self.approval_listener_failed = approval
                approval.setInformativeText("Use Talk, type “task approved”, or click Yes.")
        elif code or "WAKE" not in output:
            self.wake_button.setChecked(False)
            self._show_wake_error(error or err_str)
        elif self._wake_idle():
            self.voice_session = True
            self._log_activity("Wake detected; opening microphone")
            self._start_capture(conversational=True)
            if self.voice_turn is None:
                self.voice_session = False
            if not self.card.isVisible():
                self.toggle_message()
            self.raise_()

    def toggle_listen(self):
        if self.listening:
            self._stop_capture()
        else:
            self._start_capture()

    def _start_capture(self, *, conversational=False):
        task = self.task_proc if self.cancel_task_button.isEnabled() else None
        if self.voice_turn is not None or (self.busy and task is None and self.approval is None):
            self.bridge.result.emit("JEAN needs a moment",
                                    "Finish the current step before listening.")
            return
        self._stop_wake_listener()
        self._stop_barge_in_listener()
        self.stop_speech_playback()
        try:
            microphone = self._microphone(wake=conversational)
            directory = tempfile.TemporaryDirectory(prefix="jean-voice-", ignore_cleanup_errors=True)
        except OSError as exc:
            self.show_result("Voice unavailable", str(exc))
            return
        root = Path(directory.name)
        turn = VoiceTurn(self.mode, self.backend, task, directory,
                         conversational=conversational, approval=self.approval)
        try:
            argv, cwd = voice_bench.capture_command(
                root / "clip.wav",
                root / "stop.marker",
                max_seconds=30.0 if conversational else 20.0, microphone=microphone)
            if conversational:
                argv.extend(["--idle", "15"])
            if turn.backend == model_settings.GEMINI:
                config = self.model_profiles["listening"]
                key = model_settings.credential("listening", config)
                if not key:
                    raise ValueError("Enter a Google AI Studio key in Models → Listening.")
                turn.live = gemini_listening.Listening(config["model"], key)
                argv.append("--stream-pcm")
            proc, self.capture_standby = self.capture_standby, None
            if proc is not None and proc.poll() is None:
                try:
                    args = argv[argv.index("--out"):]
                    proc.stdin.write(json.dumps(args) + "\n")
                    proc.stdin.close()
                except OSError:
                    proc = None
            else:
                if proc is not None:
                    for pipe in (proc.stdin, proc.stdout):
                        if pipe is not None:
                            try:
                                pipe.close()
                            except OSError:
                                pass
                proc = None
            if proc is None:
                proc = subprocess.Popen(
                    argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    creationflags=NO_WINDOW)
        except (RuntimeError, OSError, ValueError) as exc:
            if turn.live:
                turn.live.cancelled.set()
            directory.cleanup()
            self.show_result("Voice unavailable", str(exc))
            return
        self.voice_turn = turn
        self.capture_proc = proc
        self.listening = True
        self.mic_level = 0.0
        self.talk.setText("Opening mic…")
        self.talk.setEnabled(False)
        self.status.setText("●  OPENING MIC")
        QTimer.singleShot(35_000, lambda: self._expire_capture(turn, proc))
        threading.Thread(target=self._capture_reader, args=(turn, proc), daemon=True).start()

    def _on_capture_ready(self, turn):
        if self.voice_turn is not turn or turn.abandoned:
            return
        self.talk.setText("■ End recording")
        self.talk.setEnabled(True)
        self.status.setText("●  LISTENING")
        if turn.conversational and self.wake_button.isChecked():
            self._prepare_capture_standby()
        self._log_activity(f"Microphone ready in {round(1000 * (time.monotonic() - turn.opening_at))} ms")
        self.show_result("Microphone is listening", (
            'Say “task approved” or “deny task”.' if turn.approval is not None
            else 'Say “task status” or “cancel task”.' if turn.task is not None
            else 'Speak now or say “Stop JEAN” to end the conversation.' if turn.conversational
            else "Speak now, then click End recording."
        ))

    def _stop_capture(self):
        turn = self.voice_turn
        if turn is not None and self.capture_proc is not None and turn.released_at is None:
            turn.released_at = time.monotonic()
            try:
                (Path(turn.directory.name) / "stop.marker").touch()
            except OSError as exc:
                self.show_result("Could not end capture", str(exc))

    def _expire_capture(self, turn, proc):
        if self.voice_turn is turn and self.capture_proc is proc and proc.poll() is None:
            proc.kill()

    def _capture_reader(self, turn, proc):
        saw_ready = False
        error = ""
        diagnostic = ""
        ended_at = 0.0
        try:
            with proc.stdout:
                for line in proc.stdout:
                    line = line.strip()
                    if line.startswith("LEVEL "):
                        try:
                            self.bridge.level.emit(float(line.split(maxsplit=1)[1]))
                        except ValueError:
                            pass
                    elif line == "READY":
                        saw_ready = True
                        self.bridge.capture_ready.emit(turn)
                    elif line.startswith("SPEECH "):
                        try:
                            turn.heard_speech |= float(line[7:]) >= 0.012
                        except ValueError:
                            pass
                    elif line == "ENDED":
                        ended_at = time.monotonic()
                    elif line.startswith("AUDIO ") and turn.live:
                        if not turn.abandoned and not turn.live.result.done():
                            turn.live.chunks.put(line[6:])
                    elif line.startswith("ERROR "):
                        error = line[6:]
                    elif line and not line.startswith(("SPEECH ", "DONE ")):
                        diagnostic = line
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired) as exc:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            error = str(exc)
        if not saw_ready or proc.returncode != 0:
            error = error or diagnostic or "microphone capture did not finish successfully"
        if turn.live:
            if error or turn.abandoned or (turn.conversational and not turn.heard_speech):
                turn.live.cancelled.set()
            turn.live.ended.set()
        self.bridge.capture_finished.emit(turn, error, ended_at)

    def _on_capture_finished(self, turn, error, ended_at):
        if self.voice_turn is not turn:
            turn.directory.cleanup()
            return
        self.listening = False
        self.mic_level = 0.0
        self.capture_proc = None
        self.talk.setText("● Talk")
        self.talk.setEnabled(True)
        clip = Path(turn.directory.name) / "clip.wav"
        if turn.conversational and (error or turn.abandoned or not turn.heard_speech):
            self.voice_session = False
            if not error and not turn.abandoned:
                self.show_result("Conversation ended", "Say JEAN to start again.")
                self._finish_voice(turn)
                return
        if turn.abandoned or error or not clip.is_file():
            if not turn.abandoned:
                self.show_result("Microphone failed", error or "no WAV was produced")
            self._finish_voice(turn)
            return
        start = turn.released_at or ended_at or time.monotonic()
        self.status.setText("●  TRANSCRIBING")
        self.detail.setText(f"{turn.backend} is decoding the clip…")
        self._fit_card_height()

        def work():
            try:
                if turn.live:
                    transcript, failure = turn.live.result.result(timeout=23), ""
                else:
                    outcome = voice_bench.decode_clip(turn.backend, clip, timeout=240)
                    if (turn.backend == "project2-hybrid" and not turn.abandoned
                            and "Expected one model under" in (outcome["error"] or "")):
                        turn.asr_fallback = True
                        turn.backend = "project9-whisper"
                        outcome = voice_bench.decode_clip(turn.backend, clip, timeout=240)
                    transcript, failure = outcome["transcript"].strip(), outcome["error"] or ""
            except TimeoutError:
                if turn.live:
                    turn.live.cancelled.set()
                transcript, failure = "", "Gemini Live transcription timed out."
            except (OSError, RuntimeError, ValueError) as exc:
                transcript, failure = "", str(exc)
            finally:
                turn.directory.cleanup()
            self.bridge.decoded.emit(turn, transcript, failure, round((time.monotonic() - start) * 1000))

        threading.Thread(target=work, daemon=True).start()

    def _on_decoded(self, turn, transcript, error, elapsed_ms):
        if self.voice_turn is not turn or turn.abandoned:
            self._finish_voice(turn)
            return
        if turn.asr_fallback:
            self._log_activity("Project 2 model unavailable. Retried this recording with Project 9.")
        if error or not transcript:
            if turn.conversational and not error and self.voice_misses < 1:
                self.voice_misses += 1
                self.show_result("Didn't catch that", "Go ahead — I'm still listening.")
                self._finish_voice(turn)
                self._speak_async("Didn't catch that. Go ahead.", False)
                return
            if turn.conversational:
                self.voice_session = False
                self.voice_misses = 0
            self.show_result("Transcription failed", error or "empty transcript")
            self._finish_voice(turn)
            self._speak_async(
                "I couldn't understand that. Say Jean when you want to try again."
                if turn.conversational else "I couldn't understand that. Please try again.",
                False,
            )
            return
        self.voice_misses = 0
        if turn.conversational and voice_bench.normalize_tokens(transcript) in STANDBY_PHRASES:
            self.voice_session = False
            self.show_result("Standing by", "Say JEAN whenever you need me.")
            self._finish_voice(turn)
            self._speak_async("Standing by. Say Jean whenever you need me.", False)
            return
        address = WAKE_ADDRESS.match(transcript)
        if address and voice_bench.normalize_tokens(transcript[address.end():]) == "terminate":
            self._finish_voice(turn)
            self._terminate()
            return
        if address:
            transcript = transcript[address.end():].strip()
            if not transcript:
                self._finish_voice(turn)
                self.voice_session = True
                self.show_result("JEAN", "Yes? I'm listening.")
                self._speak_async("Yes? I'm listening.", False)
                return
        self.show_result("Heard you", f"{transcript}\n{turn.backend} · {elapsed_ms} ms to text")
        if self._answer_approval(transcript, turn.approval):
            self._finish_voice(turn)
            self._speak_async("I received your approval response.", False)
            return
        mode = request_mode(turn.mode, transcript)
        if turn.task is not None:
            self._voice_task_control(turn, transcript)
        else:
            self._finish_voice(turn)
            self.busy = True
            self.voice_reply = ["I finished handling your request. Check the activity panel for details."]
            self._submit_request(mode, transcript, spoken=True)

    def _finish_voice(self, turn):
        turn.directory.cleanup()
        if self.voice_turn is turn:
            self.voice_turn = None
            self._update_status()

    def _voice_task_control(self, turn, transcript):
        words = voice_bench.normalize_tokens(transcript)
        if self.task_proc is not turn.task:
            reply = "That task already finished. Start a new recording for another request."
            self.show_result("Task already finished", reply)
        elif words in {"task status", "status", "what is it doing", "what s it doing", "whats it doing"}:
            self._finish_voice(turn)
            self._request_task_status(speak=True, task_id=self.active_task_id)
            return
        elif words in {"cancel task", "cancel the task"}:
            self._finish_voice(turn)
            self._cancel_task()
            self._speak_async("I requested task cancellation.", False)
            return
        else:
            reply = "The task is still running. Say task status or cancel task."
            self.show_result("Task still running", reply)
        self._finish_voice(turn)
        self._speak_async(reply, False)

    def _submit_request(self, mode, text, *, spoken=False, allow_task_escalation=True):
        self.last_request_spoken = spoken
        cleaned_cmd = voice_bench.normalize_tokens(site_request_text(text))
        if cleaned_cmd in {"read the full reply", "read full reply", "read the full answer"}:
            reply = self.last_full_spoken_reply
            if reply:
                self._speak_async(*reply, full=True)
            else:
                self._speak_async("There isn't a longer spoken reply yet.", False)
            self._finish_busy_ui()
            return
        if cleaned_cmd in {"hear me", "do you hear me", "just say something", "say something"}:
            reply = "Yes, I can hear you." if cleaned_cmd.endswith("hear me") else "I'm here. What would you like to do?"
            self.show_result("JEAN", reply)
            self._speak_async(reply, False)
            self._finish_busy_ui()
            return
        if cleaned_cmd in {"new conversation", "clear chat", "reset chat", "fresh conversation"}:
            self.chat_history.clear()
            self.show_result("Conversation reset", "Starting a fresh conversation.")
            self._finish_busy_ui()
            if spoken:
                self._speak_async("Starting a fresh conversation.", False)
            return
        desktop_request = cleaned_cmd
        if desktop_request in {"desktop windows", "list windows", "show open windows"}:
            self._list_desktop_windows()
            return
        if (self._handle_reminder(text) or self._handle_companion_control(text)
                or self._handle_memory(text) or self._handle_workflow(text)):
            return
        scope = clock_request(text)
        if scope:
            self.last_local_step = None
            try:
                answer = clock_answer(scope)
            except (OSError, subprocess.SubprocessError):
                self.show_result("Clock unavailable", "Windows could not read the Sri Lanka clock.")
                self._finish_busy_ui()
                return
            self.show_result("Sri Lanka time" if scope == "sri-lanka" else "Device time", answer)
            self.last_local_step = ["clock", scope]
            self._finish_busy_ui()
            self._speak_async(answer, False)
            return
        mode = request_mode(mode, text)
        if mode == "task":
            self.last_local_step = None
            request = site_request_text(text).rstrip(".").strip()
            if youtube_tab_playback(text):
                self._run_task("/desktop " + json.dumps({
                    "window": "YouTube", "goal": text, "launch": False,
                }))
                return
            if re.fullmatch(r"(?:create|add|make)\s+(?:a\s+|new\s+|a new\s+)?section", request, re.I):
                self.entry.setText(text + " ")
                self.show_result("Where should the section go?",
                                 "Name the app, document or workspace, and give the section a heading.")
                self._finish_busy_ui()
                return
            spotify = re.fullmatch(r"((?:play|search|find|pause)\b.*?)\s+(?:on|in)\s+Spotify", request, re.I)
            if spotify:
                self._run_task("/desktop " + json.dumps({
                    "window": "Spotify", "goal": spotify[1].strip(), "launch": True,
                }))
                return
            if request and not text.lstrip().startswith("/") and request != text:
                text = request
        self._log_activity(f"{mode.capitalize()} request: {text}")
        command, _, task_id = text.partition(" ")
        if command.lower() == "/status":
            if task_id.strip():
                self.task_id.setText(task_id.strip())
            self._request_task_status()
            self._finish_busy_ui()
            return
        if mode == "task" and self._handle_trash(text):
            return
        elif mode == "task" and gmail_request(text):
            self._open_gmail()
        elif mode == "task" and controlled_browser_task_request(text):
            self._run_task(text)
        elif mode == "task" and (
                self._open_requested_site(text, spoken=True) if spoken
                else self._open_requested_site(text)):
            self._finish_busy_ui()
        elif mode == "task" and command.lower() == "/browse":
            self._browse(task_id.strip())
        elif mode == "chat":
            self._run_chat(text, allow_task_escalation=allow_task_escalation)
        else:
            self._run_task(text)

    def _emit_safe(self, signal, *args):
        if self._closing:
            return
        try:
            if isinstance(signal, str):
                signal = getattr(self.bridge, signal)
            signal.emit(*args)
        except RuntimeError:
            # Widget/Bridge was already destroyed during interpreter or app shutdown.
            pass

    def _finish_busy(self):
        # Safe from a worker thread: the connected GUI slot owns all widgets.
        self._emit_safe("work_finished")

    def _finish_busy_ui(self):
        self.foreground_cancel = None
        self.busy = False
        self._update_status()
        if self.voice_reply is not None:
            pending = self.voice_reply
            QTimer.singleShot(0, lambda: self._finish_voice_reply(pending))

    def _finish_voice_reply(self, pending):
        if self.voice_reply is pending and not self.busy:
            self._speak_async(pending[0], False)

    def _update_status(self):
        if self.listening:
            label = "LISTENING"
        elif self.approval is not None:
            label = "AWAITING APPROVAL"
        elif self.voice_turn is not None:
            label = "TRANSCRIBING"
        elif self.speaking_proc is not None:
            label = "SPEAKING"
        elif self.task_proc is not None:
            label = "CANCELLING" if self.cancel_sent else "TASK"
        elif self.busy:
            label = "CHATTING"
        else:
            label = "READY"
        self.status.setText(f"●  {label}")

    # ---------- chat (read-only) ----------

    def _format_chat_context(self):
        if not self.chat_history:
            return ""
        lines = []
        budget = 3000
        for speaker, content in self.chat_history[-10:]:
            entry = f"{speaker}: {content[:500]}"
            if sum(len(item) + 1 for item in lines) + len(entry) > budget:
                break
            lines.append(entry)
        return "\n".join(lines)

    def _on_chat_delta(self, partial):
        if self._closing or not self.busy:
            return
        self.title.setText("JEAN")
        self.detail.setText((partial or "").strip()[:600])
        self._fit_card_height()

    def _jean_stream(self, argv, timeout, on_line, cancel=None, env=None, use_saved_models=True):
        try:
            if use_saved_models:
                env = model_settings.cli_environment(self.model_profiles, env)
            proc = subprocess.Popen(
                argv, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW, env=env,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return "", str(exc)

        timed_out = threading.Event()
        done = threading.Event()
        deadline = time.monotonic() + timeout

        def watchdog():
            while not done.is_set():
                if time.monotonic() >= deadline or (cancel is not None and cancel.is_set()):
                    if cancel is None or not cancel.is_set():
                        timed_out.set()
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    return
                done.wait(0.15)

        wd = threading.Thread(target=watchdog, daemon=True)
        wd.start()
        collected = []
        stderr_text = ""
        try:
            if proc.stdout is not None:
                for raw_line in proc.stdout:
                    collected.append(raw_line)
                    on_line(raw_line)
            if proc.stderr is not None:
                stderr_text = proc.stderr.read()
            proc.wait(timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            try:
                proc.kill()
            except OSError:
                pass
            done.set()
            return "".join(collected), str(exc)
        finally:
            done.set()
            wd.join(timeout=0.5)

        if cancel is not None and cancel.is_set():
            return "".join(collected), "terminated"
        if timed_out.is_set():
            return "".join(collected), f"timed out after {timeout}s"
        out = "".join(collected) + (("\n" + stderr_text) if stderr_text else "")
        if proc.returncode != 0:
            tail = [line for line in out.strip().splitlines() if line.strip()]
            return out, tail[-1] if tail else f"exit code {proc.returncode}"
        return out, ""

    def _run_chat(self, text, *, allow_task_escalation=True):
        self.status.setText("●  CHATTING")
        self.detail.setText("jean chat is thinking (read-only)…")
        self._fit_card_height()

        context_text = self._format_chat_context()
        can_escalate = bool(allow_task_escalation)
        cancel = self.foreground_cancel = threading.Event()

        def work():
            argv = [str(EXE), "chat", text]
            if context_text:
                argv.extend(["--context", context_text])
            # Preserve direct _jean mocking compatibility while defaulting to real --stream in production.
            if "_jean" in self.__dict__:
                reply, error = self._jean(argv, timeout=180, cancel=cancel)
                if cancel.is_set():
                    self._finish_busy()
                    return
                if error and PROVIDER_NONE_MARKER in error:
                    self._finish_busy()
                    self.bridge.chat_setup.emit(reply.strip() or error)
                    return
                if error:
                    self.bridge.result.emit("Chat failed", error)
                    self.bridge.speak_requested.emit("I couldn't get a response from the main model.", False)
                elif re.search(r'\brun as["”]? (?:a )?task\b', reply, re.IGNORECASE):
                    if can_escalate:
                        self._finish_busy()
                        self.bridge.task_auto_escalate.emit(text)
                        return
                    self.bridge.task_retry.emit(text)
                else:
                    clean_reply = reply.strip() or "(empty reply)"
                    self.chat_history.append(("User", text[:500]))
                    self.chat_history.append(("JEAN", clean_reply[:500]))
                    self.chat_history[:] = self.chat_history[-20:]
                    self.pending_dream_turns += 1
                    self.bridge.chat_setup.emit("")
                    self.bridge.result.emit("JEAN", clean_reply)
                    self.bridge.transcript.emit(f"JEAN: {clean_reply}")
                    self.bridge.speak_requested.emit(clean_reply, False)
                self._finish_busy()
                return

            stream_argv = [*argv, "--stream"]
            accumulated = []
            sentence_buf = ""
            final_text = ""
            spoken_chars = 0
            last_ui_emit = 0.0
            spoke_any_chunk = False
            escalation_suspected = False

            def handle_line(raw_line):
                nonlocal sentence_buf, final_text, spoken_chars, last_ui_emit, spoke_any_chunk, escalation_suspected
                s = raw_line.strip()
                if not s:
                    return
                try:
                    frame = json.loads(s)
                except json.JSONDecodeError:
                    return
                if isinstance(frame, dict) and "delta" in frame:
                    delta = str(frame["delta"])
                    if not delta:
                        return
                    accumulated.append(delta)
                    full_so_far = "".join(accumulated)
                    if re.search(r'\brun as["”]? (?:a )?task\b', full_so_far, re.IGNORECASE):
                        escalation_suspected = True
                    now = time.monotonic()
                    if now - last_ui_emit >= 0.08:
                        last_ui_emit = now
                        self._emit_safe("chat_delta", full_so_far)
                    if self.speak_replies and self.voice_turn is None and not escalation_suspected:
                        sentence_buf += delta
                        ready, sentence_buf = split_speakable_sentences(sentence_buf)
                        for sent in ready:
                            if self.brief_speech and spoken_chars >= 220:
                                continue
                            piece = sent[:220] if self.brief_speech and spoken_chars + len(sent) > 220 else sent
                            spoken_chars += len(piece) + 1
                            spoke_any_chunk = True
                            self._emit_safe("enqueue_speech_requested", piece, False)
                elif isinstance(frame, dict) and frame.get("done") is True:
                    final_text = str(frame.get("text") or "")

            raw_out, error = self._jean_stream(stream_argv, timeout=180, on_line=handle_line, cancel=cancel)
            if cancel.is_set():
                self._finish_busy()
                return
            reply = final_text or "".join(accumulated) or raw_out
            if error and PROVIDER_NONE_MARKER in error:
                self._finish_busy()
                self.bridge.chat_setup.emit(reply.strip() or error)
                return
            if error and not reply.strip():
                self.bridge.result.emit("Chat failed", error)
                self.bridge.speak_requested.emit("I couldn't get a response from the main model.", False)
            elif re.search(r'\brun as["”]? (?:a )?task\b', reply, re.IGNORECASE):
                if can_escalate:
                    self._finish_busy()
                    self.bridge.task_auto_escalate.emit(text)
                    return
                self.bridge.task_retry.emit(text)
            else:
                clean_reply = reply.strip() or "(empty reply)"
                self.chat_history.append(("User", text[:500]))
                self.chat_history.append(("JEAN", clean_reply[:500]))
                self.chat_history[:] = self.chat_history[-20:]
                self.pending_dream_turns += 1
                self.bridge.chat_setup.emit("")
                self.bridge.result.emit("JEAN", clean_reply)
                self.bridge.transcript.emit(f"JEAN: {clean_reply}")
                if self.voice_reply is not None:
                    self.voice_reply = None
                tail = sentence_buf.strip()
                if spoke_any_chunk:
                    if tail and self.speak_replies and (not self.brief_speech or spoken_chars < 220):
                        self._emit_safe("enqueue_speech_requested", tail, False)
                    if self.brief_speech and len(" ".join(clean_reply.split())) > 220:
                        self.last_full_spoken_reply = (clean_reply, False)
                else:
                    self._emit_safe("enqueue_speech_requested", clean_reply, False)
            self._finish_busy()

        threading.Thread(target=work, daemon=True).start()

    def _auto_escalate_to_task(self, text):
        if self.busy or self.voice_turn is not None:
            return
        self._log_activity(f"Smart mode escalated to task: {text}")
        self.busy = True
        self._submit_request("task", text, spoken=self.last_request_spoken, allow_task_escalation=False)

    def _offer_task_retry(self, text):
        if not self.entry.text().strip():
            self.entry.setText(text)
        self.show_result("Run this as a task", "Rephrase what you want J.E.A.N. to do, then press Send.")
        self._speak_async("Please tell me the exact action you want me to run.", False)

    def _chat_idle(self):
        return not self.busy and self.voice_turn is None and self.task_proc is None

    def _on_chat_setup(self, diagnostic):
        self.chat_setup_detail = diagnostic
        if diagnostic and self._chat_idle():
            self._present_chat_setup()

    def _present_chat_setup(self):
        self.show_result(CHAT_SETUP_TITLE, CHAT_SETUP_HINT)
        self.detail.setToolTip(self.chat_setup_detail)

    def _choose_workspace(self):
        directory = QFileDialog.getExistingDirectory(self, "Choose task workspace", self.workspace.text())
        if directory:
            self.set_workspace_path(directory)

    def _open_requested_site(self, text, *, spoken=False):
        address = web_request(text)
        remainder = ""
        if address is None:
            parts = re.split(r"\s+and\s+", text, maxsplit=1, flags=re.IGNORECASE)
            if len(parts) != 2 or web_request(parts[0]) != "https://www.youtube.com/":
                requested = SITE_REQUEST.fullmatch(site_request_text(text))
                if requested and requested["browser"]:
                    self.show_result("Which website?", f'I heard “{requested["destination"]}”. '
                                     "Say the site name again or enter its URL.")
                    if spoken:
                        self._speak_async("Which website should I open?", False)
                    return True
                return False
            address = "https://www.youtube.com/"
            remainder = "\nPlease repeat the second request separately."
        if not valid_web_url(address):
            self.show_result("Browser request failed", "Enter a valid web URL.")
            if spoken:
                self._speak_async("I need a valid web address.", False)
            return True
        opened = QDesktopServices.openUrl(QUrl(address))
        if opened:
            self.last_local_step = ["browser", address]
            self.last_open_step = self.last_local_step
        self.show_result("Sent to your browser" if opened else "Could not open browser",
                         QUrl(address).toDisplayString() + (remainder if opened else ""))
        if spoken:
            reply = "I couldn't open your browser."
            if opened:
                reply = "I sent YouTube to your browser." if address == "https://www.youtube.com/" else "I sent that to your browser."
                if remainder:
                    reply += " Please repeat the second request separately."
            self._speak_async(reply, False)
        return True

    def _app_discovery_env(self, base=None):
        source = os.environ if base is None else base
        blocked = {
            model_settings.MAIN_KEY,
            model_settings.DECISION_KEY,
            "JEAN_MODEL_API_KEY",
            "JEAN_DECISION_API_KEY",
            "JEAN_MODEL_API_KEY_ENV",
            "JEAN_DECISION_CONFIG",
            *(
                config.get("api_key_env", "")
                for config in self.model_profiles.values()
                if isinstance(config, dict) and config.get("api_key_env")
            ),
        }
        return {
            key: value
            for key, value in source.items()
            if key not in blocked and not key.endswith("_API_KEY")
        }

    def _open_gmail(self, on_done=None):
        remembered = self.voice_settings.value("gmail_app", "")
        env = self._app_discovery_env()

        def work():
            output, error = self._jean([
                "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                "Get-StartApps | Where-Object Name -eq 'Gmail' | Select-Object -ExpandProperty AppID",
            ], timeout=5, env=env, use_saved_models=False)
            apps = sorted({line.strip() for line in output.splitlines()
                           if re.fullmatch(r"[\w.!-]+", line.strip())})
            self.bridge.gmail_discovered.emit(apps, error, remembered, on_done)

        threading.Thread(target=work, daemon=True).start()

    def _on_gmail_discovered(self, apps, error, remembered, on_done):
        app = remembered if remembered in apps else apps[0] if len(apps) == 1 else None
        opened = False
        if error or app is None:
            self.show_result("Could not open Gmail", error or (
                "Windows lists multiple Gmail apps." if apps else "Windows did not list a Gmail app."
            ))
        else:
            try:
                subprocess.Popen(
                    ["explorer.exe", rf"shell:AppsFolder\{app}"],
                    creationflags=NO_WINDOW,
                    env=self._app_discovery_env(),
                )
            except OSError as exc:
                self.show_result("Could not open Gmail", str(exc))
            else:
                self.voice_settings.setValue("gmail_app", app)
                self.last_local_step = ["gmail", ""]
                self.last_open_step = self.last_local_step
                self.show_result("Sent to Gmail app", "Opening your installed Gmail app.")
                opened = True
        if callable(on_done):
            on_done(opened)
        else:
            self._finish_busy_ui()

    def _handle_workflow(self, text):
        text = site_request_text(text).rstrip(".").strip()
        lower = text.casefold()
        if lower in {"list playbooks", "show playbooks", "show my playbooks", "what tasks do you know"}:
            self._run_task("/playbook list")
            return True
        playbook_cmd = re.fullmatch(
            r"(?P<verb>run|undo|forget|show)\s+playbook\s+(?P<rest>.+)",
            text, re.IGNORECASE,
        )
        if playbook_cmd:
            verb = playbook_cmd["verb"].casefold()
            rest = playbook_cmd["rest"].strip()
            if verb == "show":
                def work():
                    try:
                        output, error = self._jean(
                            [str(EXE), "playbook", "show", "--", rest],
                            timeout=5, use_saved_models=False,
                        )
                        if error:
                            self.bridge.result.emit("Playbook unavailable", error)
                        else:
                            self.bridge.result.emit("Saved playbook", output.strip())
                    finally:
                        self._finish_busy()

                threading.Thread(target=work, daemon=True).start()
                return True
            self._run_task(f"/playbook {verb} {rest}")
            return True
        if lower in {"list workflows", "show my workflows"}:
            self.voice_settings.beginGroup("workflows")
            try:
                names = self.voice_settings.childKeys()
            finally:
                self.voice_settings.endGroup()
            self.show_result("Saved workflows", ", ".join(names) or "No workflows saved yet.")
            self._finish_busy_ui()
            return True
        teach = WORKFLOW_TEACH.fullmatch(text)
        remember = re.fullmatch(rf"remember this as (?P<name>{WORKFLOW_NAME})", text, re.IGNORECASE)
        command = WORKFLOW_COMMAND.fullmatch(text)
        repeat = text.casefold()
        if not (teach or remember or command or repeat in {"open it again", "run that again", "do that again"}):
            return False
        if not (teach or remember or command):
            step = self.last_open_step if repeat == "open it again" else self.last_local_step
            if step is None:
                self.show_result("Nothing to repeat", "Run a browser, Gmail, or clock action first.")
                self._finish_busy_ui()
            else:
                self._run_workflow("Last action", [step])
            return True
        name = (teach or remember or command)["name"].strip().casefold()
        key = f"workflows/{name}"
        revisions = workflow_revisions(self.voice_settings.value(key, "null", type=str))
        if teach or remember:
            steps = ([workflow_step(item.strip()) for item in teach["steps"].split(";")]
                     if teach else [self.last_local_step])
            if not valid_workflow(steps):
                self.show_result("Could not learn workflow",
                                 "Use up to five browser, Gmail, or clock actions separated by semicolons.")
            else:
                if not revisions or revisions[-1] != steps:
                    revisions = [*revisions[-7:], steps]
                self._save_workflow(key, revisions)
                slot = next((value for kind, value in steps if kind == "input"), None)
                suffix = f" with {slot} …" if slot else ""
                self.show_result("Workflow saved", f'Say “run workflow {name}{suffix}” to use it.')
        elif command["input"] and command["verb"].casefold() != "run":
            self.show_result("Workflow command needs no input", name)
        elif command["verb"].casefold() == "forget":
            self.voice_settings.remove(key)
            self.voice_settings.sync()
            self.show_result("Workflow removed", name)
        elif not revisions:
            self.show_result("Workflow unavailable", f'No usable workflow named “{name}”.')
        elif command["verb"].casefold() == "undo":
            if len(revisions) < 2:
                self.show_result("No previous workflow version", name)
            else:
                self._save_workflow(key, revisions[:-1])
                self.show_result("Previous workflow restored", name)
        elif command["verb"].casefold() == "show":
            labels = {"browser": "Open", "clock": "Read clock", "gmail": "Open Gmail",
                      "input": "Use input"}
            summary = "\n".join(f"{labels[kind]} {value}".rstrip() for kind, value in revisions[-1])
            self.show_result("Saved workflow", f"{name} · {len(revisions)} version(s)\n{summary}")
        else:
            try:
                steps = bind_workflow(revisions[-1], command["input"], command["value"])
            except ValueError as exc:
                self.show_result("Workflow needs input", str(exc))
            else:
                self._run_workflow(name, steps)
                return True
        self._finish_busy_ui()
        return True

    def _save_workflow(self, key, revisions):
        self.voice_settings.setValue(key, json.dumps({"version": 1, "revisions": revisions}))
        self.voice_settings.sync()
        name = key.removeprefix("workflows/")
        latest = revisions[-1] if revisions else []
        if name and latest:
            self._mirror_workflow_to_playbook(name, latest)

    def _mirror_workflow_to_playbook(self, name, steps):
        """Mirror desktop workflows into JEAN's Rust SQLite playbooks table in the background."""
        pb_steps = []
        pb_params = []
        for kind, value in steps:
            if kind == "clock":
                pb_steps.append({"kind": "clock", "scope": value})
            elif kind == "gmail":
                pb_steps.append({"kind": "gmail"})
            elif kind == "browser":
                pb_steps.append({"kind": "open_url", "url": value})
            elif kind == "input":
                if value == "query":
                    pb_steps.append({
                        "kind": "open_url",
                        "url": "https://www.youtube.com/results?search_query={query}",
                    })
                    pb_params.append({"name": "query", "kind": "text", "required": True})
                elif value == "url":
                    pb_steps.append({"kind": "open_url", "url": "{url}"})
                    pb_params.append({"name": "url", "kind": "url", "required": True})
        if not pb_steps:
            return
        argv = [
            str(EXE), "playbook", "teach", name,
            "--description", f"Desktop workflow {name}",
            "--trigger", f"run workflow {name}",
            "--trigger", name,
            "--steps-json", json.dumps(pb_steps),
            "--params-json", json.dumps(pb_params),
            "--source", "migrated",
        ]
        threading.Thread(
            target=lambda: self._jean(argv, timeout=5, use_saved_models=False),
            daemon=True,
        ).start()

    def _handle_memory(self, text):
        text = WAKE_ADDRESS.sub("", text.strip())
        stripped = REQUEST_PREFIX.sub("", text).strip()
        lower = stripped.casefold().rstrip("?.!")
        remember = re.fullmatch(
            r"(?:remember that|remember my|save to memory:?)\s+(.+)",
            stripped, re.IGNORECASE,
        )
        observe = re.fullmatch(
            r"(?:update (?:my )?memory:?|actually,|correction:)\s*(.+)",
            stripped, re.IGNORECASE,
        )
        personal = re.fullmatch(
            r"(?:do you (?:remember|know(?: about)?)|what do you (?:remember|know) about|recall)\s+my\s+(.+?)[.?!]*",
            stripped, re.IGNORECASE,
        )
        search = re.fullmatch(
            r"(?:recall|what do you remember about)\s+(.+?)\??",
            stripped, re.IGNORECASE,
        )
        forget_fact = re.fullmatch(r"forget memory\s+(\S+)", stripped, re.IGNORECASE)
        forget_note = re.fullmatch(r"forget note\s+(\S+)", stripped, re.IGNORECASE)
        use_saved_models = False
        timeout = 10

        if remember:
            value = remember[1].strip()
            if stripped.casefold().startswith("remember my "):
                value = "My " + value
            args = ["add", "--", value]
            title = "Memory saved"
        elif observe:
            args = ["observe", "--", stripped]
            title = "Memory updated"
        elif personal:
            topic = re.sub(r"\bgit\s+hub\b", "GitHub", personal[1].strip(), flags=re.IGNORECASE)
            if topic.casefold() == "github profile":
                topic = "GitHub"
            args = ["recall", "--spoken", "--personal", "--", topic]
            title = "Local memory"
        elif search:
            args = ["recall", "--spoken", "--", search[1].strip()]
            title = "Local memory"
        elif lower in {"list memories", "show memories", "show my memories", "what do you remember"}:
            args = ["list", "--limit", "10"]
            title = "Local memory"
        elif lower in {"list memory notes", "show memory notes", "consolidated memories"}:
            args = ["notes", "--limit", "15"]
            title = "Local memory"
        elif lower in {"dream now", "dream", "consolidate memories", "consolidate your memory", "update your memory"}:
            args = ["dream"]
            title = "Dream cycle complete"
            timeout = 20
        elif lower in {"deep dream", "deep consolidate", "dream deep"}:
            args = ["dream", "--deep"]
            title = "Dream cycle complete"
            use_saved_models = True
            timeout = 90
        elif lower in {"dream log", "memory dream log", "show dream log"}:
            args = ["dream-log", "--limit", "10"]
            title = "Dream log"
        elif forget_fact:
            args = ["forget", "--", forget_fact[1]]
            title = "Memory forgotten"
        elif forget_note:
            args = ["forget-note", "--", forget_note[1]]
            title = "Memory forgotten"
        else:
            return False

        def work():
            try:
                output, error = self._jean(
                    [str(EXE), "memory", *args],
                    timeout=timeout,
                    use_saved_models=use_saved_models,
                )
                if error:
                    self.bridge.result.emit("Memory request failed", error)
                else:
                    self.bridge.result.emit(title, output.strip() or "No matching memories.")
            finally:
                self._finish_busy()

        threading.Thread(target=work, daemon=True).start()
        return True

    def _handle_reminder(self, text):
        args = parse_reminder_request(text)
        if args is None:
            return False

        def work():
            try:
                out, err = self._jean(
                    [str(EXE), "remind", *args], timeout=10, use_saved_models=False
                )
                if err:
                    self.bridge.result.emit("Reminder failed", err)
                else:
                    clean = out.strip() or "Done."
                    if clean.startswith("result: "):
                        clean = clean.removeprefix("result: ")
                    self.bridge.result.emit("Reminder", clean)
            finally:
                self._finish_busy()

        threading.Thread(target=work, daemon=True).start()
        return True

    def _check_due_reminders(self):
        if self._closing or self._reminder_check_running:
            return
        self._reminder_check_running = True

        def work():
            try:
                out, err = self._jean(
                    [str(EXE), "remind", "due", "--notify", "--json"],
                    timeout=6,
                    cancel=self._bg_stop,
                    use_saved_models=False,
                )
                if not err and out.strip().startswith("["):
                    items = json.loads(out)
                    if items:
                        self._emit_safe("reminders_due", items)
            except (OSError, ValueError, json.JSONDecodeError):
                pass
            finally:
                self._reminder_check_running = False

        threading.Thread(target=work, daemon=True).start()

    def _on_reminders_due(self, items):
        if self._closing or not items:
            return
        lines = []
        spoken_parts = []
        for item in items[:5]:
            kind = item.get("kind", "reminder")
            msg = str(item.get("message", "")).strip()
            if not msg:
                continue
            prefix = "Timer done" if kind == "timer" else "Reminder"
            lines.append(f"{prefix}: {msg}")
            spoken_parts.append(f"{prefix}: {msg}")
        if not lines:
            return
        title = "Timer done" if items[0].get("kind") == "timer" else "Reminder"
        body = "\n".join(lines)
        self.show_result(title, body)
        self._notify_tray(f"J.E.A.N. {title}", lines[0])
        if spoken_parts:
            self._enqueue_speech(". ".join(spoken_parts), False)

    def _handle_companion_control(self, text):
        cleaned = REQUEST_PREFIX.sub("", WAKE_ADDRESS.sub("", (text or "").strip())).strip()
        cmd = windows_controls.parse_companion_command(cleaned)
        if cmd is None:
            return False
        kind, action, arg = cmd
        try:
            if kind == "media":
                msg = windows_controls.send_media_key(action)
                self.show_result("Media", msg)
            elif kind == "volume_mute":
                if self.playback_meter is None:
                    raise OSError("Windows speaker volume control is unavailable.")
                self.playback_meter.set_muted(False, bool(action))
                msg = "Muted Windows speaker." if action else "Unmuted Windows speaker."
                self.show_result("Speaker volume", msg)
            elif kind == "volume_set":
                if self.playback_meter is None:
                    raise OSError("Windows speaker volume control is unavailable.")
                self.playback_meter.set_volume(False, int(action))
                msg = f"Set Windows speaker volume to {int(action)}%."
                self.show_result("Speaker volume", msg)
            elif kind == "clipboard_read":
                cb = QApplication.clipboard()
                raw = cb.text() if cb is not None else ""
                if not raw:
                    self.show_result("Clipboard", "Clipboard is empty.", log=False)
                else:
                    redacted = windows_controls.redact_sensitive(raw)[:400]
                    # Never write raw clipboard text to activity logs.
                    self.show_result("Clipboard", redacted, log=False)
            elif kind == "clipboard_write":
                cb = QApplication.clipboard()
                if cb is None:
                    raise OSError("Clipboard is unavailable.")
                cb.setText(str(action))
                self.show_result("Clipboard updated", f"Copied {len(str(action))} character(s) to clipboard.", log=False)
            elif kind == "window":
                msg = windows_controls.manage_window(action, arg, exclude_hwnd=int(self.winId()))
                self.show_result("Window updated", msg)
            elif kind == "screen_ask":
                self._inspect_active_screen()
                return True
        except (OSError, LookupError, ValueError) as exc:
            self.show_result("Companion control unavailable", str(exc))
        self._finish_busy_ui()
        return True

    def _inspect_active_screen(self):
        exclude = int(self.winId())
        info = windows_controls.active_window_info(exclude_hwnd=exclude)
        if not info:
            self.show_result("Active window", "No active non-J.E.A.N. window was found.")
            self._finish_busy_ui()
            return
        self.detail.setText("Inspecting active window locally (offline)…")
        self._fit_card_height()

        def work():
            safe_title = windows_controls.redact_sensitive(info["title"])
            safe_proc = info.get("process") or "unknown"
            summary = f"Active window: {safe_title} ({safe_proc})"
            out, err = self._jean(
                [str(EXE), "desktop", "inspect", "--hwnd", hex(info["hwnd"]), "--json"],
                timeout=8,
                use_saved_models=False,
            )
            labels = []
            if not err and out.strip():
                try:
                    data = json.loads(out)
                    for ctrl in data.get("controls", [])[:25]:
                        cname = windows_controls.redact_sensitive(str(ctrl.get("name") or "")).strip()
                        if cname and not ctrl.get("password"):
                            labels.append(f"{ctrl.get('kind', 'Control')}: {cname[:80]}")
                except (ValueError, TypeError):
                    pass
            if labels:
                summary += "\nVisible controls: " + "; ".join(labels[:12])
            self._emit_safe("screen_observed", info, summary)

        threading.Thread(target=work, daemon=True).start()

    def _on_screen_observed(self, info, local_summary):
        if self._closing:
            return
        self.show_result("Active window", local_summary, log=False)
        dlg = QMessageBox(self)
        dlg.setWindowTitle("Share active window summary?")
        dlg.setTextFormat(Qt.TextFormat.PlainText)
        dlg.setText(
            f"Allow J.E.A.N. to send this redacted summary of \"{windows_controls.redact_sensitive(info.get('title', ''))}\" to the configured model to explain what's on screen?"
        )
        dlg.setInformativeText("No screenshot pixels are sent. Click No to keep everything offline.")
        dlg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dlg.setDefaultButton(QMessageBox.StandardButton.No)
        choice = dlg.exec()
        dlg.deleteLater()
        if choice == QMessageBox.StandardButton.Yes.value:
            prompt = (
                "Based ONLY on this redacted local observation of the active window, "
                "concisely explain what the user is looking at:\n\n" + local_summary
            )
            self._run_chat(prompt, allow_task_escalation=False)
        else:
            self._finish_busy_ui()

    def _maybe_idle_dream(self):
        if (not self.idle_dream_enabled or self.dream_running or self.pending_dream_turns < 3
                or time.monotonic() < self.dream_retry_at
                or self.busy or self.voice_turn is not None or self.task_proc is not None
                or self.speaking_proc is not None or self.approval is not None):
            return
        self.dream_running = True
        pending = self.pending_dream_turns

        def work():
            try:
                output, error = self._jean(
                    [str(EXE), "memory", "dream"],
                    timeout=20,
                    use_saved_models=False,
                )
                summary = output.strip().splitlines()[0] if output.strip() else ""
            except (OSError, RuntimeError, ValueError) as exc:
                summary, error = "", str(exc)
            self.bridge.dream_done.emit(not bool(error), error or summary, pending)

        threading.Thread(target=work, daemon=True).start()

    def _on_idle_dream_done(self, succeeded, summary, pending):
        self.dream_running = False
        if succeeded:
            self.pending_dream_turns = max(0, self.pending_dream_turns - pending)
            self.dream_retry_at = 0.0
            self.dream_retry_delay = 30.0
        else:
            self.dream_retry_at = time.monotonic() + self.dream_retry_delay
            self.dream_retry_delay = min(300.0, self.dream_retry_delay * 2)
        if summary:
            self._log_activity(f"Idle dream: {summary}")

    def _run_workflow(self, name, steps):
        results = []

        def run_from(index):
            while index < len(steps):
                kind, value = steps[index]
                if kind == "clock":
                    try:
                        result = clock_answer(value)
                    except (OSError, subprocess.SubprocessError):
                        self.show_result("Workflow stopped", f"{name}: Windows could not read the clock.")
                        self._finish_busy_ui()
                        return
                elif kind == "gmail":
                    def after_gmail(opened, next_index=index + 1):
                        if not opened:
                            self._finish_busy_ui()
                            return
                        results.append("Sent to Gmail app.")
                        run_from(next_index)

                    self._open_gmail(on_done=after_gmail)
                    return
                else:
                    if not QDesktopServices.openUrl(QUrl(value)):
                        self.show_result("Workflow stopped", f"{name}: browser handoff failed.")
                        self._finish_busy_ui()
                        return
                    result = f"Sent to browser: {value}"
                self.last_local_step = [kind, value]
                if kind != "clock":
                    self.last_open_step = self.last_local_step
                results.append(result)
                index += 1
            self.show_result("Workflow ran", f"{name}\n" + "\n".join(results))
            self._finish_busy_ui()

        run_from(0)

    def _expire_trash(self):
        if self.trash.directory.is_dir():
            def work():
                try:
                    self.trash.purge()
                except (OSError, ValueError) as exc:
                    self.bridge.result.emit("Trash cleanup deferred", str(exc))

            threading.Thread(target=work, daemon=True).start()

    def _handle_trash(self, text):
        request = trash_request(text)
        if request is None:
            return False
        action, argument = request
        workspace = Path(self.workspace.text().strip() or ROOT)
        if not workspace.is_absolute():
            workspace = ROOT / workspace

        def work():
            try:
                if action == "list":
                    entries = self.trash.list()
                    self.bridge.result.emit("Workspace trash",
                                            "\n".join(entries) or "Trash is empty.")
                elif action == "put":
                    entry_id = self.trash.put(workspace, argument)
                    self.bridge.result.emit("Moved to workspace trash",
                                            f"{argument}\nRestore with /trash restore {entry_id}")
                elif action == "restore":
                    path = self.trash.restore(argument)
                    self.bridge.result.emit("Restored from trash", str(path))
                else:
                    removed = self.trash.purge(everything=True)
                    self.bridge.result.emit("Workspace trash cleaned", f"Removed {removed} entries.")
            except (OSError, ValueError, KeyError) as exc:
                self.bridge.result.emit("Workspace trash request failed", str(exc))
            finally:
                self._finish_busy()

        threading.Thread(target=work, daemon=True).start()
        return True

    def _browse(self, url):
        target = url[len("--verify-video "):].strip() if url.startswith("--verify-video ") else url
        if not target or not target.startswith(("https://", "http://")):
            self.show_result("Enter a browser URL", "Example: /browse https://example.com/")
            self._finish_busy_ui()
            return
        self._run_task(f"/browse {url}")

    def _run_task(self, text, *, extra_env=None):
        try:
            environment = model_settings.cli_environment(self.model_profiles)
            if extra_env:
                environment.update(extra_env)
        except (RuntimeError, OSError, ValueError) as exc:
            self.show_result("Model settings unavailable", str(exc))
            self._finish_busy()
            return
        channel = secrets.token_hex(16)
        args = ["desktop-request", "--channel", channel]
        for name, value in (
            ("workspace", self.workspace.text().strip()),
            ("worker", self.worker.text().strip()),
            ("profile", self.profile.currentData()),
            ("instruction", self.instruction.text().strip()),
        ):
            if value:
                args.extend([f"--{name}={value}"])
        self.task_channel = f"JEAN:{channel} "
        self.task_output = []
        self.task_error = ""
        self.review_preview = None
        self.active_task_id = ""
        self.cancel_sent = False
        self.activity.clear()
        self.status.setText("●  TASK")
        self.show_result("Task request", text)
        proc = QProcess(self)
        self.task_proc = proc
        proc.setWorkingDirectory(str(ROOT))
        process_environment = QProcessEnvironment()
        for key, value in environment.items():
            process_environment.insert(key, value)
        process_environment.insert("JEAN_DESKTOP_AUTHORIZE_PLAN", "1" if self.yolo.isChecked() else "0")
        proc.setProcessEnvironment(process_environment)
        proc.readyReadStandardOutput.connect(self._read_task_output)
        proc.readyReadStandardError.connect(self._read_task_error)
        if text.split(maxsplit=1)[0] not in ("/review", "/apply", "/discard"):
            proc.started.connect(lambda: self.cancel_task_button.setEnabled(not self.cancel_sent))
        proc.started.connect(
            lambda: self._send_task_input({"kind": "cancel"}) if self.cancel_sent else None
        )
        proc.finished.connect(self._task_finished)
        proc.errorOccurred.connect(self._task_process_error)
        proc.start(str(EXE), [*args, "--", text])

    def _read_task_output(self, final=False):
        proc = self.task_proc
        while proc.canReadLine() or (final and proc.bytesAvailable()):
            data = proc.readLine() if proc.canReadLine() else proc.readAllStandardOutput()
            line = bytes(data).decode("utf-8", errors="replace").rstrip("\r\n")
            if line.startswith(self.task_channel):
                try:
                    event = json.loads(line[len(self.task_channel):])
                except json.JSONDecodeError:
                    continue
                if event["kind"] == "task" and not self.active_task_id:
                    self.active_task_id = event["id"]
                    self.task_id.setText(self.active_task_id)
                    self.activity.setText(self.active_task_id)
                    self._log_activity(f"Task started: {self.active_task_id}")
                    self.poll_task.start()
                elif event["kind"] == "progress":
                    self.detail.setText(event["message"])
                    self._log_activity(event["message"])
                    self._fit_card_height()
                elif event["kind"] == "approval":
                    self._ask_approval(event)
                elif event["kind"] == "review":
                    self.review_preview = event
                continue
            if line:
                self._log_activity(line)
                self.task_output.append(line[:4000])
                # Keep the opening result context plus the latest detail.
                if len(self.task_output) > 100:
                    del self.task_output[25]
                is_step = re.match(r"^  (?:\d+\. |\S+ \[)", line)
                if self.approval is None and (
                    is_step or line.startswith(("strategy:", "plan accepted", "recovery plan accepted"))
                ):
                    self.detail.setText(line.strip()[:600])
                    self._fit_card_height()

    def _read_task_error(self):
        data = bytes(self.task_proc.readAllStandardError()).decode("utf-8", errors="replace")
        self.task_error = (self.task_error + data)[-4000:]

    def _ask_approval(self, event):
        process = self.task_proc
        if process is None or self.cancel_sent:
            return
        if self.yolo.isChecked() and event["operation"] not in EXPLICIT_APPROVAL_OPERATIONS:
            self._log_activity(f'YOLO approved {event["operation"]}: {event["summary"]}')
            self._send_task_input({"kind": "approve", "id": event["id"], "allow": True})
            return
        if self.approval is not None:
            self.approval.reject()
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Approve J.E.A.N. action")
        dialog.setProperty("operation", event["operation"])
        dialog.setModal(False)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(event["summary"])
        details = [f'{event["operation"]} · {event["tier"]}']
        if event["tool"]:
            details.append(f'Tool: {event["tool"]}')
        details.extend(event["capabilities"])
        dialog.setInformativeText("\n".join(details) + '\nSay or type “task approved” to continue.')
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        dialog.setEscapeButton(QMessageBox.StandardButton.No)
        self.approval = dialog
        self.approval_listener_failed = None
        self._update_status()

        def answer(code):
            if self.approval is dialog:
                self.approval = None
                if self.task_proc is process and not self.cancel_sent:
                    allow = code == QMessageBox.StandardButton.Yes.value
                    self._send_task_input({"kind": "approve", "id": event["id"],
                                           "allow": allow})
                    self.show_result("Action approved" if allow else "Action declined",
                                     event["summary"])
                self._update_status()
            dialog.deleteLater()

        dialog.finished.connect(answer)
        timeout = QTimer(dialog)
        timeout.setSingleShot(True)
        timeout.timeout.connect(dialog.reject)
        timeout.start(min(event["timeout_ms"], 2_147_483_647))
        dialog.show()
        if not self.isVisible():
            self._notify_tray("J.E.A.N. needs your approval", event["summary"])

    def _answer_approval(self, text, expected):
        words = voice_bench.normalize_tokens(text)
        if words in {"task approved", "approve task", "approve the task", "i approve"}:
            answer = QMessageBox.StandardButton.Yes
        elif words in {"deny task", "deny the task", "task denied"}:
            answer = QMessageBox.StandardButton.No
        elif expected is not None and words in {"yes", "no"}:
            answer = (QMessageBox.StandardButton.Yes if words == "yes"
                      else QMessageBox.StandardButton.No)
        else:
            return False
        if expected is not None and self.approval is expected:
            expected.done(answer.value)
        else:
            self.show_result("No matching approval", "There is no pending action for that reply.")
        return True

    def _send_task_input(self, message):
        if self.task_proc is not None and self.task_proc.state() == QProcess.ProcessState.Running:
            self.task_proc.write((json.dumps(message) + "\n").encode("utf-8"))

    def _cancel_task(self):
        if self.task_proc is None or self.cancel_sent:
            return
        self.cancel_sent = True
        self._send_task_input({"kind": "cancel"})
        if self.approval is not None:
            self.approval.reject()
        self.cancel_task_button.setEnabled(False)
        self.status.setText("●  CANCELLING")

    def _resume_task(self):
        task_id = self.task_id.text().strip()
        if not task_id or self.busy or self.voice_turn is not None:
            return
        self.busy = True
        self._run_task(f"/resume {task_id}")

    def _review_task(self):
        task_id = self.task_id.text().strip()
        if task_id and not self.busy and self.voice_turn is None:
            self.busy = True
            self._run_task(f"/review {task_id}")

    def _show_review(self, review):
        dialog = QDialog(self)
        dialog.setWindowTitle(f"Review {review['id']}")
        dialog.resize(780, 540)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        layout = QVBoxLayout(dialog)
        metadata = QLabel(
            f"{review['workspace']}\nBaseline {review['baseline']}\n"
            f"SHA-256 {review['sha256']} · {review['state']}\n"
            "Independent verification passed."
        )
        metadata.setTextFormat(Qt.TextFormat.PlainText)
        metadata.setWordWrap(True)
        layout.addWidget(metadata)
        patch = QPlainTextEdit()
        patch.setReadOnly(True)
        patch.setPlainText(review["patch"])
        layout.addWidget(patch)
        buttons = QHBoxLayout()
        buttons.addStretch()
        if review["state"] == "pending":
            for label, request in (
                ("Discard", f"/discard {review['id']}"),
                ("Apply and stage", f"/apply {review['id']} {review['sha256']}"),
            ):
                button = QPushButton(label)
                button.clicked.connect(
                    lambda checked=False, command=request: self._decide_review(dialog, command)
                )
                buttons.addWidget(button)
        close = QPushButton("Close")
        close.clicked.connect(dialog.reject)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        dialog.open()

    def _decide_review(self, dialog, command):
        if not self.busy and self.voice_turn is None:
            dialog.accept()
            self.busy = True
            self._run_task(command)

    def _request_task_status(self, *, speak=False, task_id=None):
        task_id = self.task_id.text().strip() if task_id is None else task_id
        if not task_id:
            if speak:
                self.show_result("Task is starting", "Its task ID is not available yet.")
            return
        if speak:
            self.spoken_status.add(task_id)
        if task_id in self.status_pending:
            return
        self.status_pending.add(task_id)

        def work():
            output, error = self._jean([str(EXE), "task", "--", task_id], timeout=15)
            if error:
                status = error
            else:
                labels = ("state ", "worker ", "model ", "latest step ", "verifier ", "checkpoint ", "resumed as ")
                lines = [line.strip() for line in output.splitlines()
                         if line.strip().startswith(labels)]
                status = "\n".join(lines) or output.strip()
            self.bridge.task_status.emit(task_id, status[:600])

        threading.Thread(target=work, daemon=True).start()

    def _show_task_status(self, task_id, status):
        self.status_pending.discard(task_id)
        if task_id == self.task_id.text().strip() or task_id in self.spoken_status:
            self.activity.setText(status)
            self._fit_card_height()
        if task_id in self.spoken_status:
            self.spoken_status.discard(task_id)
            self._speak_async(status, True)

    def _task_process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.task_error = self.task_proc.errorString()
            self._task_finished(-1, QProcess.ExitStatus.CrashExit)

    def _task_finished(self, code, _exit_status):
        self._read_task_output(final=True)
        self._read_task_error()
        if self.approval is not None:
            self.approval.reject()
        self.poll_task.stop()
        self.cancel_task_button.setEnabled(False)
        self.task_proc.deleteLater()
        self.task_proc = None
        self._finish_busy_ui()
        if code == 0 and self.review_preview is not None:
            self.show_result("Verified patch", "Review the patch before applying or discarding.")
            self._show_review(self.review_preview)
            return
        if self.active_task_id:
            self._request_task_status()
        self.pending_dream_turns += 1
        clarify = next((line.removeprefix("clarify: ").strip() for line in self.task_output
                        if line.startswith("clarify: ")), "")
        if clarify:
            self.show_result("Clarification needed", clarify)
            self._speak_async(clarify, False)
            return
        if code == 0:
            title = "Task completed"
        elif code == 130:
            title = "Task cancelled"
        else:
            title = "Task couldn't finish"
        output = "\n".join(self.task_output)
        if code and self.task_error.strip():
            output = (output + "\n" + self.task_error.strip()).strip()
        result_lines = [
            line for line in self.task_output
            if line.startswith(("result:", "result ", "verification:", "verdict ", "outcome ", "reason:", "playbook:"))
        ]
        summary = ("\n".join(result_lines[-5:]) or self.task_error.strip()
                   or output[-600:] or f"Exit code {code}")
        if code:
            blocked_step = next((line.partition(" note: ")[2].strip() for line in self.task_output
                                 if " note: " in line and line.partition(" note: ")[2].strip()), "")
            if blocked_step:
                summary = blocked_step
        next_step = next((line.removeprefix("next: ") for line in self.task_output
                          if line.startswith("next: ")), "")
        if code and next_step:
            summary = next_step + "\n" + summary
        watch_url = None
        if code == 0:
            raw_watch = next((line.removeprefix("watch_url: ").strip() for line in reversed(self.task_output)
                              if line.startswith("watch_url: ")), "")
            watch_url = valid_youtube_watch_url(raw_watch)
            if watch_url and self.keep_watching_youtube:
                if QDesktopServices.openUrl(QUrl(watch_url)):
                    self._log_activity(f"Opened verified YouTube video in browser: {watch_url}")
                    summary = (summary + "\nOpened verified video in your browser to keep watching.").strip()
        self.show_result(title, summary[:600])
        self.detail.setToolTip(output[-8000:])
        self._speak_async(f"{title}. {summary}", True)

    def _list_desktop_windows(self):
        self._run_task(
            "/windows",
            extra_env={"CUA_DRIVER_RS_TELEMETRY_ENABLED": "0"},
        )

    def _jean(self, argv, timeout, cancel=None, env=None, use_saved_models=True):
        try:
            if use_saved_models:
                env = model_settings.cli_environment(self.model_profiles, env)
            with subprocess.Popen(argv, cwd=ROOT, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                  errors="replace", creationflags=NO_WINDOW, env=env) as proc:
                deadline = time.monotonic() + timeout
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or (cancel is not None and cancel.is_set()):
                        proc.kill()
                        proc.communicate()
                        return "", ("terminated" if cancel is not None and cancel.is_set()
                                    else f"timed out after {timeout}s")
                    try:
                        stdout, stderr = proc.communicate(
                            timeout=min(remaining, .05) if cancel is not None else remaining
                        )
                        break
                    except subprocess.TimeoutExpired:
                        continue
        except (OSError, RuntimeError, ValueError) as exc:
            return "", str(exc)
        out = stdout + (("\n" + stderr) if stderr else "")
        if proc.returncode != 0:
            tail = [l for l in out.strip().splitlines() if l.strip()]
            return out, tail[-1] if tail else f"exit code {proc.returncode}"
        return out, ""

    # ---------- typed chat ----------

    def submit(self):
        text = self.entry.text().strip()
        if not text:
            return
        if voice_bench.normalize_tokens(text) == "jean terminate":
            self.entry.clear()
            self._terminate()
            return
        if self._answer_approval(text, self.approval):
            self.entry.clear()
            return
        command, _, task_id = text.partition(" ")
        if command.lower() == "/status":
            self.entry.clear()
            self._request_task_status(task_id=task_id.strip() or None)
            return
        if self.busy or self.voice_turn is not None:
            return
        self.entry.clear()
        self.busy = True
        self._submit_request(self.mode, text)

    # ---------- spoken output (project 9 TTS + project 12 readback) ----------

    def _load_voices(self):
        self.voices = list(available_voices(self.data_dir))
        self.preview_voice = None
        for voice in self.voices:
            self.voice_choice.addItem(voice.label, voice.key)
        key = self.voice_settings.value(f"voices/{self.tts_provider}", self.voice_settings.value("voice", ""))
        choices = [i for i, v in enumerate(self.voices) if v.provider == self.tts_provider]
        index = next((i for i in choices if self.voices[i].key == key), choices[0] if choices else self.voice_choice.findData(""))
        self.voice_choice.setCurrentIndex(index)
        self.tts_provider = self.voices[index].provider
        self.voice_choice.currentIndexChanged.connect(self._select_voice)
        self.voice_choice.preview.connect(self.preview_sample)

    def _select_voice(self, index):
        if index < 0:
            return
        voice = self.voices[index]
        self.tts_provider = voice.provider
        self.voice_settings.setValue("tts_provider", voice.provider)
        self.voice_settings.setValue(f"voices/{voice.provider}", voice.key)
        self.voice_settings.setValue("voice", voice.key)
        self._sync_voice_controls()

    def _mark_preview(self, voice):
        self.preview_voice = voice
        key = voice.key if voice else None
        self.voice_choice.set_preview(key)
        if self.settings_dialog is not None:
            self.settings_dialog.voice_box.set_preview(key)

    def preview_sample(self, index):
        if index < 0 or self._closing:
            return
        if self.voice_turn is not None or self.busy or self.approval is not None:
            self.show_result("Voice preview", "Finish the current turn before previewing a voice.")
            return
        voice = self.voices[index]
        same = self.preview_voice == voice
        self.stop_speech_playback()
        if not same:
            self._start_speech_chunk(voice.greeting, False, preview=voice)

    def _test_speaker(self):
        if self.voice_turn is not None:
            self.show_result("Speaker test waiting", "End recording and let JEAN finish the turn, then test again.")
            return
        self.show_result("Speaker test", "Listen for a short message on your selected Windows output.")
        self._speak_async("This is the JEAN speaker test.", False, force=True)

    @staticmethod
    def _short_spoken_reply(text):
        stripped = " ".join(text.split())
        if len(stripped) <= 220:
            return stripped
        sentences = re.split(r"(?<=[.!?])\s+", stripped, maxsplit=2)
        summary = " ".join(sentences[:2])
        if len(summary) > 220:
            summary = sentences[0]
        if len(summary) > 220:
            summary = summary[:217].rsplit(" ", 1)[0].rstrip(",;:") + "…"
        return summary

    def _speak_async(self, text, task_result, *, full=False, force=False):
        if not text or self.voice_turn is not None:
            return
        if not self.speak_replies and not force:
            self.voice_reply = None
            return
        if not full and self.brief_speech:
            shortened = self._short_spoken_reply(text)
            if len(shortened) < len(" ".join(text.split())):
                self.last_full_spoken_reply = (text, task_result)
            text = shortened
        self.voice_reply = None
        self.stop_speech_playback()
        self._start_speech_chunk(text, task_result, full=full)

    def _enqueue_speech(self, text, task_result=False, *, full=False, force=False):
        if not text or self.voice_turn is not None:
            return
        if not self.speak_replies and not force:
            return
        clean = " ".join(str(text).split())
        if not clean:
            return
        if self.speaking_proc is None:
            self.voice_reply = None
            self._start_speech_chunk(clean, task_result, full=full)
        elif len(self.speech_queue) < 12:
            self.speech_queue.append((clean, task_result, full))

    def _start_speech_chunk(self, text, task_result, *, full=False, preview=None):
        if self._closing or not text or self.voice_turn is not None:
            return
        self._stop_wake_listener()
        argv = [sys.executable, str(HERE / "speech_playback.py"), str(EXE)]
        voice = preview or self.voices[self.voice_choice.currentIndex()]
        argv.append(f"--provider={voice.provider}")
        argv.append(f"--rate={self.voice_rate.currentData()}")
        if voice.key and voice.provider != "piper":
            argv.extend(["--voice", voice.key])
        if preview:
            argv.append("--no-fallback")
        if task_result and not full:
            argv.append("--task-result")
        try:
            proc = subprocess.Popen(
                argv, cwd=ROOT, stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        except OSError as exc:
            self.bridge.result.emit("Speech unavailable", str(exc))
            return
        self.speaking_proc = proc
        if preview:
            self._mark_preview(preview)
        self.current_spoken_text = text
        self.speech_started_at = time.monotonic()
        self._log_activity("Speech playback started")
        self.stop_speech.setEnabled(True)
        self.status.setText("●  SPEAKING")
        if not preview:
            self._start_barge_in_listener()

        def watch():
            error_text = ""
            try:
                _, stderr = proc.communicate(text, timeout=90)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                error_text = "playback exceeded 90 seconds and was stopped"
            else:
                if proc.returncode != 0:
                    error_text = stderr.strip() or f"exit code {proc.returncode}"
            self.bridge.playback_finished.emit(proc, error_text)

        threading.Thread(target=watch, daemon=True).start()

    def _on_playback_finished(self, proc, error):
        stopped_by_user = proc in self._stopped_speech
        self._stopped_speech.discard(proc)
        if self.speaking_proc is proc:
            if self.preview_voice:
                self._mark_preview(None)
            self.speaking_proc = None
            if not stopped_by_user and self.speech_queue and not self._closing and self.voice_turn is None:
                next_text, next_task_result, next_full = self.speech_queue.popleft()
                self._start_speech_chunk(next_text, next_task_result, full=next_full)
                return
            self.stop_speech.setEnabled(False)
            self._stop_barge_in_listener()
        if error and not stopped_by_user:
            self.speech_queue.clear()
            self.bridge.result.emit("Speech playback failed", error)
        elif not stopped_by_user:
            self._log_activity("Speech playback finished")
        self._update_status()

    def stop_speech_playback(self):
        if self.preview_voice:
            self._mark_preview(None)
        self.speech_queue.clear()
        self._stop_barge_in_listener()
        proc = self.speaking_proc
        if proc is None:
            return
        self._stopped_speech.add(proc)
        if proc.poll() is None:
            proc.terminate()
            QTimer.singleShot(500, lambda: proc.kill() if proc.poll() is None else None)
        self.speaking_proc = None
        self.stop_speech.setEnabled(False)
        self._update_status()

    # ---------- existing overlay behavior ----------

    def closeEvent(self, event):
        if (self.close_to_tray and not self._force_quit and event.spontaneous()
                and self.tray_icon is not None and QSystemTrayIcon.isSystemTrayAvailable()):
            event.ignore()
            self.hide()
            self._notify_tray("J.E.A.N. is still running", "Click the tray icon anytime to open J.E.A.N.")
            return
        if self.voice_turn is not None:
            self.voice_turn.abandoned = True
            if self.voice_turn.live:
                self.voice_turn.live.cancelled.set()
            self._stop_capture()
            self.show_result("Ending voice input", "Wait for the recording to close before closing J.E.A.N.")
            event.ignore()
            return
        if self.task_proc is not None:
            if self.cancel_task_button.isEnabled():
                self._cancel_task()
            self.show_result("Task in progress", "Wait for the task to finish before closing.")
            event.ignore()
            return
        self._closing = True
        self._release_capture_standby()
        self._bg_stop.set()
        if self.settings_dialog is not None:
            self.settings_dialog.close()
        self.stop_speech_playback()
        if self.foreground_cancel is not None:
            self.foreground_cancel.set()
        self.wake_timer.stop()
        self.hotkey_timer.stop()
        self.trash_timer.stop()
        self.dream_timer.stop()
        self.reminder_timer.stop()
        self._stop_barge_in_listener()
        self._stop_wake_listener()
        if self.tray_icon is not None:
            self.tray_icon.hide()
        if self.hotkey_registered:
            QApplication.instance().removeNativeEventFilter(self.hotkey_filter)
            ctypes.windll.user32.UnregisterHotKey(self.hotkey_window, TALK_HOTKEY_ID)
        self.anim.stop()
        if self.playback_meter is not None:
            self.playback_meter.close()
        super().closeEvent(event)

    def show_transcript(self, text):
        if text:
            self.detail.setText(text[:600])
            self._fit_card_height()

    def refresh(self):
        def work():
            if self._closing or self._bg_stop.is_set():
                return
            output, error = self._jean([str(EXE), "model", "status"], timeout=15, cancel=self._bg_stop)
            if self._closing or self._bg_stop.is_set():
                return
            if not error:
                for line in output.splitlines():
                    parts = line.split(None, 1)
                    if len(parts) == 2 and parts[0] == "provider":
                        self._emit_safe(
                            "chat_setup",
                            output.strip() if parts[1].strip() == "none" else "",
                        )
                        break
            status_out, status_err = self._jean(
                [str(EXE), "status"], timeout=15, cancel=self._bg_stop, use_saved_models=False
            )
            if not self._closing and not self._bg_stop.is_set() and not status_err:
                rows = [line for line in status_out.splitlines() if line.startswith("t-")]
                if rows:
                    self._emit_safe("latest_task", rows[0].split()[0])
        threading.Thread(target=work, daemon=True).start()

    def _show_latest_task(self, task_id):
        if not self.task_id.text() and not self.busy:
            self.task_id.setText(task_id)

    @staticmethod
    def _spoken_detail(title, detail):
        spoken_titles = {
            "JEAN", CHAT_SETUP_TITLE, "Where should the section go?",
            "Local memory", "Memory saved", "Memory updated", "Memory forgotten",
            "Dream cycle complete", "Dream log",
            "Saved workflows", "Saved workflow", "Saved playbook",
            "Workflow saved", "Workflow ran", "Workflow removed",
            "Workspace trash", "Moved to workspace trash", "Restored from trash",
            "Workspace trash cleaned", "Clarification needed", "Conversation reset",
            "Reminder", "Timer done", "Media", "Speaker volume", "Window updated",
            "Active window", "Clipboard updated",
        }
        if not detail or title not in spoken_titles:
            return title + "."
        # Strip tabular IDs/timestamps from memory/playbook listings when speaking aloud.
        spoken_lines = []
        for raw in detail.splitlines():
            line = raw.strip()
            if not line or line in {"created", "duplicate"}:
                continue
            if "\t" in line:
                parts = [p.strip() for p in line.split("\t") if p.strip()]
                line = parts[-1] if parts else line
            spoken_lines.append(line)
            if len(spoken_lines) >= 3:
                break
        spoken = ". ".join(spoken_lines).strip()
        if not spoken:
            return title + "."
        if title in {"Memory saved", "Memory updated", "Memory forgotten", "Saved workflows"}:
            return f"{title}. {spoken}"
        return spoken

    def show_result(self, title, detail, *, log=True):
        if title == "Dream cycle complete":
            self.pending_dream_turns = 0
        if self.voice_reply is not None:
            self.voice_reply[0] = self._spoken_detail(title, detail)
        if log:
            self._log_activity(f"{title}: {detail}")
        self.title.setText(title)
        self.detail.setText(detail)
        self.detail.setToolTip(detail if len(detail) > 180 else "")
        self._fit_card_height()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setFont(repair_font(app.font()))
    window = Overlay()
    window.toggle_message()
    window.show()
    window.raise_()
    window.activateWindow()
    first_guide.maybe_show(window)
    sys.exit(app.exec())
