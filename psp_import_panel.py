"""
psp_import_panel.py — GUI over psp_import_ps3. Pick the folder holding your PS3 translation CSVs
and fill the PSP project's translation CSVs by matching English source text (slot also matches by
shared olang hash). Runs in a background thread with a live log. Requires the channels extracted.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QPlainTextEdit, QProgressBar, QGroupBox, QCheckBox, QFileDialog,
)
from PySide6.QtCore import QThread, Signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P
import psp_import_ps3 as M


class _Worker(QThread):
    line = Signal(str)
    done = Signal(bool, str)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.fn(self.line.emit)
            self.done.emit(True, "")
        except Exception as e:           # noqa: BLE001
            self.line.emit("ERROR: " + str(e))
            self.done.emit(False, str(e))


class ImportPanel(QDialog):
    def __init__(self, proj: "P.Project", parent=None):
        super().__init__(parent)
        self.proj = proj
        self.worker = None
        self.setWindowTitle("Import PS3 translations")
        self.resize(820, 580)
        lay = QVBoxLayout(self)
        intro = QLabel(
            "Reuse existing <b>PS3</b> translations. The layouts differ, but the English source "
            "text (and the shared olang hash for SLOT) maps them across. This fills the project's "
            "translation CSVs — review them in the studios, then Build.<br>"
            "<b>Extract the channels first</b> so we know which olangs/records exist.")
        intro.setWordWrap(True); lay.addWidget(intro)

        row = QHBoxLayout()
        row.addWidget(QLabel("PS3 folder:"))
        self.edt = QLineEdit()
        self.edt.setPlaceholderText("folder with briefing_studio_project.csv and slot/<page>/*.olang.csv")
        row.addWidget(self.edt, 1)
        b = QPushButton("Browse…"); b.clicked.connect(self._browse); row.addWidget(b)
        lay.addLayout(row)

        box = QGroupBox("What to import"); bl = QVBoxLayout(box)
        self.chk_slot = QCheckBox("SLOT  (menu/UI olang — match by olang hash + source)")
        self.chk_slot.setChecked(True)
        self.chk_brief = QCheckBox("BRIEFING  (match by source text)")
        self.chk_brief.setChecked(True)
        self.chk_hashonly = QCheckBox("SLOT: hash-exact only (skip global source fallback)")
        bl.addWidget(self.chk_slot); bl.addWidget(self.chk_brief); bl.addWidget(self.chk_hashonly)
        lay.addWidget(box)

        self.btn_run = QPushButton("Import → fill project CSVs")
        self.btn_run.clicked.connect(self._run)
        lay.addWidget(self.btn_run)

        self.bar = QProgressBar(); self.bar.setRange(0, 0); self.bar.hide(); lay.addWidget(self.bar)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); lay.addWidget(self.log, 1)
        self.close_btn = QPushButton("Close"); self.close_btn.clicked.connect(self.close)
        lay.addWidget(self.close_btn)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the PS3 translations folder")
        if d:
            self.edt.setText(d)

    def _busy(self, b):
        self.bar.setVisible(b)
        for x in (self.btn_run, self.close_btn):
            x.setEnabled(not b)

    def _run(self):
        ps3 = Path(self.edt.text().strip())
        if not ps3.exists():
            self.log.appendPlainText("Pick a valid PS3 folder first."); return
        do_slot = self.chk_slot.isChecked()
        do_brief = self.chk_brief.isChecked()
        hash_only = self.chk_hashonly.isChecked()
        if not (do_slot or do_brief):
            return

        def fn(log):
            if do_slot:
                log("\n=== Import SLOT ===")
                M.import_slot(self.proj, ps3, hash_only=hash_only, log=log)
            if do_brief:
                log("\n=== Import BRIEFING ===")
                M.import_briefing(self.proj, ps3, log=log)
            log("\nDone. Open the studios to review, then Build.")

        if self.worker:
            return
        self._busy(True)
        self.worker = _Worker(fn)
        self.worker.line.connect(self.log.appendPlainText)
        self.worker.done.connect(self._done)
        self.worker.start()

    def _done(self, ok, msg):
        self.worker = None
        self.log.appendPlainText("✓ import complete" if ok else "✗ " + msg)
        self._busy(False)

    def closeEvent(self, e):
        if self.worker and self.worker.isRunning():
            e.ignore()
        else:
            super().closeEvent(e)
