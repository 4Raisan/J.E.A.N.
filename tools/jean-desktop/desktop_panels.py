"""Optional audio controls, desktop layout editor, and unified SettingsDialog."""

import json
import threading
from pathlib import Path

from PyQt6.QtCore import QSignalBlocker, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QPlainTextEdit, QPushButton, QSlider, QTabWidget,
    QVBoxLayout, QWidget,
)

import config_editor
from voice_picker import VoicePicker

LAYOUT_KEY = "overlay/sections-v1"


def positive_point_size(font, fallback=10):
    """Return a point size QFont.setPointSize will accept.

    A font sized in pixels reports pointSize() == -1. Passing that to
    setPointSize logs "Point size <= 0 (-1)" and leaves the font unchanged.
    """
    size = font.pointSize()
    if size > 0:
        return size
    pixel = font.pixelSize()
    if pixel > 0:
        return max(1, int(round(pixel * 72 / 96)))
    return fallback if fallback > 0 else 10


def repair_font(font, fallback=10):
    size = positive_point_size(font, fallback)
    if font.pointSize() == size:
        return font
    repaired = QFont(font)
    repaired.setPointSize(size)
    return repaired


def enforce_positive_fonts(root, fallback=10):
    widgets = [root]
    find_children = getattr(root, "findChildren", None)
    if find_children is not None:
        widgets.extend(find_children(QWidget))
    for widget in widgets:
        font = widget.font()
        if font.pointSize() <= 0:
            widget.setFont(repair_font(font, fallback))


def read_layout(settings, sections):
    try:
        rows = json.loads(settings.value(LAYOUT_KEY, "[]", type=str))
        saved = {key: pinned for key, pinned in rows if key in sections and isinstance(pinned, bool)}
    except (ValueError, TypeError):
        saved = {}
    return {**saved, **{key: False for key in sections if key not in saved}}


def tts_engine_summary(data_dir, provider="edge"):
    if provider == "sapi":
        return "Windows speech (offline)"
    models_dir = Path(data_dir) / "models"
    has_kokoro = False
    has_piper = False
    if models_dir.is_dir():
        for entry in models_dir.glob("kokoro*"):
            if entry.is_dir() and ((entry / "kokoro-v1.0.onnx").is_file() or (entry / "tokens.txt").is_file() or (entry / "voices.bin").is_file() or (entry / "voices-v1.0.bin").is_file()):
                has_kokoro = True
                break
        piper_dir = models_dir / "piper"
        if piper_dir.is_dir() and any(piper_dir.glob("*.onnx")):
            has_piper = True
    labels = {
        "edge": "Edge Neural TTS (online)",
        "kokoro": "Kokoro ONNX (offline)" + (" · ready" if has_kokoro else " · assets missing"),
        "piper": "Piper ONNX (offline)" + (" · ready" if has_piper else " · assets missing"),
    }
    active = labels.get((provider or "edge").strip().lower(), labels["edge"])
    return f"{active} · Windows SAPI automatic fallback"


