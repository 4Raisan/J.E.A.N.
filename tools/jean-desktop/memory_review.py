"""Local memory review. CLI calls run off the GUI thread and never load a provider."""
import json
from pathlib import Path
import threading

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTableWidget,
    QTableWidgetItem, QVBoxLayout,
)


class MemoryReview(QDialog):
    ready = pyqtSignal(object, str)

    def __init__(self, parent, exe: Path):
        super().__init__(parent)
        self.exe = str(exe)
        self.runner = parent._jean
        self.setWindowTitle("JEAN · Memory")
        self.resize(860, 540)
        layout = QVBoxLayout(self)
        bar = QHBoxLayout()
        self.scope = QLineEdit()
        self.scope.setPlaceholderText("Global memory · enter a workspace scope to switch")
        self.reload = QPushButton("Load memory")
        self.reload.clicked.connect(self.refresh)
        self.scope.returnPressed.connect(self.refresh)
        self.scope.textEdited.connect(lambda _: self.table.setCurrentCell(-1, -1))
        bar.addWidget(self.scope)
        bar.addWidget(self.reload)
        layout.addLayout(bar)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Type", "Memory or result", "Status", "Count"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        layout.addWidget(self.table, 3)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        layout.addWidget(self.details, 1)
        controls = QHBoxLayout()
        self.actions = {}
        for action in ("correct", "forget", "restore", "undo"):
            button = QPushButton(action.capitalize())
            button.clicked.connect(lambda _, key=action: self.edit(key))
            self.actions[action] = button
            controls.addWidget(button)
        layout.addLayout(controls)
        self.rows = []
        self.busy = False
        self.table.itemSelectionChanged.connect(self.selection)
        self.ready.connect(self.loaded)
        self.refresh()

    def request(self, args):
        if self.busy:
            return
        self.busy = True
        self.scope.setEnabled(False)
        self.reload.setEnabled(False)
        self.selection()
        self.status.setText("Reading local memory…")
        scope = self.scope.text().strip()

        def work():
            try:
                if args:
                    _, err = self.runner([self.exe, "memory", *args], 15, use_saved_models=False)
                    if err:
                        raise ValueError(err)
                out, err = self.runner([self.exe, "memory", "review", "--scope", scope],
                                       15, use_saved_models=False)
                if err:
                    raise ValueError(err)
                self.ready.emit(json.loads(out), "")
            except (ValueError, OSError, RuntimeError) as exc:
                self.ready.emit([], str(exc))

        threading.Thread(target=work, daemon=True).start()

    def refresh(self):
        self.request([])

    def loaded(self, rows, error):
        self.table.setRowCount(0)
        self.rows = rows
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, key in enumerate(("kind", "text", "status", "count")):
                self.table.setItem(i, j, QTableWidgetItem(str(row[key])))
        self.busy = False
        self.scope.setEnabled(True)
        self.reload.setEnabled(True)
        self.status.setText(error or f"{len(rows)} records · {self.scope.text().strip() or 'Global'}")
        if rows:
            self.table.selectRow(0)
        self.selection()

    def selection(self):
        i = self.table.currentRow()
        item = self.rows[i] if 0 <= i < len(self.rows) else None
        self.details.setPlainText("" if not item else
            f"{item['text']}\n{item['status']} · {item['scope'] or 'Global'}\n"
            f"ID  {item['id']}\nEvidence or source  {item['source']}")
        for action, button in self.actions.items():
            allowed = item and ((item["kind"] in ("fact", "note") and action != "restore"
                                and item["status"] == "active") or
                               (item["kind"].startswith("forgotten ") and action in ("restore", "undo")))
            button.setEnabled(bool(allowed and not self.busy))

    def edit(self, action):
        item = self.rows[self.table.currentRow()]
        scope = item["scope"]
        label = scope or "Global"
        args = ["edit", item["kind"].removeprefix("forgotten "), item["id"], action, "--scope", scope]
        if action == "correct":
            text, ok = QInputDialog.getMultiLineText(self, "Correct memory", label, item["text"])
            if not ok or not text.strip():
                return
            args += ["--text", text.strip()]
        else:
            message = f"{action.capitalize()} this memory in {label}?"
            if action == "forget":
                message += "\nIt will be hidden from recall. A local recovery copy remains until restored."
            if QMessageBox.question(self, "Review memory", message) != QMessageBox.StandardButton.Yes:
                return
        self.request(args)
