"""
psp_mod_studio.py — PSP Mod Studio **Hub** (PSP counterpart of pw_mod_studio.py).

First-run wizard (pick/create a project → pick the PSP game folder, auto-detected & validated)
and a dashboard showing the detected game files + per-channel status, launching the studios and
the extract/build/install panels with the active project.

Sits entirely on psp_project — it only READS the game folder and writes inside the project.

Run:  python psp_mod_studio.py            (opens last project, or the first-run wizard)
      python psp_mod_studio.py --project <folder>
"""
from __future__ import annotations

import sys
import subprocess
from pathlib import Path
from typing import Optional

from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QPushButton, QLineEdit, QFileDialog, QDialog, QDialogButtonBox,
    QScrollArea, QGroupBox, QListWidget, QListWidgetItem, QMessageBox, QSizePolicy,
)
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QFont, QAction, QDesktopServices

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P
import psp_extract_panel
import psp_build_panel
import psp_import_panel
import psp_texture_panel
import psp_font_panel
import pw_notes

OK_COLOR = "#2e7d32"
BAD_COLOR = "#c62828"
WARN_COLOR = "#e65100"

# Studios (launched standalone; project handed over via the active-project pointer + --project).
STUDIOS = [
    ("psp_briefing_studio.py", [], "Briefing Studio", "briefing",
     "Translate BRIEFING.DAT (grow mode — unlimited text)"),
    ("psp_slot_translation_studio.py", ["--mode", "slot"], "SLOT Translation", "slot",
     "Translate SLOT.DAT menu/UI olang sub-files"),
    ("psp_slot_translation_studio.py", ["--mode", "stage"], "STAGEDAT Translation", "stagedat",
     "Translate STAGEDAT .dar olang / ohd (in-mission text)"),
    ("translation_editor.py", [], "Single-Olang Editor", None,
     "Translate one .olang file via CSV"),
]


def _pythonw() -> str:
    cand = Path(sys.executable).with_name("pythonw.exe")
    return str(cand) if cand.exists() else sys.executable


def launch_studio(script: str, extra: list, proj: "P.Project", parent: QWidget) -> None:
    P.set_active_project(proj.root)
    target = Path(__file__).resolve().parent / script
    if not target.exists():
        QMessageBox.critical(parent, "Missing tool",
                             f"Not found:\n{target}\n\n(This studio may not be built yet.)")
        return
    try:
        subprocess.Popen([_pythonw(), str(target), "--project", str(proj.root), *extra],
                         cwd=str(target.parent))
    except Exception as e:                                # noqa: BLE001
        QMessageBox.critical(parent, "Launch failed", f"{script}\n\n{e}")


def _line(text: str, color: str = "") -> QLabel:
    lab = QLabel(text)
    if color:
        lab.setStyleSheet(f"color:{color};")
    return lab


