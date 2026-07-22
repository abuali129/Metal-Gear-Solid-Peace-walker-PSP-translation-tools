"""
psp_slot_translation_studio.py — translate the olang sub-files inside SLOT.DAT or STAGEDAT.PDT.

PSP translation studio (record/file-centric). Two modes, chosen by --mode:

  --mode slot  : olangs under <project>/extracted/slot/<page>/<file>.olang
                 → export modified copies to  prebuild/slot/<page>/<file>.olang
                 (psp_build build_slot → psp_slot_repack repacks them into SLOT.DAT)
  --mode stage : olangs under <project>/extracted/stagedat/STAGEDAT_pdt/<hash>_dar/<file>.olang
                 → export to  prebuild/stage/<hash>_dar/<file>.olang
                 (psp_build build_stagedat → psp_stage_build repacks the _dar then patches STAGEDAT)

Built on olang.py (the shared PSP/PS3 olang reader/writer). Files are listed cheaply and read
lazily on selection. Only files you actually edit are written on Export. Google Translate EN→AR
and Arabic Form-B reshape are optional (degrade gracefully).

CSV load/save mirrors the source tree — one standalone CSV per olang under a chosen root:
<root>/<page>/<name>.csv (slot) or <root>/<hash>_dar/<name>.csv (stage), each with columns
text_idx, source_text, translation. This loads/saves far quicker than a single big CSV and is
easy to diff per page. A legacy monolithic CSV (with an extra 'olang' relpath column) is still
accepted on load.

Usage:  python psp_slot_translation_studio.py --mode slot|stage [--project <dir>]
"""
import sys
import csv
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QLineEdit, QFileDialog, QSplitter, QHeaderView, QComboBox, QTreeWidget,
    QTreeWidgetItem, QCheckBox, QMessageBox, QToolBar, QProgressBar,
    QTableWidget, QTableWidgetItem, QAbstractItemView, QPushButton,
    QMenu, QDialog, QGridLayout, QPlainTextEdit,
)
from PySide6.QtCore import Qt, QThread, Signal, QTimer
from PySide6.QtGui import QColor, QAction, QKeySequence, QFont

sys.path.insert(0, str(Path(__file__).parent))
import olang as OL
import ypk_ohd
import pw_notes         # shared 'Translator notes' viewer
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

STATUS_OPTIONS = ["all", "untranslated", "partial", "translated"]
LANG_OPTIONS = ["all", "en", "fr", "de", "it", "jp", "es"]


def olang_lang(o: "OL.OlangFile") -> str:
    """An olang's source language, from its references' primary lang_id (definitive)."""
    from collections import Counter
    c = Counter(r.lang_id for r in o.references)
    if not c:
        return ""
    return OL.LANG_NAMES.get(c.most_common(1)[0][0], "").lower()


def byte_len(s: str) -> int:
    return len(s.encode("utf-8")) if s else 0


def formb_byte_len(s: str) -> int:
    if not s or not s.strip():
        return 0
    if HAS_RESHAPER:
        try:
            return byte_len(arabic_forms.shape(s))
        except Exception:
            pass
    return byte_len(s)


def preview(s: str, n: int = 46) -> str:
    return s.replace("\n", " ").strip()[:n]


def _replace_count(s: str, find: str, repl: str, match_case: bool):
    """Plain (non-regex) find→replace. Returns (new_string, occurrences_replaced)."""
    if not find:
        return s, 0
    if match_case:
        k = s.count(find)
        return (s.replace(find, repl), k) if k else (s, 0)
    # case-insensitive, but LITERAL replacement (the lambda avoids \1-style backref parsing in repl)
    return re.subn(re.escape(find), lambda _m: repl, s, flags=re.IGNORECASE)


def _contains(hay: str, needle: str, match_case: bool) -> bool:
    return (needle in hay) if match_case else (needle.lower() in hay.lower())


# ── sub-file dispatch (.olang via olang.py, .ypk/.ohd via ypk_ohd.py) ──────────
def source_texts(path: Path) -> List[str]:
    """Editable source strings for a SLOT sub-file, dispatched by extension."""
    if path.suffix.lower() == ".olang":
        return list(OL.read(str(path)).texts)
    return list(ypk_ohd.read_texts(str(path)))     # .ypk / .ohd


def write_translated(src_path: Path, dst_path: Path, edits: Dict[int, str], reshape: bool) -> None:
    """Apply {text_idx: translation} onto a fresh copy of src_path and write to dst_path.
    Dispatches by extension so .olang, .ypk and .ohd all round-trip through their own writer."""
    def shaped(v: str) -> str:
        return arabic_forms.shape(v) if reshape else v
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if src_path.suffix.lower() == ".olang":
        o = OL.read(str(src_path))                 # fresh read (don't mutate the cache)
        for idx, val in edits.items():
            if idx < len(o.texts):
                o.texts[idx] = shaped(val)
        OL.write(o, str(dst_path))
    else:
        texts = list(ypk_ohd.read_texts(str(src_path)))
        for idx, val in edits.items():
            if idx < len(texts):
                texts[idx] = shaped(val)
        dst_path.write_bytes(ypk_ohd.build(str(src_path), texts))


# ── background total-counter (so page nodes can show translated/total %) ─────
class ScanWorker(QThread):
    one = Signal(str, int, str, str)   # relpath, text_count, lang, content_blob (lowercased)
    finished_all = Signal()

    def __init__(self, src_root: Path, files: List[str]):
        super().__init__()
        self.src_root = Path(src_root)
        self.files = files
        self._cancel = False
        self.parsed: Dict[str, List[str]] = {}   # rel -> source texts; merged into the studio's
                                                 # _cache on finish so nav/bulk never re-parse

    def cancel(self):
        self._cancel = True

    def run(self):
        for rel in self.files:
            if self._cancel:
                break
            try:
                p = self.src_root / rel
                if p.suffix.lower() == ".olang":
                    o = OL.read(str(p))
                    texts, lang = o.texts, olang_lang(o)
                else:
                    texts, lang = ypk_ohd.read_texts(str(p)), "en"   # ypk/ohd hold English text
                self.parsed[rel] = texts
                blob = " ".join(t for t in texts if t).lower()
                self.one.emit(rel, len(texts), lang, blob)
            except Exception:
                self.one.emit(rel, 0, "", "")
        self.finished_all.emit()


