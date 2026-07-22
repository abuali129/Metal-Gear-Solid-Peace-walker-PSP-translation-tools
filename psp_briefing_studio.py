"""
psp_briefing_studio.py — MGS:PW **PSP** BRIEFING.DAT Translation Studio
======================================================================

PSP counterpart of briefing_studio.py (PS3). Record-centric (PSP records are
identified by index, not by an audio-filename map), and built on psp_briefing.py.

Stripped of PS3-only machinery (no VOICEBF audio playback, no ffmpeg). Unlimited
text works like PS3: naive growth breaks (the engine seeks each briefing to a
precomputed packed offset), so Export uses **psp_briefing_remap** — append windows
at BRIEFING.DAT EOF + a code-cave hook in the DECRYPTED EBOOT — producing both
BRIEFING.DAT and a patched EBOOT.BIN. Without a decrypted EBOOT it falls back to
safe in-place (oversize records stay English).

Features
--------
  * Per-record list (index, first-line preview, line count, status, audio flag)
  * Filter by status + free-text/index search
  * Subtitle table for the selected record: source line + editable translation,
    with live UTF-8 / Form-B byte counts (informational — grow mode has no cap)
  * Google Translate (deep-translator) EN→AR for empty lines of the shown record
  * Arabic Form-B reshape (arabic-reshaper + python-bidi via arabic_forms.py),
    applied on export (toggle) and on demand
  * Project CSV interop: rec_idx, str_idx, fn_hint, source_text, translation
    (identical schema to psp_briefing.py + translation_editor.py)
  * Export → BRIEFING.DAT + patched EBOOT.BIN via psp_briefing_remap (unlimited text)

Dependencies: PySide6 (required); deep-translator, arabic-reshaper, python-bidi
(optional — translate / Form-B degrade gracefully if missing).

Usage:  python psp_briefing_studio.py [BRIEFING.DAT]
"""

import sys
import csv
import re
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QTableWidget, QTableWidgetItem, QLabel, QLineEdit,
    QFileDialog, QSplitter, QHeaderView, QComboBox, QTreeWidget,
    QTreeWidgetItem, QCheckBox, QMessageBox, QToolBar, QProgressBar,
    QAbstractItemView, QMenu, QDialog, QGridLayout, QPlainTextEdit,
)
from PySide6.QtCore import Qt, QThread, Signal, QTimer
from PySide6.QtGui import QColor, QAction, QKeySequence, QFont

sys.path.insert(0, str(Path(__file__).parent))
import psp_briefing as B
from psp_studio_common import (MultilineDelegate, TransTable, TransEditor,
                               saved_translations_summary, ask_load_saved)

try:
    from deep_translator import GoogleTranslator
    HAS_TRANSLATOR = True
except ImportError:
    HAS_TRANSLATOR = False

try:
    import arabic_forms
    HAS_RESHAPER = True
except ImportError:
    HAS_RESHAPER = False


DEFAULT_USRDIR = Path(r"C:\Users\HP\Downloads\psp\MGSPW\PSP_GAME\USRDIR")
CSV_COLUMNS = ["rec_idx", "str_idx", "fn_hint", "source_text", "translation"]
STATUS_OPTIONS = ["all", "untranslated", "partial", "translated"]
KIND_OPTIONS = ["all", "bri", "cst", "mrd", "none"]
LANG_OPTIONS = ["all", "en", "fr", "de", "it", "es"]

import re as _re

# Kind from the audio filename (mirrors the PS3 studio's parse_filename categories).
_MRD = _re.compile(r"d\d+(?:_\d+)?_m\d+(?:_\d+)?_mrd")


def kind_of(fn: str) -> str:
    if not fn:
        return "none"
    if _MRD.match(fn):
        return "mrd"
    if fn.startswith("v_bri_"):
        return "bri"
    if fn.startswith("v_"):
        return "cst"
    return "none"


_LANG_ORDER = ["en", "fr", "de", "it", "es"]


