"""
pw_char_picker.py — a visual Unicode picker. Browse by block or search by name/char/hex, tick the
characters you need (or tick a whole block at once), and get back the selected codepoints.
Characters already present in the game font are shown greyed so you don't waste donor slots.
"""
from __future__ import annotations

import unicodedata
from typing import Iterable, List, Optional

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QScrollArea, QWidget, QGridLayout, QCheckBox, QDialogButtonBox, QPushButton,
)
from PySide6.QtCore import Qt

# Curated blocks (name, start, end) — the scripts a translator is likely to need.
BLOCKS = [
    ("Basic Latin", 0x20, 0x7E),
    ("Latin-1 Supplement", 0xA0, 0xFF),
    ("Latin Extended-A", 0x100, 0x17F),
    ("Latin Extended-B", 0x180, 0x24F),
    ("Latin Extended Additional", 0x1E00, 0x1EFF),
    ("IPA Extensions", 0x250, 0x2AF),
    ("Greek and Coptic", 0x370, 0x3FF),
    ("Greek Extended", 0x1F00, 0x1FFF),
    ("Cyrillic", 0x400, 0x4FF),
    ("Cyrillic Supplement", 0x500, 0x52F),
    ("Hebrew", 0x590, 0x5FF),
    ("Arabic", 0x600, 0x6FF),
    ("Arabic Pres. Forms-A", 0xFB50, 0xFDFF),
    ("Arabic Pres. Forms-B", 0xFE70, 0xFEFF),
    ("Thai", 0xE00, 0xE7F),
    ("Devanagari", 0x900, 0x97F),
    ("General Punctuation", 0x2000, 0x206F),
    ("CJK Symbols & Punctuation", 0x3000, 0x303F),
    ("Hiragana", 0x3040, 0x309F),
    ("Katakana", 0x30A0, 0x30FF),
    ("Fullwidth & Halfwidth Forms", 0xFF00, 0xFFEF),
    ("CJK Unified (huge — search it)", 0x4E00, 0x9FFF),
]
CAP = 1200  # max cells rendered at once (search to narrow huge blocks)


class CharPicker(QDialog):
    def __init__(self, parent=None, current: Optional[Iterable[int]] = None):
        super().__init__(parent)
        self.setWindowTitle("Pick characters to register")
        self.resize(720, 600)
        self.selected = set()
        self.current = set(current or [])
        self._cache = {}            # (a,b) -> [assigned codepoints]
        self._syncing = False

        lay = QVBoxLayout(self)
        intro = QLabel("Tick the characters your translation needs — or tick a whole block's "
                       "checkbox to take all of it. Greyed “·in” = already in the font. Pick a "
                       "block or search by name / character / U+hex (Enter).")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        top = QHBoxLayout()
        top.addWidget(QLabel("Search:"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("e.g. cyrillic small a   /   é   /   0E01   (Enter)")
        self.search.returnPressed.connect(self._repopulate)
        sbtn = QPushButton("Go"); sbtn.clicked.connect(self._repopulate)
        top.addWidget(self.search); top.addWidget(sbtn)
        lay.addLayout(top)

        body = QHBoxLayout()
        self.blocks = QListWidget(); self.blocks.setMaximumWidth(250)
        for name, a, b in BLOCKS:
            it = QListWidgetItem(name)
            it.setData(Qt.UserRole, (a, b))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Unchecked)
            self.blocks.addItem(it)
        self.blocks.currentRowChanged.connect(self._on_block)
        self.blocks.itemChanged.connect(self._on_block_checked)   # connect AFTER populating
        body.addWidget(self.blocks)

        self.scroll = QScrollArea(); self.scroll.setWidgetResizable(True)
        self.grid_host = QWidget(); self.grid = QGridLayout(self.grid_host)
        self.scroll.setWidget(self.grid_host)
        body.addWidget(self.scroll, 1)
        lay.addLayout(body, 1)

        self.status = QLabel("Selected: 0"); lay.addWidget(self.status)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.blocks.setCurrentRow(0)

    # ---- data ----
    def _assigned(self, a, b):
        key = (a, b)
        if key not in self._cache:
            out = []
            for cp in range(a, b + 1):
                try:
                    unicodedata.name(chr(cp)); out.append(cp)
                except ValueError:
                    pass
            self._cache[key] = out
        return self._cache[key]

    def _search_hits(self, q):
        hits = []
        ql = q.lower().replace("u+", "")
        try:
            as_hex = int(ql, 16)
        except ValueError:
            as_hex = None
        for _name, a, b in BLOCKS:
            for cp in self._assigned(a, b):
                try:
                    nm = unicodedata.name(chr(cp))
                except ValueError:
                    continue
                if (q.lower() in nm.lower()) or (as_hex == cp) or (len(q) == 1 and ord(q) == cp):
                    hits.append(cp)
                    if len(hits) >= CAP:
                        return hits
        return hits

    # ---- block (char-list) checkbox ----
    def _on_block(self, _row):
        self.search.blockSignals(True); self.search.clear(); self.search.blockSignals(False)
        self._repopulate()

    def _on_block_checked(self, item):
        if self._syncing:
            return
        cps = self._assigned(*item.data(Qt.UserRole))
        if item.checkState() == Qt.Checked:
            self.selected.update(cps)
        else:
            self.selected.difference_update(cps)
        self._repopulate()

    def _sync_block_checkbox(self):
        it = self.blocks.currentItem()
        if not it:
            return
        cps = self._assigned(*it.data(Qt.UserRole))
        n = sum(1 for c in cps if c in self.selected)
        state = Qt.Unchecked if n == 0 else (Qt.Checked if n == len(cps) else Qt.PartiallyChecked)
        self._syncing = True
        it.setCheckState(state)
        self._syncing = False

    # ---- grid ----
    def _repopulate(self):
        while self.grid.count():
            w = self.grid.takeAt(0).widget()
            if w:
                w.deleteLater()
        q = self.search.text().strip()
        if q:
            cps = self._search_hits(q)
        else:
            it = self.blocks.currentItem()
            cps = self._assigned(*it.data(Qt.UserRole)) if it else []
        shown = cps[:CAP]
        cols = 6
        for i, cp in enumerate(shown):
            tag = " ·in" if cp in self.current else ""
            cb = QCheckBox(f"{chr(cp)}  {cp:04X}{tag}")
            cb.setChecked(cp in self.selected)
            if cp in self.current:
                cb.setEnabled(False)
            cb.toggled.connect(lambda on, c=cp: self._toggle(c, on))
            self.grid.addWidget(cb, i // cols, i % cols)
        more = f"  (capped at {CAP} — refine search)" if len(cps) > CAP else ""
        self._sync_block_checkbox()
        self._update(extra=f"{len(shown)} shown{more}")

    def _toggle(self, cp, on):
        if on:
            self.selected.add(cp)
        else:
            self.selected.discard(cp)
        self._sync_block_checkbox()
        self._update()

    def _update(self, extra=""):
        self.status.setText(f"Selected: {len(self.selected)}" + (f"   ·   {extra}" if extra else ""))

    def codepoints(self) -> List[int]:
        return sorted(self.selected)
