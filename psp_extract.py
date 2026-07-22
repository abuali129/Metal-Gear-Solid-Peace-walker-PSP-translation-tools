"""
psp_extract.py — fill a PSP project's `extracted/` from the game, via the bundled tools.

PSP counterpart of pw_extract.py (PS3). One function per channel, all headless (a `log`
callback), each updates the project's channel status on success. Originals are never
modified — STAGEDAT is hardlinked (or copied across volumes) into the workspace so
PeaceWalkerTools' `_pdt` output never lands in the game folder.

  SLOT      → Chrysalis.exe SLOT.DAT (PSP default)   → extracted/slot/<page>/…
  STAGEDAT  → PeaceWalkerTools STAGEDAT.PDT          → extracted/stagedat/STAGEDAT_pdt/…
  BRIEFING  → copy BRIEFING.DAT                       → extracted/briefing/BRIEFING.DAT

PSP has NO separate menu/font extraction (menu text is inside SLOT.DAT; fonts are PGF,
handled by the external ttf2pgf2 tool). Chrysalis runs in PSP mode by default (no -ps3).

CLI:  python psp_extract.py <project_folder> <slot|stagedat|briefing|all>
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P

Log = Optional[Callable[[str], None]]


def _log(cb: Log, msg: str) -> None:
    (cb or print)(msg)


def link_or_copy(src: Path, dst: Path) -> str:
    """Hardlink src→dst (instant, same volume); fall back to a copy across volumes."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
        return "hardlinked"
    except OSError:
        shutil.copy2(src, dst)
        return "copied"


# ── SLOT (Chrysalis, PSP mode) ───────────────────────────────────────────────
def extract_slot(proj: "P.Project", log: Log = None, pages: Optional[str] = None) -> Path:
    g = proj.game
    chry = P.AppPaths.chrysalis()
    if not chry:
        raise FileNotFoundError("Chrysalis.exe not found (expected in bin/ or app dir)")
    if not g.slot_key.exists():
        raise FileNotFoundError(f"SLOT.KEY missing next to SLOT.DAT: {g.slot_key}")
    # Chrysalis writes a 'slot/' folder into its working dir → run with cwd = extracted/.
    cwd = proj.extracted_dir
    cwd.mkdir(parents=True, exist_ok=True)
    cmd = [str(chry), str(g.slot_dat)]               # PSP is Chrysalis' default (no -ps3)
    if pages:
        cmd.append(str(pages))                       # PAGEID (single page; quick tests)
    _log(log, "Chrysalis: " + " ".join(cmd) + f"   (cwd={cwd})")
    r = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    if r.stdout:
        _log(log, r.stdout.strip()[-1500:])
    if r.returncode != 0:
        _log(log, (r.stderr or "").strip()[-1500:])
        raise RuntimeError(f"Chrysalis exited {r.returncode}")
    if not proj.slot_extract_dir.exists():
        raise RuntimeError(f"Chrysalis produced no 'slot/' under {cwd}")
    proj.set_status("slot", "extracted", True)
    return proj.slot_extract_dir


# ── STAGEDAT (PeaceWalkerTools) ──────────────────────────────────────────────
def extract_stagedat(proj: "P.Project", log: Log = None, unpack_dars: bool = True) -> Path:
    g = proj.game
    pwt = P.AppPaths.peacewalkertools()
    if not pwt:
        raise FileNotFoundError("PeaceWalkerTools.exe not found")
    work = proj.stagedat_extract_dir
    work.mkdir(parents=True, exist_ok=True)
    staged = work / "STAGEDAT.PDT"
    how = link_or_copy(g.stagedat_pdt, staged)
    _log(log, f"{how} STAGEDAT.PDT into workspace; running PeaceWalkerTools (this is big)…")
    r = subprocess.run([str(pwt), str(staged)], cwd=str(work), capture_output=True, text=True)
    if r.stdout:
        _log(log, r.stdout.strip()[-1500:])
    out = work / "STAGEDAT_pdt"
    try:
        staged.unlink()                              # drop the link/copy, keep the extraction
    except OSError:
        pass
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"PeaceWalkerTools failed (rc={r.returncode}); no STAGEDAT_pdt")
    if unpack_dars:
        dars = sorted(out.glob("*.dar"))
        _log(log, f"unpacking {len(dars)} .dar archives…")
        for i, d in enumerate(dars):
            subprocess.run([str(pwt), str(d)], cwd=str(out), capture_output=True, text=True)
            if log and (i + 1) % 25 == 0:
                _log(log, f"   …{i + 1}/{len(dars)}")
        _log(log, f"unpacked {len(dars)} .dar (qar/textures stay packed — opt-in)")
    proj.set_status("stagedat", "extracted", True)
    return out


# ── BRIEFING (copy) ──────────────────────────────────────────────────────────
def extract_briefing(proj: "P.Project", log: Log = None) -> Path:
    g = proj.game
    proj.briefing_extract_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(g.briefing_dat, proj.briefing_dat)
    _log(log, f"copied BRIEFING.DAT → {proj.briefing_extract_dir}")
    proj.set_status("briefing", "extracted", True)
    return proj.briefing_dat


# ── registry (drives a panel + CLI) ──────────────────────────────────────────
EXTRACTORS = [
    ("slot",     "SLOT.DAT  (Chrysalis)",            extract_slot,     "extract"),
    ("stagedat", "STAGEDAT.PDT  (PeaceWalkerTools)", extract_stagedat, "extract"),
    ("briefing", "BRIEFING.DAT",                     extract_briefing, "copy"),
]


def _cli(argv) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # arrows on cp1252 consoles
    except Exception:
        pass
    if len(argv) < 3:
        print(__doc__)
        return 1
    proj = P.Project.open(argv[1])
    which = argv[2].lower()
    for key, label, fn, kind in EXTRACTORS:
        if which in (key, "all"):
            print(f"\n=== {label} ===")
            try:
                fn(proj)
            except Exception as e:  # noqa: BLE001
                print(f"  ERROR: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv))
