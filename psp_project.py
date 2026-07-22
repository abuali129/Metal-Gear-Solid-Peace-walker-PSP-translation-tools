"""
psp_project.py — shared project + game-folder model for the **PSP** side of PW Mod Studio.

PSP counterpart of pw_project.py (PS3). Same role — the single source of truth for *where
files live* — but for the PSP disc layout, which is flatter than the PS3 port:

    <PSP_GAME>/                 game_root   (PARAM.SFO, ICON0.PNG, SYSDIR/, USRDIR/)
      PARAM.SFO                 metadata (DISC_ID = ULUS10509, TITLE, APP_VER)
      SYSDIR/EBOOT.BIN          the boot ELF (encrypted on disc)
      USRDIR/                   ALL game data, FLAT (no MLG/disc0_rel):
        SLOT.DAT  SLOT.KEY      menu/UI text (olang) — see psp_slot_repack.py
        BRIEFING.DAT            briefing dialogue   — see psp_briefing.py
        STAGEDAT.PDT            stage data          — PeaceWalkerTools
        VOICEBF/VOICEPS/VOICERT/BGM .PDT   audio

PSP differences vs PS3 (pw_project):
  * USRDIR is flat — SLOT.DAT/KEY/BRIEFING/STAGEDAT live directly in USRDIR.
  * No separate menu olang dir (all menu text is inside SLOT.DAT).
  * No FONT_UTF16 / hd_font.txp (PSP uses PGF fonts; handled by the external ttf2pgf2 tool).
  * Title id comes from PARAM.SFO DISC_ID (ULUS10509), not TITLE_ID.
  * Deployment is via UMDGen (ISO rebuild), not a PS3 .pkg.

Reuses the platform-agnostic helpers from pw_project (AppPaths, read_param_sfo, the
active-project config pointer) so the two sides share the bundled tools and recent-project
list. Projects are tagged ``platform="psp"`` in their manifest so the Hub can tell them apart.

CLI:  python psp_project.py detect <game_folder>
      python psp_project.py init   <project_folder> <game_folder> [name]
      python psp_project.py info   <project_folder>
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

# Reuse the shared, platform-agnostic pieces from the PS3 module.
import pw_project as _pw
from pw_project import (            # noqa: F401  (re-exported for callers)
    AppPaths, read_param_sfo, _first_existing,
    config_dir, set_active_project, get_active_project, recent_projects,
)

SCHEMA_VERSION = 1
PLATFORM = "psp"
PSP_DISC_ID = "ULUS10509"          # MGS:PW PSP (US). Other regions differ; not enforced.

# Moddable surfaces on PSP. Menu text lives in SLOT (no separate menu channel); no font channel.
CHANNELS = ["slot", "briefing", "stagedat"]


# ════════════════════════════════════════════════════════════════════════════
#  Game-folder detection (PSP layout)
# ════════════════════════════════════════════════════════════════════════════
@dataclass
class PspGameFiles:
    """Every moddable path under a PSP MGS:PW install, resolved from one picked folder."""
    game_root: Path          # the PSP_GAME folder
    usrdir: Path             # PSP_GAME/USRDIR
    sysdir: Path             # PSP_GAME/SYSDIR
    eboot: Path              # SYSDIR/EBOOT.BIN
    slot_dat: Path           # USRDIR/SLOT.DAT
    slot_key: Path           # USRDIR/SLOT.KEY
    briefing_dat: Path       # USRDIR/BRIEFING.DAT
    stagedat_pdt: Path       # USRDIR/STAGEDAT.PDT
    voicebf_pdt: Path
    voiceps_pdt: Path
    voicert_pdt: Path
    bgm_pdt: Path
    title_id: Optional[str] = None    # PARAM.SFO DISC_ID
    title: Optional[str] = None
    app_ver: Optional[str] = None

    _REQUIRED = ("slot_dat", "slot_key", "briefing_dat", "stagedat_pdt")

    def missing(self) -> List[str]:
        return [n for n in self._REQUIRED if not getattr(self, n).exists()]

    def is_primary(self) -> bool:
        return (self.title_id or "").upper() == PSP_DISC_ID

    def as_dict(self) -> Dict[str, str]:
        return {f: (str(v) if isinstance(v, Path) else v)
                for f, v in ((k, getattr(self, k)) for k in self.__dataclass_fields__)}


def _find_usrdir(root: Path) -> Optional[Path]:
    """Locate the USRDIR holding SLOT.DAT from a user-picked folder. Accepts the USRDIR
    itself, the PSP_GAME folder, the ISO root (parent of PSP_GAME), or a nearby parent."""
    root = Path(root)
    direct = [
        root,                                   # picked USRDIR directly
        root / "USRDIR",                        # picked PSP_GAME
        root / "PSP_GAME" / "USRDIR",           # picked ISO root
    ]
    for d in direct:
        if (d / "SLOT.DAT").exists() and (d / "SLOT.KEY").exists():
            return d
    # Bounded walk (≤4 levels) for the "point at the parent" case.
    base = len(root.parts)
    for cur, dirs, files in os.walk(root):
        cur_p = Path(cur)
        if len(cur_p.parts) - base > 4:
            dirs[:] = []
            continue
        if cur_p.name.upper() == "USRDIR" and "SLOT.DAT" in files and "SLOT.KEY" in files:
            return cur_p
    return None


def detect_game(picked: Path) -> Optional[PspGameFiles]:
    """Point at any sensible PSP game folder → a fully-resolved PspGameFiles, or None if no
    USRDIR with SLOT.DAT/SLOT.KEY is found beneath it."""
    usrdir = _find_usrdir(Path(picked))
    if usrdir is None:
        return None
    game_root = usrdir.parent                   # PSP_GAME
    sysdir = game_root / "SYSDIR"
    sfo = read_param_sfo(game_root / "PARAM.SFO")
    return PspGameFiles(
        game_root=game_root,
        usrdir=usrdir,
        sysdir=sysdir,
        eboot=sysdir / "EBOOT.BIN",
        slot_dat=usrdir / "SLOT.DAT",
        slot_key=usrdir / "SLOT.KEY",
        briefing_dat=usrdir / "BRIEFING.DAT",
        stagedat_pdt=usrdir / "STAGEDAT.PDT",
        voicebf_pdt=usrdir / "VOICEBF.PDT",
        voiceps_pdt=usrdir / "VOICEPS.PDT",
        voicert_pdt=usrdir / "VOICERT.PDT",
        bgm_pdt=usrdir / "BGM.PDT",
        title_id=(sfo.get("DISC_ID") or sfo.get("TITLE_ID")),
        title=sfo.get("TITLE"),
        app_ver=sfo.get("APP_VER"),
    )


# ════════════════════════════════════════════════════════════════════════════
#  Project — the per-user PSP workspace
# ════════════════════════════════════════════════════════════════════════════
def _now_iso() -> str:
    return _pw._now_iso()


class Project:
    """A PSP workspace folder + its project.json manifest. Mirrors pw_project.Project but
    targets the PSP layout and tags the manifest platform=psp."""

    MANIFEST = "project.json"

    def __init__(self, root: Path, data: dict):
        self.root = Path(root).resolve()
        self.data = data

    # ---- construction ----
    @classmethod
    def create(cls, folder: Path, game: PspGameFiles, name: Optional[str] = None) -> "Project":
        root = Path(folder).resolve()
        root.mkdir(parents=True, exist_ok=True)
        data = {
            "schema_version": SCHEMA_VERSION,
            "platform": PLATFORM,
            "name": name or root.name,
            "created": _now_iso(),
            "modified": _now_iso(),
            "game_root": str(game.game_root),
            "usrdir": str(game.usrdir),
            "sysdir": str(game.sysdir),
            "title_id": game.title_id,
            "title": game.title,
            "app_ver": game.app_ver,
            "channels": {c: {} for c in CHANNELS},
        }
        proj = cls(root, data)
        proj.ensure_dirs()
        proj.save()
        return proj

    @classmethod
    def open(cls, folder: Path) -> "Project":
        root = Path(folder).resolve()
        mf = root / cls.MANIFEST
        if not mf.exists():
            raise FileNotFoundError(f"No {cls.MANIFEST} in {root}")
        data = json.loads(mf.read_text(encoding="utf-8"))
        if data.get("platform") != PLATFORM:
            raise ValueError(f"{root} is not a PSP project (platform={data.get('platform')!r})")
        return cls(root, data)

    def save(self) -> None:
        self.data["modified"] = _now_iso()
        (self.root / self.MANIFEST).write_text(
            json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")

    # ---- top-level folders ----
    @property
    def extracted_dir(self) -> Path:    return self.root / "extracted"
    @property
    def translations_dir(self) -> Path: return self.root / "translations"
    @property
    def prebuild_dir(self) -> Path:     return self.root / "prebuild"
    @property
    def build_dir(self) -> Path:        return self.root / "build"
    @property
    def backups_dir(self) -> Path:      return self.root / "backups"
    @property
    def logs_dir(self) -> Path:         return self.root / "logs"

    # ---- per-channel extraction folders ----
    @property
    def slot_extract_dir(self) -> Path:     return self.extracted_dir / "slot"
    @property
    def stagedat_extract_dir(self) -> Path: return self.extracted_dir / "stagedat"
    @property
    def briefing_extract_dir(self) -> Path: return self.extracted_dir / "briefing"
    @property
    def briefing_dat(self) -> Path:         return self.briefing_extract_dir / "BRIEFING.DAT"
    @property
    def eboot_extract_dir(self) -> Path:    return self.extracted_dir / "eboot"
    @property
    def eboot_decrypted(self) -> Path:
        """DECRYPTED stock EBOOT to patch for unlimited briefing text. Carried over by the
        user (PPSSPP dumps it to memstick/PSP/SYSTEM/DUMP/ULUS*_EBOOT.BIN); drop it here."""
        return self.eboot_extract_dir / "EBOOT.BIN"

    # ---- translation projects (the studios' saved CSVs) ----
    @property
    def briefing_csv(self) -> Path:  return self.translations_dir / "briefing_studio_project.csv"
    @property
    def slot_tr_dir(self) -> Path:   return self.translations_dir / "slot"
    @property
    def stage_tr_dir(self) -> Path:  return self.translations_dir / "stage"

    # ---- prebuild (modified sub-files staged for repack) ----
    @property
    def slot_prebuild_dir(self) -> Path:  return self.prebuild_dir / "slot"
    @property
    def stage_prebuild_dir(self) -> Path: return self.prebuild_dir / "stage"

    def ALL_DIRS(self) -> List[Path]:
        return [self.extracted_dir, self.slot_extract_dir, self.stagedat_extract_dir,
                self.briefing_extract_dir, self.eboot_extract_dir, self.translations_dir,
                self.slot_tr_dir, self.stage_tr_dir, self.prebuild_dir, self.slot_prebuild_dir,
                self.stage_prebuild_dir, self.build_dir, self.backups_dir, self.logs_dir]

    def ensure_dirs(self) -> None:
        for d in self.ALL_DIRS():
            d.mkdir(parents=True, exist_ok=True)

    # ---- the game this project targets ----
    @property
    def game(self) -> PspGameFiles:
        gf = detect_game(Path(self.data["game_root"]))
        if gf is None:
            raise FileNotFoundError(
                f"Game folder for this project is gone/moved: {self.data['game_root']}")
        return gf

    # ---- channel status ----
    def set_status(self, channel: str, key: str, value=True) -> None:
        self.data.setdefault("channels", {}).setdefault(channel, {})[key] = value
        self.save()

    def get_status(self, channel: str) -> dict:
        return self.data.get("channels", {}).get(channel, {})

    # ---- backup + install (USRDIR-relative; identical mechanics to pw_project) ----
    def _backup_path_for(self, game_path: Path, game_root: Path) -> Path:
        try:
            rel = Path(game_path).resolve().relative_to(Path(game_root).resolve())
        except ValueError:
            rel = Path(game_path).name
        return self.backups_dir / rel

    def backup_game_file(self, game_path: Path, game_root: Path) -> Optional[Path]:
        game_path = Path(game_path)
        if not game_path.exists():
            return None
        dest = self._backup_path_for(game_path, game_root)
        if dest.exists():
            return dest                       # keep the pristine first copy
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(game_path, dest)
        return dest

    def install_file(self, build_path: Path, game_path: Path, game_root: Path) -> Path:
        build_path, game_path = Path(build_path), Path(game_path)
        if not build_path.exists():
            raise FileNotFoundError(f"Build output missing: {build_path}")
        self.backup_game_file(game_path, game_root)
        game_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build_path, game_path)
        return game_path

    def restore_file(self, game_path: Path, game_root: Path) -> Optional[Path]:
        bak = self._backup_path_for(game_path, game_root)
        if not bak.exists():
            return None
        shutil.copy2(bak, game_path)
        return Path(game_path)


def project_from_argv(argv: Optional[List[str]] = None):
    """Resolve (Project|None, mode|None) from `--project <dir>` / `--mode <m>`, else the
    shared active-project pointer — but only return it if it is a PSP project."""
    argv = list(argv if argv is not None else sys.argv)
    root = mode = None
    if "--project" in argv:
        i = argv.index("--project")
        if i + 1 < len(argv):
            root = argv[i + 1]
    if "--mode" in argv:
        i = argv.index("--mode")
        if i + 1 < len(argv):
            mode = argv[i + 1]
    if root is None:
        root = get_active_project()
    proj = None
    if root and (Path(root) / "project.json").exists():
        try:
            proj = Project.open(root)
        except Exception:
            proj = None
    return proj, mode


# ════════════════════════════════════════════════════════════════════════════
#  CLI
# ════════════════════════════════════════════════════════════════════════════
def _cli(argv: List[str]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "detect" and len(argv) >= 3:
        gf = detect_game(argv[2])
        if gf is None:
            print("No PSP game (USRDIR with SLOT.DAT/SLOT.KEY) found under:", argv[2])
            return 2
        print(f"title_id : {gf.title_id}   title: {gf.title}   ver: {gf.app_ver}"
              f"   primary={gf.is_primary()}")
        for f in gf.__dataclass_fields__:
            v = getattr(gf, f)
            if isinstance(v, Path):
                mark = "ok " if v.exists() else "MISSING"
                print(f"  [{mark}] {f:14} {v}")
        miss = gf.missing()
        print("MISSING:", miss if miss else "none")
        return 0
    if cmd == "init" and len(argv) >= 4:
        gf = detect_game(argv[3])
        if gf is None:
            print("No PSP game found under:", argv[3]); return 2
        name = argv[4] if len(argv) >= 5 else None
        proj = Project.create(argv[2], gf, name)
        set_active_project(proj.root)
        print(f"Created PSP project '{proj.data['name']}' at {proj.root}")
        print("active project set.")
        return 0
    if cmd == "info" and len(argv) >= 3:
        proj = Project.open(argv[2])
        print(json.dumps(proj.data, indent=2, ensure_ascii=False))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv))
