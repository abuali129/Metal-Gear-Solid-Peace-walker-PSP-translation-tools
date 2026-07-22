"""
psp_studio_common.py — shared PySide6 widgets for the PSP translation studios.

Both psp_slot_translation_studio.py and psp_briefing_studio.py present the same
right-hand "source / editable translation" table. This module holds the two small
widgets they share so the behaviour stays identical:

  * MultilineDelegate — Translation-column cell editor built on QPlainTextEdit, so a
    hard line break can be inserted with Shift+Enter. Plain Enter commits and closes
    the editor (normal cell UX).
  * TransTable — a QTableWidget that emits copy_requested / paste_requested on
    Ctrl+C / Ctrl+V, but only when a cell editor is NOT open (so copy/paste inside an
    open editor behaves normally). The studio wires these to row-level clipboard I/O.

...plus the startup "load what you saved last time?" prompt both studios use
(saved_translations_summary / ask_load_saved).
"""
from datetime import datetime
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import (QTableWidget, QStyledItemDelegate, QPlainTextEdit,
                               QAbstractItemView, QMessageBox)
from PySide6.QtCore import Qt, Signal, QEvent
from PySide6.QtGui import QKeySequence, QTextCursor


# ── startup: offer to reload the project's saved translations ────────────────────
# Both studios default their Save to the project's translations/ folder, but neither
# used to READ it back on launch: you reopened the studio and your work looked gone
# until you remembered to Load it by hand. These two helpers drive the startup prompt.

def saved_translations_summary(path: Path) -> Optional[str]:
    """One-line description of what is saved at `path` — a CSV file (briefing) or a
    folder of CSVs (slot/stage) — or None when there is nothing worth loading.

    Deliberately does NOT parse the CSVs: this runs before the window is shown, and
    the projects hold ~700 files / multi-MB CSVs. The exact translation count comes
    from the load itself and lands in the status bar."""
    try:
        if path.is_file():
            st = path.stat()
            if st.st_size <= 0:
                return None
            what = f"{path.name}  ({st.st_size:,} bytes)"
        elif path.is_dir():
            files = list(path.rglob("*.csv"))
            if not files:
                return None
            st = path.stat()
            what = f"{len(files):,} CSV file(s) in {path.name}/"
        else:
            return None
        when = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        return f"{what}\nLast saved: {when}"
    except OSError:
        return None


def ask_load_saved(parent, path: Path, summary: str) -> bool:
    """Ask whether to load the saved translations described by `summary`.
    Returns True to load. Call before show(); `parent` may be None."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Question)
    box.setWindowTitle("Load saved translations?")
    box.setText("This project already has saved translations.")
    box.setInformativeText(f"{summary}\n\n{path}\n\nLoad them into the editor?")
    box.setStandardButtons(QMessageBox.Yes | QMessageBox.No)
    box.setDefaultButton(QMessageBox.Yes)
    box.button(QMessageBox.Yes).setText("Load")
    box.button(QMessageBox.No).setText("Start empty")
    return box.exec() == QMessageBox.Yes


class TransEditor(QPlainTextEdit):
    """The big translation box under the subtitle/olang table (both studios).
    Ctrl+↑ / Ctrl+↓ move to the previous / next row (the studio commits the current
    text first). Everything else — including plain Enter and Shift+Enter for newlines —
    behaves like a normal multi-line editor."""
    navigate = Signal(int)     # -1 = previous row, +1 = next row

    def keyPressEvent(self, event):
        if (event.modifiers() & Qt.ControlModifier) and event.key() in (Qt.Key_Up, Qt.Key_Down):
            self.navigate.emit(-1 if event.key() == Qt.Key_Up else 1)
            return
        super().keyPressEvent(event)


class MultilineDelegate(QStyledItemDelegate):
    """Translation-column editor: QPlainTextEdit with Shift+Enter = newline, Enter = commit."""

    def createEditor(self, parent, option, index):
        ed = QPlainTextEdit(parent)
        ed.setFrameShape(QPlainTextEdit.NoFrame)
        ed.installEventFilter(self)
        return ed

    def setEditorData(self, editor, index):
        editor.setPlainText(index.data(Qt.EditRole) or "")
        editor.moveCursor(QTextCursor.End)

    def setModelData(self, editor, model, index):
        model.setData(index, editor.toPlainText(), Qt.EditRole)

    def updateEditorGeometry(self, editor, option, index):
        editor.setGeometry(option.rect)

    def eventFilter(self, editor, event):
        if event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            if event.modifiers() & Qt.ShiftModifier:
                return False                       # let QPlainTextEdit insert a newline
            self.commitData.emit(editor)           # plain Enter → commit + close
            self.closeEditor.emit(editor)
            return True
        return super().eventFilter(editor, event)


class TransTable(QTableWidget):
    """QTableWidget with row-level Ctrl+C / Ctrl+V (suppressed while editing a cell)."""
    copy_requested = Signal()
    paste_requested = Signal()

    def keyPressEvent(self, event):
        if self.state() != QAbstractItemView.EditingState:
            if event.matches(QKeySequence.StandardKey.Copy):
                self.copy_requested.emit(); return
            if event.matches(QKeySequence.StandardKey.Paste):
                self.paste_requested.emit(); return
        super().keyPressEvent(event)