# ── New-project dialog ──────────────────────────────────────────────────────
class NewProjectDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("New PSP Project")
        self.setMinimumWidth(620)
        self.project: Optional[P.Project] = None
        self._game: Optional[P.PspGameFiles] = None

        form = QGridLayout(self)
        form.addWidget(QLabel("Project name:"), 0, 0)
        self.name_edit = QLineEdit("My PSP Translation")
        form.addWidget(self.name_edit, 0, 1, 1, 2)

        form.addWidget(QLabel("Create in folder:"), 1, 0)
        self.loc_edit = QLineEdit()
        form.addWidget(self.loc_edit, 1, 1)
        b1 = QPushButton("Browse…"); b1.clicked.connect(self._browse_loc)
        form.addWidget(b1, 1, 2)

        form.addWidget(QLabel("Game folder:"), 2, 0)
        self.game_edit = QLineEdit()
        self.game_edit.textChanged.connect(self._check_game)
        form.addWidget(self.game_edit, 2, 1)
        b2 = QPushButton("Browse…"); b2.clicked.connect(self._browse_game)
        form.addWidget(b2, 2, 2)

        self.game_status = _line("Point at the PSP_GAME folder, its USRDIR, or the ISO root.", "#777")
        self.game_status.setWordWrap(True)
        form.addWidget(self.game_status, 3, 1, 1, 2)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self._create)
        self.buttons.rejected.connect(self.reject)
        form.addWidget(self.buttons, 4, 0, 1, 3)
        self._refresh_ok()

    def _browse_loc(self):
        d = QFileDialog.getExistingDirectory(self, "Choose where to create the project")
        if d:
            self.loc_edit.setText(d); self._refresh_ok()

    def _browse_game(self):
        d = QFileDialog.getExistingDirectory(self, "Choose the PSP game folder")
        if d:
            self.game_edit.setText(d)

    def _check_game(self):
        path = self.game_edit.text().strip()
        self._game = P.detect_game(path) if path else None
        if self._game is None:
            self.game_status.setText("✗ No PSP game here (need a USRDIR with SLOT.DAT + SLOT.KEY).")
            self.game_status.setStyleSheet(f"color:{BAD_COLOR};")
        else:
            g = self._game
            miss = g.missing()
            primary = "" if g.is_primary() else "  ⚠ not ULUS10509 (allowed, but untested)"
            extra = ("  ⚠ missing: " + ", ".join(miss)) if miss else ""
            self.game_status.setText(
                f"✓ {g.title_id} — {g.title or '?'} (v{g.app_ver or '?'}){primary}{extra}")
            self.game_status.setStyleSheet(f"color:{OK_COLOR if not miss else WARN_COLOR};")
        self._refresh_ok()

    def _refresh_ok(self):
        ok = bool(self.name_edit.text().strip()) and bool(self.loc_edit.text().strip()) \
            and self._game is not None
        btn = self.buttons.button(QDialogButtonBox.Ok)
        if btn:
            btn.setEnabled(ok)

    def _create(self):
        name = self.name_edit.text().strip()
        root = Path(self.loc_edit.text().strip()) / name
        if root.exists() and any(root.iterdir()):
            if (root / "project.json").exists():
                QMessageBox.warning(self, "Exists", "A project already exists there. Use Open instead.")
                return
            r = QMessageBox.question(self, "Folder not empty",
                                     f"{root} is not empty. Create the project here anyway?")
            if r != QMessageBox.Yes:
                return
        try:
            self.project = P.Project.create(root, self._game, name)
            P.set_active_project(self.project.root)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Create failed", str(e))
            return
        self.accept()


# ── Startup picker ──────────────────────────────────────────────────────────
class StartupDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("PSP Mod Studio")
        self.setMinimumWidth(520)
        self.project: Optional[P.Project] = None

        lay = QVBoxLayout(self)
        title = QLabel("PSP Mod Studio")
        f = QFont(); f.setPointSize(16); f.setBold(True); title.setFont(f)
        lay.addWidget(title)
        lay.addWidget(_line("Open a translation project, or create a new one.", "#777"))

        row = QHBoxLayout()
        bnew = QPushButton("New Project…"); bnew.clicked.connect(self._new)
        bopen = QPushButton("Open Project…"); bopen.clicked.connect(self._open)
        row.addWidget(bnew); row.addWidget(bopen); row.addStretch(1)
        lay.addLayout(row)

        lay.addWidget(_line("Recent:", "#777"))
        self.recent = QListWidget()
        for p in P.recent_projects():
            it = QListWidgetItem(f"{p.name}    —    {p}")
            it.setData(Qt.UserRole, str(p))
            self.recent.addItem(it)
        self.recent.itemDoubleClicked.connect(self._open_recent)
        lay.addWidget(self.recent)

        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _new(self):
        dlg = NewProjectDialog(self)
        if dlg.exec() == QDialog.Accepted and dlg.project:
            self.project = dlg.project; self.accept()

    def _open(self):
        d = QFileDialog.getExistingDirectory(self, "Open project folder")
        if not d:
            return
        if not (Path(d) / "project.json").exists():
            QMessageBox.warning(self, "Not a project", "No project.json in that folder.")
            return
        try:
            self.project = P.Project.open(d)
            P.set_active_project(self.project.root); self.accept()
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Open failed", str(e))

    def _open_recent(self, item: QListWidgetItem):
        d = item.data(Qt.UserRole)
        try:
            self.project = P.Project.open(d)
            P.set_active_project(self.project.root); self.accept()
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "Open failed", str(e))


