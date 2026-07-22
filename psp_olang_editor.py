"""
psp_olang_editor.py — PSP olang editor with byte-count analysis
Opens .olang files directly (no CSV step).
Dependencies: PySide6  deep-translator  arabic-reshaper  python-bidi

Translate direction (per session):
  → Arabic   write translated text back into the olang (for modding)
  → English  show meaning only; useful for reading JP files
"""

import sys
import time
import struct
from pathlib import Path

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QTableWidget, QTableWidgetItem, QTextEdit, QLabel,
    QLineEdit, QFileDialog, QSplitter, QHeaderView, QStatusBar, QFrame,
    QProgressBar, QMenu, QMessageBox, QComboBox,
)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont, QColor, QKeySequence, QShortcut

import olang as OL   # olang.py must be in the same folder


# ── Palette-aware colours ─────────────────────────────────────────────────────
def _is_dark() -> bool:
    return QApplication.palette().base().color().lightness() < 128

def _clr_translated()   -> QColor: return QColor("#66cc66")      if _is_dark() else QColor("#1a7f1a")
def _clr_untranslated() -> QColor: return QColor("#888888")      if _is_dark() else QColor("#b0b0b0")
def _clr_row_empty()    -> QColor: return QColor(80, 60, 0,  70) if _is_dark() else QColor("#fff8e1")
def _clr_row_done()     -> QColor: return QColor( 0, 60, 0,  50) if _is_dark() else QColor("#e8ffe8")
def _clr_byte_ok()      -> QColor: return QColor( 0,  0, 0,   0) if _is_dark() else QColor("#ffffff")
def _clr_byte_warn()    -> QColor: return QColor(100,70, 0,  80) if _is_dark() else QColor("#fff3cd")
def _clr_byte_over()    -> QColor: return QColor(120, 0, 0, 100) if _is_dark() else QColor("#ffd6d6")


# ── Dependency check ──────────────────────────────────────────────────────────
DEPS = [
    ("deep-translator", "deep_translator"),
    ("arabic-reshaper", "arabic_reshaper"),
    ("python-bidi",     "bidi"),
]

def _missing_deps():
    out = []
    for pip_name, import_name in DEPS:
        try:
            __import__(import_name)
        except ImportError:
            out.append(pip_name)
    return out


def _byte_len(s: str) -> int:
    return len(s.encode("utf-8")) if s else 0


# ── Table subclass — intercepts Ctrl+C / Ctrl+V ───────────────────────────────
class _Table(QTableWidget):
    copy_requested  = Signal()
    paste_requested = Signal()

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.StandardKey.Copy):
            self.copy_requested.emit()
        elif event.matches(QKeySequence.StandardKey.Paste):
            self.paste_requested.emit()
        else:
            super().keyPressEvent(event)


# ── Background translation worker ─────────────────────────────────────────────
class TranslateWorker(QThread):
    row_done = Signal(int, str)
    progress = Signal(int, int)
    finished = Signal()
    error    = Signal(str)

    def __init__(self, jobs: list, target_lang: str):
        super().__init__()
        self.jobs        = jobs          # [(text_idx, source_text), …]
        self.target_lang = target_lang   # "ar" or "en"
        self._cancel     = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            from deep_translator import GoogleTranslator
            tr    = GoogleTranslator(source="auto", target=self.target_lang)
            total = len(self.jobs)
            for done, (idx, text) in enumerate(self.jobs, 1):
                if self._cancel:
                    break
                if text.strip():
                    try:
                        result = tr.translate(text) or ""
                    except Exception as e:
                        result = ""
                        self.error.emit(f"[{idx}]: {e}")
                    self.row_done.emit(idx, result)
                self.progress.emit(done, total)
                time.sleep(0.09)
        except Exception as e:
            self.error.emit(str(e))
        finally:
            self.finished.emit()


