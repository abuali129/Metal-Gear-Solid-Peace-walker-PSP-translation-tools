"""
pw_project.py — shared project + game-folder model for **PW Mod Studio**.

The single source of truth for *where files live*. Every tool (the Hub, the studios,
and the build panels) imports this instead of computing paths from ``__file__`` — so all
data becomes project-relative, the originals are never touched until Install, and a studio
launched standalone still knows which project to load (via the active-project pointer).

Three things live here:
  • AppPaths      — read-only locations that ship WITH the app (assets + the bundled .exes)
  • detect_game() — point at a game folder, get every container path back (auto-located by
                    `…\\USRDIR\\MLG\\disc0_rel\\`, NOT the title id — so other regions work too)
  • Project       — the per-user workspace: extracted/ translations/ build/ backups/, a
                    project.json manifest, path resolvers, channel status, backup+install.

Headless and dependency-free (std-lib only). UI sits on top of this in later phases.

CLI:  python pw_project.py detect <game_folder>
      python pw_project.py init   <project_folder> <game_folder> [name]
      python pw_project.py info   <project_folder>
"""
from __future__ import annotations

import json
import os
import shutil
import struct
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

SCHEMA_VERSION = 1
APP_NAME = "PWModStudio"
PRIMARY_TITLE_ID = "NPUB30611"

# Channels = the moddable surfaces. Status is a free dict per channel so each can carry
# only the flags that make sense (font has no "translated", etc.).
CHANNELS = ["menu", "slot", "stagedat", "briefing", "voicebf", "font", "texture"]


# ════════════════════════════════════════════════════════════════════════════
#  App-level paths — ship WITH the app, read-only
# ════════════════════════════════════════════════════════════════════════════
APP_DIR = Path(__file__).resolve().parent          # tools/  (where this module lives)


def _first_existing(*candidates: Path) -> Optional[Path]:
    for c in candidates:
        if c and Path(c).exists():
            return Path(c)
    return None


class AppPaths:
    """Locations that travel with the app. Tweak ASSETS/BIN layout in Phase 5; the
    resolvers below already search the legacy in-tree locations so nothing breaks now."""

    app_dir = APP_DIR
    # Read-only reference assets shipped with the app (currently loose in tools/).
    assets_dir = APP_DIR
    bin_dir = APP_DIR / "bin"

    # ---- reference assets ----
    @classmethod
    def derived_mapping(cls) -> Optional[Path]:
        return _first_existing(cls.assets_dir / "derived_mapping_v4.tsv",
                               APP_DIR / "derived_mapping_v4.tsv")

    @classmethod
    def mapping_corrections(cls) -> Optional[Path]:
        return _first_existing(cls.assets_dir / "mapping_corrections.tsv",
                               APP_DIR / "mapping_corrections.tsv")

    # ---- bundled binaries ----
    @classmethod
    def chrysalis(cls) -> Optional[Path]:
        return _first_existing(cls.bin_dir / "Chrysalis.exe", APP_DIR / "Chrysalis.exe")

    @classmethod
    def peacewalkertools(cls) -> Optional[Path]:
        names = ["net8.0-windows", "net7.0-windows"]
        cands = [cls.bin_dir / "PeaceWalkerTools.exe"]
        for cfg in ("Release", "Debug"):
            for net in names:
                cands.append(APP_DIR / "PeaceWalkerTools" / "bin" / cfg / net / "PeaceWalkerTools.exe")
        return _first_existing(*cands)

    @classmethod
    def ffmpeg(cls) -> Optional[Path]:
        env = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
        return _first_existing(cls.bin_dir / "ffmpeg.exe", Path(env) if env else None)