class LayoutEditor(QDialog):
    def __init__(self, parent, sections, layout):
        super().__init__(parent)
        self.setWindowTitle("Edit J.E.A.N. layout")
        self.resize(350, 300)
        self.sections = sections
        box = QVBoxLayout(self)
        hint = QLabel("Drag sections to reorder them. Check a section to show it when J.E.A.N. starts. All sections stay in More.")
        hint.setWordWrap(True)
        box.addWidget(hint)
        self.rows = QListWidget()
        self.rows.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.rows.setDefaultDropAction(Qt.DropAction.MoveAction)
        box.addWidget(self.rows)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                  | QDialogButtonBox.StandardButton.Cancel
                                  | QDialogButtonBox.StandardButton.RestoreDefaults)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            lambda: self.populate(dict.fromkeys(sections, False)))
        box.addWidget(buttons)
        self.populate(layout)

    def populate(self, layout):
        self.rows.clear()
        for key, pinned in layout.items():
            item = QListWidgetItem(self.sections[key])
            item.setData(Qt.ItemDataRole.UserRole, key)
            item.setFlags((item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                          & ~Qt.ItemFlag.ItemIsDropEnabled)
            item.setCheckState(Qt.CheckState.Checked if pinned else Qt.CheckState.Unchecked)
            self.rows.addItem(item)

    def selection(self):
        return {item.data(Qt.ItemDataRole.UserRole): item.checkState() == Qt.CheckState.Checked
                for item in (self.rows.item(index) for index in range(self.rows.count()))}


class AudioControls(QWidget):
    def __init__(self, meter, open_devices, wake, voice, pace, switch_device, test_speaker=None):
        super().__init__()
        self.meter = meter
        self.rows = {}
        self.selectors = {}
        self.device_lists = {}
        self._refresh_ticks = 0
        self.switch_device = switch_device
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        for index, (capture, title) in enumerate(((True, "Microphone"), (False, "Speaker"))):
            label = QLabel(title)
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, 100)
            slider.setAccessibleName(title + " Windows level")
            slider.valueChanged.connect(lambda value, capture=capture: self._change(capture, value=value))
            mute = QPushButton("Mute")
            mute.setObjectName("mini")
            mute.setCheckable(True)
            mute.setAccessibleName(title + " mute")
            mute.clicked.connect(lambda checked, capture=capture: self._change(capture, muted=checked))
            self.rows[capture] = label, slider, mute
            selector = QComboBox()
            selector.setMinimumContentsLength(12)
            selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            selector.setAccessibleName(title + " device")
            selector.setToolTip("Changes the Windows default and communications device")
            selector.activated.connect(lambda _, capture=capture: self._select(capture))
            self.selectors[capture] = selector
            grid.addWidget(label, index * 2, 0)
            grid.addWidget(selector, index * 2, 1, 1, 2)
            grid.addWidget(slider, index * 2 + 1, 0, 1, 2)
            grid.addWidget(mute, index * 2 + 1, 2)
        settings = QPushButton("Windows audio devices…")
        settings.setObjectName("mini")
        devices = QMenu(settings)
        devices.addAction("Recording devices", lambda: open_devices(True))
        devices.addAction("Playback devices", lambda: open_devices(False))
        settings.setMenu(devices)
        if wake is not None:
            grid.addWidget(wake, 4, 0)
            grid.addWidget(settings, 4, 1, 1, 2)
        else:
            grid.addWidget(settings, 4, 0, 1, 3)
        grid.addWidget(voice, 5, 0, 1, 2)
        grid.addWidget(pace, 5, 2)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.hide()
        if test_speaker is not None:
            test = QPushButton("Test speaker")
            test.setObjectName("mini")
            test.clicked.connect(test_speaker)
            grid.addWidget(test, 6, 0, 1, 3)
        grid.addWidget(self.error, 7, 0, 1, 3)
        self.poll = QTimer(self)
        self.poll.setInterval(750)
        self.poll.timeout.connect(self.refresh)

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_ticks = 0
        self.refresh(force_devices=True)
        self.poll.start()

    def hideEvent(self, event):
        self.poll.stop()
        super().hideEvent(event)

    def refresh(self, *, force_devices=False):
        refresh_devices = force_devices or (self._refresh_ticks % 4 == 0)
        self._refresh_ticks += 1
        for capture, (label, slider, mute) in self.rows.items():
            if refresh_devices:
                self._refresh_selector(capture)
            title = "Microphone" if capture else "Speaker"
            try:
                if self.meter is None:
                    raise OSError("Windows audio controls are unavailable.")
                level, muted = self.meter.volume_state(capture)
            except OSError as exc:
                label.setText(title)
                label.setToolTip(str(exc))
                slider.setEnabled(False)
                mute.setEnabled(False)
                continue
            slider.setEnabled(True)
            mute.setEnabled(True)
            label.setText(f"{title} {level}%")
            label.setToolTip("Windows default device level")
            with QSignalBlocker(slider), QSignalBlocker(mute):
                if not slider.isSliderDown():
                    slider.setValue(level)
                mute.setChecked(muted)
                mute.setText("Unmute" if muted else "Mute")

    def _refresh_selector(self, capture):
        selector = self.selectors[capture]
        if selector.view().isVisible():
            return
        try:
            devices = self.meter.endpoints(capture) if self.meter else []
            selected = self.meter.default_endpoint(capture) if devices else None
        except OSError:
            devices, selected = [], None
        with QSignalBlocker(selector):
            if self.device_lists.get(capture) != devices:
                selector.clear()
                selector.setPlaceholderText("Choose a device" if devices else "No audio devices")
                for endpoint, name in devices:
                    selector.addItem(name, endpoint)
                self.device_lists[capture] = devices
            selector.setCurrentIndex(selector.findData(selected))
            selector.setEnabled(bool(devices))

    def _select(self, capture):
        endpoint = self.selectors[capture].currentData()
        if endpoint is None:
            return
        try:
            self.switch_device(capture, endpoint)
        except OSError as exc:
            self.error.setText(str(exc))
            self.error.show()
        else:
            self.error.hide()
        self.refresh(force_devices=True)

    def _change(self, capture, *, value=None, muted=None):
        if self.meter is None:
            return
        try:
            if value is not None:
                self.meter.set_volume(capture, value)
            if muted is not None:
                self.meter.set_muted(capture, muted)
        except OSError as exc:
            self.error.setText(str(exc))
            self.error.show()
        else:
            self.error.hide()
        self.refresh()


