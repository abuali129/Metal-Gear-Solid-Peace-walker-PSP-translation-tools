"""Shared 'Translator notes' viewer — renders TRANSLATOR_NOTES.md in an in-app dialog.

Used by the Hub (pw_mod_studio) and the SLOT studio so translators can pull up the
field-notes guide (EBOOT warnings, container breakdown, the SLOT page playbook) without
leaving the app. Falls back to opening the file externally if Qt's markdown render is off.
"""
import re
from pathlib import Path

from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QTextBrowser, QPushButton, QMessageBox,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl

NOTES_FILE = Path(__file__).resolve().parent / "TRANSLATOR_NOTES.md"

# QTextBrowser.setMarkdown can't parse <details>/<summary> — it silently drops the
# surrounding content. GitHub renders those as collapsible spoilers; for the in-app
# viewer we flatten each to a labelled inline line so the whole guide still renders.
_DETAILS = re.compile(r"<details>\s*<summary>.*?</summary>\s*(.*?)\s*</details>", re.DOTALL)


def _qt_markdown(md: str) -> str:
    md = _DETAILS.sub(lambda m: f"**⚠ Spoiler:** {m.group(1).strip()}", md)
    # A <br> inside a markdown table cell corrupts Qt's setMarkdown parser (it silently
    # drops scattered later paragraphs). GitHub needs the <br>; in-app we flatten it.
    return md.replace("<br>", " ")


class NotesDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Translator notes — read this first")
        self.resize(860, 680)
        lay = QVBoxLayout(self)

        self.view = QTextBrowser()
        self.view.setOpenExternalLinks(True)
        try:
            self.view.setMarkdown(_qt_markdown(NOTES_FILE.read_text(encoding="utf-8")))
        except Exception as e:  # noqa: BLE001 — render is best-effort; external open is the fallback
            self.view.setPlainText(f"Could not render {NOTES_FILE.name}:\n{e}")
        lay.addWidget(self.view)

        row = QHBoxLayout()
        btn_ext = QPushButton("Open in external viewer")
        btn_ext.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(NOTES_FILE))))
        row.addWidget(btn_ext)
        row.addStretch(1)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        row.addWidget(btn_close)
        lay.addLayout(row)


def show_translator_notes(parent=None):
    """Open the translator-notes guide in a modal viewer (or warn if it's missing)."""
    if not NOTES_FILE.exists():
        QMessageBox.information(
            parent, "Translator notes",
            f"Notes file not found:\n{NOTES_FILE}")
        return
    NotesDialog(parent).exec()
