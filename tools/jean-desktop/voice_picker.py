"""English voice catalogue and preview controls shared by the overlay and Settings."""
from dataclasses import dataclass
from pathlib import Path
import winreg
import zipfile

from PyQt6.QtCore import QEvent, QPoint, QSize, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPolygon
from PyQt6.QtWidgets import QComboBox, QListView, QStyle, QStyledItemDelegate

import tts_providers as tts


@dataclass(frozen=True)
class Voice:
    provider: str
    key: str
    name: str
    accent: str = ""

    @property
    def label(self):
        engine = {"edge": "Edge online", "kokoro": "Kokoro", "piper": "Piper", "sapi": "Windows"}[self.provider]
        return " · ".join(filter(None, (self.name, self.accent, engine)))

    @property
    def greeting(self):
        return f"Hi, I'm {self.name}. How can I help you today?" if self.key else "Hi, I'm your default Windows voice."


def available_voices(data_dir):
    # Keep startup offline. These are English Edge voices with distinct speakers.
    for name in "Ava Emma Aria Jenny Michelle Ana Andrew Brian Christopher Eric Guy Roger Steffan Hollie Oliver".split():
        locale = "en-GB" if name in ("Hollie", "Oliver") else "en-US"
        suffix = "MultilingualNeural" if name in ("Ava", "Emma", "Andrew", "Brian") else "Neural"
        yield Voice("edge", f"{locale}-{name}{suffix}", name, locale[-2:])

    assets = tts.resolve_kokoro_assets(tts.default_kokoro_dir(data_dir))
    if assets:
        try:
            with zipfile.ZipFile(assets[1]) as archive:
                keys = [Path(n).stem for n in archive.namelist() if n.endswith(".npy")]
            for key in sorted(keys, key=lambda k: (k != tts.DEFAULT_KOKORO_VOICE, k)):
                if key.startswith(("af_", "am_", "bf_", "bm_")):
                    yield Voice("kokoro", key, key[3:].title(), "GB" if key.startswith("b") else "US")
        except (OSError, zipfile.BadZipFile):
            pass
    piper = tts.resolve_piper_model(tts.default_piper_dir(data_dir))
    if piper and Path(str(piper) + ".json").is_file():
        parts = piper.stem.split("-")
        yield Voice("piper", piper.stem, parts[1].title() if len(parts) > 1 else piper.stem, parts[0][-2:])
    yield Voice("sapi", "", "System default")
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Speech\Voices\Tokens") as tokens:
            for i in range(winreg.QueryInfoKey(tokens)[0]):
                with winreg.OpenKey(tokens, winreg.EnumKey(tokens, i)) as token:
                    key = winreg.QueryValue(token, None).split(" - ", 1)[0]
                    yield Voice("sapi", key, key.removeprefix("Microsoft ").removesuffix(" Desktop"))
    except OSError:
        pass


class _VoiceRow(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(280, max(36, option.fontMetrics.height() + 14))

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(option.font)
        rect = option.rect
        selected = option.state & QStyle.StateFlag.State_Selected
        painter.fillRect(rect, QColor("#343351" if selected else "#171b2c"))
        center = QPoint(rect.left() + 20, rect.center().y())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#a99aff"))
        painter.drawEllipse(center, 12, 12)
        painter.setBrush(QColor("#17152c"))
        if index.data(Qt.ItemDataRole.UserRole) == self.parent().preview_key:
            painter.drawRect(center.x() - 4, center.y() - 4, 8, 8)
        else:
            painter.drawPolygon(QPolygon([center + QPoint(-3, -6), center + QPoint(6, 0), center + QPoint(-3, 6)]))
        painter.setPen(QColor("#f2f0ff"))
        name, _, engine = index.data().rpartition(" · ")
        room = rect.width() - option.fontMetrics.horizontalAdvance(engine) - 70
        label = option.fontMetrics.elidedText(name, Qt.TextElideMode.ElideRight, room)
        painter.drawText(rect.adjusted(42, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter, label)
        painter.setPen(QColor("#bbb6db"))
        painter.drawText(rect.adjusted(0, 0, -12, 0), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, engine)
        painter.restore()


class VoicePicker(QComboBox):
    preview = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.preview_key = None
        self._pressed = None
        self.setView(QListView())
        self.setStyleSheet("QComboBox { combobox-popup: 0; }")
        self.setItemDelegate(_VoiceRow(self))
        self.setMaxVisibleItems(8)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(14)
        self.setToolTip("Click ▶ to listen or the name to select. Space previews the highlighted voice.")
        self.view().setMinimumWidth(305)
        self.view().setStyleSheet("QListView { background: #171b2c; border: 1px solid #494566; padding: 0; }")
        self.view().viewport().installEventFilter(self)
        self.view().installEventFilter(self)

    def set_preview(self, key):
        self.preview_key = key
        self.view().viewport().update()

    def showPopup(self):
        self._pressed = None
        super().showPopup()
        self.view().viewport().installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self.preview.emit(self.view().currentIndex().row())
            return True
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                            QEvent.Type.MouseButtonDblClick) and event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            index = self.view().indexAt(pos)
            if event.type() == QEvent.Type.MouseButtonRelease and self._pressed is not None:
                row, self._pressed = self._pressed, None
                if index.row() == row and pos.x() < 40:
                    self.preview.emit(row)
                return True
            if index.isValid() and pos.x() < 40 and event.type() != QEvent.Type.MouseButtonRelease:
                self._pressed = index.row()
                return True
        return super().eventFilter(obj, event)