class SettingsDialog(QDialog):
    """Unified, clean dark-themed Settings dialog so the main overlay card stays simple
    while everyday customization, safe jean.toml toggles, and memory/playbook actions stay one click away."""

    status_ready = pyqtSignal(str)
    memory_data_ready = pyqtSignal(list, list, list, list)
    action_feedback = pyqtSignal(str, bool)

    def __init__(self, overlay):
        super().__init__(overlay)
        self.overlay = overlay
        self._bg_cancel = threading.Event()
        self.setWindowTitle("J.E.A.N. Settings")
        self.resize(620, 520)
        self.setStyleSheet("""
            QDialog { background: #141827; color: #f1f0ff; }
            QTabWidget::pane { border: 1px solid rgba(183, 178, 242, 42); border-radius: 10px;
                               background: #181c2c; padding: 6px; }
            QTabBar::tab { background: #1d2236; color: #b9b5e8; padding: 7px 14px;
                           border-top-left-radius: 8px; border-top-right-radius: 8px;
                           margin-right: 4px; font-size: 11pt; }
            QTabBar::tab:selected { background: #2d2952; color: #ffffff; font-weight: 600; }
            QLabel { color: #e8e6ff; font-size: 12pt; }
            QCheckBox { color: #e8e6ff; spacing: 8px; font-size: 12pt; }
            QLineEdit, QComboBox, QPlainTextEdit, QListWidget {
                background: #101320; color: #f6f5ff; border: 1px solid rgba(205, 200, 255, 42);
                border-radius: 8px; padding: 5px 8px; font-size: 12pt;
            }
            QListWidget::item { padding: 3px 4px; }
            QListWidget::item:selected { background: #3b3563; color: #ffffff; }
            QPushButton { background: #262a42; color: #e9e6ff; border: 1px solid rgba(205, 200, 255, 48);
                          border-radius: 8px; padding: 5px 11px; font-size: 11pt; }
            QPushButton:hover { background: #3b3563; }
            QPushButton:disabled { color: #757c9c; }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # --- Tab 1: General ---
        general = QWidget()
        gen_form = QFormLayout(general)
        gen_form.setSpacing(10)

        ws_row = QHBoxLayout()
        self.ws_edit = QLineEdit()
        self.ws_edit.setPlaceholderText("No workspace selected (optional)")
        self.ws_edit.editingFinished.connect(
            lambda: self.overlay.set_workspace_path(self.ws_edit.text().strip())
        )
        ws_browse = QPushButton("Browse…")
        ws_browse.clicked.connect(self._browse_workspace)
        ws_clear = QPushButton("Clear")
        ws_clear.clicked.connect(lambda: self._set_ws(""))
        ws_row.addWidget(self.ws_edit, 1)
        ws_row.addWidget(ws_browse)
        ws_row.addWidget(ws_clear)
        gen_form.addRow("Workspace", ws_row)

        self.speak_check = QCheckBox("Speak replies aloud")
        self.speak_check.toggled.connect(self.overlay.set_speak_replies)
        gen_form.addRow("", self.speak_check)

        self.brief_check = QCheckBox("Keep spoken replies brief (say 'read the full reply' for all)")
        self.brief_check.toggled.connect(self.overlay.set_brief_speech)
        gen_form.addRow("", self.brief_check)

        self.keep_youtube_check = QCheckBox("Open verified YouTube videos in browser to keep watching")
        self.keep_youtube_check.toggled.connect(self.overlay.set_keep_watching_youtube)
        gen_form.addRow("", self.keep_youtube_check)

        self.ontop_check = QCheckBox("Always keep J.E.A.N. above other windows")
        self.ontop_check.toggled.connect(self.overlay.set_always_on_top)
        gen_form.addRow("", self.ontop_check)

        self.close_to_tray_check = QCheckBox("Hide to system tray when closing the card")
        self.close_to_tray_check.toggled.connect(self.overlay.set_close_to_tray)
        gen_form.addRow("", self.close_to_tray_check)

        self.dream_check = QCheckBox("Consolidate memory automatically when idle")
        self.dream_check.toggled.connect(self.overlay.set_idle_dream_enabled)
        gen_form.addRow("", self.dream_check)

        pos_row = QHBoxLayout()
        center_btn = QPushButton("Center overlay on screen")
        center_btn.clicked.connect(self.overlay.center_on_screen)
        layout_btn = QPushButton("Edit pinned card sections…")
        layout_btn.clicked.connect(self.overlay._edit_layout)
        pos_row.addWidget(center_btn)
        pos_row.addWidget(layout_btn)
        pos_row.addStretch()
        gen_form.addRow("Overlay", pos_row)

        self.tabs.addTab(general, "General")

        # --- Tab 2: Voice & Audio ---
        voice_tab = QWidget()
        voice_form = QFormLayout(voice_tab)
        voice_form.setSpacing(10)

        self.wake_check = QCheckBox("Enable local wake word while idle (“Jean”)")
        self.wake_check.toggled.connect(self.overlay.wake_button.setChecked)
        voice_form.addRow("Wake word", self.wake_check)

        self.barge_in_check = QCheckBox("Allow saying “JEAN” to interrupt while speaking (barge-in)")
        self.barge_in_check.toggled.connect(self.overlay.set_barge_in_enabled)
        voice_form.addRow("Interruption", self.barge_in_check)

        self.tts_provider_box = QComboBox()
        for label, prov in (
            ("Edge Neural (Online)", "edge"),
            ("Kokoro ONNX (Offline)", "kokoro"),
            ("Piper (Offline)", "piper"),
            ("Windows (Offline)", "sapi"),
        ):
            if any(v.provider == prov for v in overlay.voices):
                self.tts_provider_box.addItem(label, prov)
        self.tts_provider_box.currentIndexChanged.connect(self._sync_tts_provider_to_overlay)
        voice_form.addRow("TTS provider", self.tts_provider_box)

        self.voice_box = VoicePicker()
        self.voice_box.preview.connect(overlay.preview_sample)
        self.voice_box.currentIndexChanged.connect(self._sync_voice_to_overlay)
        voice_form.addRow("Spoken voice", self.voice_box)

        self.pace_box = QComboBox()
        for label, rate in (("Slower pace", -2), ("Natural pace", 0), ("Faster pace", 2)):
            self.pace_box.addItem(label, rate)
        self.pace_box.currentIndexChanged.connect(self._sync_pace_to_overlay)
        voice_form.addRow("Speaking pace", self.pace_box)

        self.tts_engine_label = QLabel(tts_engine_summary(self.overlay.data_dir, getattr(self.overlay, "tts_provider", "edge")))
        self.tts_engine_label.setWordWrap(True)
        self.tts_engine_label.setStyleSheet("color: #9da6c4; font-size: 11pt;")
        voice_form.addRow("Voice synthesis", self.tts_engine_label)

        self.listener_label = QLabel()
        self.listener_label.setWordWrap(True)
        voice_form.addRow("Listening engine", self.listener_label)

        audio_btns = QHBoxLayout()
        test_spk = QPushButton("Test speaker")
        test_spk.clicked.connect(self.overlay._test_speaker)
        models_btn = QPushButton("Models && Listening…")
        models_btn.clicked.connect(self.overlay.show_model_settings)
        win_audio = QPushButton("Windows audio…")
        win_audio_menu = QMenu(win_audio)
        win_audio_menu.addAction("Recording devices", lambda: self.overlay._open_audio_devices(True))
        win_audio_menu.addAction("Playback devices", lambda: self.overlay._open_audio_devices(False))
        win_audio.setMenu(win_audio_menu)
        audio_btns.addWidget(test_spk)
        audio_btns.addWidget(models_btn)
        audio_btns.addWidget(win_audio)
        audio_btns.addStretch()
        voice_form.addRow("Tools", audio_btns)

        self.tabs.addTab(voice_tab, "Voice && Audio")

        # --- Tab 3: Safety & Tools ---
        safety_tab = QWidget()
        safety_box = QVBoxLayout(safety_tab)
        safety_box.setSpacing(7)

        self.yolo_check = QCheckBox("Auto-approve routine steps (YOLO mode)")
        self.yolo_check.toggled.connect(self.overlay.yolo.setChecked)
        safety_box.addWidget(self.yolo_check)

        self.startup_check = QCheckBox("Start in Pro view with Smart mode, Wake and YOLO on")
        self.startup_check.setToolTip("When off, JEAN remembers your last choices instead.")
        self.startup_check.toggled.connect(
            lambda enabled: self.overlay.voice_settings.setValue("startup/smart_wake_yolo", enabled)
        )
        safety_box.addWidget(self.startup_check)

        safety_note = QLabel(
            "Workspace file sharing, desktop UI observations, screen reading, and unlisted browser origins "
            "always ask for explicit approval even when YOLO is on."
        )
        safety_note.setWordWrap(True)
        safety_note.setStyleSheet("color: #9da6c4; font-size: 11pt;")
        safety_box.addWidget(safety_note)

        cfg_checks = QHBoxLayout()
        self.desktop_enabled_check = QCheckBox("Enable desktop automation")
        self.browser_enabled_check = QCheckBox("Enable controlled browser")
        self.browser_headless_check = QCheckBox("Headless browser")
        cfg_checks.addWidget(self.desktop_enabled_check)
        cfg_checks.addWidget(self.browser_enabled_check)
        cfg_checks.addWidget(self.browser_headless_check)
        safety_box.addLayout(cfg_checks)

        origins_hdr = QLabel("Allowlisted browser origins (unlisted origins prompt per origin):")
        origins_hdr.setStyleSheet("color: #c9c5f0; font-size: 11pt;")
        safety_box.addWidget(origins_hdr)

        origins_row = QHBoxLayout()
        self.origins_list = QListWidget()
        self.origins_list.setFixedHeight(78)
        origins_btns = QVBoxLayout()
        origins_btns.setSpacing(4)
        add_origin_btn = QPushButton("Add origin…")
        add_origin_btn.clicked.connect(self._add_origin)
        rm_origin_btn = QPushButton("Remove")
        rm_origin_btn.clicked.connect(self._remove_origin)
        origins_btns.addWidget(add_origin_btn)
        origins_btns.addWidget(rm_origin_btn)
        origins_btns.addStretch()
        origins_row.addWidget(self.origins_list, 1)
        origins_row.addLayout(origins_btns)
        safety_box.addLayout(origins_row)

        verify_row = QHBoxLayout()
        verify_lbl = QLabel("Verify command")
        self.verify_cmd_edit = QLineEdit()
        self.verify_cmd_edit.setPlaceholderText("e.g. cargo test (optional for coding delegation)")
        self.save_toml_btn = QPushButton("Save config")
        self.save_toml_btn.clicked.connect(self._save_toml_config)
        verify_row.addWidget(verify_lbl)
        verify_row.addWidget(self.verify_cmd_edit, 1)
        verify_row.addWidget(self.save_toml_btn)
        safety_box.addLayout(verify_row)

        self.config_status = QLabel()
        self.config_status.setWordWrap(True)
        self.config_status.setStyleSheet("color: #91dfc5; font-size: 11pt;")
        safety_box.addWidget(self.config_status)

        self.status_view = QPlainTextEdit()
        self.status_view.setReadOnly(True)
        self.status_view.setPlaceholderText("Loading subsystem status…")
        safety_box.addWidget(self.status_view, 1)

        safety_btns = QHBoxLayout()
        refresh_status = QPushButton("Refresh status")
        refresh_status.clicked.connect(self.refresh_status_async)
        activity_btn = QPushButton("Activity log")
        activity_btn.clicked.connect(self.overlay._show_activity)
        config_btn = QPushButton("Open config folder")
        config_btn.clicked.connect(self.overlay.open_config_folder)
        safety_btns.addWidget(refresh_status)
        safety_btns.addWidget(activity_btn)
        safety_btns.addWidget(config_btn)
        safety_btns.addStretch()
        safety_box.addLayout(safety_btns)

        self.tabs.addTab(safety_tab, "Safety && Tools")

        # --- Tab 4: Memory & Playbooks ---
        mem_tab = QWidget()
        mem_box = QVBoxLayout(mem_tab)
        mem_box.setSpacing(6)

        self.memory_status = QLabel("Local memories, known playbooks, and active reminders:")
        self.memory_status.setWordWrap(True)
        mem_box.addWidget(self.memory_status)

        mem_hdr = QHBoxLayout()
        mem_hdr.addWidget(QLabel("Saved memories"))
        mem_hdr.addStretch()
        remember_btn = QPushButton("Remember…")
        remember_btn.clicked.connect(self.overlay.prompt_remember_fact)
        self.forget_mem_btn = QPushButton("Forget selected")
        self.forget_mem_btn.clicked.connect(self._forget_selected_memory)
        mem_hdr.addWidget(remember_btn)
        mem_hdr.addWidget(self.forget_mem_btn)
        mem_box.addLayout(mem_hdr)

        self.memory_list = QListWidget()
        mem_box.addWidget(self.memory_list, 1)

        pb_hdr = QHBoxLayout()
        pb_hdr.addWidget(QLabel("Known playbooks"))
        pb_hdr.addStretch()
        self.run_pb_btn = QPushButton("Run")
        self.run_pb_btn.clicked.connect(self._run_selected_playbook)
        self.undo_pb_btn = QPushButton("Undo")
        self.undo_pb_btn.clicked.connect(self._undo_selected_playbook)
        self.forget_pb_btn = QPushButton("Forget")
        self.forget_pb_btn.clicked.connect(self._forget_selected_playbook)
        pb_hdr.addWidget(self.run_pb_btn)
        pb_hdr.addWidget(self.undo_pb_btn)
        pb_hdr.addWidget(self.forget_pb_btn)
        mem_box.addLayout(pb_hdr)

        self.playbook_list = QListWidget()
        mem_box.addWidget(self.playbook_list, 1)

        rem_hdr = QHBoxLayout()
        rem_hdr.addWidget(QLabel("Pending reminders & timers"))
        rem_hdr.addStretch()
        self.cancel_rem_btn = QPushButton("Cancel selected")
        self.cancel_rem_btn.clicked.connect(self._cancel_selected_reminder)
        rem_hdr.addWidget(self.cancel_rem_btn)
        mem_box.addLayout(rem_hdr)

        self.reminder_list = QListWidget()
        mem_box.addWidget(self.reminder_list, 1)

        mem_btns = QHBoxLayout()
        dream_btn = QPushButton("Dream now")
        dream_btn.clicked.connect(self.overlay._trigger_dream_menu)
        refresh_mem = QPushButton("Refresh")
        refresh_mem.clicked.connect(self.refresh_memory_async)
        mem_btns.addWidget(dream_btn)
        mem_btns.addWidget(refresh_mem)
        self._skills = []
        self.skills_btn = QPushButton("Skills (0)")
        self.skills_btn.clicked.connect(self._open_skills_dialog)
        mem_btns.addWidget(self.skills_btn)
        mem_btns.addStretch()
        mem_box.addLayout(mem_btns)

        self.tabs.addTab(mem_tab, "Memory && Playbooks")

        # Footer
        footer = QHBoxLayout()
        footer.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        self.status_ready.connect(self.status_view.setPlainText)
        self.memory_data_ready.connect(self._populate_memory_lists)
        self.action_feedback.connect(self._on_action_feedback)
        self.sync_from_overlay()
        enforce_positive_fonts(self)

    def showEvent(self, event):
        super().showEvent(event)
        self._bg_cancel = threading.Event()
        self.sync_from_overlay()
        self.refresh_toml_fields()
        self.refresh_status_async()
        self.refresh_memory_async()

    def hideEvent(self, event):
        self._bg_cancel.set()
        super().hideEvent(event)

    def closeEvent(self, event):
        self._bg_cancel.set()
        super().closeEvent(event)

    def sync_from_overlay(self):
        ov = self.overlay
        with QSignalBlocker(self.ws_edit):
            self.ws_edit.setText(ov.workspace.text().strip())
        with QSignalBlocker(self.speak_check):
            self.speak_check.setChecked(ov.speak_replies)
        with QSignalBlocker(self.brief_check):
            self.brief_check.setChecked(ov.brief_speech)
            self.brief_check.setEnabled(ov.speak_replies)
        with QSignalBlocker(self.keep_youtube_check):
            self.keep_youtube_check.setChecked(ov.keep_watching_youtube)
        with QSignalBlocker(self.ontop_check):
            self.ontop_check.setChecked(ov.always_on_top)
        with QSignalBlocker(self.close_to_tray_check):
            self.close_to_tray_check.setChecked(ov.close_to_tray)
        with QSignalBlocker(self.dream_check):
            self.dream_check.setChecked(ov.idle_dream_enabled)
        with QSignalBlocker(self.wake_check):
            self.wake_check.setChecked(ov.wake_button.isChecked())
        with QSignalBlocker(self.barge_in_check):
            self.barge_in_check.setChecked(ov.barge_in_enabled)
        with QSignalBlocker(self.startup_check):
            self.startup_check.setChecked(ov.voice_settings.value("startup/smart_wake_yolo", False, type=bool))
        with QSignalBlocker(self.yolo_check):
            self.yolo_check.setChecked(ov.yolo.isChecked())
        self.sync_voice_controls()
        with QSignalBlocker(self.pace_box):
            self.pace_box.setCurrentIndex(max(0, self.pace_box.findData(ov.voice_rate.currentData())))
        self.listener_label.setText(ov.listening_summary())

    def _config_path(self):
        return config_editor.resolve_config_path(root_dir=self.overlay.repo_root, data_dir=self.overlay.data_dir)

    def refresh_toml_fields(self):
        try:
            cfg = config_editor.load_editable_settings(
                self._config_path(), root_dir=self.overlay.repo_root
            )
        except (OSError, ValueError) as exc:
            self.config_status.setStyleSheet("color: #ff9c9c; font-size: 11pt;")
            self.config_status.setText(f"Could not read config: {exc}")
            return
        with QSignalBlocker(self.desktop_enabled_check):
            self.desktop_enabled_check.setChecked(cfg["desktop_enabled"])
        with QSignalBlocker(self.browser_enabled_check):
            self.browser_enabled_check.setChecked(cfg["browser_enabled"])
        with QSignalBlocker(self.browser_headless_check):
            self.browser_headless_check.setChecked(cfg["browser_headless"])
        self.origins_list.clear()
        for origin in cfg["allowed_origins"]:
            self.origins_list.addItem(origin)
        with QSignalBlocker(self.verify_cmd_edit):
            self.verify_cmd_edit.setText(cfg["verify_command"])
        self.config_status.setStyleSheet("color: #9da6c4; font-size: 11pt;")
        self.config_status.setText(f"Editing {cfg['config_path']}")

    def _add_origin(self):
        raw, accepted = QInputDialog.getText(
            self, "Allow browser origin", "Enter origin URL (e.g. https://www.youtube.com)"
        )
        if not accepted or not raw.strip():
            return
        try:
            origin = config_editor.validate_origin(raw)
        except ValueError as exc:
            self.config_status.setStyleSheet("color: #ff9c9c; font-size: 11pt;")
            self.config_status.setText(str(exc))
            return
        existing = [self.origins_list.item(i).text() for i in range(self.origins_list.count())]
        if origin not in existing:
            self.origins_list.addItem(origin)
        self.config_status.setStyleSheet("color: #91dfc5; font-size: 11pt;")
        self.config_status.setText(f"Added {origin} (click Save config to persist)")

    def _remove_origin(self):
        row = self.origins_list.currentRow()
        if row >= 0:
            item = self.origins_list.takeItem(row)
            if item is not None:
                self.config_status.setStyleSheet("color: #91dfc5; font-size: 11pt;")
                self.config_status.setText(f"Removed {item.text()} (click Save config to persist)")

    def _save_toml_config(self):
        origins = [self.origins_list.item(i).text() for i in range(self.origins_list.count())]
        updates = {
            "desktop_enabled": self.desktop_enabled_check.isChecked(),
            "browser_enabled": self.browser_enabled_check.isChecked(),
            "browser_headless": self.browser_headless_check.isChecked(),
            "allowed_origins": origins,
            "verify_command": self.verify_cmd_edit.text().strip(),
        }
        try:
            saved_path = config_editor.save_editable_settings(self._config_path(), updates)
        except (OSError, ValueError) as exc:
            self.config_status.setStyleSheet("color: #ff9c9c; font-size: 11pt;")
            self.config_status.setText(f"Save failed: {exc}")
            return
        self.config_status.setStyleSheet("color: #91dfc5; font-size: 11pt;")
        self.config_status.setText(f"Saved {saved_path}")
        self.refresh_status_async()

    def _browse_workspace(self):
        self.overlay._choose_workspace()
        with QSignalBlocker(self.ws_edit):
            self.ws_edit.setText(self.overlay.workspace.text().strip())

    def _set_ws(self, path):
        self.overlay.set_workspace_path(path)
        with QSignalBlocker(self.ws_edit):
            self.ws_edit.setText(path)

    def sync_voice_controls(self):
        ov = self.overlay
        with QSignalBlocker(self.tts_provider_box), QSignalBlocker(self.voice_box):
            self.tts_provider_box.setCurrentIndex(self.tts_provider_box.findData(ov.tts_provider))
            if not self.voice_box.count():
                for voice in ov.voices:
                    self.voice_box.addItem(voice.label, voice.key)
            self.voice_box.setCurrentIndex(ov.voice_choice.currentIndex())
            self.voice_box.set_preview(ov.voice_choice.preview_key)
        self.tts_engine_label.setText(tts_engine_summary(ov.data_dir, ov.tts_provider))

    def _sync_tts_provider_to_overlay(self):
        prov = self.tts_provider_box.currentData()
        if hasattr(self.overlay, "set_tts_provider"):
            self.overlay.set_tts_provider(prov)

    def _sync_voice_to_overlay(self):
        idx = self.voice_box.currentIndex()
        if 0 <= idx < self.overlay.voice_choice.count():
            self.overlay.voice_choice.setCurrentIndex(idx)

    def _sync_pace_to_overlay(self):
        rate = self.pace_box.currentData()
        idx = self.overlay.voice_rate.findData(rate)
        if idx >= 0:
            self.overlay.voice_rate.setCurrentIndex(idx)

    def refresh_status_async(self):
        self.status_view.setPlainText("Checking J.E.A.N. subsystems…")
        cancel = self._bg_cancel

        def emit_safe(text):
            if cancel.is_set():
                return
            try:
                self.status_ready.emit(text)
            except RuntimeError:
                pass

        self.overlay.load_settings_status(emit_safe, cancel=cancel)

    def refresh_memory_async(self):
        self.memory_status.setText("Loading local memories, playbooks, and reminders…")
        cancel = self._bg_cancel

        def emit_safe(memories, playbooks, reminders, skills=None):
            if cancel.is_set():
                return
            try:
                self.memory_data_ready.emit(memories, playbooks, reminders, list(skills or []))
            except RuntimeError:
                pass

        self.overlay.load_settings_structured_memory(emit_safe, cancel=cancel)

    def _populate_memory_lists(self, memories, playbooks, reminders, skills=None):
        self.memory_list.clear()
        for mem_id, label in memories:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, mem_id)
            self.memory_list.addItem(item)
        if not memories:
            self.memory_list.addItem(QListWidgetItem("(No saved memories yet)"))

        self.playbook_list.clear()
        for pb_name, label in playbooks:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, pb_name)
            self.playbook_list.addItem(item)
        if not playbooks:
            self.playbook_list.addItem(QListWidgetItem("(No saved playbooks yet)"))

        self.reminder_list.clear()
        for rem_id, label in reminders:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, rem_id)
            self.reminder_list.addItem(item)
        if not reminders:
            self.reminder_list.addItem(QListWidgetItem("(No pending reminders or timers)"))

        self._skills = list(skills or [])
        if hasattr(self, "skills_btn"):
            self.skills_btn.setText(f"Skills ({len(self._skills)})")
        self.memory_status.setText(
            f"{len(memories)} memor{'y' if len(memories) == 1 else 'ies'} · "
            f"{len(playbooks)} playbook{'' if len(playbooks) == 1 else 's'} · "
            f"{len(self._skills)} skill{'' if len(self._skills) == 1 else 's'} · "
            f"{len(reminders)} pending reminder{'' if len(reminders) == 1 else 's'}"
        )

    def _on_action_feedback(self, message, ok):
        color = "#91dfc5" if ok else "#ff9c9c"
        self.memory_status.setStyleSheet(f"color: {color}; font-size: 12pt;")
        self.memory_status.setText(message)
        if ok:
            self.refresh_memory_async()

    def _selected_user_data(self, widget):
        item = widget.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _run_bg_action(self, fn):
        cancel = self._bg_cancel

        def work():
            msg, ok = fn(cancel)
            if not cancel.is_set():
                try:
                    self.action_feedback.emit(msg, ok)
                except RuntimeError:
                    pass

        threading.Thread(target=work, daemon=True).start()

    def _forget_selected_memory(self):
        mem_id = self._selected_user_data(self.memory_list)
        if not mem_id:
            self.memory_status.setText("Select a saved memory item first.")
            return
        self._run_bg_action(lambda cancel: self.overlay.forget_memory_by_id(mem_id, cancel=cancel))

    def _run_selected_playbook(self):
        name = self._selected_user_data(self.playbook_list)
        if not name:
            self.memory_status.setText("Select a playbook first.")
            return
        if self.overlay.busy or self.overlay.voice_turn is not None:
            self.memory_status.setText("Wait for the current overlay action to finish.")
            return
        self.overlay._run_task(f"/playbook run {name}")
        self.memory_status.setText(f"Dispatched playbook '{name}'.")

    def _undo_selected_playbook(self):
        name = self._selected_user_data(self.playbook_list)
        if not name:
            self.memory_status.setText("Select a playbook first.")
            return
        self._run_bg_action(lambda cancel: self.overlay.undo_playbook_by_name(name, cancel=cancel))

    def _forget_selected_playbook(self):
        name = self._selected_user_data(self.playbook_list)
        if not name:
            self.memory_status.setText("Select a playbook first.")
            return
        self._run_bg_action(lambda cancel: self.overlay.forget_playbook_by_name(name, cancel=cancel))

    def _cancel_selected_reminder(self):
        rem_id = self._selected_user_data(self.reminder_list)
        if not rem_id:
            self.memory_status.setText("Select a pending reminder first.")
            return
        self._run_bg_action(lambda cancel: self.overlay.cancel_reminder_by_id(rem_id, cancel=cancel))

    def _open_skills_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Learned Transferable Skills")
        dlg.resize(520, 340)
        dlg.setStyleSheet(self.styleSheet())
        layout = QVBoxLayout(dlg)
        hint = QLabel(
            "Abstract skills distilled from verified tasks and dreaming. "
            "J.E.A.N. recalls matching skills when handling unfamiliar domains or platforms."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        skill_list = QListWidget()
        skills = getattr(self, "_skills", [])
        for slug, label in skills:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, slug)
            skill_list.addItem(item)
        if not skills:
            skill_list.addItem(QListWidgetItem("(No transferable skills learned yet)"))
        layout.addWidget(skill_list)
        btns = QHBoxLayout()
        forget_btn = QPushButton("Forget selected")
        forget_btn.setEnabled(bool(skills))
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(dlg.accept)
        btns.addWidget(forget_btn)
        btns.addStretch()
        btns.addWidget(close_btn)
        layout.addLayout(btns)

        def do_forget():
            slug = self._selected_user_data(skill_list)
            if not slug:
                self.memory_status.setText("Select a learned skill first.")
                return
            self._run_bg_action(lambda cancel: self.overlay.forget_skill_by_slug(slug, cancel=cancel))
            dlg.accept()

        forget_btn.clicked.connect(do_forget)
        dlg.exec()