# ── Main window ───────────────────────────────────────────────────────────────
class PspOlangEditor(QMainWindow):

    # Column indices
    COL_IDX   = 0
    COL_SBYTES = 1
    COL_SRC   = 2
    COL_TBYTES = 3
    COL_TRL   = 4

    def __init__(self, initial_path: str | None = None):
        super().__init__()
        self._olang      : OL.OlangFile | None = None
        self._path       : str | None = None
        self._trl        : list[str] = []    # parallel to olang.texts
        self._dirty      : bool = False
        self._cur        : int = -1
        self._loading    : bool = False
        self._worker     : TranslateWorker | None = None

        self.setWindowTitle("PSP Olang Editor")
        self.resize(1350, 860)
        self._build_ui()

        missing = _missing_deps()
        if missing:
            QMessageBox.warning(
                self, "Missing Packages",
                "Some packages are not installed:\n\n"
                + "\n".join(f"  • {p}" for p in missing)
                + "\n\nInstall with:\n  pip install " + " ".join(missing),
            )

        if initial_path:
            self._load(initial_path)

    # ── UI ────────────────────────────────────────────────────────────────────

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(5)

        # Row 1: file ops
        bar1 = QHBoxLayout()
        self.btn_open = QPushButton("📂  Open .olang")
        self.btn_save = QPushButton("💾  Save .olang")
        self.btn_save.setEnabled(False)

        self.overall_progress = QProgressBar()
        self.overall_progress.setFixedWidth(230)
        self.overall_progress.setFormat("%v / %m translated")
        self.overall_progress.hide()

        bar1.addWidget(self.btn_open)
        bar1.addWidget(self.btn_save)
        bar1.addStretch()
        bar1.addWidget(self.overall_progress)
        root.addLayout(bar1)

        self.btn_open.clicked.connect(self.open_olang)
        self.btn_save.clicked.connect(self.save_olang)

        # Row 2: translation ops
        bar2 = QHBoxLayout()

        tgt_label = QLabel("Translate →")
        self.combo_lang = QComboBox()
        self.combo_lang.addItem("Arabic  (for modding)", "ar")
        self.combo_lang.addItem("English  (JP analysis)", "en")
        self.combo_lang.setFixedWidth(210)

        self.btn_translate_all = QPushButton("🌐  Translate All Empty")
        self.btn_convert_all   = QPushButton("🔤  Convert All → Pres. Forms-B")
        self.btn_cancel        = QPushButton("✕  Cancel")
        self.btn_dup           = QPushButton("⬇  Copy Source → Translation")

        for b in (self.btn_translate_all, self.btn_convert_all,
                  self.btn_cancel, self.btn_dup):
            b.setEnabled(False)
        self.btn_cancel.hide()

        self.trans_progress = QProgressBar()
        self.trans_progress.setFixedWidth(180)
        self.trans_progress.setFormat("Translating %v / %m")
        self.trans_progress.hide()

        bar2.addWidget(tgt_label)
        bar2.addWidget(self.combo_lang)
        bar2.addSpacing(8)
        bar2.addWidget(self.btn_translate_all)
        bar2.addWidget(self.btn_convert_all)
        bar2.addWidget(self.btn_cancel)
        bar2.addSpacing(8)
        bar2.addWidget(self.btn_dup)
        bar2.addWidget(self.trans_progress)
        bar2.addStretch()
        root.addLayout(bar2)

        self.btn_translate_all.clicked.connect(self.translate_all_empty)
        self.btn_convert_all.clicked.connect(self.convert_all)
        self.btn_cancel.clicked.connect(self._cancel_translation)
        self.btn_dup.clicked.connect(self.duplicate_originals)

        # ── search bar (Ctrl+F) ──
        self._search_bar = QFrame()
        self._search_bar.setFrameShape(QFrame.Shape.StyledPanel)
        sl = QHBoxLayout(self._search_bar)
        sl.setContentsMargins(4, 2, 4, 2)
        sl.setSpacing(4)
        sl.addWidget(QLabel("🔍"))
        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText("Search…")
        self._search_input.setFixedWidth(260)
        self._search_input.textChanged.connect(lambda _: self._do_search(0))
        self._search_input.returnPressed.connect(lambda: self._do_search(1))
        sl.addWidget(self._search_input)
        self._search_scope = QComboBox()
        self._search_scope.addItem("Source",      "src")
        self._search_scope.addItem("Translation", "trl")
        self._search_scope.addItem("Both",        "both")
        self._search_scope.currentIndexChanged.connect(lambda _: self._do_search(0))
        sl.addWidget(self._search_scope)
        btn_prev = QPushButton("↑ Prev")
        btn_prev.setFixedWidth(60)
        btn_prev.clicked.connect(lambda: self._do_search(-1))
        sl.addWidget(btn_prev)
        btn_next = QPushButton("↓ Next")
        btn_next.setFixedWidth(60)
        btn_next.clicked.connect(lambda: self._do_search(1))
        sl.addWidget(btn_next)
        self._search_count = QLabel("")
        sl.addWidget(self._search_count)
        sl.addStretch()
        btn_close_s = QPushButton("✕")
        btn_close_s.setFixedWidth(28)
        btn_close_s.clicked.connect(self._hide_search)
        sl.addWidget(btn_close_s)
        self._search_bar.hide()
        root.addWidget(self._search_bar)

        # Splitter
        splitter = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(splitter)

        # Table
        self.table = _Table()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(
            ["#", "Src\nBytes", "Source Text", "Trl\nBytes", "Translation"]
        )
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(self.COL_IDX,    QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(self.COL_SBYTES, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(self.COL_SRC,    QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(self.COL_TBYTES, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(self.COL_TRL,    QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.itemSelectionChanged.connect(self._on_row_selected)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)
        self.table.copy_requested.connect(self._copy_translations)
        self.table.paste_requested.connect(self._paste_translations)
        splitter.addWidget(self.table)

        # Edit panel
        panel = QFrame()
        panel.setFrameShape(QFrame.Shape.StyledPanel)
        pl = QVBoxLayout(panel)
        pl.setContentsMargins(8, 6, 8, 6)
        pl.setSpacing(4)

        src_hdr = QHBoxLayout()
        lbl_src = QLabel("Source Text")
        lbl_src.setStyleSheet("font-weight:bold; color:#444;")
        self.lbl_src_bytes = QLabel("")
        self.lbl_src_bytes.setStyleSheet("color:#666;")
        src_hdr.addWidget(lbl_src)
        src_hdr.addWidget(self.lbl_src_bytes)
        src_hdr.addStretch()
        pl.addLayout(src_hdr)

        self.source_view = QTextEdit()
        self.source_view.setReadOnly(True)
        self.source_view.setFixedHeight(65)
        self.source_view.setStyleSheet("border:1px solid palette(mid);")
        pl.addWidget(self.source_view)

        trl_hdr = QHBoxLayout()
        self.lbl_trl = QLabel("Translation")
        self.lbl_trl.setStyleSheet("font-weight:bold; color:#444;")
        self.lbl_trl_bytes = QLabel("")
        self.lbl_trl_bytes.setStyleSheet("color:#666;")
        hint = QLabel(
            "<span style='color:#888;font-weight:normal;'>"
            "Ctrl+↑/↓ navigate · Ctrl+C copy · Ctrl+V paste</span>"
        )
        trl_hdr.addWidget(self.lbl_trl)
        trl_hdr.addWidget(self.lbl_trl_bytes)
        trl_hdr.addSpacing(20)
        trl_hdr.addWidget(hint)
        trl_hdr.addStretch()
        pl.addLayout(trl_hdr)

        self.trans_edit = QTextEdit()
        self.trans_edit.setFixedHeight(90)
        self.trans_edit.setFont(QFont("Arial", 13))
        self.trans_edit.setStyleSheet("border:1px solid palette(mid); padding:4px; font-size:13pt;")
        self.trans_edit.textChanged.connect(self._on_translation_changed)
        pl.addWidget(self.trans_edit)

        splitter.addWidget(panel)
        splitter.setSizes([540, 230])

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

        QShortcut(QKeySequence("Ctrl+O"),    self, self.open_olang)
        QShortcut(QKeySequence("Ctrl+S"),    self, self.save_olang)
        QShortcut(QKeySequence("Ctrl+Up"),   self, self._nav_up)
        QShortcut(QKeySequence("Ctrl+Down"), self, self._nav_down)
        QShortcut(QKeySequence("Ctrl+F"),    self, self._show_search)
        QShortcut(QKeySequence("Escape"),    self, self._hide_search)

        self._apply_lang_ui()
        self.combo_lang.currentIndexChanged.connect(self._apply_lang_ui)

    def _apply_lang_ui(self):
        is_arabic = self.combo_lang.currentData() == "ar"
        if is_arabic:
            self.trans_edit.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
            self.trans_edit.setPlaceholderText("اكتب الترجمة هنا…")
            self.lbl_trl.setText("Translation  (Arabic — RTL)")
            self.btn_convert_all.setEnabled(bool(self._olang))
        else:
            self.trans_edit.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
            self.trans_edit.setPlaceholderText("English meaning…")
            self.lbl_trl.setText("Translation  (English)")
            self.btn_convert_all.setEnabled(False)

    # ── File I/O ──────────────────────────────────────────────────────────────

    def open_olang(self):
        start = str(Path(self._path).parent) if self._path else ""
        path, _ = QFileDialog.getOpenFileName(
            self, "Open PSP Olang", start, "Olang files (*.olang)"
        )
        if path:
            self._load(path)

    def _load(self, path: str):
        try:
            self._olang = OL.read(path)
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Could not read olang:\n{e}")
            return

        self._path  = path
        self._trl   = [""] * len(self._olang.texts)
        self._dirty = False
        self._cur   = -1

        self._populate_table()
        for b in (self.btn_save, self.btn_translate_all,
                  self.btn_dup):
            b.setEnabled(True)
        self._apply_lang_ui()
        self.overall_progress.show()
        self._refresh_status()
        self.setWindowTitle(f"PSP Olang Editor — {Path(path).name}")
        self._loading = True
        self.source_view.clear()
        self.trans_edit.clear()
        self._loading = False

        info = (f"Loaded: {Path(path).name}  ·  "
                f"{len(self._olang.texts)} unique strings  ·  "
                f"{len(self._olang.entities)} entities  ·  "
                f"{len(self._olang.references)} references")
        self.status_bar.showMessage(info, 6000)

    def save_olang(self):
        if not self._olang or not self._path:
            return

        # Apply _trl back into olang.texts
        for i, text in enumerate(self._trl):
            if text.strip():
                self._olang.texts[i] = text

        try:
            OL.write(self._olang, self._path)
        except Exception as e:
            QMessageBox.critical(self, "Save Error", str(e))
            return

        self._dirty = False
        self._refresh_status()
        self.status_bar.showMessage(f"Saved → {self._path}", 4000)

    # ── Table ─────────────────────────────────────────────────────────────────

    def _populate_table(self):
        self._loading = True
        self.table.setRowCount(0)
        self.table.setRowCount(len(self._olang.texts))

        for i, src in enumerate(self._olang.texts):
            trl = self._trl[i]
            self._set_row(i, src, trl)

        self.table.resizeRowsToContents()
        self._loading = False
        self._refresh_progress()

    def _set_row(self, i: int, src: str, trl: str):
        sb = _byte_len(src)
        tb = _byte_len(trl)
        has = bool(trl.strip())

        num = QTableWidgetItem(str(i))
        num.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        num.setFlags(num.flags() & ~Qt.ItemFlag.ItemIsEditable)

        sb_item = QTableWidgetItem(str(sb))
        sb_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        sb_item.setFlags(sb_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

        src_item = QTableWidgetItem(src)
        src_item.setFlags(src_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

        tb_item = QTableWidgetItem(str(tb) if has else "")
        tb_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        tb_item.setFlags(tb_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

        trl_item = QTableWidgetItem(trl)
        trl_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        trl_item.setFlags(trl_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        trl_item.setForeground(_clr_translated() if has else _clr_untranslated())

        bg_row = _clr_row_done() if has else _clr_row_empty()
        bg_tb  = self._byte_bg(sb, tb) if has else _clr_byte_ok()

        for item in (num, sb_item, src_item):
            item.setBackground(bg_row)
        tb_item.setBackground(bg_tb)
        trl_item.setBackground(bg_row)

        self.table.setItem(i, self.COL_IDX,    num)
        self.table.setItem(i, self.COL_SBYTES, sb_item)
        self.table.setItem(i, self.COL_SRC,    src_item)
        self.table.setItem(i, self.COL_TBYTES, tb_item)
        self.table.setItem(i, self.COL_TRL,    trl_item)

    def _byte_bg(self, src_bytes: int, trl_bytes: int) -> QColor:
        if src_bytes == 0 or trl_bytes == 0:
            return _clr_byte_ok()
        ratio = trl_bytes / src_bytes
        if ratio > 1.5:
            return _clr_byte_over()
        if ratio > 1.0:
            return _clr_byte_warn()
        return _clr_byte_ok()

    def _update_row_visuals(self, i: int):
        src = self._olang.texts[i]
        trl = self._trl[i]
        self._set_row(i, src, trl)

    # ── Selection & edit panel ────────────────────────────────────────────────

    def _on_row_selected(self):
        if self._loading:
            return
        row = self.table.currentRow()
        if row < 0 or row >= len(self._olang.texts):
            return
        self._cur = row
        src = self._olang.texts[row]
        trl = self._trl[row]
        sb  = _byte_len(src)
        tb  = _byte_len(trl)

        self._loading = True
        self.source_view.setPlainText(src)
        self.lbl_src_bytes.setText(f"({sb} bytes)")
        self.trans_edit.setPlainText(trl)
        self._update_trl_byte_label(sb, tb)
        self._loading = False

    def _on_translation_changed(self):
        if self._loading or self._cur < 0:
            return
        text = self.trans_edit.toPlainText()
        self._trl[self._cur] = text
        self._update_row_visuals(self._cur)

        src = self._olang.texts[self._cur]
        sb  = _byte_len(src)
        tb  = _byte_len(text)
        self._update_trl_byte_label(sb, tb)

        self._dirty = True
        self._refresh_progress()
        self._refresh_status()

    def _update_trl_byte_label(self, src_bytes: int, trl_bytes: int):
        if trl_bytes == 0:
            self.lbl_trl_bytes.setText("")
            self.lbl_trl_bytes.setStyleSheet("color:#666;")
            return
        ratio = trl_bytes / src_bytes if src_bytes else 0
        label = f"({trl_bytes} bytes"
        if src_bytes:
            label += f" vs {src_bytes} src — {ratio:.1f}×"
        label += ")"
        if ratio > 1.5:
            colour = "#cc0000"
        elif ratio > 1.0:
            colour = "#aa6600"
        else:
            colour = "#1a7f1a"
        self.lbl_trl_bytes.setText(label)
        self.lbl_trl_bytes.setStyleSheet(f"color:{colour};font-weight:bold;")

    # ── Navigation ────────────────────────────────────────────────────────────

    def _nav_up(self):
        row = max(0, (self._cur if self._cur >= 0 else self.table.currentRow()) - 1)
        self.table.setCurrentCell(row, self.COL_SRC)
        self.trans_edit.setFocus()

    def _nav_down(self):
        n   = len(self._olang.texts) if self._olang else 0
        row = min(n - 1, (self._cur if self._cur >= 0 else self.table.currentRow()) + 1)
        self.table.setCurrentCell(row, self.COL_SRC)
        self.trans_edit.setFocus()

    # ── Copy / paste ──────────────────────────────────────────────────────────

    def _selected_rows(self) -> list[int]:
        return sorted(set(item.row() for item in self.table.selectedItems()))

    def _copy_translations(self):
        rows = self._selected_rows()
        if not rows:
            return
        QApplication.clipboard().setText("\n".join(self._trl[i] for i in rows))
        self.status_bar.showMessage(f"Copied {len(rows)} translation(s).", 3000)

    def _paste_translations(self):
        if self._cur < 0:
            return
        lines  = QApplication.clipboard().text().split("\n")
        pasted = 0
        for offset, line in enumerate(lines):
            target = self._cur + offset
            if target >= len(self._trl):
                break
            self._trl[target] = line
            self._update_row_visuals(target)
            pasted += 1
        self._loading = True
        self.trans_edit.setPlainText(self._trl[self._cur])
        self._loading = False
        self._dirty = True
        self._refresh_progress()
        self._refresh_status()
        self.status_bar.showMessage(f"Pasted {pasted} translation(s).", 3000)

    # ── Context menu ──────────────────────────────────────────────────────────

    def _show_context_menu(self, pos):
        rows = self._selected_rows()
        if not rows:
            return
        n    = len(rows)
        menu = QMenu(self)
        menu.addAction(
            f"🌐  Translate {n} row(s) → {self.combo_lang.currentText().split()[0]}",
            self._translate_selected,
        )
        is_arabic = self.combo_lang.currentData() == "ar"
        if is_arabic:
            menu.addAction(
                f"🔤  Convert {n} row(s) → Pres. Forms-B",
                self._convert_selected,
            )
        menu.addSeparator()
        menu.addAction(
            f"⬇  Copy source → translation  ({n} rows)",
            self._copy_src_selected,
        )
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ── Duplicate source ──────────────────────────────────────────────────────

    def duplicate_originals(self):
        count = 0
        for i, src in enumerate(self._olang.texts):
            if not self._trl[i].strip():
                self._trl[i] = src
                self._update_row_visuals(i)
                count += 1
        if count:
            self._loading = True
            if self._cur >= 0:
                self.trans_edit.setPlainText(self._trl[self._cur])
            self._loading = False
            self._dirty = True
            self._refresh_progress()
            self._refresh_status()
        self.status_bar.showMessage(
            f"Copied source → translation for {count} row(s).", 4000
        )

    def _copy_src_selected(self):
        for i in self._selected_rows():
            self._trl[i] = self._olang.texts[i]
            self._update_row_visuals(i)
        self._loading = True
        if self._cur >= 0:
            self.trans_edit.setPlainText(self._trl[self._cur])
        self._loading = False
        self._dirty = True
        self._refresh_progress()
        self._refresh_status()

    # ── Translation (background thread) ──────────────────────────────────────

    def translate_all_empty(self):
        jobs = [
            (i, src)
            for i, src in enumerate(self._olang.texts)
            if not self._trl[i].strip() and src.strip()
        ]
        if not jobs:
            self.status_bar.showMessage("No empty rows to translate.", 3000)
            return
        self._start_translation(jobs)

    def _translate_selected(self):
        jobs = [
            (i, self._olang.texts[i])
            for i in self._selected_rows()
            if self._olang.texts[i].strip()
        ]
        if jobs:
            self._start_translation(jobs)

    def _start_translation(self, jobs: list):
        try:
            import deep_translator  # noqa
        except ImportError:
            QMessageBox.warning(
                self, "Missing Package",
                "deep-translator is not installed.\n\nRun:\n  pip install deep-translator",
            )
            return

        target = self.combo_lang.currentData()   # "ar" or "en"
        self._worker = TranslateWorker(jobs, target)
        self._worker.row_done.connect(self._on_row_translated)
        self._worker.progress.connect(self._on_trans_progress)
        self._worker.error.connect(
            lambda msg: self.status_bar.showMessage(f"⚠ {msg}", 5000)
        )
        self._worker.finished.connect(self._on_translation_done)

        self.btn_translate_all.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_cancel.show()
        self.trans_progress.setMaximum(len(jobs))
        self.trans_progress.setValue(0)
        self.trans_progress.show()
        self._worker.start()

    def _on_row_translated(self, idx: int, text: str):
        self._trl[idx] = text
        self._update_row_visuals(idx)
        if idx == self._cur:
            self._loading = True
            self.trans_edit.setPlainText(text)
            self._loading = False
        self._dirty = True
        self._refresh_progress()
        self._refresh_status()

    def _on_trans_progress(self, done: int, total: int):
        self.trans_progress.setMaximum(total)
        self.trans_progress.setValue(done)
        self.status_bar.showMessage(f"Translating… {done}/{total}")

    def _on_translation_done(self):
        self.btn_translate_all.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.btn_cancel.hide()
        self.trans_progress.hide()
        self._worker = None
        self._refresh_status()
        self.status_bar.showMessage("Translation complete.", 4000)

    def _cancel_translation(self):
        if self._worker:
            self._worker.cancel()

    # ── Arabic reshaping ──────────────────────────────────────────────────────

    def convert_all(self):
        self._reshape(list(range(len(self._trl))))

    def _convert_selected(self):
        self._reshape(self._selected_rows())

    def _reshape(self, indices: list[int]):
        try:
            import arabic_reshaper
            from bidi.algorithm import get_display
        except ImportError:
            QMessageBox.warning(
                self, "Missing Package",
                "Run:\n  pip install arabic-reshaper python-bidi",
            )
            return
        count = 0
        for i in indices:
            if self._trl[i].strip():
                self._trl[i] = get_display(arabic_reshaper.reshape(self._trl[i]))
                self._update_row_visuals(i)
                count += 1
        if count and self._cur >= 0:
            self._loading = True
            self.trans_edit.setPlainText(self._trl[self._cur])
            self._loading = False
            self._dirty = True
            self._refresh_progress()
            self._refresh_status()
        self.status_bar.showMessage(f"Reshaped {count} translation(s).", 4000)

    # ── Progress & status ─────────────────────────────────────────────────────

    def _refresh_progress(self):
        if not self._olang:
            return
        done  = sum(1 for t in self._trl if t.strip())
        total = len(self._trl)
        self.overall_progress.setMaximum(total)
        self.overall_progress.setValue(done)

    def _refresh_status(self):
        if not self._path:
            self.status_bar.showMessage("No file open — Ctrl+O or 📂 Open .olang")
            return
        name  = Path(self._path).name
        dirty = " ●" if self._dirty else ""
        done  = sum(1 for t in self._trl if t.strip())
        total = len(self._trl)
        pct   = int(done / total * 100) if total else 0

        over  = sum(
            1 for i, t in enumerate(self._trl)
            if t.strip() and _byte_len(t) > _byte_len(self._olang.texts[i])
        )
        over_txt = f"  ⚠ {over} over-budget" if over else ""

        self.status_bar.showMessage(
            f"{name}{dirty}    {done}/{total} translated ({pct}%){over_txt}"
        )

    # ── Search (Ctrl+F) ───────────────────────────────────────────────────────

    def _show_search(self):
        self._search_bar.show()
        self._search_input.setFocus()
        self._search_input.selectAll()

    def _hide_search(self):
        self._search_bar.hide()
        self._search_count.setText("")
        self.table.setFocus()

    def _do_search(self, direction: int):
        """direction: 0=refresh, 1=next, -1=prev."""
        query = self._search_input.text().lower()
        if not query:
            self._search_count.setText("")
            return
        scope = self._search_scope.currentData()
        matches = []
        for i in range(self.table.rowCount()):
            src = (self.table.item(i, self.COL_SRC).text()
                   if self.table.item(i, self.COL_SRC) else "").lower()
            trl = (self.table.item(i, self.COL_TRL).text()
                   if self.table.item(i, self.COL_TRL) else "").lower()
            hit = (scope == "src"  and query in src) \
               or (scope == "trl"  and query in trl) \
               or (scope == "both" and (query in src or query in trl))
            if hit:
                matches.append(i)
        if not matches:
            self._search_count.setText("no matches")
            return
        cur = self.table.currentRow()
        if direction > 0:
            nxt = next((m for m in matches if m > cur), matches[0])
        elif direction < 0:
            prev = [m for m in matches if m < cur]
            nxt  = prev[-1] if prev else matches[-1]
        else:
            nxt = next((m for m in matches if m >= cur), matches[0])
        self.table.setCurrentCell(nxt, self.COL_SRC)
        self.table.scrollTo(self.table.model().index(nxt, 0))
        pos = matches.index(nxt) + 1
        self._search_count.setText(f"{pos} / {len(matches)}")

    # ── Close guard ───────────────────────────────────────────────────────────

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(2000)
        if self._dirty:
            reply = QMessageBox.question(
                self, "Unsaved Changes",
                "You have unsaved changes. Save before closing?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Save:
                self.save_olang()
                event.accept()
            elif reply == QMessageBox.StandardButton.Discard:
                event.accept()
            else:
                event.ignore()
        else:
            event.accept()


# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    win = PspOlangEditor(sys.argv[1] if len(sys.argv) > 1 else None)
    win.show()
    sys.exit(app.exec())