def lang_from_rec_idx(ri: int, total: int) -> str:
    """Source language from the record's position — DERIVED FROM THE FILE STRUCTURE, not guessed.

    The MLG BRIEFING.DAT (2290 records) lays scenes out in language blocks (proven by the same
    audio scene repeating every 357 records, then every 101): five 357-record blocks
    EN/FR/DE/IT/ES (recs 0-1784), then five 101-record blocks EN/FR/DE/IT/ES (recs 1785-2289).
    There is no Japanese block in this build. Returns '' for an unrecognised layout (don't guess)."""
    if total == 2290:
        if ri < 1785:
            return _LANG_ORDER[ri // 357]
        return _LANG_ORDER[min((ri - 1785) // 101, 4)]
    return ""


# ── helpers ────────────────────────────────────────────────────────────────
def unique_strings(rec: "B.BriefRecord") -> List[Tuple[int, str]]:
    """[(str_idx, text)] collapsing duplicate-offset pairs (str[0]==str[1])."""
    seen = set()
    out = []
    for si, (off, raw) in enumerate(zip(rec.str_offsets, rec.strings)):
        if off in seen:
            continue
        seen.add(off)
        out.append((si, raw.decode("utf-8", errors="replace")))
    return out


def byte_len(text: str) -> int:
    return len(text.encode("utf-8")) if text else 0


def formb_byte_len(text: str) -> int:
    if not text or not text.strip():
        return 0
    if HAS_RESHAPER:
        try:
            return byte_len(arabic_forms.shape(text))
        except Exception:
            pass
    return byte_len(text)


def preview(text: str, n: int = 50) -> str:
    return text.replace("\n", " ").strip()[:n]


def _replace_count(s: str, find: str, repl: str, match_case: bool):
    """Plain (non-regex) find→replace. Returns (new_string, occurrences_replaced)."""
    if not find:
        return s, 0
    if match_case:
        k = s.count(find)
        return (s.replace(find, repl), k) if k else (s, 0)
    return re.subn(re.escape(find), lambda _m: repl, s, flags=re.IGNORECASE)   # literal repl


def _contains(hay: str, needle: str, match_case: bool) -> bool:
    return (needle in hay) if match_case else (needle.lower() in hay.lower())


# ── background translate worker ──────────────────────────────────────────────
class TranslateWorker(QThread):
    one_done = Signal(int, int, str)     # rec_idx, str_idx, translated
    progress = Signal(int, int)
    finished_all = Signal()
    error = Signal(str)

    def __init__(self, jobs: List[Tuple[int, int, str]]):
        super().__init__()
        self.jobs = jobs
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        if not HAS_TRANSLATOR:
            self.error.emit("deep-translator not installed (pip install deep-translator)")
            return
        try:
            tr = GoogleTranslator(source="auto", target="ar")
        except Exception as e:
            self.error.emit(f"Translator init failed: {e}")
            return
        for i, (ri, si, txt) in enumerate(self.jobs):
            if self._cancel:
                break
            try:
                self.one_done.emit(ri, si, tr.translate(txt) or "")
            except Exception:
                self.one_done.emit(ri, si, "")
            self.progress.emit(i + 1, len(self.jobs))
        self.finished_all.emit()


# ── Notepad++-style Find / Replace (plain text, no regex) ─────────────────────
class FindReplaceDialog(QDialog):
    """Find/Replace ACROSS records — Find Next steps through every record shown in the tree, opening
    the record and landing on the matching row (Source or Translation). Replace / Replace All act on
    the editable Translation; 'Replace All (all records)' applies across every entered translation."""

    def __init__(self, studio):
        super().__init__(studio)
        self.s = studio
        self.setWindowTitle("Find / Replace")
        self.setModal(False)
        g = QGridLayout(self)
        g.addWidget(QLabel("Find what:"), 0, 0)
        self.edt_find = QLineEdit(); g.addWidget(self.edt_find, 0, 1)
        g.addWidget(QLabel("Replace with:"), 1, 0)
        self.edt_repl = QLineEdit(); g.addWidget(self.edt_repl, 1, 1)
        opt = QHBoxLayout()
        self.chk_case = QCheckBox("Match case"); opt.addWidget(self.chk_case)
        self.chk_back = QCheckBox("Search up"); opt.addWidget(self.chk_back)
        self.chk_tr = QCheckBox("Translations only"); opt.addWidget(self.chk_tr)
        opt.addStretch(1)
        g.addLayout(opt, 2, 1)
        col = QVBoxLayout()
        for label, slot, default in [
            ("Find Next", self._find, True),
            ("Replace", self._replace, False),
            ("Replace All (this record)", self._replace_all_rec, False),
            ("Replace All (all records)", self._replace_all_project, False),
            ("Close", self.hide, False),
        ]:
            b = QPushButton(label); b.clicked.connect(slot)
            if default:
                b.setDefault(True)
            col.addWidget(b)
        col.addStretch(1)
        g.addLayout(col, 0, 2, 4, 1)
        self.lbl = QLabel(""); self.lbl.setStyleSheet("color:#1a7f1a;")
        g.addWidget(self.lbl, 3, 0, 1, 2)
        self.edt_find.returnPressed.connect(self._find)
        self.resize(600, 190)

    def open_for(self, prefill: str = ""):
        if prefill:
            self.edt_find.setText(prefill)
        self.show(); self.raise_(); self.activateWindow()
        self.edt_find.setFocus(); self.edt_find.selectAll()

    def _cols(self):
        return (self.s.C_TR,) if self.chk_tr.isChecked() else (self.s.C_SRC, self.s.C_TR)

    def _order(self):
        t = self.s.tree
        return [t.topLevelItem(i).data(0, Qt.UserRole) for i in range(t.topLevelItemCount())]

    def _find(self):
        find = self.edt_find.text()
        if not find:
            return
        s = self.s
        mc = self.chk_case.isChecked()
        back = self.chk_back.isChecked()
        cols = self._cols()
        want_src, want_tr = s.C_SRC in cols, s.C_TR in cols
        order = self._order()                       # records in the tree (respects the filter)
        if not order:
            self.lbl.setText("Open a BRIEFING.DAT first."); return
        nrec = len(order)
        fi = order.index(s.cur_rec) if s.cur_rec in order else 0
        open_here = s.cur_rec in order and s.table.rowCount() > 0
        cur_row = s.table.currentRow() if open_here else -1
        step = -1 if back else 1

        def hit(rec_idx, lines, r):
            si, src = lines[r]
            if want_src and _contains(src, find, mc):
                return True
            if want_tr and _contains(s.trans.get((rec_idx, si), ""), find, mc):
                return True
            return False

        for foff in range(nrec + 1):
            rec_idx = order[(fi + step * foff) % nrec]
            lines = s._lines(rec_idx)
            n = len(lines)
            if n == 0:
                continue
            if not back:
                lo = cur_row + 1 if foff == 0 else 0
                hi = cur_row + 1 if foff == nrec else n
                rng = range(max(lo, 0), max(hi, 0))
            else:
                hi = cur_row - 1 if foff == 0 else n - 1
                lo = cur_row - 1 if foff == nrec else -1
                rng = range(min(hi, n - 1), lo, -1)
            for r in rng:
                if hit(rec_idx, lines, r):
                    self._land(rec_idx, r); return
        self.lbl.setText(f"No matches for “{find}”.")

    def _land(self, rec_idx, r):
        s = self.s
        if s.cur_rec != rec_idx:
            item = s._row_items.get(rec_idx)
            if item is not None:
                s.tree.setCurrentItem(item); s.tree.scrollToItem(item)
            if s.cur_rec != rec_idx:                # fallback if selection didn't open it
                s._show_record(rec_idx)
        if 0 <= r < s.table.rowCount():
            s.table.setCurrentCell(r, s.C_TR)
            s.table.scrollToItem(s.table.item(r, s.C_TR))
        self.lbl.setText(f"record {rec_idx} · row {r}")

    def _replace(self):
        find, repl, mc = self.edt_find.text(), self.edt_repl.text(), self.chk_case.isChecked()
        if not find:
            return
        t = self.s.table; r = t.currentRow()
        if r >= 0:
            it = t.item(r, self.s.C_TR)
            if it is not None:
                new, k = _replace_count(it.text(), find, repl, mc)
                if k:
                    it.setText(new)   # -> _on_table_item_changed syncs trans/tree/Tr-B
        self._find()

    def _replace_all_rec(self):
        find, repl, mc = self.edt_find.text(), self.edt_repl.text(), self.chk_case.isChecked()
        if not find or self.s.cur_rec is None:
            self.lbl.setText("Open a record first."); return
        t = self.s.table; total = 0
        for r in range(t.rowCount()):
            it = t.item(r, self.s.C_TR)
            if it is None:
                continue
            new, k = _replace_count(it.text(), find, repl, mc)
            if k:
                it.setText(new); total += k
        self.lbl.setText(f"Replaced {total} occurrence(s) in this record.")

    def _replace_all_project(self):
        find, repl, mc = self.edt_find.text(), self.edt_repl.text(), self.chk_case.isChecked()
        if not find:
            return
        total = 0; touched = set()
        for key in list(self.s.trans.keys()):
            new, k = _replace_count(self.s.trans[key], find, repl, mc)
            if k:
                if new.strip():
                    self.s.trans[key] = new
                else:
                    self.s.trans.pop(key, None)
                total += k; touched.add(key[0])
        if total:
            self.s._set_dirty(True)
            if self.s.cur_rec is not None:
                self.s._show_record(self.s.cur_rec)
            self.s._populate_list()
        self.lbl.setText(f"Replaced {total} occurrence(s) across {len(touched)} record(s).")


# ── main window ──────────────────────────────────────────────────────────────
class PspBriefingStudio(QMainWindow):
    # subtitle table columns
    C_IDX, C_SRC, C_TR = range(3)

    def __init__(self, dat_path: Optional[str] = None):
        super().__init__()
        self.setWindowTitle("PSP Briefing Studio")
        self.resize(1320, 820)

        self.dat_path: Optional[Path] = None
        self.records: List[B.BriefRecord] = []
        self.trans: Dict[Tuple[int, int], str] = {}
        self.csv_path: Optional[Path] = None
        self.build_dir: Optional[Path] = None      # project's build/ — Export defaults here
        self.cur_rec: Optional[int] = None
        self._editor_row: Optional[int] = None        # table row currently loaded in the bottom panel
        self.dirty = False
        self.worker: Optional[TranslateWorker] = None
        self._lines_cache: Dict[int, List[Tuple[int, str]]] = {}   # rec_idx -> unique_strings (static;
                                                                   # decoding is not free, don't redo it)
        self._row_items: Dict[int, QTreeWidgetItem] = {}           # rec_idx -> tree item (O(1) refresh)
        self._fr_dialog: Optional["FindReplaceDialog"] = None

        self._build_ui()

        # resolve a starting BRIEFING.DAT
        start = dat_path
        if not start:
            for cand in (DEFAULT_USRDIR / "BRIEFING.DAT.ORIG", DEFAULT_USRDIR / "BRIEFING.DAT"):
                if cand.exists():
                    start = str(cand)
                    break
        if start and Path(start).exists():
            self._open_dat(Path(start))

    # ── UI ───────────────────────────────────────────────────────────────────
    def _build_ui(self):
        tb = QToolBar()
        tb.setMovable(False)
        self.addToolBar(tb)
        for label, slot, sc in [
            ("📂 Open BRIEFING.DAT", self.open_dat_dialog, None),
            ("📋 Load CSV", self.load_csv, None),
            ("💾 Save CSV", self.save_csv, "Ctrl+S"),
            ("📤 Export BRIEFING.DAT", self.export_briefing, None),
            ("🌐 Translate empty (this record)", self.translate_shown, None),
            ("🌍 Translate empty (all viewed)", self.translate_all_viewed, None),
        ]:
            act = QAction(label, self)
            act.triggered.connect(slot)
            if sc:
                act.setShortcut(QKeySequence(sc))
            tb.addAction(act)
        tb.addSeparator()
        act_fr = QAction("🔎 Find / Replace", self)
        act_fr.setShortcuts([QKeySequence("Ctrl+F"), QKeySequence("Ctrl+H")])
        act_fr.setToolTip("Notepad++-style Find/Replace that steps through records (and Replace-All "
                          "across all records). Separate from the top filter box.")
        act_fr.triggered.connect(self._open_find_replace)
        tb.addAction(act_fr)
        tb.addSeparator()
        self.chk_formb = QCheckBox("Apply Form-B on export")
        self.chk_formb.setChecked(True)
        self.chk_formb.setToolTip("Reshape Basic Arabic → Presentation Forms-B (the form the "
                                  "game font renders). Requires arabic-reshaper + python-bidi.")
        tb.addWidget(self.chk_formb)

        central = QWidget()
        self.setCentralWidget(central)
        cv = QVBoxLayout(central)
        cv.setContentsMargins(4, 4, 4, 4)

        # filter bar
        fb = QHBoxLayout()
        fb.addWidget(QLabel("Kind:"))
        self.cmb_kind = QComboBox(); self.cmb_kind.addItems(KIND_OPTIONS)
        self.cmb_kind.setToolTip("Filter by record type, from the audio filename:\n"
                                 "bri = briefing · cst = cutscene · mrd = mission radio · none = no audio")
        self.cmb_kind.currentTextChanged.connect(self._populate_list)
        fb.addWidget(self.cmb_kind)
        fb.addWidget(QLabel("Source lang:"))
        self.cmb_lang = QComboBox(); self.cmb_lang.addItems(LANG_OPTIONS)
        self.cmb_lang.setToolTip("Filter by detected source language (the briefing holds 6 language "
                                 "blocks). en/fr/de/it/es are best-effort; jp/ar are exact.")
        self.cmb_lang.currentTextChanged.connect(self._populate_list)
        fb.addWidget(self.cmb_lang)
        fb.addWidget(QLabel("Status:"))
        self.cmb_status = QComboBox()
        self.cmb_status.addItems(STATUS_OPTIONS)
        self.cmb_status.currentTextChanged.connect(self._populate_list)
        fb.addWidget(self.cmb_status)
        fb.addWidget(QLabel("Search:"))
        self.edt_search = QLineEdit()
        self.edt_search.setPlaceholderText("search source or translation text (or record index)…")
        self.edt_search.setToolTip("Filters the record list by source/translation text (or record "
                                   "index). For step-through Find/Replace across records, use Ctrl+F.")
        # debounce: rebuild the list ~250 ms after the last keystroke, not every character
        self._search_timer = QTimer(self); self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._populate_list)
        self.edt_search.textChanged.connect(lambda _=None: self._search_timer.start())
        fb.addWidget(self.edt_search, 1)
        cv.addLayout(fb)

        outer = QSplitter(Qt.Vertical)
        cv.addWidget(outer, 1)
        top = QSplitter(Qt.Horizontal)

        # left: record tree
        self.tree = QTreeWidget()
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels(["Rec", "Kind", "Lang", "Preview", "Lines", "Status"])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        th = self.tree.header()                     # size columns once (not per repopulate)
        for c in (0, 1, 2, 4, 5):
            th.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        th.setSectionResizeMode(3, QHeaderView.Stretch)   # Preview
        self.tree.itemSelectionChanged.connect(self._on_tree_select)
        top.addWidget(self.tree)

        # right: subtitle table
        self.table = TransTable()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["#", "Source Text", "Translation"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(self.C_IDX, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(self.C_SRC, QHeaderView.Stretch)
        hh.setSectionResizeMode(self.C_TR, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setWordWrap(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.SelectedClicked
                                   | QAbstractItemView.EditKeyPressed)
        # Shift+Enter → line break inside a translation cell (see MultilineDelegate)
        self.table.setItemDelegateForColumn(self.C_TR, MultilineDelegate(self.table))
        self.table.itemChanged.connect(self._on_table_item_changed)
        self.table.currentCellChanged.connect(self._on_current_cell)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.copy_requested.connect(self._copy_translations)
        self.table.paste_requested.connect(self._paste_translations)
        top.addWidget(self.table)
        top.setSizes([480, 840])
        outer.addWidget(top)

        # ── bottom edit panel: large read-only source + big RTL translation box ──
        bottom = QWidget()
        bl = QVBoxLayout(bottom); bl.setContentsMargins(2, 6, 2, 2); bl.setSpacing(3)
        self.lbl_src = QLabel("Source Text (read-only)")
        self.src_view = QPlainTextEdit(); self.src_view.setReadOnly(True)
        sf = QFont(); sf.setPointSize(12); self.src_view.setFont(sf)
        self.src_view.setMaximumHeight(120)
        bl.addWidget(self.lbl_src); bl.addWidget(self.src_view)
        self.lbl_tr = QLabel(); self.lbl_tr.setTextFormat(Qt.RichText)
        self.tr_edit = TransEditor()
        self.tr_edit.setLayoutDirection(Qt.RightToLeft)
        tf = QFont(); tf.setPointSize(15); self.tr_edit.setFont(tf)
        self.tr_edit.setPlaceholderText("اكتب الترجمة هنا…")
        self.tr_edit.navigate.connect(self._navigate_editor)
        self.tr_edit.textChanged.connect(self._on_editor_text_changed)
        bl.addWidget(self.lbl_tr); bl.addWidget(self.tr_edit, 1)
        outer.addWidget(bottom)
        outer.setSizes([520, 260])
        self.tr_edit.setEnabled(False)
        self._update_editor_labels()

        # status bar
        self.status_label = QLabel("Open a BRIEFING.DAT to begin.")
        self.dirty_label = QLabel("")
        self.dirty_label.setStyleSheet("color:#c00; font-weight:bold;")
        self.prog = QProgressBar()
        self.prog.setMaximumWidth(220)
        self.prog.hide()
        sb = self.statusBar()
        sb.addWidget(self.status_label, 1)
        sb.addPermanentWidget(self.prog)
        sb.addPermanentWidget(self.dirty_label)

    # ── data loading ─────────────────────────────────────────────────────────
    def _open_dat(self, path: Path):
        try:
            data = path.read_bytes()
            self.records = B.parse_file(data)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not parse BRIEFING.DAT:\n{e}")
            return
        self.dat_path = path
        self.trans.clear()
        self._lines_cache.clear()
        self.cur_rec = None
        # precompute kind + source language per record (language from the file's block layout)
        self._kind = {}
        self._lang = {}
        n = len(self.records)
        for rec in self.records:
            self._kind[rec.rec_idx] = kind_of(rec.fn_hint)
            self._lang[rec.rec_idx] = lang_from_rec_idx(rec.rec_idx, n)
        # Only offer the language filter when we recognise the block layout (no guessing).
        known_layout = any(self._lang.values())
        self.cmb_lang.setEnabled(known_layout)
        if not known_layout:
            self.cmb_lang.setCurrentText("all")
        self.cmb_lang.setToolTip("Source language by record block (from the file layout)."
                                 if known_layout else "Language layout not recognised for this file.")
        self._set_dirty(False)
        self._populate_list()
        self.table.setRowCount(0)
        self.setWindowTitle(f"PSP Briefing Studio — {path.name}")
        self.status_label.setText(
            f"Loaded {len(self.records)} records from {path}")

    def open_dat_dialog(self):
        start = str(self.dat_path.parent) if self.dat_path else str(DEFAULT_USRDIR)
        p, _ = QFileDialog.getOpenFileName(self, "Open BRIEFING.DAT", start,
                                           "BRIEFING (*.DAT *.ORIG *.*)")
        if p:
            self._open_dat(Path(p))

    # ── list population ──────────────────────────────────────────────────────
    def _lines(self, rec_idx: int) -> List[Tuple[int, str]]:
        """Cached unique_strings for a record (source lines never change once the DAT is loaded)."""
        v = self._lines_cache.get(rec_idx)
        if v is None:
            v = unique_strings(self.records[rec_idx])
            self._lines_cache[rec_idx] = v
        return v

    def _populate_list(self):
        self.tree.blockSignals(True)
        self.tree.setUpdatesEnabled(False)          # rebuild off-screen, one repaint at the end
        self.tree.clear()
        self._row_items.clear()
        status_flt = self.cmb_status.currentText()
        kind_flt = self.cmb_kind.currentText()
        lang_flt = self.cmb_lang.currentText()
        search = self.edt_search.text().lower().strip()
        # Translations change live, so build a per-record blob of them on demand for search.
        tr_index: Dict[int, str] = {}
        if search:
            for (ri, _si), val in self.trans.items():
                if val:
                    tr_index[ri] = tr_index.get(ri, "") + " " + val.lower()
        shown = translated = 0
        for rec in self.records:
            ri = rec.rec_idx
            kind = self._kind.get(ri, "none")
            lang = self._lang.get(ri, "?")
            lines = self._lines(ri)
            n = len(lines)
            done = sum(1 for si, _ in lines if self.trans.get((ri, si), "").strip())
            status = "translated" if (n == 0 or done == n) else ("untranslated" if done == 0 else "partial")
            if status == "translated":
                translated += 1
            if kind_flt != "all" and kind != kind_flt:
                continue
            if lang_flt != "all" and lang != lang_flt:
                continue
            if status_flt != "all" and status != status_flt:
                continue
            if search:
                # match the record index (digit navigation), any source line, or any translation
                rec_id_match = (search == str(ri) or (search.isdigit() and str(ri).startswith(search)))
                hay = " ".join(t for _si, t in lines).lower()
                if not (rec_id_match or search in hay or search in tr_index.get(ri, "")):
                    continue
            first = lines[0][1] if lines else ""
            item = QTreeWidgetItem([str(ri), kind, lang, preview(first), f"{done}/{n}", status])
            item.setData(0, Qt.UserRole, ri)
            if status == "translated":
                item.setForeground(5, QColor("#1a7f1a"))
            elif status == "partial":
                item.setForeground(5, QColor("#aa6600"))
            self.tree.addTopLevelItem(item)
            self._row_items[ri] = item
            shown += 1
        self.tree.setUpdatesEnabled(True)
        self.tree.blockSignals(False)
        total = len(self.records)
        self.status_label.setText(
            f"{shown}/{total} records shown · {translated} fully translated")

    # ── Find / Replace dialog ─────────────────────────────────────────────────
    def _open_find_replace(self):
        if self._fr_dialog is None:
            self._fr_dialog = FindReplaceDialog(self)
        prefill = ""
        it = self.table.currentItem()
        if it is not None and it.column() in (self.C_SRC, self.C_TR):
            txt = it.text().strip()
            if 0 < len(txt) <= 40:
                prefill = txt
        self._fr_dialog.open_for(prefill)

    # ── record detail ────────────────────────────────────────────────────────
    def _on_tree_select(self):
        items = self.tree.selectedItems()
        if not items:
            return
        ri = items[0].data(0, Qt.UserRole)
        self._show_record(ri)

    def _show_record(self, rec_idx: int):
        self._commit_editor()          # flush any pending edit to the record we're leaving
        self._editor_row = None
        self.cur_rec = rec_idx
        lines = self._lines(rec_idx)
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)         # one repaint at the end, not per cell
        self.table.setRowCount(len(lines))
        for row, (si, src) in enumerate(lines):
            tr = self.trans.get((rec_idx, si), "")
            self._set_cell(row, self.C_IDX, str(si), editable=False)
            self._set_cell(row, self.C_SRC, src, editable=False)
            tr_item = QTableWidgetItem(tr)
            tr_item.setData(Qt.UserRole, si)
            self.table.setItem(row, self.C_TR, tr_item)
        if len(lines) <= 400:                       # measuring every row is slow on big records
            self.table.resizeRowsToContents()
        self.table.setUpdatesEnabled(True)
        self.table.blockSignals(False)
        # load the first line into the bottom edit panel (or clear it if the record is empty)
        if self.table.rowCount() > 0:
            self.table.setCurrentCell(0, self.C_TR)   # -> _on_current_cell -> _load_editor
        else:
            self._load_editor(-1)

    def _set_cell(self, row, col, text, editable=True):
        it = QTableWidgetItem(text)
        if not editable:
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, col, it)

    def _on_table_item_changed(self, item: QTableWidgetItem):
        if item.column() != self.C_TR or self.cur_rec is None:
            return
        si = item.data(Qt.UserRole)
        if si is None:
            return
        text = item.text()
        if text.strip():
            self.trans[(self.cur_rec, si)] = text
        else:
            self.trans.pop((self.cur_rec, si), None)
        # keep the bottom edit box in sync when the change came from elsewhere
        # (cell delegate, translate worker, paste, copy-original …) — not from the box itself
        if item.row() == self._editor_row:
            if self.tr_edit.toPlainText() != text:
                self.tr_edit.blockSignals(True)
                self.tr_edit.setPlainText(text)
                self.tr_edit.blockSignals(False)
            self._update_editor_labels()
        self._set_dirty(True)
        # refresh just this record's tree row status without full repopulate
        self._refresh_tree_row(self.cur_rec)

    def _refresh_tree_row(self, rec_idx: int):
        it = self._row_items.get(rec_idx)
        if it is None:
            return
        lines = self._lines(rec_idx)
        n = len(lines)
        done = sum(1 for si, _ in lines if self.trans.get((rec_idx, si), "").strip())
        status = "translated" if (n == 0 or done == n) else ("untranslated" if done == 0 else "partial")
        it.setText(4, f"{done}/{n}")                  # Lines column
        it.setText(5, status)                         # Status column
        it.setForeground(5, QColor("#1a7f1a") if status == "translated"
                         else QColor("#aa6600") if status == "partial"
                         else QColor("#888888"))

    # ── bottom edit panel (large source + RTL translation box) ────────────────
    def _on_current_cell(self, cur_row, _cur_col, _prev_row, _prev_col):
        """Table selection moved → load that row into the bottom edit panel."""
        self._load_editor(cur_row)

    def _load_editor(self, row: int):
        """Commit whatever is in the box, then show `row`'s source + translation.
        row < 0 (or no record open) clears and disables the box."""
        self._commit_editor()
        if self.cur_rec is None or row is None or row < 0 or row >= self.table.rowCount():
            self._editor_row = None
            self.src_view.setPlainText("")
            self.tr_edit.blockSignals(True); self.tr_edit.setPlainText(""); self.tr_edit.blockSignals(False)
            self.tr_edit.setEnabled(False)
            self._update_editor_labels()
            return
        self._editor_row = row
        src_it = self.table.item(row, self.C_SRC)
        tr_it = self.table.item(row, self.C_TR)
        self.src_view.setPlainText(src_it.text() if src_it else "")
        self.tr_edit.setEnabled(True)
        self.tr_edit.blockSignals(True)
        self.tr_edit.setPlainText(tr_it.text() if tr_it else "")
        self.tr_edit.blockSignals(False)
        self._update_editor_labels()

    def _commit_editor(self):
        """Write the box's current text back onto its table cell (which syncs trans/tree)."""
        row = self._editor_row
        if row is None or self.cur_rec is None or row >= self.table.rowCount():
            return
        it = self.table.item(row, self.C_TR)
        new = self.tr_edit.toPlainText()
        if it is not None and it.text() != new:
            it.setText(new)                       # -> _on_table_item_changed
        self._update_editor_labels()

    def _on_editor_text_changed(self):
        """Live-commit each keystroke in the box to the loaded row (keeps counts/tree current)."""
        row = self._editor_row
        if row is None or self.cur_rec is None or row >= self.table.rowCount():
            return
        it = self.table.item(row, self.C_TR)
        new = self.tr_edit.toPlainText()
        if it is not None and it.text() != new:
            it.setText(new)                       # -> _on_table_item_changed
        self._update_editor_labels()

    def _navigate_editor(self, delta: int):
        """Ctrl+↑/↓ in the box → move to the previous / next row (commit happens on selection change)."""
        if self.cur_rec is None or self.table.rowCount() == 0:
            return
        r = self.table.currentRow()
        if r < 0:
            r = 0
        nr = max(0, min(self.table.rowCount() - 1, r + delta))
        if nr != r:
            self.table.setCurrentCell(nr, self.C_TR)   # -> _on_current_cell -> _load_editor
            self.table.scrollToItem(self.table.item(nr, self.C_TR))
        self.tr_edit.setFocus()

    def _update_editor_labels(self):
        hint = "Ctrl+↑/↓ navigate · Ctrl+C copy · Ctrl+V paste"
        src_b = byte_len(self.src_view.toPlainText())
        tr_b = formb_byte_len(self.tr_edit.toPlainText())
        self.lbl_src.setText(f"Source Text (read-only)   ·   {src_b} B")
        self.lbl_tr.setText(
            f'<b>Translation (Arabic — RTL)</b>  ·  {tr_b} B'
            f'  <span style="color:#888">{hint}</span>')

    # ── multi-row selection / table context menu ──────────────────────────────
    def _selected_t_rows(self) -> List[int]:
        return sorted(set(i.row() for i in self.table.selectedItems()))

    def _show_context_menu(self, pos):
        rows = self._selected_t_rows()
        if not rows or self.cur_rec is None:
            return
        n = len(rows)
        m = QMenu(self)
        m.addAction(f"🌐  Translate {n} selected row(s)", self._translate_selected)
        m.addAction(f"⬇  Copy original → translation  ({n} rows)", self._copy_original_selected)
        m.addSeparator()
        m.addAction(f"📄  Copy translation(s)  ({n})", self._copy_translations)
        m.addAction("📋  Paste translation(s)", self._paste_translations)
        m.exec(self.table.viewport().mapToGlobal(pos))

    def _translate_selected(self):
        if not HAS_TRANSLATOR:
            QMessageBox.warning(self, "Missing", "pip install deep-translator")
            return
        if self.cur_rec is None:
            return
        jobs = []
        for r in self._selected_t_rows():
            tr_it = self.table.item(r, self.C_TR)
            src_it = self.table.item(r, self.C_SRC)
            if tr_it is None or src_it is None:
                continue
            si = tr_it.data(Qt.UserRole)
            src = src_it.text()
            if si is not None and src.strip():
                jobs.append((self.cur_rec, si, src))
        if jobs:
            self._start_worker(jobs)

    def _copy_original_selected(self):
        """Fill each selected row's translation with its own source text."""
        n = 0
        for r in self._selected_t_rows():
            src_it = self.table.item(r, self.C_SRC)
            tr_it = self.table.item(r, self.C_TR)
            if src_it is not None and tr_it is not None:
                tr_it.setText(src_it.text())        # triggers _on_table_item_changed
                n += 1
        self.status_label.setText(f"Copied original → translation for {n} row(s).")

    def _copy_translations(self):
        rows = self._selected_t_rows()
        if not rows:
            return
        lines = [(self.table.item(r, self.C_TR).text() if self.table.item(r, self.C_TR) else "")
                 for r in rows]
        QApplication.clipboard().setText("\n".join(lines))
        self.status_label.setText(f"Copied {len(lines)} translation(s) to clipboard.")

    def _paste_translations(self):
        rows = self._selected_t_rows()
        start = rows[0] if rows else self.table.currentRow()
        if start < 0:
            return
        lines = QApplication.clipboard().text().split("\n")
        n = 0
        for off, line in enumerate(lines):
            r = start + off
            if r >= self.table.rowCount():
                break
            it = self.table.item(r, self.C_TR)
            if it is not None:
                it.setText(line)                    # triggers _on_table_item_changed
                n += 1
        self.status_label.setText(f"Pasted {n} translation(s).")

    # ── translation ──────────────────────────────────────────────────────────
    def translate_shown(self):
        if self.cur_rec is None:
            return
        if not HAS_TRANSLATOR:
            QMessageBox.warning(self, "Missing", "pip install deep-translator")
            return
        jobs = [(self.cur_rec, si, src) for si, src in self._lines(self.cur_rec)
                if src.strip() and not self.trans.get((self.cur_rec, si), "").strip()]
        if not jobs:
            self.status_label.setText("Nothing empty to translate in this record.")
            return
        self._start_worker(jobs)

    def translate_all_viewed(self):
        """Translate every empty string across the records currently shown in the tree
        (i.e. respecting the active Kind / Lang / Status / Search filters)."""
        if not HAS_TRANSLATOR:
            QMessageBox.warning(self, "Missing", "pip install deep-translator")
            return
        rec_ids = [self.tree.topLevelItem(i).data(0, Qt.UserRole)
                   for i in range(self.tree.topLevelItemCount())]
        jobs = []
        for ri in rec_ids:
            for si, src in self._lines(ri):
                if src.strip() and not self.trans.get((ri, si), "").strip():
                    jobs.append((ri, si, src))
        if not jobs:
            self.status_label.setText("No empty strings in the current view.")
            return
        r = QMessageBox.question(
            self, "Translate all viewed",
            f"Translate {len(jobs):,} empty string(s) across {len(rec_ids):,} shown record(s)?\n\n"
            f"This calls Google Translate once per string and may take a while. "
            f"Form-B reshape is applied on export, not here.")
        if r != QMessageBox.Yes:
            return
        self._start_worker(jobs)

    def _start_worker(self, jobs):
        if self.worker and self.worker.isRunning():
            self.status_label.setText("A translation is already running…")
            return
        self.worker = TranslateWorker(jobs)
        self.worker.one_done.connect(self._on_translated)
        self.worker.progress.connect(self._on_progress)
        self.worker.error.connect(lambda m: self.status_label.setText(f"⚠ {m}"))
        self.worker.finished_all.connect(self._on_worker_done)
        self.prog.setMaximum(len(jobs))
        self.prog.setValue(0)
        self.prog.show()
        self.worker.start()

    def _on_translated(self, ri, si, text):
        if text:
            self.trans[(ri, si)] = text
            self._set_dirty(True)
            if ri == self.cur_rec:
                self._show_record(ri)
            self._refresh_tree_row(ri)

    def _on_progress(self, done, total):
        self.prog.setValue(done)
        self.status_label.setText(f"Translating… {done}/{total}")

    def _on_worker_done(self):
        self.prog.hide()
        self.worker = None
        self.status_label.setText("Translation complete.")

    # ── CSV save / load ──────────────────────────────────────────────────────
    def _write_csv(self, path: Path):
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            w.writerow(CSV_COLUMNS)
            for rec in self.records:
                for si, raw in enumerate(rec.strings):
                    src = raw.decode("utf-8", errors="replace")
                    tr = self.trans.get((rec.rec_idx, si), "")
                    w.writerow([rec.rec_idx, si, rec.fn_hint, src, tr])

    def save_csv(self):
        if not self.records:
            return
        if not self.csv_path:
            start = str(self.dat_path.with_suffix(".csv")) if self.dat_path else ""
            p, _ = QFileDialog.getSaveFileName(self, "Save project CSV", start, "CSV (*.csv)")
            if not p:
                return
            self.csv_path = Path(p)
        self._write_csv(self.csv_path)
        self._set_dirty(False)
        self.status_label.setText(f"Saved → {self.csv_path}")

    def load_csv_path(self, p: Path) -> int:
        """Load translations from CSV `p` and refresh the UI; returns how many were loaded.
        Split out of load_csv() so the startup prompt can reuse it (see main())."""
        loaded = 0
        with open(p, "r", newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                try:
                    ri = int(row["rec_idx"]); si = int(row["str_idx"])
                except (KeyError, ValueError):
                    continue
                val = (row.get("translation") or "").strip()
                if val:
                    self.trans[(ri, si)] = val
                    loaded += 1
        self.csv_path = Path(p)
        self._set_dirty(False)
        self._populate_list()
        if self.cur_rec is not None:
            self._show_record(self.cur_rec)
        self.status_label.setText(f"Loaded {loaded} translations from {Path(p).name}")
        return loaded

    def load_csv(self):
        start = str(self.dat_path.parent) if self.dat_path else ""
        p, _ = QFileDialog.getOpenFileName(self, "Load project CSV", start, "CSV (*.csv)")
        if not p:
            return
        self.load_csv_path(Path(p))

    # ── export ───────────────────────────────────────────────────────────────
    def export_briefing(self):
        if not self.dat_path or not self.records:
            return
        if not self.trans:
            QMessageBox.information(self, "Nothing to export", "No translations entered yet.")
            return
        # Default into the project's build/ (where Install and the ISO step look for it);
        # fall back to beside the source DAT when running standalone (no --project).
        if self.build_dir is not None:
            try:
                self.build_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            start = str(self.build_dir / "BRIEFING.DAT")
        else:
            start = str(self.dat_path.with_name("BRIEFING.DAT.out"))
        out, _ = QFileDialog.getSaveFileName(self, "Export BRIEFING.DAT", start, "BRIEFING (*.DAT *.*)")
        if not out:
            return
        # Write a temp CSV in psp_briefing schema.
        tmp = Path(tempfile.gettempdir()) / "_psp_brief_export.csv"
        self._write_csv(tmp)
        reshape = self.chk_formb.isChecked()

        eboot = self._find_eboot()
        if eboot:
            import psp_briefing_remap as R
            out_eboot = str(Path(out).with_name("EBOOT.pre_slot.BIN"))
            try:
                stats = R.build(str(self.dat_path), str(tmp), str(eboot),
                                out, out_eboot, reshape=reshape, verbose=False)
            except Exception as e:
                QMessageBox.critical(self, "Export failed", str(e))
                return
            skip_line = ""
            if stats.get('menu_skipped'):
                skip_line = (f"\n{stats['menu_skipped']} menu record(s) skipped — their sector-group's "
                             f"combined growth exceeds the fixed 16 KB read size.")
            QMessageBox.information(
                self, "Exported (unlimited text)",
                f"Wrote:\n  {out}\n  {out_eboot}\n\n"
                f"Radio (in-mission): {stats['records']} records remapped.\n"
                f"Menu (database): {stats['menu_records']} records remapped.{skip_line}\n"
                f"BRIEFING.DAT grew by {stats['dat_growth']:,} B.\n\n"
                f"To test BRIEFING.DAT now, rename (EBOOT.pre_slot.BIN) to (EBOOT.BIN)\n"
                f"then deploy BOTH via UMDGen: USRDIR/BRIEFING.DAT + SYSDIR/EBOOT.BIN.\n\n"
                f"Or move-on to Build SLOT.DAY / KEY that would use (EBOOT.pre_slot.BIN) to\n"
                f"patch it to EBOOT.BIN.")
            self.status_label.setText(f"Exported → {out} (+ {out_eboot}")
            return

        # No decrypted EBOOT → safe in-place (limited: oversize records stay English).
        try:
            B.import_csv(str(self.dat_path), str(tmp), out, reshape_arabic=reshape, grow=False)
        except Exception as e:
            QMessageBox.critical(self, "Export failed", str(e))
            return
        QMessageBox.warning(
            self, "Exported (in-place — limited)",
            f"Wrote {out}\n\nNo decrypted EBOOT provided, so records whose Arabic exceeds the "
            f"stock slot stay English. For unlimited text, drop the decrypted EBOOT into the "
            f"project (extracted/eboot/EBOOT.BIN) — PPSSPP dumps it to "
            f"memstick/PSP/SYSTEM/DUMP/ULUS10509_EBOOT.BIN — and export again.")
        self.status_label.setText(f"Exported → {out} (in-place)")

    def _find_eboot(self):
        """Locate the DECRYPTED stock EBOOT for the unlimited-text patch:
        the project's extracted/eboot/EBOOT.BIN, else ask (Cancel = in-place)."""
        if self.dat_path:
            # extracted/briefing/BRIEFING.DAT  ->  extracted/eboot/EBOOT.BIN
            cand = self.dat_path.parent.parent / "eboot" / "EBOOT.BIN"
            if cand.exists():
                return cand
        p, _ = QFileDialog.getOpenFileName(
            self, "Select DECRYPTED EBOOT.BIN (ULUS10509) — Cancel for in-place",
            str(self.dat_path.parent if self.dat_path else ""), "EBOOT (*.BIN *.*)")
        return Path(p) if p else None

    # ── dirty / close ────────────────────────────────────────────────────────
    def _set_dirty(self, on: bool):
        self.dirty = on
        self.dirty_label.setText("● unsaved" if on else "")

    def closeEvent(self, ev):
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait(1500)
        if self.dirty:
            r = QMessageBox.question(
                self, "Unsaved changes", "Save the project CSV before closing?",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Save:
                self.save_csv(); ev.accept()
            elif r == QMessageBox.Discard:
                ev.accept()
            else:
                ev.ignore()
        else:
            ev.accept()


def _resolve_from_project():
    """If launched with --project (or an active project), return
    (dat_path, csv_path, build_dir) for it."""
    try:
        import psp_project as PP
        proj, _ = PP.project_from_argv()
        if proj is None:
            return None, None, None
        dat = proj.briefing_dat if proj.briefing_dat.exists() else proj.game.briefing_dat
        return str(dat), proj.briefing_csv, proj.build_dir
    except Exception:
        return None, None, None


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # A bare path arg still works; --project resolves the project's briefing + CSV.
    dat = sys.argv[1] if (len(sys.argv) > 1 and not sys.argv[1].startswith("-")) else None
    proj_csv = proj_build = None
    if dat is None:
        dat, proj_csv, proj_build = _resolve_from_project()
    win = PspBriefingStudio(dat)
    win.build_dir = proj_build           # Export BRIEFING.DAT defaults to the project's build/
    if proj_csv is not None:
        win.csv_path = proj_csv          # Save default to the project's translations/
        # ...and offer to load what was saved there last time, instead of opening empty.
        summary = saved_translations_summary(proj_csv)
        if summary and ask_load_saved(None, proj_csv, summary):
            try:
                win.load_csv_path(proj_csv)
            except Exception as e:
                QMessageBox.warning(None, "Could not load translations",
                                    f"{proj_csv}\n\n{e}")
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
