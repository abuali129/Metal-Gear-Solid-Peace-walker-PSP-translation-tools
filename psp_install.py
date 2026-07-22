"""
psp_install.py — install a PSP project's build/ outputs into the game USRDIR (backing up each
original first), and restore originals from the backups.

PSP counterpart of pw_install.py (PS3). Flat USRDIR mapping, only the PSP surfaces:

  build/SLOT.DAT, SLOT.KEY   → USRDIR/SLOT.DAT, USRDIR/SLOT.KEY
  build/STAGEDAT.PDT         → USRDIR/STAGEDAT.PDT
  build/BRIEFING.DAT         → USRDIR/BRIEFING.DAT

No EBOOT install (PSP grows dynamically — no EBOOT patch), no fonts (PGF via ttf2pgf2), no
separate menus (menu text is inside SLOT.DAT). Originals are backed up under <project>/backups/
on first install (never overwritten), so `restore` always recovers the pristine files.

After install, rebuild the UMD ISO with UMDGen (or point PPSSPP at the game folder) to play.

CLI:  python psp_install.py <project_folder> [install|restore|plan]
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P

Log = Optional[Callable[[str], None]]


def _log(cb: Log, msg: str) -> None:
    (cb or print)(msg)


_LABEL_CHAN = {"SLOT.DAT": "slot", "SLOT.KEY": "slot",
               "STAGEDAT.PDT": "stagedat", "BRIEFING.DAT": "briefing"}


def install_plan(proj: "P.Project") -> List[Tuple[Path, Path, str]]:
    """Return [(build_src, game_dest, label)] for every build/ output that exists."""
    g = proj.game
    b = proj.build_dir
    plan: List[Tuple[Path, Path, str]] = []
    for name, dest in [("SLOT.DAT", g.slot_dat), ("SLOT.KEY", g.slot_key),
                       ("STAGEDAT.PDT", g.stagedat_pdt), ("BRIEFING.DAT", g.briefing_dat)]:
        src = b / name
        if src.exists():
            plan.append((src, dest, name))
    return plan


def install_all(proj: "P.Project", log: Log = None) -> int:
    plan = install_plan(proj)
    if not plan:
        raise FileNotFoundError("Nothing in build/ to install — build something first.")
    root = proj.game.game_root
    chans = set()
    for src, dest, label in plan:
        proj.install_file(src, dest, root)
        _log(log, f"installed  {label:14}  →  {dest}")
        if label in _LABEL_CHAN:
            chans.add(_LABEL_CHAN[label])
    for ch in chans:
        proj.set_status(ch, "installed", True)
    _log(log, f"\ninstalled {len(plan)} file(s). Originals backed up under {proj.backups_dir}")
    _log(log, "Rebuild the UMD ISO with UMDGen (or point PPSSPP at the game folder) to play.")
    return len(plan)


def restore_all(proj: "P.Project", log: Log = None) -> int:
    """Copy every file under backups/ back to its game location (undo installs)."""
    root = proj.game.game_root
    bdir = proj.backups_dir
    n = 0
    for bak in sorted(bdir.rglob("*")):
        if bak.is_file():
            rel = bak.relative_to(bdir)
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(bak, dest)
            _log(log, f"restored  {rel}")
            n += 1
    _log(log, "no backups to restore." if n == 0 else f"\nrestored {n} original(s).")
    return n


def _cli(argv) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(argv) < 2:
        print(__doc__)
        return 1
    proj = P.Project.open(argv[1])
    cmd = argv[2] if len(argv) > 2 else "plan"
    if cmd == "plan":
        plan = install_plan(proj)
        if not plan:
            print("  (build/ is empty — nothing to install)")
        for src, dest, label in plan:
            print(f"  {label:14}  →  {dest}")
    elif cmd == "install":
        install_all(proj)
    elif cmd == "restore":
        restore_all(proj)
    else:
        print(__doc__); return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv))
