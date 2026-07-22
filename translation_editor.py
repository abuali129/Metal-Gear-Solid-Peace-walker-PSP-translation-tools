"""
translation_editor.py — MGS: Peace Walker CSV translation editor
Dependencies: PySide6  deep-translator  arabic-reshaper  python-bidi
"""

import sys
import csv
import time
from pathlib import Path

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QTableWidget, QTableWidgetItem, QTextEdit, QLabel,
    QLineEdit, QFileDialog, QSplitter, QHeaderView, QStatusBar, QFrame,
    QProgressBar, QMenu, QMessageBox, QComboBox, QCheckBox,
)
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont, QColor, QKeySequence, QShortcut


# ── Palette-aware colours (computed after QApplication is ready) ──────────────
def _is_dark() -> bool:
    return QApplication.palette().base().color().lightness() < 128

def _clr_translated()   -> QColor: return QColor("#66cc66") if _is_dark() else QColor("#1a7f1a")
def _clr_untranslated() -> QColor: return QColor("#888888") if _is_dark() else QColor("#b0b0b0")
def _clr_row_empty()    -> QColor: return QColor(80, 60, 0, 70) if _is_dark() else QColor("#fff8e1")
def _clr_row_done()     -> QColor: return QColor(0, 0, 0, 0)    if _is_dark() else QColor("#ffffff")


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
    row_done = Signal(int, str)   # (row_index, translated_text)
    progress = Signal(int, int)   # (done, total)
    finished = Signal()
    error    = Signal(str)

    def __init__(self, jobs: list):
        super().__init__()
        self.jobs    = jobs        # [(row_idx, source_text), …]
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            from deep_translator import GoogleTranslator
            tr    = GoogleTranslator(source="en", target="ar")
            total = len(self.jobs)
            for done, (idx, text) in enumerate(self.jobs, 1):
                if self._cancel:
                    break
                if text.strip():
                    try:
                        result = tr.translate(text) or ""
                    except Exception as e:
                        result = ""
                        self.error.emit(f"Row {idx}: {e}")
                    self.row_done.emit(idx, result)
                self.progress.emit(done, total)
                time.sleep(0.08)          # gentle rate-limit
        except Exception as e:
            self.error.emit(str(e))
        finally:
            self.finished.emit()