# ── translate worker ─────────────────────────────────────────────────────────
class TranslateWorker(QThread):
    one_done = Signal(str, int, str)     # relpath, text_idx, translated
    progress = Signal(int, int)
    finished_all = Signal()
    error = Signal(str)

    def __init__(self, jobs: List[Tuple[str, int, str]]):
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
        for i, (rel, idx, txt) in enumerate(self.jobs):
            if self._cancel:
                break
            try:
                self.one_done.emit(rel, idx, tr.translate(txt) or "")
            except Exception:
                self.one_done.emit(rel, idx, "")
            self.progress.emit(i + 1, len(self.jobs))
        self.finished_all.emit()


# ── Notepad++-style Find / Replace (plain text, no regex) ─────────────────────
class FindReplaceDialog(QDialog):
    """Find/Replace over the OPEN file's table — Find Next steps through rows whose Source or
    Translation contains the term; Replace / Replace All act on the (editable) Translation column.
    'Replace All (all files)' applies across every entered translation project-wide. Complements the
    top filter box (which narrows the file tree); this navigates/edits within/across files."""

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
            ("Replace All (this file)", self._replace_all_file, False),
            ("Replace All (all files)", self._replace_all_project, False),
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

    def _find(self):
        """Find Next ACROSS pages: search from the current position through every file shown in the
        tree (respecting the top filter), opening the matching page and landing on the row — works
        even when no file is open yet."""
        find = self.edt_find.text()
        if not find:
            return
        s = self.s
        mc = self.chk_case.isChecked()
        back = self.chk_back.isChecked()
        cols = self._cols()
        want_src, want_tr = s.C_SRC in cols, s.C_TR in cols
        order = list(s._leaf_items.keys())          # pages/files in the tree (respects the filter)
        if not order:
            self.lbl.setText("No files in the current view."); return
        nfiles = len(order)
        fi = order.index(s.cur_rel) if s.cur_rel in order else 0
        open_here = s.cur_rel in order and s.table.rowCount() > 0
        cur_row = s.table.currentRow() if open_here else -1
        step = -1 if back else 1

        def texts_of(rel):
            try:
                return s._texts(rel)
            except Exception:
                return []

        def hit(rel, texts, r):
            if want_src and r < len(texts) and _contains(texts[r], find, mc):
                return True
            if want_tr and _contains(s.trans.get((rel, r), ""), find, mc):
                return True
            return False

        # walk files from the current one, wrapping once (foff == nfiles re-scans the start file's
        # skipped half so every row is checked exactly once)
        for foff in range(nfiles + 1):
            rel = order[(fi + step * foff) % nfiles]
            texts = texts_of(rel)
            n = len(texts)
            if n == 0:
                continue
            if not back:
                lo = cur_row + 1 if foff == 0 else 0
                hi = cur_row + 1 if foff == nfiles else n
                rng = range(max(lo, 0), max(hi, 0))
            else:
                hi = cur_row - 1 if foff == 0 else n - 1
                lo = cur_row - 1 if foff == nfiles else -1
                rng = range(min(hi, n - 1), lo, -1)
            for r in rng:
                if hit(rel, texts, r):
                    self._land(rel, r); return
        self.lbl.setText(f"No matches for “{find}”.")

    def _land(self, rel, r):
        """Open `rel` (selecting its page in the tree) and select row `r`."""
        s = self.s
        if s.cur_rel != rel:
            item = s._leaf_items.get(rel)
            if item is not None:
                if item.parent() is not None:
                    item.parent().setExpanded(True)
                s.tree.setCurrentItem(item)          # -> _on_tree_select opens the file + highlights page
                s.tree.scrollToItem(item)
            if s.cur_rel != rel:                     # fallback if the selection didn't open it
                s._show_file(rel)
        if 0 <= r < s.table.rowCount():
            s.table.setCurrentCell(r, s.C_TR)
            s.table.scrollToItem(s.table.item(r, s.C_TR))
        self.lbl.setText(f"{s._leaf_of(rel)} · row {r}")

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
                    it.setText(new)   # -> _on_item_changed syncs trans/count/tree/Tr-B
        self._find()

    def _replace_all_file(self):
        find, repl, mc = self.edt_find.text(), self.edt_repl.text(), self.chk_case.isChecked()
        if not find or self.s.cur_rel is None:
            self.lbl.setText("Open a file first."); return
        t = self.s.table; total = 0
        for r in range(t.rowCount()):
            it = t.item(r, self.s.C_TR)
            if it is None:
                continue
            new, k = _replace_count(it.text(), find, repl, mc)
            if k:
                it.setText(new); total += k
        self.lbl.setText(f"Replaced {total} occurrence(s) in this file.")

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
            self.s._recount_edits()
            self.s._set_dirty(True)
            if self.s.cur_rel:
                self.s._show_file(self.s.cur_rel)
            self.s._populate_list()
        self.lbl.setText(f"Replaced {total} occurrence(s) across {len(touched)} file(s).")