def pick_project(parent=None) -> Optional["P.Project"]:
    dlg = StartupDialog(parent)
    return dlg.project if dlg.exec() == QDialog.Accepted else None


# ── Hub dashboard ───────────────────────────────────────────────────────────
class HubWindow(QMainWindow):
    def __init__(self, proj: "P.Project"):
        super().__init__()
        self.proj = proj
        self.setWindowTitle(f"PSP Mod Studio — {proj.data.get('name','')}")
        self.resize(940, 700)
        self._build_menu()
        self._build_ui()

    def _build_menu(self):
        m = self.menuBar().addMenu("&Project")
        a_switch = QAction("Switch / New project…", self); a_switch.triggered.connect(self._switch)
        a_folder = QAction("Open project folder", self); a_folder.triggered.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.proj.root))))
        a_refresh = QAction("Refresh", self); a_refresh.triggered.connect(self._refresh)
        a_quit = QAction("Quit", self); a_quit.triggered.connect(self.close)
        for a in (a_switch, a_folder, a_refresh):
            m.addAction(a)
        m.addSeparator(); m.addAction(a_quit)

    def _build_ui(self):
        scroll = QScrollArea(); scroll.setWidgetResizable(True)
        host = QWidget(); self.col = QVBoxLayout(host)
        self.col.setContentsMargins(16, 16, 16, 16); self.col.setSpacing(14)
        scroll.setWidget(host)
        self.setCentralWidget(scroll)
        self._populate()

    def _populate(self):
        while self.col.count():
            it = self.col.takeAt(0)
            if it.widget():
                it.widget().deleteLater()

        try:
            g = self.proj.game
            game_ok = True
        except Exception as e:  # noqa: BLE001
            self.col.addWidget(_line(f"⚠ Game folder unavailable: {e}", BAD_COLOR))
            g = None; game_ok = False

        head = QLabel(self.proj.data.get("name", "project"))
        hf = QFont(); hf.setPointSize(15); hf.setBold(True); head.setFont(hf)
        self.col.addWidget(head)
        if game_ok:
            badge = f"{g.title_id} — {g.title or '?'} (v{g.app_ver or '?'})"
            self.col.addWidget(_line(badge if g.is_primary()
                                     else badge + "   ⚠ not ULUS10509 (untested)",
                                     OK_COLOR if g.is_primary() else WARN_COLOR))
        self.col.addWidget(_line(str(self.proj.root), "#777"))

        nrow = QHBoxLayout()
        btn_notes = QPushButton("📖  Translator notes")
        btn_notes.setToolTip("Field notes — EBOOT limits, container breakdown & the SLOT page playbook")
        btn_notes.clicked.connect(lambda: pw_notes.show_translator_notes(self))
        nrow.addWidget(btn_notes); nrow.addStretch(1)
        self.col.addLayout(nrow)

        if game_ok:
            self.col.addWidget(self._game_files_group(g))
        self.col.addWidget(self._studios_group())
        self.col.addWidget(self._panels_group())
        self.col.addWidget(self._channels_group())
        self.col.addStretch(1)

    def _game_files_group(self, g) -> QGroupBox:
        box = QGroupBox("Detected game files"); grid = QGridLayout(box)
        rows = [
            ("SLOT", [g.slot_dat, g.slot_key], "menu/UI text (olang)"),
            ("STAGEDAT", [g.stagedat_pdt], "in-mission text + assets (.dar/.qar)"),
            ("BRIEFING", [g.briefing_dat], "briefing dialogue"),
            ("EBOOT", [g.eboot], "SYSDIR/EBOOT.BIN (not patched on PSP)"),
            ("VOICEBF", [g.voicebf_pdt], ""),
        ]
        for r, (label, paths, note) in enumerate(rows):
            ok = all(p.exists() for p in paths)
            grid.addWidget(_line(("✓" if ok else "✗"), OK_COLOR if ok else BAD_COLOR), r, 0)
            grid.addWidget(QLabel(label), r, 1)
            grid.addWidget(_line(note, "#777"), r, 2)
            pth = _line(str(paths[0]), "#999"); pth.setWordWrap(True)
            pth.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            grid.addWidget(pth, r, 3)
        grid.setColumnStretch(3, 1)
        return box

    def _channels_group(self) -> QGroupBox:
        box = QGroupBox("Channel status"); grid = QGridLayout(box)
        cols = ["extracted", "translated", "built", "installed"]
        grid.addWidget(_line("channel", "#777"), 0, 0)
        for c, name in enumerate(cols):
            grid.addWidget(_line(name, "#777"), 0, c + 1)
        for r, ch in enumerate(P.CHANNELS, start=1):
            st = self.proj.get_status(ch)
            grid.addWidget(QLabel(ch), r, 0)
            for c, key in enumerate(cols):
                done = bool(st.get(key))
                grid.addWidget(_line("✓" if done else "—", OK_COLOR if done else "#aaa"), r, c + 1)
        return box

    def _studios_group(self) -> QGroupBox:
        box = QGroupBox("Translate"); lay = QVBoxLayout(box)
        for script, extra, title, req, desc in STUDIOS:
            row = QHBoxLayout()
            b = QPushButton(title); b.setMinimumWidth(230)
            ready = (req is None) or bool(self.proj.get_status(req).get("extracted"))
            b.setEnabled(ready)
            if ready:
                b.clicked.connect(lambda _=False, s=script, x=extra:
                                  launch_studio(s, x, self.proj, self))
                note = desc
            else:
                b.setToolTip(f"Extract '{req}' first")
                note = f"{desc}   ·  extract {req} first"
            row.addWidget(b); row.addWidget(_line(note, "#777" if ready else "#999"))
            row.addStretch(1); lay.addLayout(row)
        return box

    def _panels_group(self) -> QGroupBox:
        box = QGroupBox("Extract · Build"); lay = QVBoxLayout(box)
        tiles = [
            ("Extract game files", "SLOT / STAGEDAT / BRIEFING → extracted/", self._open_extract),
            ("Import PS3 translations", "reuse PS3 CSVs → fill project translation CSVs (match by source)",
             self._open_import),
            ("Build game files", "translations → build/ (SLOT.DAT, STAGEDAT.PDT)",
             self._open_build),
            ("Textures (STAGEDAT)", ".qar/.txp ↔ PNG → prebuild/stage (opt-in)", self._open_texture),
            ("Build font (PGF)", "base + Arabic TTF → build/ltn0.pgf (ttf2pgf_ext)", self._open_font),
        ]
        for title, note, handler in tiles:
            row = QHBoxLayout()
            b = QPushButton(title); b.setMinimumWidth(230); b.clicked.connect(handler)
            row.addWidget(b); row.addWidget(_line(note, "#777")); row.addStretch(1)
            lay.addLayout(row)
        return box

    def _open_extract(self):
        psp_extract_panel.ExtractPanel(self.proj, self).exec()
        self._refresh()

    def _open_import(self):
        psp_import_panel.ImportPanel(self.proj, self).exec()
        self._refresh()

    def _open_texture(self):
        psp_texture_panel.TexturePanel(self.proj, self).exec()
        self._refresh()

    def _open_font(self):
        psp_font_panel.FontPanel(self.proj, self).exec()
        self._refresh()

    def _open_build(self):
        psp_build_panel.BuildPanel(self.proj, self).exec()
        self._refresh()

    def _refresh(self):
        try:
            self.proj = P.Project.open(self.proj.root)
        except Exception:  # noqa: BLE001
            pass
        self._populate()

    def _switch(self):
        proj = pick_project(self)
        if proj:
            self.proj = proj
            self.setWindowTitle(f"PSP Mod Studio — {proj.data.get('name','')}")
            self._populate()


# ── entry point ─────────────────────────────────────────────────────────────
def _arg_project(argv) -> Optional[Path]:
    if "--project" in argv:
        i = argv.index("--project")
        if i + 1 < len(argv):
            return Path(argv[i + 1])
    return None


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("PSP Mod Studio")

    proj = None
    forced = _arg_project(sys.argv)
    if forced and (forced / "project.json").exists():
        proj = P.Project.open(forced)
    elif P.get_active_project():
        try:
            proj = P.Project.open(P.get_active_project())
        except Exception:  # noqa: BLE001
            proj = None
    if proj is None:
        proj = pick_project()
        if proj is None:
            return 0

    win = HubWindow(proj)
    win.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
