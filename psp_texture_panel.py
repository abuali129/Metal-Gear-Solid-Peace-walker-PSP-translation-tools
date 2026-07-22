"""
psp_texture_panel.py — GUI for the PSP STAGEDAT texture workflow (opt-in).

  Unpack .qar  →  Decode .txp → PNG  →  (edit PNGs)  →  Encode PNG → prebuild/stage  →  Build STAGEDAT

Textures live in STAGEDAT's .qar archives, which extract leaves packed; this panel unpacks them,
batch-decodes .txp to indexed PNGs, and batch-encodes edited PNGs back into prebuild/stage so
'Build STAGEDAT' folds them in. Runs in a background thread with a live log.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QPlainTextEdit,
    QProgressBar, QGroupBox, QMessageBox,
)
from PySide6.QtCore import QThread, Signal, QUrl
from PySide6.QtGui import QDesktopServices

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P
import psp_texture as TX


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


class TexturePanel(QDialog):
    def __init__(self, proj: "P.Project", parent=None):
        super().__init__(parent)
        self.proj = proj
        self.worker = None
        self.setWindowTitle("Textures (STAGEDAT .qar / .txp)")
        self.resize(820, 600)

        self.pdt = proj.stagedat_extract_dir / "STAGEDAT_pdt"
        self.png_dir = proj.root / "textures" / "png"
        self.out_dir = proj.stage_prebuild_dir

        lay = QVBoxLayout(self)
        intro = QLabel(
            "Edit STAGEDAT textures. <b>1.</b> Unpack the .qar archives, <b>2.</b> Decode .txp → PNG, "
            "<b>3.</b> edit the PNGs (keep dimensions), <b>4.</b> Encode back to prebuild/stage, then "
            "<b>Build STAGEDAT</b>. Only palettized (16/256-colour) textures are supported; others "
            "are skipped.")
        intro.setWordWrap(True); lay.addWidget(intro)

        box = QGroupBox("Paths"); bl = QVBoxLayout(box)
        bl.addWidget(QLabel(f"STAGEDAT_pdt : {self.pdt}"))
        row = QHBoxLayout()
        row.addWidget(QLabel(f"PNG work dir : {self.png_dir}"))
        b = QPushButton("Open PNG folder"); b.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.png_dir))))
        row.addWidget(b); row.addStretch(1); bl.addLayout(row)
        bl.addWidget(QLabel(f"Output       : {self.out_dir}  (prebuild/stage)"))
        lay.addWidget(box)

        row = QHBoxLayout()
        self.btn_unpack = QPushButton("1 · Unpack .qar")
        self.btn_unpack.clicked.connect(self._unpack)
        self.btn_decode = QPushButton("2 · Decode .txp → PNG")
        self.btn_decode.clicked.connect(self._decode)
        self.btn_encode = QPushButton("4 · Encode PNG → prebuild/stage")
        self.btn_encode.clicked.connect(self._encode)
        for b in (self.btn_unpack, self.btn_decode, self.btn_encode):
            row.addWidget(b)
        row.addStretch(1); lay.addLayout(row)

        self.bar = QProgressBar(); self.bar.setRange(0, 0); self.bar.hide(); lay.addWidget(self.bar)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); lay.addWidget(self.log, 1)
        self.close_btn = QPushButton("Close"); self.close_btn.clicked.connect(self.close)
        lay.addWidget(self.close_btn)
        if not self.pdt.exists():
            self.log.appendPlainText(f"STAGEDAT not extracted — {self.pdt} missing. Extract STAGEDAT first.")

    def _busy(self, b):
        self.bar.setVisible(b)
        for x in (self.btn_unpack, self.btn_decode, self.btn_encode, self.close_btn):
            x.setEnabled(not b)

    def _run(self, fn):
        if self.worker:
            return
        self._busy(True)
        self.worker = _Worker(fn)
        self.worker.line.connect(self.log.appendPlainText)
        self.worker.done.connect(self._done)
        self.worker.start()

    def _done(self, ok, msg):
        self.worker = None
        self.log.appendPlainText("✓ done" if ok else "✗ " + msg)
        self._busy(False)

    def _unpack(self):
        pwt = P.AppPaths.peacewalkertools()
        if not pwt:
            QMessageBox.warning(self, "Missing", "PeaceWalkerTools.exe not found."); return
        self.log.appendPlainText("\n=== Unpack .qar ===")
        self._run(lambda log: TX.unpack_qars(str(self.pdt), str(pwt), log))

    def _decode(self):
        self.log.appendPlainText("\n=== Decode .txp → PNG ===")
        self._run(lambda log: TX.decode_tree(str(self.pdt), str(self.png_dir), log))

    def _encode(self):
        self.log.appendPlainText("\n=== Encode PNG → prebuild/stage ===")
        self._run(lambda log: TX.encode_tree(str(self.pdt), str(self.png_dir), str(self.out_dir), log))

    def closeEvent(self, e):
        if self.worker and self.worker.isRunning():
            e.ignore()
        else:
            super().closeEvent(e)