# ── main window ──────────────────────────────────────────────────────────────
class SlotTranslationStudio(QMainWindow):
    C_IDX, C_SRC, C_TR = range(3)

    def __init__(self, mode: str, src_root: Path, export_root: Path,
                 csv_path: Optional[Path] = None):
        super().__init__()
        self.mode = mode
        self.src_root = Path(src_root)
        self.export_root = Path(export_root)
        self.csv_path = csv_path
        self.files: List[str] = []                    # relpaths under src_root
        self.trans: Dict[Tuple[str, int], str] = {}   # (relpath, text_idx) -> translation
        self._edit_counts: Dict[str, int] = {}        # relpath -> # non-empty translations (kept in
                                                      # sync so status/labels are O(1), not O(all trans))
        self._cache: Dict[str, List[str]] = {}        # relpath -> source strings (any sub-file kind)
        self._totals: Dict[str, int] = {}             # relpath -> text count (filled by scan)
        self._langs: Dict[str, str] = {}              # relpath -> source language (filled by scan)
        self._content: Dict[str, str] = {}            # relpath -> lowercased source text (for search)
        self._leaf_items: Dict[str, QTreeWidgetItem] = {}
        self._group_items: Dict[str, QTreeWidgetItem] = {}
        self.cur_rel: Optional[str] = None
        self._editor_row: Optional[int] = None        # row currently loaded in the bottom edit panel
        self.dirty = False
        self.worker: Optional[TranslateWorker] = None
        self.scan_worker: Optional[ScanWorker] = None
        self._fr_dialog: Optional["FindReplaceDialog"] = None

        self.setWindowTitle(f"PSP {mode.upper()} Translation — {self.src_root}")
        self.resize(1320, 820)
        self._build_ui()
        self._scan_files()
        self._populate_list()
        self._start_scan()

    @staticmethod
    def _group_of(rel: str) -> str:
        return rel.split("/", 1)[0] if "/" in rel else "(root)"

    @staticmethod
    def _leaf_of(rel: str) -> str:
        return rel.split("/", 1)[1] if "/" in rel else rel

    # ── UI ───────────────────────────────────────────────────────────────────
    def _build_ui(self):
        tb = QToolBar(); tb.setMovable(False); self.addToolBar(tb)
        for label, slot, sc in [
            ("📋 Load CSVs (folder)", self.load_csv, None),
            ("💾 Save CSVs (folder)", self.save_csv, "Ctrl+S"),
            ("📤 Export modified olangs", self.export_olangs, None),
            ("🌐 Translate empty (this file)", self.translate_shown, None),
            ("🌍 Translate empty (all viewed)", self.translate_all_viewed, None),
        ]:
            a = QAction(label, self); a.triggered.connect(slot)
            if sc:
                a.setShortcut(QKeySequence(sc))
            tb.addAction(a)
        tb.addSeparator()
        act_fr = QAction("🔎 Find / Replace", self)
        act_fr.setShortcuts([QKeySequence("Ctrl+F"), QKeySequence("Ctrl+H")])
        act_fr.setToolTip("Notepad++-style Find/Replace inside the open file (and Replace-All across "
                          "all files). Separate from the top filter box.")
        act_fr.triggered.connect(self._open_find_replace)
        tb.addAction(act_fr)
        tb.addSeparator()
        act_notes = QAction("📖 Notes", self)
        act_notes.setToolTip("Translator notes — EBOOT limits & the SLOT page playbook")
        act_notes.triggered.connect(lambda: pw_notes.show_translator_notes(self))
        tb.addAction(act_notes)
        tb.addSeparator()
        self.chk_formb = QCheckBox("Apply Form-B on export")
        self.chk_formb.setChecked(True)
        tb.addWidget(self.chk_formb)

        central = QWidget(); self.setCentralWidget(central)
        cv = QVBoxLayout(central); cv.setContentsMargins(4, 4, 4, 4)

        fb = QHBoxLayout()
        fb.addWidget(QLabel("Source lang:"))
        self.cmb_lang = QComboBox(); self.cmb_lang.addItems(LANG_OPTIONS)
        self.cmb_lang.setToolTip("Filter olangs by their source language (read from the olang's "
                                 "reference table). Available once the background scan finishes.")
        self.cmb_lang.currentTextChanged.connect(self._populate_list)
        fb.addWidget(self.cmb_lang)
        fb.addWidget(QLabel("Status:"))
        self.cmb_status = QComboBox(); self.cmb_status.addItems(STATUS_OPTIONS)
        self.cmb_status.currentTextChanged.connect(self._populate_list)
        fb.addWidget(self.cmb_status)
        fb.addWidget(QLabel("Search:"))
        self.edt_search = QLineEdit()
        self.edt_search.setPlaceholderText("search source or translation text (or page / file path)…")
        self.edt_search.setToolTip("Searches the source text (available once the background scan "
                                   "finishes) and your entered translations; also matches the "
                                   "page / file path.")
        # debounce: rebuild the tree only ~250 ms after the last keystroke (not every character)
        self._search_timer = QTimer(self); self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._populate_list)
        self.edt_search.textChanged.connect(lambda _=None: self._search_timer.start())
        fb.addWidget(self.edt_search, 1)
        bexp = QPushButton("⊞ Expand"); bexp.clicked.connect(lambda: self.tree.expandAll())
        bcol = QPushButton("⊟ Collapse"); bcol.clicked.connect(lambda: self.tree.collapseAll())
        fb.addWidget(bexp); fb.addWidget(bcol)
        cv.addLayout(fb)

        outer = QSplitter(Qt.Vertical); cv.addWidget(outer, 1)
        top = QSplitter(Qt.Horizontal)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(1)
        self.tree.setHeaderLabels(["Pages & Olangs" if self.mode == "slot"
                                   else "Archives & Olangs"])
        self.tree.setRootIsDecorated(True)        # show expand/collapse arrows
        self.tree.setAlternatingRowColors(True)
        self.tree.setColumnWidth(0, 300)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.itemSelectionChanged.connect(self._on_tree_select)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._show_tree_menu)
        top.addWidget(self.tree)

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
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.currentCellChanged.connect(self._on_current_cell)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.copy_requested.connect(self._copy_translations)
        self.table.paste_requested.connect(self._paste_translations)
        top.addWidget(self.table)
        top.setSizes([460, 860])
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

        self.status_label = QLabel("")
        self.dirty_label = QLabel(""); self.dirty_label.setStyleSheet("color:#c00; font-weight:bold;")
        self.prog = QProgressBar(); self.prog.setMaximumWidth(220); self.prog.hide()
        sb = self.statusBar()
        sb.addWidget(self.status_label, 1)
        sb.addPermanentWidget(self.prog)
        sb.addPermanentWidget(self.dirty_label)

    # ── files ─────────────────────────────────────────────────────────────────
    def _scan_files(self):
        if not self.src_root.exists():
            self.files = []
            return
        # SLOT holds .olang + .ypk (GTT) + .ohd (spirit subtitle); STAGEDAT holds .olang + .ohd (no .ypk).
        patterns = ["*.olang", "*.ohd"] + (["*.ypk"] if self.mode == "slot" else [])
        files: List[str] = []
        for pat in patterns:
            files += [p.relative_to(self.src_root).as_posix() for p in self.src_root.rglob(pat)]
        self.files = sorted(files)

    def _texts(self, rel: str) -> List[str]:
        """Cached source strings for a sub-file (.olang via olang.py, .ypk/.ohd via ypk_ohd.py)."""
        if rel not in self._cache:
            self._cache[rel] = source_texts(self.src_root / rel)
        return self._cache[rel]

    def _edits_for(self, rel: str) -> int:
        return self._edit_counts.get(rel, 0)          # O(1) — see _recount_edits / _bump_edit

    def _recount_edits(self):
        """Rebuild the per-file edit counts from self.trans in ONE pass. Call after any BULK change
        to self.trans that bypasses _on_item_changed (CSV load, empty/stub whole files)."""
        counts: Dict[str, int] = {}
        for (r, _i), v in self.trans.items():
            if v.strip():
                counts[r] = counts.get(r, 0) + 1
        self._edit_counts = counts

    def _bump_edit(self, rel: str, was: bool, now: bool):
        """Adjust one file's edit count for a single translation going empty<->non-empty."""
        if now and not was:
            self._edit_counts[rel] = self._edit_counts.get(rel, 0) + 1
        elif was and not now:
            c = self._edit_counts.get(rel, 0) - 1
            if c > 0:
                self._edit_counts[rel] = c
            else:
                self._edit_counts.pop(rel, None)

    def _total_for(self, rel: str) -> Optional[int]:
        if rel in self._totals:
            return self._totals[rel]
        if rel in self._cache:
            return len(self._cache[rel])
        return None

    def _status_for(self, rel: str) -> str:
        e = self._edits_for(rel)
        if e == 0:
            return "untranslated"
        total = self._total_for(rel)
        if total is None:
            return "partial"
        return "translated" if e >= total else "partial"

    def _leaf_label(self, rel: str) -> str:
        e = self._edits_for(rel)
        total = self._total_for(rel)
        return f"{e}/{total}" if total is not None else (str(e) if e else "")

    def _child_text(self, rel: str) -> str:
        """Single-column tree label for an olang: name + inline progress."""
        lbl = self._leaf_label(rel)
        name = self._leaf_of(rel)
        return f"{name}   {lbl}" if lbl else name

    def _viewed_rels(self) -> List[str]:
        """All leaf (olang) relpaths currently in the tree view (respecting filters)."""
        return list(self._leaf_items.keys())

    def _populate_list(self):
        """Build a two-level tree: group (page/archive) → olang files, with progress."""
        self.tree.blockSignals(True)
        self.tree.setUpdatesEnabled(False)            # rebuild off-screen, one repaint at the end
        self.tree.clear()
        self._leaf_items.clear()
        self._group_items.clear()
        status_flt = self.cmb_status.currentText()
        lang_flt = self.cmb_lang.currentText()
        search = self.edt_search.text().lower().strip()
        # Translations change live, so build a per-file blob of them on demand for search.
        tr_index: Dict[str, str] = {}
        if search:
            for (rel, _idx), val in self.trans.items():
                if val:
                    tr_index[rel] = tr_index.get(rel, "") + " " + val.lower()

        groups: Dict[str, List[str]] = {}
        for rel in self.files:
            if search and (search not in self._content.get(rel, "")
                           and search not in tr_index.get(rel, "")
                           and search not in rel.lower()):
                continue
            if status_flt != "all" and self._status_for(rel) != status_flt:
                continue
            if lang_flt != "all" and self._langs.get(rel, "") != lang_flt:
                continue
            groups.setdefault(self._group_of(rel), []).append(rel)

        def _gsort(k):
            return (0, int(k)) if k.isdigit() else (1, k)

        shown = 0
        for grp in sorted(groups, key=_gsort):
            gitem = QTreeWidgetItem([grp])
            gitem.setData(0, Qt.UserRole, None)
            self.tree.addTopLevelItem(gitem)
            self._group_items[grp] = gitem
            for rel in sorted(groups[grp]):
                status = self._status_for(rel)
                child = QTreeWidgetItem([self._child_text(rel)])
                child.setData(0, Qt.UserRole, rel)
                self._colorize(child, status)
                gitem.addChild(child)
                self._leaf_items[rel] = child
                shown += 1
            self._refresh_group_label(grp)
        self.tree.setUpdatesEnabled(True)
        self.tree.blockSignals(False)
        scanning = " (scanning…)" if self.scan_worker else ""
        kind = "files" if self.mode == "slot" else "olang files"
        self.status_label.setText(
            f"{len(groups)} {'pages' if self.mode=='slot' else 'archives'} · {shown} {kind} · "
            f"{sum(self._edit_counts.values())} strings translated{scanning}")

    def _colorize(self, item: QTreeWidgetItem, status: str):
        item.setForeground(0, QColor("#1a7f1a") if status == "translated"
                           else QColor("#aa6600") if status == "partial" else QColor("#888"))

    def _refresh_group_label(self, grp: str):
        gitem = self._group_items.get(grp)
        if gitem is None:
            return
        rels = [self._leaf_of_to_rel(grp, gitem.child(i)) for i in range(gitem.childCount())]
        edits = sum(self._edits_for(r) for r in rels)
        totals = [self._total_for(r) for r in rels]
        if all(t is not None for t in totals):
            tot = sum(totals)
            pct = int(100 * edits / tot) if tot else 0
            gitem.setText(0, f"{grp}   {edits}/{tot}  ({pct}%)")
            self._colorize(gitem, "translated" if tot and edits >= tot else
                           "partial" if edits else "untranslated")
        else:
            gitem.setText(0, f"{grp}   {edits} edits" if edits else grp)

    def _leaf_of_to_rel(self, grp: str, child: QTreeWidgetItem) -> str:
        rel = child.data(0, Qt.UserRole)
        return rel if rel else (grp + "/" + child.text(0))

    # ── background scan (fills per-file totals + language) ─────────────────────
    def _start_scan(self):
        if not self.files:
            return
        self.scan_worker = ScanWorker(self.src_root, self.files)
        self.scan_worker.one.connect(self._on_scan_one)
        self.scan_worker.finished_all.connect(self._on_scan_done)
        self.prog.setMaximum(len(self.files)); self.prog.setValue(0); self.prog.show()
        self._scanned = 0
        self.scan_worker.start()

    def _on_scan_one(self, rel: str, count: int, lang: str, blob: str):
        self._totals[rel] = count
        self._langs[rel] = lang
        self._content[rel] = blob
        self._scanned += 1
        if self._scanned % 200 == 0:
            self.prog.setValue(self._scanned)

    def _on_scan_done(self):
        self.prog.hide()
        if self.scan_worker is not None:
            # prefill the source-text cache from the scan's single parse pass, so opening a file or
            # bulk-translating never re-reads/parses it on the UI thread
            for rel, texts in self.scan_worker.parsed.items():
                self._cache.setdefault(rel, texts)
        self.scan_worker = None
        # repopulate so totals AND the language column/filter are fully applied
        self._populate_list()
        for grp in self._group_items:
            self._refresh_group_label(grp)

    # ── Find / Replace dialog ─────────────────────────────────────────────────
    def _open_find_replace(self):
        if self._fr_dialog is None:
            self._fr_dialog = FindReplaceDialog(self)
        prefill = ""
        it = self.table.currentItem()
        if it is not None and it.column() in (self.C_SRC, self.C_TR):
            txt = it.text().strip()
            if 0 < len(txt) <= 40:      # convenient prefill from a short current cell
                prefill = txt
        self._fr_dialog.open_for(prefill)

    # ── detail ────────────────────────────────────────────────────────────────
    def _on_tree_select(self):
        items = self.tree.selectedItems()
        if not items:
            return
        rel = items[0].data(0, Qt.UserRole)
        if rel is None:                      # a group (page/archive) node — toggle expand
            items[0].setExpanded(not items[0].isExpanded())
            return
        self._show_file(rel)

    def _show_file(self, rel: str):
        try:
            texts = self._texts(rel)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not read {rel}:\n{e}")
            return
        self._commit_editor()          # flush any pending edit to the file we're leaving
        self._editor_row = None
        self.cur_rel = rel
        self.table.blockSignals(True)
        self.table.setUpdatesEnabled(False)           # one repaint at the end, not per cell
        self.table.setRowCount(len(texts))
        for row, src in enumerate(texts):
            tr = self.trans.get((rel, row), "")
            self._set_cell(row, self.C_IDX, str(row), False)
            self._set_cell(row, self.C_SRC, src, False)
            tr_item = QTableWidgetItem(tr)
            tr_item.setData(Qt.UserRole, row)
            self.table.setItem(row, self.C_TR, tr_item)
        # resizeRowsToContents() measures every row (slow on big files) — only worth it when small;
        # otherwise a uniform default height keeps navigation instant (rows still edit fine).
        if len(texts) <= 400:
            self.table.resizeRowsToContents()
        self.table.setUpdatesEnabled(True)
        self.table.blockSignals(False)
        # update this file's tree status now that it's read (text count known)
        self._refresh_tree_row(rel)
        # load the first row into the bottom edit panel (or clear it if the file is empty)
        if self.table.rowCount() > 0:
            self.table.setCurrentCell(0, self.C_TR)   # -> _on_current_cell -> _load_editor
        else:
            self._load_editor(-1)

    def _set_cell(self, row, col, text, editable=True):
        it = QTableWidgetItem(text)
        if not editable:
            it.setFlags(it.flags() & ~Qt.ItemIsEditable)
        self.table.setItem(row, col, it)

    def _on_item_changed(self, item: QTableWidgetItem):
        if item.column() != self.C_TR or self.cur_rel is None:
            return
        idx = item.data(Qt.UserRole)
        if idx is None:
            return
        text = item.text()
        key = (self.cur_rel, idx)
        was = bool(self.trans.get(key, "").strip()); now = bool(text.strip())
        if now:
            self.trans[key] = text
        else:
            self.trans.pop(key, None)
        self._bump_edit(self.cur_rel, was, now)
        # keep the bottom edit box in sync when the change came from elsewhere
        # (cell delegate, translate worker, paste, copy-original …) — not from the box itself
        if item.row() == self._editor_row:
            if self.tr_edit.toPlainText() != text:
                self.tr_edit.blockSignals(True)
                self.tr_edit.setPlainText(text)
                self.tr_edit.blockSignals(False)
            self._update_editor_labels()
        self._set_dirty(True)
        self._refresh_tree_row(self.cur_rel)

    def _refresh_tree_row(self, rel: str):
        item = self._leaf_items.get(rel)
        if item is not None:
            item.setText(0, self._child_text(rel))
            self._colorize(item, self._status_for(rel))
        self._refresh_group_label(self._group_of(rel))

    # ── bottom edit panel (large source + RTL translation box) ────────────────
    def _on_current_cell(self, cur_row, _cur_col, _prev_row, _prev_col):
        """Table selection moved → load that row into the bottom edit panel."""
        self._load_editor(cur_row)

    def _load_editor(self, row: int):
        """Commit whatever is in the box, then show `row`'s source + translation.
        row < 0 (or no file open) clears and disables the box."""
        self._commit_editor()
        if self.cur_rel is None or row is None or row < 0 or row >= self.table.rowCount():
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
        if row is None or self.cur_rel is None or row >= self.table.rowCount():
            return
        it = self.table.item(row, self.C_TR)
        new = self.tr_edit.toPlainText()
        if it is not None and it.text() != new:
            it.setText(new)                       # -> _on_item_changed
        self._update_editor_labels()

    def _on_editor_text_changed(self):
        """Live-commit each keystroke in the box to the loaded row (keeps counts/tree current)."""
        row = self._editor_row
        if row is None or self.cur_rel is None or row >= self.table.rowCount():
            return
        it = self.table.item(row, self.C_TR)
        new = self.tr_edit.toPlainText()
        if it is not None and it.text() != new:
            it.setText(new)                       # -> _on_item_changed
        self._update_editor_labels()

    def _navigate_editor(self, delta: int):
        """Ctrl+↑/↓ in the box → move to the previous / next row (commit happens on selection change)."""
        if self.cur_rel is None or self.table.rowCount() == 0:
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
        if not rows or self.cur_rel is None:
            return
        n = len(rows)
        m = QMenu(self)
        m.addAction(f"🌐  Translate {n} selected row(s)", self._translate_selected)
        m.addAction(f"⬇  Copy original → translation  ({n} rows)", self._copy_original_selected)
        m.addSeparator()
        m.addAction(f"📄  Copy translation(s)  ({n})", self._copy_translations)
        m.addAction("📋  Paste translation(s)", self._paste_translations)
        m.addSeparator()
        m.addAction(f"⌫  Empty line — clear translation  ({n} rows)", self._empty_rows)
        if self.mode == "slot":
            m.addAction(f"●  Make stub — fill non-blank with '.'  ({n} rows)",
                        self._make_stub_rows)
        m.exec(self.table.viewport().mapToGlobal(pos))

    def _empty_rows(self):
        """Clear the translation on every selected row (blanks the line)."""
        n = 0
        for r in self._selected_t_rows():
            it = self.table.item(r, self.C_TR)
            if it is not None and it.text():
                it.setText("")                      # triggers _on_item_changed (pops from trans)
                n += 1
        self.status_label.setText(f"Cleared {n} translation(s).")

    def _make_stub_rows(self):
        """Stub the selected rows: set each non-blank source row's translation to '.'
        (blank source rows stay blank). Explicit selection → overwrites any existing text."""
        if self.cur_rel is None:
            return
        texts = self._texts(self.cur_rel)
        n = 0
        for r in self._selected_t_rows():
            if r >= len(texts) or not texts[r].strip():
                continue
            it = self.table.item(r, self.C_TR)
            if it is not None:
                it.setText(".")                     # triggers _on_item_changed
                n += 1
        self.status_label.setText(f"Stubbed {n} row(s) with '.'.")

    def _translate_selected(self):
        if not HAS_TRANSLATOR:
            QMessageBox.warning(self, "Missing", "pip install deep-translator")
            return
        if self.cur_rel is None:
            return
        texts = self._texts(self.cur_rel)
        jobs = [(self.cur_rel, r, texts[r]) for r in self._selected_t_rows()
                if r < len(texts) and texts[r].strip()]
        if jobs:
            self._start_worker(jobs)

    def _copy_original_selected(self):
        """Fill each selected row's translation with its own source text."""
        if self.cur_rel is None:
            return
        texts = self._texts(self.cur_rel)
        n = 0
        for r in self._selected_t_rows():
            if r >= len(texts):
                continue
            it = self.table.item(r, self.C_TR)
            if it is not None:
                it.setText(texts[r])            # triggers _on_item_changed (trans + Tr B + tree)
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
                it.setText(line)                # triggers _on_item_changed
                n += 1
        self.status_label.setText(f"Pasted {n} translation(s).")

    # ── tree (left pane) context menu: whole-file Empty / Make stub ────────────
    def _tree_menu_rels(self, pos) -> List[str]:
        """Files the tree menu should act on: the selected leaves, or — if nothing is
        selected — the leaf under the cursor. Group nodes (UserRole None) are ignored."""
        rels = [it.data(0, Qt.UserRole) for it in self.tree.selectedItems()
                if it.data(0, Qt.UserRole)]
        if not rels:
            it = self.tree.itemAt(pos)
            if it is not None and it.data(0, Qt.UserRole):
                rels = [it.data(0, Qt.UserRole)]
        return rels

    def _show_tree_menu(self, pos):
        rels = self._tree_menu_rels(pos)
        if not rels:
            return
        n = len(rels)
        unit = f"{n} file{'s' if n != 1 else ''}"
        m = QMenu(self)
        m.addAction(f"⌫  Empty file — clear all translations  ({unit})",
                    lambda: self._empty_files(rels))
        if self.mode == "slot":
            m.addAction(f"●  Make stub — fill non-blank lines with '.'  ({unit})",
                        lambda: self._make_stub_files(rels))
        m.exec(self.tree.viewport().mapToGlobal(pos))

    def _empty_files(self, rels: List[str]):
        """Clear every translation for each given file (blanks the whole file)."""
        relset = set(rels)
        keys = [k for k in self.trans if k[0] in relset]
        for k in keys:
            del self.trans[k]
        if keys:
            for rel in rels:
                self._edit_counts.pop(rel, None)
            self._set_dirty(True)
            if self.cur_rel in relset:
                self._show_file(self.cur_rel)
            for rel in rels:
                self._refresh_tree_row(rel)
        self.status_label.setText(
            f"Cleared {len(keys)} translation(s) across {len(rels)} file(s).")

    def _make_stub_files(self, rels: List[str]):
        """For each given file, set every non-blank source line's translation to '.'
        (blank source lines stay blank). Existing real translations are left untouched, so
        this reliably minimises an otherwise-untranslated file to free page budget."""
        filled = 0
        for rel in rels:
            try:
                texts = self._texts(rel)
            except Exception:
                continue
            for i, s in enumerate(texts):
                if s.strip() and not self.trans.get((rel, i), "").strip():
                    self.trans[(rel, i)] = "."
                    self._edit_counts[rel] = self._edit_counts.get(rel, 0) + 1
                    filled += 1
        if filled:
            self._set_dirty(True)
            if self.cur_rel in set(rels):
                self._show_file(self.cur_rel)
            for rel in rels:
                self._refresh_tree_row(rel)
        self.status_label.setText(
            f"Stubbed {filled} line(s) with '.' across {len(rels)} file(s).")

    # ── translation ─────────────────────────────────────────────────────────
    def translate_shown(self):
        if self.cur_rel is None:
            return
        if not HAS_TRANSLATOR:
            QMessageBox.warning(self, "Missing", "pip install deep-translator")
            return
        texts = self._texts(self.cur_rel)
        jobs = [(self.cur_rel, i, s) for i, s in enumerate(texts)
                if s.strip() and not self.trans.get((self.cur_rel, i), "").strip()]
        if not jobs:
            self.status_label.setText("Nothing empty to translate in this file.")
            return
        self._start_worker(jobs)

    def translate_all_viewed(self):
        """Translate every empty string across all olang files currently shown in the tree
        (respecting the Source-lang / Status / Search filters)."""
        if not HAS_TRANSLATOR:
            QMessageBox.warning(self, "Missing", "pip install deep-translator")
            return
        rels = self._viewed_rels()
        jobs = []
        unreadable = 0
        for rel in rels:
            try:
                texts = self._texts(rel)
            except Exception:
                unreadable += 1
                continue
            for i, s in enumerate(texts):
                if s.strip() and not self.trans.get((rel, i), "").strip():
                    jobs.append((rel, i, s))
        if not jobs:
            self.status_label.setText("No empty strings in the current view.")
            return
        r = QMessageBox.question(
            self, "Translate all viewed",
            f"Translate {len(jobs):,} empty string(s) across {len(rels):,} olang file(s) in view?\n\n"
            f"This calls Google Translate once per string and may take a while. "
            f"Form-B reshape is applied on export, not here."
            + (f"\n\n({unreadable} file(s) couldn't be read and were skipped.)" if unreadable else ""))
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
        self.prog.setMaximum(len(jobs)); self.prog.setValue(0); self.prog.show()
        self.worker.start()

    def _on_translated(self, rel, idx, text):
        if text:
            was = bool(self.trans.get((rel, idx), "").strip())
            self.trans[(rel, idx)] = text
            self._bump_edit(rel, was, bool(text.strip()))
            self._set_dirty(True)
            if rel == self.cur_rel:
                self._show_file(rel)
            self._refresh_tree_row(rel)

    def _on_progress(self, done, total):
        self.prog.setValue(done)
        self.status_label.setText(f"Translating… {done}/{total}")

    def _on_worker_done(self):
        self.prog.hide(); self.worker = None
        self.status_label.setText("Translation complete.")

    # ── CSV (one standalone CSV per olang, mirroring the source tree) ───────────
    # Layout mirrors extracted/prebuild: <root>/<page>/<name>.csv (slot) or
    # <root>/<hash>_dar/<name>.csv (stage). Each file holds only its own olang's rows
    # (text_idx, source_text, translation) — far faster to load/save and diff than one
    # monolithic CSV. A legacy single CSV (with an 'olang' column) is still accepted on load.
    @staticmethod
    def _rel_to_csv(rel: str) -> str:
        # .olang stays "<name>.csv" (backward-compatible); .ypk/.ohd keep their ext: "<name>.ypk.csv"
        return (rel[:-6] + ".csv") if rel.endswith(".olang") else (rel + ".csv")

    @staticmethod
    def _csv_to_rel(crel: str) -> str:
        base = crel[:-4] if crel.endswith(".csv") else crel
        return base if base.endswith((".ypk", ".ohd")) else base + ".olang"

    def save_csv(self):
        root = self.csv_path
        if not root:
            p = QFileDialog.getExistingDirectory(self, "Choose CSV folder (per-page subfolders)")
            if not p:
                return
            root = self.csv_path = Path(p)
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)

        # group edited strings by olang (only files with edits get a CSV, keeping it minimal)
        by_file: Dict[str, Dict[int, str]] = {}
        for (rel, idx), val in self.trans.items():
            if val.strip():
                by_file.setdefault(rel, {})[idx] = val

        written = 0
        for rel, edits in by_file.items():
            dst = root / self._rel_to_csv(rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            with open(dst, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["text_idx", "source_text", "translation"])
                for idx in sorted(edits):
                    src = ""
                    if rel in self._cache and idx < len(self._cache[rel]):
                        src = self._cache[rel][idx]
                    w.writerow([idx, src, edits[idx]])
            written += 1

        # keep the tree in sync: drop per-olang CSVs whose translations were all cleared
        removed = 0
        for rel in self.files:
            if rel in by_file:
                continue
            stale = root / self._rel_to_csv(rel)
            if stale.exists():
                try:
                    stale.unlink(); removed += 1
                except OSError:
                    pass
        self._set_dirty(False)
        extra = f", removed {removed} emptied" if removed else ""
        self.status_label.setText(f"Saved {written} olang CSV(s) → {root}{extra}")

    def load_csv(self):
        start = str(self.csv_path) if self.csv_path else ""
        p = QFileDialog.getExistingDirectory(self, "Load CSV folder (per-page subfolders)", start)
        if not p:
            return
        self.load_csv_dir(Path(p))

    def load_csv_dir(self, root: Path) -> int:
        """Load every *.csv under `root` and refresh the UI; returns how many translations
        were loaded. Split out of load_csv() so the startup prompt can reuse it (see main())."""
        n = files_n = 0
        for cf in sorted(root.rglob("*.csv")):
            rel_from_path = self._csv_to_rel(cf.relative_to(root).as_posix())
            try:
                with open(cf, "r", newline="", encoding="utf-8-sig") as f:
                    for row in csv.DictReader(f):
                        try:
                            idx = int(row["text_idx"])
                        except (KeyError, ValueError, TypeError):
                            continue
                        rel = row.get("olang") or rel_from_path   # legacy monolithic CSV support
                        # keep the value verbatim — leading/trailing blank lines are
                        # meaningful (they position text vertically in-game); strip()
                        # only decides whether the cell counts as translated
                        val = row.get("translation") or ""
                        if val.strip():
                            self.trans[(rel, idx)] = val; n += 1
                files_n += 1
            except Exception:
                continue
        self.csv_path = root
        self._recount_edits()
        self._set_dirty(False)
        self._populate_list()
        if self.cur_rel:
            self._show_file(self.cur_rel)
        self.status_label.setText(f"Loaded {n} translations from {files_n} CSV(s) in {root.name}")
        return n

    # ── export ────────────────────────────────────────────────────────────────
    def export_olangs(self):
        # group edits by file
        by_file: Dict[str, Dict[int, str]] = {}
        for (rel, idx), val in self.trans.items():
            if val.strip():
                by_file.setdefault(rel, {})[idx] = val
        if not by_file:
            QMessageBox.information(self, "Nothing to export", "No translations entered yet.")
            return
        reshape = self.chk_formb.isChecked() and HAS_RESHAPER
        written = 0
        errors = []
        for rel, edits in by_file.items():
            try:
                write_translated(self.src_root / rel, self.export_root / rel, edits, reshape)
                written += 1
            except Exception as e:
                errors.append(f"{rel}: {e}")
        msg = f"Exported {written} olang file(s) → {self.export_root}"
        if errors:
            msg += f"\n\n{len(errors)} error(s):\n" + "\n".join(errors[:8])
        QMessageBox.information(self, "Export complete", msg)
        self.status_label.setText(f"Exported {written} olang(s) → {self.export_root}")

    # ── dirty / close ─────────────────────────────────────────────────────────
    def _set_dirty(self, on: bool):
        self.dirty = on
        self.dirty_label.setText("● unsaved" if on else "")

    def closeEvent(self, ev):
        if self.scan_worker and self.scan_worker.isRunning():
            self.scan_worker.cancel(); self.scan_worker.wait(1500)
        if self.worker and self.worker.isRunning():
            self.worker.cancel(); self.worker.wait(1500)
        if self.dirty:
            r = QMessageBox.question(self, "Unsaved changes", "Save the project CSV before closing?",
                                     QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
            if r == QMessageBox.Save:
                self.save_csv(); ev.accept()
            elif r == QMessageBox.Discard:
                ev.accept()
            else:
                ev.ignore()
        else:
            ev.accept()


# ── entry point ──────────────────────────────────────────────────────────────
def _resolve_roots(mode: str):
    """Return (src_root, export_root, csv_path) from --project, else None (need explicit roots)."""
    try:
        import psp_project as PP
        proj, _ = PP.project_from_argv()
        if proj is None:
            return None
        if mode == "stage":
            return (proj.stagedat_extract_dir / "STAGEDAT_pdt", proj.stage_prebuild_dir,
                    proj.stage_tr_dir / "csv")
        return (proj.slot_extract_dir, proj.slot_prebuild_dir,
                proj.slot_tr_dir / "csv")
    except Exception:
        return None


def main():
    argv = sys.argv
    mode = "slot"
    if "--mode" in argv:
        i = argv.index("--mode")
        if i + 1 < len(argv):
            mode = argv[i + 1]
    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    roots = _resolve_roots(mode)
    if roots is None:
        QMessageBox.critical(None, "No project",
                             "Launch from the Hub, or pass --project <dir>. A project is needed "
                             "to locate extracted/ and prebuild/.")
        return
    src_root, export_root, csv_path = roots
    if not src_root.exists():
        QMessageBox.critical(None, "Not extracted",
                             f"{src_root} does not exist — extract {mode.upper()} first.")
        return
    win = SlotTranslationStudio(mode, src_root, export_root, csv_path)
    # Offer to load what was saved to the project's translations/ last time, instead of
    # opening empty (the studio already defaults Save/Export to csv_path).
    if csv_path is not None:
        summary = saved_translations_summary(csv_path)
        if summary and ask_load_saved(None, csv_path, summary):
            try:
                win.load_csv_dir(csv_path)
            except Exception as e:
                QMessageBox.warning(None, "Could not load translations", f"{csv_path}\n\n{e}")
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
