"""Four short steps the first time this data directory opens the desktop."""

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from desktop_panels import enforce_positive_fonts

HERE = Path(__file__).resolve().parent
MARK = "first-guide-dismissed"

STEPS = (
    ("talk.png", "Talk or type", "One order. Typing always works."),
    ("simple.png", "Simple stays small", "Pro keeps the rest. The ring stays."),
    ("jobs.png", "Name a real job", "Open an app, save a note, or check the machine."),
    ("model.png", "A model is for new sentences", "Known jobs run without one."),
)


def dismissed(data_dir) -> bool:
    return (Path(data_dir) / MARK).is_file()


class FirstOpenGuide(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.data_dir = Path(parent.data_dir)
        self.step = 0
        self._marked = False
        self.setWindowTitle("J.E.A.N.")
        self.setModal(True)
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setFixedWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(10)
        self.picture = QLabel()
        self.picture.setFixedHeight(168)
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.picture)
        self.heading = QLabel()
        self.heading.setObjectName("guideHeading")
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)
        self.line = QLabel()
        self.line.setObjectName("guideLine")
        self.line.setWordWrap(True)
        layout.addWidget(self.line)
        row = QHBoxLayout()
        self.back = QPushButton("Back")
        self.back.clicked.connect(self._back)
        self.count = QLabel()
        self.next = QPushButton("Next")
        self.next.clicked.connect(self._next)
        row.addWidget(self.back)
        row.addStretch()
        row.addWidget(self.count)
        row.addStretch()
        row.addWidget(self.next)
        layout.addLayout(row)
        self.setStyleSheet(
            "QDialog { background: #181c2c; }"
            "QLabel { color: #f5f4ff; background: transparent; }"
            "#guideHeading { font-size: 16pt; font-weight: 700; }"
            "#guideLine { color: #adb5cd; font-size: 13pt; }"
            "QPushButton { background: rgba(255,255,255,16); color: #f5f4ff;"
            " border: 1px solid rgba(205,200,255,40); border-radius: 10px;"
            " padding: 6px 14px; }"
            "QPushButton:disabled { color: #6d7390; }"
        )
        enforce_positive_fonts(self)
        self._show_step()

    def _show_step(self):
        name, heading, line = STEPS[self.step]
        pixmap = QPixmap(str(HERE / "guide" / name))
        if not pixmap.isNull():
            pixmap = pixmap.scaled(
                404,
                168,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        self.picture.setPixmap(pixmap)
        self.heading.setText(heading)
        self.line.setText(line)
        self.count.setText(f"{self.step + 1} / {len(STEPS)}")
        self.back.setEnabled(self.step > 0)
        self.next.setText("Done" if self.step == len(STEPS) - 1 else "Next")

    def _back(self):
        if self.step:
            self.step -= 1
            self._show_step()

    def _next(self):
        if self.step < len(STEPS) - 1:
            self.step += 1
            self._show_step()
            return
        self.accept()

    def done(self, code):
        if not self._marked:
            self._marked = True
            self.data_dir.mkdir(parents=True, exist_ok=True)
            (self.data_dir / MARK).write_text("dismissed\n", encoding="utf-8")
        super().done(code)


def maybe_show(window):
    if dismissed(window.data_dir):
        return None
    guide = FirstOpenGuide(window)
    guide.show()
    guide.raise_()
    guide.activateWindow()
    return guide
