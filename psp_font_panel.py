"""
psp_font_panel.py — GUI for building a PSP PGF font via the bundled ttf2pgf2 (ttf2pgf_ext.py).

  • Arabic  (auto — built in) — pick a base TTF (Latin) and an Arabic TTF; builds a .pgf with the
    324 base glyphs + U+0600–06FF and U+FE70–FEFF, including the Form-B aliasing + stacking harakat.
  • Other languages — pick a base TTF and your language's TTF, tick the characters you need, and
    build a .pgf that adds exactly those glyphs (no Arabic patching).

Use the same TTF in both fields if one font covers everything. Deploy the .pgf as the PSP system
font (PPSSPP flash0/font/ltn0.pgf) and into the ISO. The ttf2pgf2 tool ships inside the app.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton, QLineEdit,
    QPlainTextEdit, QProgressBar, QGroupBox, QFileDialog,
)
from PySide6.QtCore import QThread, Signal

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P
import psp_font as F
import pw_char_picker


def _wrap(text: str) -> QLabel:
    lab = QLabel(text); lab.setWordWrap(True)
    return lab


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


class FontPanel(QDialog):
    def __init__(self, proj: "P.Project", parent=None):
        super().__init__(parent)
        self.proj = proj
        self.worker = None
        self._picked = set()
        self.setWindowTitle("Build PSP font (PGF)")
        self.resize(780, 660)

        lay = QVBoxLayout(self)
        intro = QLabel(
            "Build a PSP <b>.pgf</b> font via the bundled <b>ttf2pgf2</b> — it adds glyphs on top of "
            "the 324 base Latin/Cyrillic glyphs. Use the same TTF in both fields if one font covers "
            "everything. Deploy the .pgf as your PSP system font (PPSSPP flash0/font/ltn0.pgf).")
        intro.setWordWrap(True); lay.addWidget(intro)

        # ── shared: base TTF + output + options ──
        shared = QGroupBox("Base + output"); sg = QGridLayout(shared)
        self.base = QLineEdit()
        self.out = QLineEdit(str(proj.build_dir / "ltn0.pgf"))
        self.face = QLineEdit("16"); self.shadow = QLineEdit("b3.0i1.2")
        for r, (lbl, edit, kind, filt) in enumerate([
            ("Base TTF (Latin/Cyrillic):", self.base, "open", "Fonts (*.ttf *.otf)"),
            ("Output .pgf:", self.out, "save", "PGF (*.pgf)"),
        ]):
            sg.addWidget(QLabel(lbl), r, 0)
            sg.addWidget(edit, r, 1)
            b = QPushButton("Browse…")
            b.clicked.connect(lambda _=False, e=edit, k=kind, ff=filt: self._browse(e, k, ff))
            sg.addWidget(b, r, 2)
        sg.addWidget(QLabel("Face (e.g. 24bi):"), 2, 0); sg.addWidget(self.face, 2, 1)
        sg.addWidget(QLabel("Shadow (e.g. b3.0i1.2, or n):"), 3, 0); sg.addWidget(self.shadow, 3, 1)
        lay.addWidget(shared)

        # ── Arabic (auto — built in) ──
        g1 = QGroupBox("Arabic  (auto — built in)"); v = QVBoxLayout(g1)
        v.addWidget(_wrap("Adds U+0600–06FF and U+FE70–FEFF with the Form-B aliasing + stacking "
                          "harakat (the punctuation/mark fix). Pick an Arabic TTF, then Build."))
        r = QHBoxLayout(); r.addWidget(QLabel("Arabic TTF:"))
        self.arab = QLineEdit(); r.addWidget(self.arab)
        ba = QPushButton("Browse…")
        ba.clicked.connect(lambda: self._browse(self.arab, "open", "Fonts (*.ttf *.otf)"))
        r.addWidget(ba)
        self.btn_arab = QPushButton("Build PGF (Arabic)"); self.btn_arab.clicked.connect(self._build_arabic)
        r.addWidget(self.btn_arab)
        v.addLayout(r)
        lay.addWidget(g1)

        # ── Other languages ──
        g2 = QGroupBox("Other languages"); v2 = QVBoxLayout(g2)
        v2.addWidget(_wrap("Adds exactly the characters you pick, straight from your TTF (no Arabic "
                           "patching). Pick your language's TTF, tick the characters you need, then Build."))
        rg = QHBoxLayout(); rg.addWidget(QLabel("Language TTF:"))
        self.gttf = QLineEdit(); rg.addWidget(self.gttf)
        bg = QPushButton("Browse…")
        bg.clicked.connect(lambda: self._browse(self.gttf, "open", "Fonts (*.ttf *.otf)"))
        rg.addWidget(bg)
        v2.addLayout(rg)
        ra = QHBoxLayout()
        self.btn_pick = QPushButton("Pick characters…"); self.btn_pick.clicked.connect(self._pick)
        self.picked_lbl = QLabel("0 picked")
        self.btn_other = QPushButton("Build PGF (Other)"); self.btn_other.clicked.connect(self._build_other)
        ra.addWidget(self.btn_pick); ra.addWidget(self.picked_lbl); ra.addStretch(1); ra.addWidget(self.btn_other)
        v2.addLayout(ra)
        lay.addWidget(g2)

        self.bar = QProgressBar(); self.bar.setRange(0, 0); self.bar.hide(); lay.addWidget(self.bar)
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); lay.addWidget(self.log, 1)
        self.close_btn = QPushButton("Close"); self.close_btn.clicked.connect(self.close)
        lay.addWidget(self.close_btn)

    # ── browse ──
    def _browse(self, edit, kind, filt):
        if kind == "save":
            p, _ = QFileDialog.getSaveFileName(self, "Output .pgf", edit.text(), filt)
        else:
            p, _ = QFileDialog.getOpenFileName(self, "Choose font", edit.text(), filt)
        if p:
            edit.setText(p)

    # ── run plumbing ──
    def _busy(self, b):
        self.bar.setVisible(b)
        for x in (self.btn_arab, self.btn_other, self.btn_pick, self.close_btn):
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
        self.log.appendPlainText("✓ PGF built" if ok else "✗ " + msg)
        self._busy(False)

    def _opts(self):
        return (self.face.text().strip() or None, self.shadow.text().strip() or None)

    # ── Arabic ──
    def _build_arabic(self):
        base, arab = self.base.text().strip(), self.arab.text().strip()
        if not base or not arab:
            self.log.appendPlainText("Pick both a base TTF and an Arabic TTF (same file is fine)."); return
        face, shadow = self._opts()
        self.log.appendPlainText("\n=== Build PGF (Arabic) ===")
        self._run(lambda log: F.build_pgf(base, arab, self.out.text().strip(),
                                          face=face, shadow=shadow, log=log))

    # ── Other languages ──
    def _pick(self):
        current = set(range(0x20, 0x7F))   # the 324 base glyphs already cover ASCII/Latin
        dlg = pw_char_picker.CharPicker(self, current=current)
        if dlg.exec() == QDialog.Accepted:
            self._picked = set(dlg.codepoints())
            self.picked_lbl.setText(f"{len(self._picked)} picked")

    def _build_other(self):
        base, gttf = self.base.text().strip(), self.gttf.text().strip()
        if not base or not gttf:
            self.log.appendPlainText("Pick both a base TTF and your language TTF (same file is fine)."); return
        if not self._picked:
            self.log.appendPlainText("Pick the characters you need first (Pick characters…)."); return
        face, shadow = self._opts()
        cps = sorted(self._picked)
        self.log.appendPlainText(f"\n=== Build PGF (Other, {len(cps)} character(s)) ===")
        self._run(lambda log: F.build_pgf(base, gttf, self.out.text().strip(),
                                          face=face, shadow=shadow, codepoints=cps, log=log))

    def closeEvent(self, e):
        if self.worker and self.worker.isRunning():
            e.ignore()
        else:
            super().closeEvent(e)