# ════════════════════════════════════════════════════════════════════════════
#  Game-folder detection
# ════════════════════════════════════════════════════════════════════════════
@dataclass
class GameFiles:
    """Every moddable path under a NPUB30611 install, resolved from one picked folder.
    See reference_game_layout: menus live in MLG\\Text (active), NOT USRDIR\\Text."""
    game_root: Path          # the NPUB30611 folder
    usrdir: Path
    disc0_rel: Path
    eboot: Path              # USRDIR\EBOOT.BIN  (user must supply a DECRYPTED one)
    font_bin: Path           # USRDIR\FONT\FONT_UTF16.BIN
    font_ref: Path           # USRDIR\FONT\FONT_UTF16.REF
    hd_font_txp: Path        # USRDIR\Text\hd_font.txp
    menu_text_dir: Path      # USRDIR\MLG\Text   (active menu olang)
    slot_dat: Path
    slot_key: Path
    stagedat_pdt: Path
    voicebf_pdt: Path
    voiceps_pdt: Path
    voicert_pdt: Path
    briefing_dat: Path
    title_id: Optional[str] = None
    title: Optional[str] = None
    app_ver: Optional[str] = None

    # Files we expect to exist for a normal install (EBOOT may be the encrypted stock one).
    _REQUIRED = ("slot_dat", "slot_key", "stagedat_pdt", "voicebf_pdt", "briefing_dat",
                 "font_bin", "font_ref", "hd_font_txp", "menu_text_dir", "eboot")

    def missing(self) -> List[str]:
        return [n for n in self._REQUIRED if not getattr(self, n).exists()]

    def is_primary(self) -> bool:
        return (self.title_id or "").upper() == PRIMARY_TITLE_ID

    @property
    def eboot_elf(self) -> Path:
        """Decrypted ELF the user places beside EBOOT.BIN (USRDIR/EBOOT.ELF) — what the
        briefing/SLOT exports patch. RPCS3 runs a decrypted ELF renamed to EBOOT.BIN."""
        return self.usrdir / "EBOOT.ELF"

    def decrypted_eboot(self) -> Optional[Path]:
        """The decrypted EBOOT to patch: EBOOT.ELF if present, else EBOOT.BIN when it is
        already a raw ELF, else None (still the encrypted stock SELF)."""
        if self.eboot_elf.exists():
            return self.eboot_elf
        try:
            with open(self.eboot, "rb") as _f:
                if _f.read(4) == b"\x7fELF":
                    return self.eboot
        except OSError:
            pass
        return None

    def menu_olangs(self) -> List[Path]:
        if not self.menu_text_dir.exists():
            return []
        return sorted(self.menu_text_dir.glob("lang_*_ps3.olang"))

    def as_dict(self) -> Dict[str, str]:
        d = {}
        for f in self.__dataclass_fields__:
            v = getattr(self, f)
            d[f] = str(v) if isinstance(v, Path) else v
        return d


def _find_disc0_rel(root: Path) -> Optional[Path]:
    """Locate the `disc0_rel` dir (the one holding SLOT.DAT) from a user-picked folder.
    Accepts the title root, USRDIR, MLG, disc0_rel itself, or a parent of NPUB30611."""
    root = Path(root)
    direct = [root / "USRDIR" / "MLG" / "disc0_rel",
              root / "MLG" / "disc0_rel",
              root / "disc0_rel",
              root]
    for d in direct:
        if (d / "SLOT.DAT").exists():
            return d
    # Bounded walk (≤4 levels) — handles "point at the game/ parent" case.
    base = len(root.parts)
    for cur, dirs, files in os.walk(root):
        cur_p = Path(cur)
        if len(cur_p.parts) - base > 4:
            dirs[:] = []
            continue
        if cur_p.name == "disc0_rel" and "SLOT.DAT" in files:
            return cur_p
    return None


def read_param_sfo(path: Path) -> Dict[str, object]:
    """Minimal PARAM.SFO parser → {TITLE_ID, TITLE, APP_VER, …}. Returns {} on any problem."""
    try:
        data = Path(path).read_bytes()
        if data[:4] != b"\x00PSF":
            return {}
        key_start, data_start, n = struct.unpack_from("<III", data, 8)
        out: Dict[str, object] = {}
        for i in range(n):
            e = 0x14 + i * 0x10
            key_off, fmt, length, _max, data_off = struct.unpack_from("<HHIII", data, e)
            key = data[key_start + key_off:].split(b"\x00", 1)[0].decode("utf-8", "replace")
            raw = data[data_start + data_off: data_start + data_off + length]
            if fmt == 0x0404:                       # int32
                out[key] = struct.unpack_from("<I", raw)[0]
            else:                                    # utf8 (0x0204) / utf8-special (0x0004)
                out[key] = raw.split(b"\x00", 1)[0].decode("utf-8", "replace")
        return out
    except Exception:
        return {}


def detect_game(picked: Path) -> Optional[GameFiles]:
    """Point at any sensible game folder → a fully-resolved GameFiles, or None if no
    `…\\MLG\\disc0_rel\\SLOT.DAT` is found beneath it."""
    disc = _find_disc0_rel(Path(picked))
    if disc is None:
        return None
    mlg = disc.parent
    usrdir = mlg.parent
    game_root = usrdir.parent
    sfo = read_param_sfo(game_root / "PARAM.SFO")
    gf = GameFiles(
        game_root=game_root,
        usrdir=usrdir,
        disc0_rel=disc,
        eboot=usrdir / "EBOOT.BIN",
        font_bin=usrdir / "FONT" / "FONT_UTF16.BIN",
        font_ref=usrdir / "FONT" / "FONT_UTF16.REF",
        hd_font_txp=usrdir / "Text" / "hd_font.txp",
        menu_text_dir=usrdir / "MLG" / "Text",
        slot_dat=disc / "SLOT.DAT",
        slot_key=disc / "SLOT.KEY",
        stagedat_pdt=disc / "STAGEDAT.PDT",
        voicebf_pdt=disc / "VOICEBF.PDT",
        voiceps_pdt=disc / "VOICEPS.PDT",
        voicert_pdt=disc / "VOICERT.PDT",
        briefing_dat=disc / "BRIEFING.DAT",
        title_id=(sfo.get("TITLE_ID") or game_root.name),
        title=sfo.get("TITLE"),
        app_ver=sfo.get("APP_VER"),
    )
    return gf


