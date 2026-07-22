"""
psp_extract_panel.py — GUI over psp_extract. One row per channel (SLOT / STAGEDAT / BRIEFING)
with a status mark and an Extract/Copy button, a shared live log, and a busy indicator. Each
job runs in a background QThread; "Run all remaining" queues them. PSP counterpart of
pw_extract_panel.py.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QPlainTextEdit, QProgressBar, QGroupBox,
)
from PySide6.QtCore import QThread, Signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P
import psp_extract as X

OK_COLOR = "#2e7d32"
VERBS = {"extract": ("Extract", "Re-extract"), "copy": ("Copy", "Re-copy")}


class ExtractWorker(QThread):
    line = Signal(str)
    done = Signal(str, bool, str)

    def __init__(self, key, fn, proj):
        super().__init__()
        self.key, self.fn, self.proj = key, fn, proj

    def run(self):
        try:
            res = self.fn(self.proj, log=self.line.emit)
            self.done.emit(self.key, True, str(res))
        except Exception as e:           # noqa: BLE001
            self.line.emit("ERROR: " + str(e))
            self.done.emit(self.key, False, str(e))


class ExtractPanel(QDialog):
    def __init__(self, proj: "P.Project", parent=None):
        super().__init__(parent)
        self.proj = proj
        self.worker = None
        self.queue = []
        self.rows = {}
        self.setWindowTitle("Extract / copy game files")
        self.resize(740, 560)

        lay = QVBoxLayout(self)
        intro = QLabel(
            "Bring the game files into this project's <b>extracted/</b> folder — SLOT and STAGEDAT "
            "are unpacked (STAGEDAT also unpacks its <i>.dar</i>; <i>.qar</i> textures stay packed), "
            "BRIEFING is copied. Originals are never modified.")
        intro.setWordWrap(True); lay.addWidget(intro)

        box = QGroupBox("Channels"); grid = QGridLayout(box)
        for r, (key, label, _fn, kind) in enumerate(X.EXTRACTORS):
            stat = QLabel("—")
            btn = QPushButton(VERBS[kind][0])
            btn.clicked.connect(lambda _=False, k=key: self._run_one(k))
            grid.addWidget(stat, r, 0)
            grid.addWidget(QLabel(label), r, 1)
            grid.addWidget(btn, r, 2)
            self.rows[key] = (stat, btn, kind)
        grid.setColumnStretch(1, 1)
        lay.addWidget(box)

        top = QHBoxLayout()
        self.all_btn = QPushButton("Run all remaining")
        self.all_btn.clicked.connect(self._run_all)
        top.addWidget(self.all_btn); top.addStretch(1)
        lay.addLayout(top)

        self.bar = QProgressBar(); self.bar.setRange(0, 0); self.bar.hide()
        lay.addWidget(self.bar)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        lay.addWidget(self.log, 1)
        self.close_btn = QPushButton("Close"); self.close_btn.clicked.connect(self.close)
        lay.addWidget(self.close_btn)
        self._refresh_status()

    def _fn_for(self, key):
        for k, label, fn, kind in X.EXTRACTORS:
            if k == key:
                return fn, label
        return None, None

    def _refresh_status(self):
        for key, (stat, btn, kind) in self.rows.items():
            done = bool(self.proj.get_status(key).get("extracted"))
            stat.setText("✓" if done else "—")
            stat.setStyleSheet(f"color:{OK_COLOR if done else '#aaa'};")
            btn.setText(VERBS[kind][1] if done else VERBS[kind][0])

    def _set_busy(self, busy):
        self.bar.setVisible(busy)
        self.all_btn.setEnabled(not busy)
        self.close_btn.setEnabled(not busy)
        for _stat, btn, _kind in self.rows.values():
            btn.setEnabled(not busy)

    def _run_one(self, key):
        if self.worker:
            return
        fn, label = self._fn_for(key)
        self.log.appendPlainText(f"\n=== {label} ===")
        self._set_busy(True)
        self.worker = ExtractWorker(key, fn, self.proj)
        self.worker.line.connect(self.log.appendPlainText)
        self.worker.done.connect(self._on_done)
        self.worker.start()

    def _run_all(self):
        self.queue = [k for k, *_ in X.EXTRACTORS
                      if not self.proj.get_status(k).get("extracted")]
        if not self.queue:
            self.log.appendPlainText("Everything is already done.")
            return
        self._next()

    def _next(self):
        if self.queue and not self.worker:
            self._run_one(self.queue.pop(0))

    def _on_done(self, key, ok, msg):
        self.worker = None
        self.log.appendPlainText(("✓ done: " + key) if ok else f"✗ FAILED {key}: {msg}")
        self._refresh_status()
        self._set_busy(False)
        if not ok:
            self.queue = []
        self._next()

    def closeEvent(self, e):
        if self.worker and self.worker.isRunning():
            e.ignore()
        else:
            super().closeEvent(e)
