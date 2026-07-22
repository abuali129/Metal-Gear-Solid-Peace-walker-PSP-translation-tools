"""
psp_build_panel.py — GUI over psp_build. Build SLOT.DAT/KEY, BRIEFING.DAT and STAGEDAT.PDT
from the project's prebuild/ + translations/ into build/. Each build runs in a background
QThread with a live log. PSP counterpart of pw_build_panel.py — no EBOOT/skip/4th-wall
(PSP grows dynamically).
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QPlainTextEdit, QProgressBar, QGroupBox, QCheckBox,
)
from PySide6.QtCore import QThread, Signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P
import psp_build as B

OK_COLOR = "#2e7d32"

# Hide the "Build BRIEFING.DAT" group in this panel. The widgets are still built and
# _build_brief() is untouched, so flipping this back to True restores the UI as-is.
# BRIEFING.DAT stays buildable from the CLI, which is unaffected:
#     python psp_build.py <project> briefing        (or `all`)
SHOW_BRIEFING_BUILD = False


class BuildWorker(QThread):
    line = Signal(str)
    done = Signal(str, bool, str)

    def __init__(self, key, fn):
        super().__init__()
        self.key, self.fn = key, fn

    def run(self):
        try:
            res = self.fn(self.line.emit)
            self.done.emit(self.key, True, str(res))
        except Exception as e:           # noqa: BLE001
            self.line.emit("ERROR: " + str(e))
            self.done.emit(self.key, False, str(e))


class BuildPanel(QDialog):
    def __init__(self, proj: "P.Project", parent=None):
        super().__init__(parent)
        self.proj = proj
        self.worker = None
        self.setWindowTitle("Build game files")
        self.resize(760, 580)

        lay = QVBoxLayout(self)
        intro = QLabel(
            "Repack the project's translations into installable files in <b>build/</b>. "
            "Originals are never modified.")
        intro.setWordWrap(True); lay.addWidget(intro)

        # ── SLOT ──
        sbox = QGroupBox("SLOT.DAT / SLOT.KEY  (from prebuild/slot)")
        sl = QVBoxLayout(sbox)
        r = QHBoxLayout()
        self.slot_dry = QCheckBox("Dry run (report fit only, don't write)")
        self.slot_status = QLabel()
        r.addWidget(self.slot_dry); r.addStretch(1); r.addWidget(self.slot_status)
        sl.addLayout(r)
        self.btn_slot = QPushButton("Build SLOT.DAT / KEY")
        self.btn_slot.clicked.connect(self._build_slot)
        sl.addWidget(self.btn_slot)
        lay.addWidget(sbox)

        # ── BRIEFING ── (hidden via SHOW_BRIEFING_BUILD; still constructed so
        # _refresh_status()/_set_busy() keep working and re-showing is one flag)
        bbox = QGroupBox("BRIEFING.DAT  (from translations/ briefing CSV)")
        bl = QVBoxLayout(bbox)
        r = QHBoxLayout()
        self.brief_reshape = QCheckBox("Apply Arabic Form-B reshape")
        self.brief_reshape.setChecked(True)
        self.brief_status = QLabel()
        r.addWidget(self.brief_reshape); r.addStretch(1); r.addWidget(self.brief_status)
        bl.addLayout(r)
        note = QLabel("Grow mode (unlimited text) — PSP walks BRIEFING dynamically, so growth is safe.")
        note.setStyleSheet("color:#777;"); note.setWordWrap(True); bl.addWidget(note)
        self.btn_brief = QPushButton("Build BRIEFING.DAT")
        self.btn_brief.clicked.connect(self._build_brief)
        bl.addWidget(self.btn_brief)
        lay.addWidget(bbox)
        bbox.setVisible(SHOW_BRIEFING_BUILD)

        # ── STAGEDAT ──
        tbox = QGroupBox("STAGEDAT.PDT  (from prebuild/stage)")
        tl = QVBoxLayout(tbox)
        rr = QHBoxLayout(); self.stage_status = QLabel(); rr.addStretch(1); rr.addWidget(self.stage_status)
        tl.addLayout(rr)
        self.btn_stage = QPushButton("Build STAGEDAT.PDT")
        self.btn_stage.clicked.connect(self._build_stage)
        tl.addWidget(self.btn_stage)
        lay.addWidget(tbox)

        self.bar = QProgressBar(); self.bar.setRange(0, 0); self.bar.hide()
        lay.addWidget(self.bar)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True)
        lay.addWidget(self.log, 1)
        self.close_btn = QPushButton("Close"); self.close_btn.clicked.connect(self.close)
        lay.addWidget(self.close_btn)
        self._refresh_status()

    def _refresh_status(self):
        for ch, lab in (("slot", self.slot_status), ("briefing", self.brief_status),
                        ("stagedat", self.stage_status)):
            built = bool(self.proj.get_status(ch).get("built"))
            lab.setText("✓ built" if built else "")
            lab.setStyleSheet(f"color:{OK_COLOR};")

    def _set_busy(self, busy):
        self.bar.setVisible(busy)
        for b in (self.btn_slot, self.btn_brief, self.btn_stage, self.close_btn):
            b.setEnabled(not busy)

    def _build_slot(self):
        dry = self.slot_dry.isChecked()
        self.log.appendPlainText("\n=== Build SLOT.DAT / KEY ===")
        self._run("slot", lambda log: B.build_slot(self.proj, dry_run=dry, log=log))

    def _build_brief(self):
        reshape = self.brief_reshape.isChecked()
        self.log.appendPlainText("\n=== Build BRIEFING.DAT ===")
        self._run("briefing", lambda log: B.build_briefing(
            self.proj, grow=True, no_reshape=not reshape, log=log))

    def _build_stage(self):
        self.log.appendPlainText("\n=== Build STAGEDAT.PDT ===")
        self._run("stagedat", lambda log: B.build_stagedat(self.proj, log=log))

    def _run(self, key, fn):
        if self.worker:
            return
        self._set_busy(True)
        self.worker = BuildWorker(key, fn)
        self.worker.line.connect(self.log.appendPlainText)
        self.worker.done.connect(self._on_done)
        self.worker.start()

    def _on_done(self, key, ok, msg):
        self.worker = None
        self.log.appendPlainText(("✓ done: " + key) if ok else f"✗ FAILED {key}: {msg}")
        self._refresh_status()
        self._set_busy(False)

    def closeEvent(self, e):
        if self.worker and self.worker.isRunning():
            e.ignore()
        else:
            super().closeEvent(e)