# ── Main window ───────────────────────────────────────────────────────────────
class TranslationEditor(QMainWindow):

    def __init__(self, initial_path: str | None = None, default_dir: str | None = None,
                 project=None):
        super().__init__()
        self.csv_path    : str | None = None
        self.default_dir : str | None = default_dir
        self.project                  = project
        self.rows        : list[dict] = []
        self.dirty       : bool       = False
        self.current_row : int        = -1
        self._loading    : bool       = False
        self._worker     : TranslateWorker | None = None

        self.setWindowTitle("MGS:PW Translation Editor")
        self.resize(1300, 840)
        self._build_ui()
        self._warn_missing_deps()
        self._refresh_status()

        if initial_path:
            self._load(initial_path)

    # ── startup dep warning ───────────────────────────────────────────────────

    def _warn_missing_deps(self):
        missing = _missing_deps()
        if not missing:
            return
        QMessageBox.warning(
            self, "Missing Packages",
            "Some packages are not installed — affected features will be disabled:\n\n"
            + "\n".join(f"  • {p}" for p in missing)
            + "\n\nInstall with:\n  pip install " + " ".join(missing),
        )

    # ── UI construction ───────────────────────────────────────────────────────

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(5)

        # ── row 1: file ops ──
        bar1 = QHBoxLayout()
        self.btn_open = QPushButton("📂  Open CSV")
        self.btn_save = QPushButton("💾  Save CSV")
        self.btn_dup  = QPushButton("⬇  Duplicate Originals → Translation")
        self.btn_save.setEnabled(False)
        self.btn_dup.setEnabled(False)
        self.btn_open.clicked.connect(self.open_csv)
        self.btn_save.clicked.connect(self.save_csv)
        self.btn_dup.clicked.connect(self.duplicate_originals)

        self.overall_progress = QProgressBar()
        self.overall_progress.setFixedWidth(220)
        self.overall_progress.setFormat("%v / %m translated")
        self.overall_progress.hide()

        bar1.addWidget(self.btn_open)
        bar1.addWidget(self.btn_save)
        bar1.addSpacing(14)
        bar1.addWidget(self.btn_dup)
        bar1.addStretch()
        bar1.addWidget(self.overall_progress)
        root.addLayout(bar1)

        # ── row 2: translation / conversion ops ──
        bar2 = QHBoxLayout()
        self.btn_translate_all = QPushButton("🌐  Translate All Empty")
        self.btn_convert_all   = QPushButton("🔤  Convert All → Pres. Forms-B")
        self.btn_cancel        = QPushButton("✕  Cancel")
        for b in (self.btn_translate_all, self.btn_convert_all, self.btn_cancel):
            b.setEnabled(False)
        self.btn_cancel.hide()
        self.btn_translate_all.clicked.connect(self.translate_all_empty)
        self.btn_convert_all.clicked.connect(self.convert_all)
        self.btn_cancel.clicked.connect(self._cancel_translation)

        self.trans_progress = QProgressBar()
        self.trans_progress.setFixedWidth(180)
        self.trans_progress.setFormat("Translating %v / %m")
        self.trans_progress.hide()

        bar2.addWidget(self.btn_translate_all)
        bar2.addWidget(self.btn_convert_all)
        bar2.addWidget(self.btn_cancel)
        bar2.addWidget(self.trans_progress)
        bar2.addStretch()
        self.chk_formb_export = QCheckBox("Apply Form-B on export")
        self.btn_export_olang = QPushButton("📤  Export olang")
        self.btn_export_olang.setEnabled(False)
        self.btn_export_olang.clicked.connect(self.export_olang)
        bar2.addWidget(self.chk_formb_export)
        bar2.addWidget(self.btn_export_olang)
        root.addLayout(bar2)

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
        self._search_count.setStyleSheet("color:palette(mid);")
        sl.addWidget(self._search_count)
        sl.addStretch()
        btn_close_s = QPushButton("✕")
        btn_close_s.setFixedWidth(28)
        btn_close_s.clicked.connect(self._hide_search)
        sl.addWidget(btn_close_s)
        self._search_bar.hide()
        root.addWidget(self._search_bar)

        # ── splitter ──
        splitter = QSplitter(Qt.Orientation.Vertical)
        root.addWidget(splitter)

        # Table
        self.table = _Table()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(["#", "Source Text", "Translation"])
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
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

        lbl_src = QLabel("Source Text (read-only)")
        lbl_src.setStyleSheet("font-weight:bold; color:#444;")
        self.source_view = QTextEdit()
        self.source_view.setReadOnly(True)
        self.source_view.setFixedHeight(70)
        self.source_view.setStyleSheet("border:1px solid palette(mid);")

        lbl_trl = QLabel("Translation  (Arabic — RTL)    "
                         "<span style='color:#888;font-weight:normal;'>"
                         "Ctrl+↑/↓ navigate · Ctrl+C copy selected · Ctrl+V paste</span>")
        lbl_trl.setStyleSheet("font-weight:bold; color:#444;")
        self.trans_edit = QTextEdit()
        self.trans_edit.setFixedHeight(90)
        self.trans_edit.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.trans_edit.setFont(QFont("Arial", 13))
        self.trans_edit.setStyleSheet("border:1px solid palette(mid); padding:4px; font-size:13pt;")
        self.trans_edit.setPlaceholderText("اكتب الترجمة هنا…")
        self.trans_edit.textChanged.connect(self._on_translation_changed)

        pl.addWidget(lbl_src)
        pl.addWidget(self.source_view)
        pl.addWidget(lbl_trl)
        pl.addWidget(self.trans_edit)
        splitter.addWidget(panel)
        splitter.setSizes([530, 230])

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

        # ── global shortcuts ──
        QShortcut(QKeySequence("Ctrl+O"),    self, self.open_csv)
        QShortcut(QKeySequence("Ctrl+S"),    self, self.save_csv)
        QShortcut(QKeySequence("Ctrl+Up"),   self, self._nav_up)
        QShortcut(QKeySequence("Ctrl+Down"), self, self._nav_down)
        QShortcut(QKeySequence("Ctrl+F"),    self, self._show_search)
        QShortcut(QKeySequence("Escape"),    self, self._hide_search)

    # ── file I/O ──────────────────────────────────────────────────────────────

    def open_csv(self):
        start = str(Path(self.csv_path).parent) if self.csv_path else (self.default_dir or "")
        path, _ = QFileDialog.getOpenFileName(
            self, "Open Translation CSV", start, "CSV files (*.csv)"
        )
        if path:
            self._load(path)

    def _load(self, path: str):
        self.rows = []
        with open(path, "r", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                self.rows.append(dict(row))
        self.csv_path    = path
        self.dirty       = False
        self.current_row = -1
        self._populate_table()
        for b in (self.btn_save, self.btn_dup, self.btn_translate_all,
                  self.btn_convert_all, self.btn_export_olang):
            b.setEnabled(True)
        self.overall_progress.show()
        self._refresh_status()
        self.setWindowTitle(f"MGS:PW Translation Editor — {Path(path).name}")
        self._loading = True
        self.source_view.clear()
        self.trans_edit.clear()
        self._loading = False

    def export_olang(self):
        """Rebuild an .olang from the open CSV (using the game's olang as template) and write
        it to the project's build/ folder. Optionally reshape Arabic to Presentation Forms-B."""
        if not self.csv_path or not self.rows:
            self.status_bar.showMessage("Open a CSV first.", 4000); return
        if not self.project:
            QMessageBox.warning(self, "No project",
                "Export olang needs a project — launch this editor from the Hub.")
            return
        from pathlib import Path as _P
        stem = _P(self.csv_path).stem
        template = None
        cands = [self.project.menu_extract_dir / f"{stem}.olang"]
        try:
            cands.append(self.project.game.menu_text_dir / f"{stem}.olang")
        except Exception:
            pass
        for c in cands:
            if c.exists():
                template = c; break
        if template is None:
            QMessageBox.warning(self, "No source olang",
                f"Couldn't find a source '{stem}.olang' in the project's menu folder or the "
                f"game's MLG\\Text. Export olang is for menu CSVs.")
            return
        self.save_csv()                                  # persist current edits first
        rows = [dict(r) for r in self.rows]
        if self.chk_formb_export.isChecked():
            try:
                import arabic_forms
                for r in rows:
                    t = r.get("translation", "")
                    if t.strip():
                        r["translation"] = arabic_forms.shape(t)
            except Exception as e:                       # noqa: BLE001
                QMessageBox.warning(self, "Form-B unavailable", str(e)); return
        import olang as _olang, tempfile
        tmp = _P(tempfile.gettempdir()) / f"_pw_export_{stem}.csv"
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader(); w.writerows(rows)
        try:
            o = _olang.read(str(template))
            _olang.import_csv(o, str(tmp))
            out_dir = self.project.menu_build_dir
            out_dir.mkdir(parents=True, exist_ok=True)
            out = out_dir / f"{stem}.olang"
            _olang.write(o, str(out))
        except Exception as e:                           # noqa: BLE001
            QMessageBox.critical(self, "Export failed", str(e)); return
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        QMessageBox.information(self, "Exported olang",
            f"Wrote:\n{out}\n\nForm-B: {self.chk_formb_export.isChecked()}\n"
            f"(install: copy into USRDIR\\MLG\\Text)")
        self.status_bar.showMessage(f"Exported → {out}", 6000)

    def save_csv(self):
        if not self.csv_path or not self.rows:
            return
        fieldnames = list(self.rows[0].keys())
        with open(self.csv_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(self.rows)
        self.dirty = False
        self._refresh_status()
        self.status_bar.showMessage(f"Saved → {self.csv_path}", 4000)

    # ── table ─────────────────────────────────────────────────────────────────

    def _populate_table(self):
        self._loading = True
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.rows))
        for i, row in enumerate(self.rows):
            src = row.get("source_text", "")
            trl = row.get("translation", "")
            has = bool(trl.strip())

            num = QTableWidgetItem(str(i + 1))
            num.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            num.setFlags(num.flags() & ~Qt.ItemFlag.ItemIsEditable)

            src_item = QTableWidgetItem(src)
            src_item.setFlags(src_item.flags() & ~Qt.ItemFlag.ItemIsEditable)

            trl_item = QTableWidgetItem(trl)
            trl_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            trl_item.setFlags(trl_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            trl_item.setForeground(_clr_translated() if has else _clr_untranslated())

            bg = _clr_row_done() if has else _clr_row_empty()
            for item in (num, src_item, trl_item):
                item.setBackground(bg)

            self.table.setItem(i, 0, num)
            self.table.setItem(i, 1, src_item)
            self.table.setItem(i, 2, trl_item)

        self.table.resizeRowsToContents()
        self._loading = False
        self._refresh_progress()

    def _update_row_visuals(self, i: int):
        trl = self.rows[i].get("translation", "")
        has = bool(trl.strip())
        bg  = _clr_row_done() if has else _clr_row_empty()
        fg  = _clr_translated() if has else _clr_untranslated()
        if item := self.table.item(i, 2):
            item.setText(trl)
            item.setForeground(fg)
        for col in range(3):
            if cell := self.table.item(i, col):
                cell.setBackground(bg)

    # ── selection & edit panel ────────────────────────────────────────────────

    def _on_row_selected(self):
        if self._loading:
            return
        row_idx = self.table.currentRow()
        if row_idx < 0 or row_idx >= len(self.rows):
            return
        self.current_row = row_idx
        self._loading = True
        self.source_view.setPlainText(self.rows[row_idx].get("source_text", ""))
        self.trans_edit.setPlainText(self.rows[row_idx].get("translation", ""))
        self._loading = False

    def _on_translation_changed(self):
        if self._loading or self.current_row < 0:
            return
        text = self.trans_edit.toPlainText()
        self.rows[self.current_row]["translation"] = text
        self._update_row_visuals(self.current_row)
        self.dirty = True
        self._refresh_progress()
        self._refresh_status()

    def _refresh_panel(self):
        if self.current_row < 0:
            return
        self._loading = True
        self.trans_edit.setPlainText(
            self.rows[self.current_row].get("translation", "")
        )
        self._loading = False

    # ── navigation ────────────────────────────────────────────────────────────

    def _nav_up(self):
        row = max(0, (self.current_row if self.current_row >= 0
                      else self.table.currentRow()) - 1)
        self.table.setCurrentCell(row, 1)
        self.table.scrollTo(self.table.model().index(row, 0))
        self.trans_edit.setFocus()
        self.trans_edit.moveCursor(self.trans_edit.textCursor().MoveOperation.End)

    def _nav_down(self):
        row = min(len(self.rows) - 1,
                  (self.current_row if self.current_row >= 0
                   else self.table.currentRow()) + 1)
        self.table.setCurrentCell(row, 1)
        self.table.scrollTo(self.table.model().index(row, 0))
        self.trans_edit.setFocus()
        self.trans_edit.moveCursor(self.trans_edit.textCursor().MoveOperation.End)

    # ── copy / paste (multi-row translations) ─────────────────────────────────

    def _selected_row_indices(self) -> list[int]:
        return sorted(set(item.row() for item in self.table.selectedItems()))

    def _copy_translations(self):
        indices = self._selected_row_indices()
        if not indices:
            return
        lines = [self.rows[i].get("translation", "") for i in indices]
        QApplication.clipboard().setText("\n".join(lines))
        self.status_bar.showMessage(
            f"Copied {len(lines)} translation(s) to clipboard.", 3000
        )

    def _paste_translations(self):
        if self.current_row < 0:
            return
        lines = QApplication.clipboard().text().split("\n")
        pasted = 0
        for offset, line in enumerate(lines):
            target = self.current_row + offset
            if target >= len(self.rows):
                break
            self.rows[target]["translation"] = line
            self._update_row_visuals(target)
            pasted += 1
        self._refresh_panel()
        self.dirty = True
        self._refresh_progress()
        self._refresh_status()
        self.status_bar.showMessage(f"Pasted {pasted} translation(s).", 3000)

    # ── context menu ──────────────────────────────────────────────────────────

    def _show_context_menu(self, pos):
        indices = self._selected_row_indices()
        if not indices:
            return
        n = len(indices)
        menu = QMenu(self)
        menu.addAction(
            f"🌐  Translate {n} selected row(s)",
            self._translate_selected,
        )
        menu.addAction(
            f"🔤  Convert {n} selected row(s) → Pres. Forms-B",
            self._convert_selected,
        )
        menu.addSeparator()
        menu.addAction(
            f"⬇  Copy original → translation  ({n} rows)",
            self._copy_original_selected,
        )
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ── duplicate originals ───────────────────────────────────────────────────

    def duplicate_originals(self):
        count = 0
        for i, row in enumerate(self.rows):
            if not row.get("translation", "").strip():
                row["translation"] = row.get("source_text", "")
                self._update_row_visuals(i)
                count += 1
        if count:
            self._refresh_panel()
            self.dirty = True
            self._refresh_progress()
            self._refresh_status()
        self.status_bar.showMessage(
            f"Filled {count} empty translation field(s) with source text.", 4000
        )

    def _copy_original_selected(self):
        count = 0
        for i in self._selected_row_indices():
            self.rows[i]["translation"] = self.rows[i].get("source_text", "")
            self._update_row_visuals(i)
            count += 1
        if count:
            self._refresh_panel()
            self.dirty = True
            self._refresh_progress()
            self._refresh_status()
        self.status_bar.showMessage(
            f"Copied original → translation for {count} row(s).", 3000
        )

    # ── translation (background thread) ──────────────────────────────────────

    def translate_all_empty(self):
        jobs = [
            (i, row["source_text"])
            for i, row in enumerate(self.rows)
            if not row.get("translation", "").strip()
               and row.get("source_text", "").strip()
        ]
        if not jobs:
            self.status_bar.showMessage("No empty rows to translate.", 3000)
            return
        self._start_translation(jobs)

    def _translate_selected(self):
        jobs = [
            (i, self.rows[i]["source_text"])
            for i in self._selected_row_indices()
            if self.rows[i].get("source_text", "").strip()
        ]
        if jobs:
            self._start_translation(jobs)

    def _start_translation(self, jobs: list):
        try:
            import deep_translator  # noqa — availability check
        except ImportError:
            QMessageBox.warning(
                self, "Missing Package",
                "deep-translator is not installed.\n\nRun:\n  pip install deep-translator",
            )
            return

        self._worker = TranslateWorker(jobs)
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

    def _on_row_translated(self, row_idx: int, text: str):
        self.rows[row_idx]["translation"] = text
        self._update_row_visuals(row_idx)
        if row_idx == self.current_row:
            self._refresh_panel()
        self.dirty = True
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
            self.status_bar.showMessage("Cancelling…", 3000)

    # ── Arabic Presentation Forms-B reshaping ─────────────────────────────────

    def convert_all(self):
        self._reshape_rows(list(range(len(self.rows))), "all rows")

    def _convert_selected(self):
        indices = self._selected_row_indices()
        self._reshape_rows(indices, f"{len(indices)} row(s)")

    def _reshape_rows(self, indices: list[int], label: str):
        try:
            import arabic_forms
            if not arabic_forms.AVAILABLE:
                raise ImportError
        except ImportError:
            QMessageBox.warning(
                self, "Missing Package",
                "arabic-reshaper or python-bidi is not installed.\n\n"
                "Run:\n  pip install arabic-reshaper python-bidi",
            )
            return

        count = 0
        for i in indices:
            trl = self.rows[i].get("translation", "")
            if not trl.strip():
                continue
            # keep harakat (-> Form-B) + punctuation (-> carriers); see arabic_forms.py
            self.rows[i]["translation"] = arabic_forms.shape(trl)
            self._update_row_visuals(i)
            count += 1

        if count:
            self._refresh_panel()
            self.dirty = True
            self._refresh_progress()
            self._refresh_status()

        self.status_bar.showMessage(
            f"Reshaped {count} translation(s) → Arabic Pres. Forms-B  ({label}).", 4000
        )

    # ── progress & status ─────────────────────────────────────────────────────

    def _refresh_progress(self):
        if not self.rows:
            return
        done  = sum(1 for r in self.rows if r.get("translation", "").strip())
        total = len(self.rows)
        self.overall_progress.setMaximum(total)
        self.overall_progress.setValue(done)

    def _refresh_status(self):
        if not self.csv_path:
            self.status_bar.showMessage("No file open — Ctrl+O or 📂 Open CSV")
            return
        name  = Path(self.csv_path).name
        dirty = " ●" if self.dirty else ""
        done  = sum(1 for r in self.rows if r.get("translation", "").strip())
        total = len(self.rows)
        pct   = int(done / total * 100) if total else 0
        self.status_bar.showMessage(
            f"{name}{dirty}    {done}/{total} translated ({pct}%)"
        )

    # ── search (Ctrl+F) ───────────────────────────────────────────────────────

    def _show_search(self):
        self._search_bar.show()
        self._search_input.setFocus()
        self._search_input.selectAll()

    def _hide_search(self):
        self._search_bar.hide()
        self._search_count.setText("")
        self.table.setFocus()

    def _do_search(self, direction: int):
        """direction: 0=refresh matches, 1=next, -1=prev."""
        query = self._search_input.text().lower()
        if not query:
            self._search_count.setText("")
            return
        scope = self._search_scope.currentData()
        matches = []
        for i in range(self.table.rowCount()):
            src = (self.table.item(i, 1).text() if self.table.item(i, 1) else "").lower()
            trl = (self.table.item(i, 2).text() if self.table.item(i, 2) else "").lower()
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
        self.table.setCurrentCell(nxt, 1)
        self.table.scrollTo(self.table.model().index(nxt, 0))
        pos = matches.index(nxt) + 1
        self._search_count.setText(f"{pos} / {len(matches)}")

    # ── close guard ──────────────────────────────────────────────────────────

    def closeEvent(self, event):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(2000)
        if self.dirty:
            reply = QMessageBox.question(
                self, "Unsaved Changes",
                "You have unsaved changes. Save before closing?",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel,
            )
            if reply == QMessageBox.StandardButton.Save:
                self.save_csv()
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
    # Project-aware launch: ignore Hub flags (--project/--mode) when picking the file to
    # open, and default the open dialog to the project's menu translations folder.
    _initial, _ddir, _proj = None, None, None
    try:
        import pw_project as _pwp
        _proj, _ = _pwp.project_from_argv()
        _rest, _skip = [], False
        for _a in sys.argv[1:]:
            if _skip:
                _skip = False; continue
            if _a in ("--project", "--mode"):
                _skip = True; continue
            if _a.startswith("--"):
                continue
            _rest.append(_a)
        _initial = _rest[0] if _rest else None
        if _proj is not None:
            _ddir = str(_proj.menu_tr_dir)
    except Exception:
        _initial = sys.argv[1] if len(sys.argv) > 1 else None
    win = TranslationEditor(_initial, _ddir, _proj)
    win.show()
    sys.exit(app.exec())