# ════════════════════════════════════════════════════════════════════════════
#  Active-project pointer (so standalone studios know the current project)
# ════════════════════════════════════════════════════════════════════════════
def config_dir() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or str(Path.home())
    d = Path(base) / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def _config_file() -> Path:
    return config_dir() / "config.json"


def _read_config() -> dict:
    f = _config_file()
    if f.exists():
        try:
            return json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def set_active_project(project_root: Path) -> None:
    cfg = _read_config()
    cfg["active_project"] = str(Path(project_root).resolve())
    recent = [p for p in cfg.get("recent", []) if p != cfg["active_project"]]
    cfg["recent"] = [cfg["active_project"], *recent][:10]
    _config_file().write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def get_active_project() -> Optional[Path]:
    p = _read_config().get("active_project")
    if p and (Path(p) / "project.json").exists():
        return Path(p)
    return None


def recent_projects() -> List[Path]:
    return [Path(p) for p in _read_config().get("recent", []) if (Path(p) / "project.json").exists()]


def project_from_argv(argv: Optional[List[str]] = None):
    """Resolve (Project|None, mode|None) from `--project <dir>` / `--mode <m>`, else the
    active-project pointer. Studios call this so a Hub launch (or a standalone run) finds
    the current project. Never raises."""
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
#  Project — the per-user workspace
# ════════════════════════════════════════════════════════════════════════════
def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Project:
    """A workspace folder + its project.json manifest. Open/create, resolve every data
    path, track per-channel status, and back-up + install build outputs onto the game."""

    MANIFEST = "project.json"

    def __init__(self, root: Path, data: dict):
        self.root = Path(root).resolve()
        self.data = data

    # ---- construction ----
    @classmethod
    def create(cls, folder: Path, game: GameFiles, name: Optional[str] = None) -> "Project":
        root = Path(folder).resolve()
        root.mkdir(parents=True, exist_ok=True)
        data = {
            "schema_version": SCHEMA_VERSION,
            "name": name or root.name,
            "created": _now_iso(),
            "modified": _now_iso(),
            "game_root": str(game.game_root),
            "usrdir": str(game.usrdir),
            "disc0_rel": str(game.disc0_rel),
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
        return cls(root, data)

    def save(self) -> None:
        self.data["modified"] = _now_iso()
        (self.root / self.MANIFEST).write_text(
            json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")

    # ---- top-level folders ----
    @property
    def extracted_dir(self) -> Path:   return self.root / "extracted"
    @property
    def translations_dir(self) -> Path: return self.root / "translations"
    @property
    def build_dir(self) -> Path:       return self.root / "build"
    @property
    def menu_build_dir(self) -> Path:  return self.build_dir / "menus"
    @property
    def dev_flash_font_dir(self) -> Path: return self.build_dir / "dev_flash" / "data" / "font"
    @property
    def prebuild_dir(self) -> Path:    return self.root / "prebuild"
    @property
    def slot_prebuild_dir(self) -> Path:  return self.prebuild_dir / "slot"
    @property
    def stage_prebuild_dir(self) -> Path: return self.prebuild_dir / "stage"
    @property
    def texture_dir(self) -> Path:        return self.prebuild_dir / "textures"
    @property
    def pkg_dir(self) -> Path:         return self.root / "pkg"
    @property
    def manualfiles_dir(self) -> Optional[Path]:
        """Folder whose layout mirrors the game root (USRDIR/... inside it).
        Files inside are included in Install and Prepare-for-PKG verbatim.

        Resolution order:
          1. <project>/manualfiles/  — auto-detected, no config needed.
          2. Explicit path stored in project.json["manualfiles_dir"].
        """
        auto = self.root / "manualfiles"
        if auto.is_dir():
            return auto
        d = self.data.get("manualfiles_dir")
        return Path(d) if d else None
    @property
    def backups_dir(self) -> Path:     return self.root / "backups"
    @property
    def logs_dir(self) -> Path:        return self.root / "logs"

    # ---- per-channel extraction folders ----
    @property
    def slot_extract_dir(self) -> Path:     return self.extracted_dir / "slot"
    @property
    def stagedat_extract_dir(self) -> Path: return self.extracted_dir / "stagedat"
    @property
    def voicebf_dir(self) -> Path:          return self.extracted_dir / "voicebf"
    @property
    def voicebf_dec(self) -> Path:          return self.voicebf_dir / "VOICEBF.PDT.dec"
    @property
    def voicebf_wavs(self) -> Path:         return self.voicebf_dir / "VOICEBF_extract"
    @property
    def briefing_extract_dir(self) -> Path: return self.extracted_dir / "briefing"
    @property
    def briefing_dat(self) -> Path:         return self.briefing_extract_dir / "BRIEFING.DAT"
    @property
    def font_extract_dir(self) -> Path:     return self.extracted_dir / "font"
    @property
    def menu_extract_dir(self) -> Path:     return self.extracted_dir / "menu"

    # ---- translation (the studios' saved projects) ----
    @property
    def briefing_csv(self) -> Path:  return self.translations_dir / "briefing_studio_project.csv"
    @property
    def slot_tr_dir(self) -> Path:   return self.translations_dir / "slot"
    @property
    def stage_tr_dir(self) -> Path:  return self.translations_dir / "stage"
    @property
    def menu_tr_dir(self) -> Path:   return self.translations_dir / "menu"

    def ALL_DIRS(self) -> List[Path]:
        return [self.extracted_dir, self.slot_extract_dir, self.stagedat_extract_dir,
                self.voicebf_dir, self.briefing_extract_dir, self.font_extract_dir,
                self.menu_extract_dir, self.translations_dir, self.slot_tr_dir,
                self.stage_tr_dir, self.menu_tr_dir, self.prebuild_dir,
                self.slot_prebuild_dir, self.stage_prebuild_dir, self.build_dir,
                self.menu_build_dir, self.backups_dir, self.logs_dir]

    def ensure_dirs(self) -> None:
        for d in self.ALL_DIRS():
            d.mkdir(parents=True, exist_ok=True)

    # ---- the game this project targets ----
    @property
    def game(self) -> GameFiles:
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

    # ---- backup + install ----
    def _backup_path_for(self, game_path: Path, game_root: Path) -> Path:
        try:
            rel = Path(game_path).resolve().relative_to(Path(game_root).resolve())
        except ValueError:
            rel = Path(game_path).name
        return self.backups_dir / rel

    def backup_game_file(self, game_path: Path, game_root: Path) -> Optional[Path]:
        """Copy an original game file into backups/ — but NEVER overwrite an existing
        backup, so the first (pristine) copy is preserved forever. Returns the backup path
        (existing or new), or None if the source doesn't exist."""
        game_path = Path(game_path)
        if not game_path.exists():
            return None
        dest = self._backup_path_for(game_path, game_root)
        if dest.exists():
            return dest                       # pristine backup already safe — keep it
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(game_path, dest)
        return dest

    def install_file(self, build_path: Path, game_path: Path, game_root: Path) -> Path:
        """Back up the original (once), then copy a build output over the game file."""
        build_path, game_path = Path(build_path), Path(game_path)
        if not build_path.exists():
            raise FileNotFoundError(f"Build output missing: {build_path}")
        self.backup_game_file(game_path, game_root)
        game_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(build_path, game_path)
        return game_path

    def restore_file(self, game_path: Path, game_root: Path) -> Optional[Path]:
        """Put the pristine backup back over the game file (undo an install)."""
        bak = self._backup_path_for(game_path, game_root)
        if not bak.exists():
            return None
        shutil.copy2(bak, game_path)
        return Path(game_path)


# ════════════════════════════════════════════════════════════════════════════
#  CLI
# ════════════════════════════════════════════════════════════════════════════
def _cli(argv: List[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 1
    cmd = argv[1]
    if cmd == "detect" and len(argv) >= 3:
        gf = detect_game(argv[2])
        if gf is None:
            print("No game found under:", argv[2])
            return 2
        print(f"title_id : {gf.title_id}   title: {gf.title}   ver: {gf.app_ver}"
              f"   primary={gf.is_primary()}")
        for f in gf.__dataclass_fields__:
            v = getattr(gf, f)
            if isinstance(v, Path):
                mark = "ok " if v.exists() else "MISSING"
                print(f"  [{mark}] {f:14} {v}")
        miss = gf.missing()
        print("menu olang files:", len(gf.menu_olangs()))
        print("MISSING:", miss if miss else "none")
        return 0
    if cmd == "init" and len(argv) >= 4:
        gf = detect_game(argv[3])
        if gf is None:
            print("No game found under:", argv[3]); return 2
        name = argv[4] if len(argv) >= 5 else None
        proj = Project.create(argv[2], gf, name)
        set_active_project(proj.root)
        print(f"Created project '{proj.data['name']}' at {proj.root}")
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
