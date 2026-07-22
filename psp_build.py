"""
psp_build.py — turn a PSP project's translations + extractions into installable files in build/.

PSP counterpart of pw_build.py (PS3), trimmed to what PSP needs:

  build_slot     : prebuild/slot (modified olangs) + game SLOT.DAT/KEY
                   → build/SLOT.DAT + build/SLOT.KEY          (via psp_slot_repack.py)
  build_briefing : briefing CSV + game BRIEFING.DAT + DECRYPTED EBOOT
                   → build/BRIEFING.DAT + build/EBOOT.BIN     (via psp_briefing_remap.py)

Unlimited briefing text works via append + EBOOT code-cave hook (the naive --grow shifts
records and the engine reads stale offsets → wrong/blank briefing; see psp_briefing_remap).
That needs the DECRYPTED EBOOT (PPSSPP writes it to memstick/PSP/SYSTEM/DUMP/ULUS*_EBOOT.BIN);
without it, build_briefing falls back to safe in-place injection (only records whose Arabic
fits the stock slot). Currently covers the in-mission radio briefings; the menu/database
block is phase 2 (reuses the same BRIEFING.DAT). No fonts (PGF via external ttf2pgf2), no textures
in Tier 1. STAGEDAT repack is Tier 2 (build_stagedat raises until then). Everything shells out
to the proven PSP CLI tools and streams their stdout to a `log` callback. Originals are never
touched — repack reads the game files read-only and writes into build/.

CLI:  python psp_build.py <project_folder> <slot|briefing|all>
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

APP_DIR = Path(__file__).resolve().parent
Log = Optional[Callable[[str], None]]


def _log(cb: Log, msg: str) -> None:
    (cb or print)(msg)


def _stream(cmd, cwd: Path, log: Log, env=None) -> int:
    cmd = [str(c) for c in cmd]
    _log(log, "$ " + " ".join(cmd))
    e = {**(env or os.environ), "PYTHONIOENCODING": "utf-8"}
    p = subprocess.Popen(cmd, cwd=str(cwd), stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, bufsize=1,
                         encoding="utf-8", errors="replace", env=e)
    for line in p.stdout:
        _log(log, line.rstrip("\n"))
    return p.wait()


def _find_slot_pages_dir(prebuild_slot: Path) -> Optional[Path]:
    """psp_slot_repack's --mod-dir wants the dir CONTAINING digit page subdirs (or a 'slot/'
    holding them). The studio's export writes <out>/slot/<page>/…, so check both."""
    for cand in (prebuild_slot / "slot", prebuild_slot):
        if cand.is_dir() and any(p.is_dir() and p.name.isdigit() for p in cand.iterdir()):
            return prebuild_slot   # psp_slot_repack resolves the 'slot/' nesting itself
    return None


def _build_slot_inplace(proj: "P.Project", g, mod_dir: Path, dry_run: bool,
                        pages: Optional[str], log: Log) -> Path:
    """Legacy safe path: in-place per-page repack (oversized pages stay English, no EBOOT
    patch). Used only when no decrypted EBOOT is available to carry the overflow cache."""
    cmd = [sys.executable, APP_DIR / "psp_slot_repack.py", g.slot_dat,
           "--mod-dir", mod_dir, "--out", proj.build_dir]
    if pages:
        cmd += ["--pages", pages]
    if dry_run:
        cmd += ["--dry-run"]
    rc = _stream(cmd, APP_DIR, log)
    if rc != 0:
        raise RuntimeError(f"psp_slot_repack exited {rc}")
    out_dat = proj.build_dir / "SLOT.DAT"
    if not dry_run:
        proj.set_status("slot", "built", True)
        _log(log, f"built → {out_dat}  (+ SLOT.KEY)")
    return out_dat


def build_slot(proj: "P.Project", dry_run: bool = False, pages: Optional[str] = None,
               log: Log = None) -> Path:
    """Repack modified olangs in prebuild/slot into build/SLOT.DAT + SLOT.KEY.

    With a DECRYPTED EBOOT available (build/EBOOT.BIN from a briefing build, else
    extracted/eboot/EBOOT.BIN), uses the full partial-native + id-keyed overflow-cache
    pipeline (psp_slot_overflow) so oversized Arabic pages render fully: small entities
    natively in SLOT.DAT, the overflow offloaded to build/sovr/ + build/sovr.idx and
    injected via an EBOOT code-cave hook → build/SLOT.DAT, SLOT.KEY, sovr.idx, sovr/,
    and a patched build/EBOOT.BIN (chained on the briefing patch if present — the two
    caves are disjoint). Without a decrypted EBOOT it falls back to safe in-place repack
    (oversized pages stay English).
    """
    g = proj.game
    mod_dir = _find_slot_pages_dir(proj.slot_prebuild_dir)
    if mod_dir is None:
        raise FileNotFoundError(
            "No modified SLOT pages in prebuild/slot — translate olangs and stage them under "
            "prebuild/slot/<pageIndex>/<file>.olang first.")
    proj.build_dir.mkdir(parents=True, exist_ok=True)
    import psp_slot_overflow as O

    # Resolve the pre-SLOT base EBOOT to patch — the SLOT overflow-cache hook chains on top
    # of the briefing patch (disjoint caves), so prefer build/EBOOT.BIN when it's briefing-
    # only, else the decrypted stock EBOOT. A base_stash snapshot keeps re-builds correct:
    # once we patch build/EBOOT.BIN it's SLOT-patched, so a second run must re-chain from the
    # saved pre-SLOT base rather than double-patching (which would trip the stock-site assert).
    built_eboot = proj.build_dir / "EBOOT.BIN"
    base_stash = proj.build_dir / "EBOOT.pre_slot.BIN"
    eboot_in = None
    if built_eboot.exists() and not O.is_slot_patched(built_eboot):
        eboot_in = built_eboot                       # fresh briefing (or plain) EBOOT → chain
        shutil.copy(built_eboot, base_stash)         # snapshot this base for re-runs
        _log(log, f"chaining SLOT overflow cache onto EBOOT: {built_eboot}")
    elif base_stash.exists():
        eboot_in = base_stash                        # recover pre-SLOT base from a prior run
        _log(log, f"re-chaining SLOT overflow cache onto saved base: {base_stash}")
    elif proj.eboot_decrypted.exists():
        eboot_in = proj.eboot_decrypted
        shutil.copy(proj.eboot_decrypted, base_stash)
        _log(log, f"patching decrypted EBOOT: {eboot_in}")
    else:
        _log(log, "No decrypted EBOOT (build/EBOOT.BIN or extracted/eboot/EBOOT.BIN) — "
                  "in-place repack only; oversized Arabic pages stay English. Provide the "
                  "PPSSPP-dumped EBOOT for full text.")
        return _build_slot_inplace(proj, g, mod_dir, dry_run, pages, log)

    try:
        stats = O.build_slot_overflow(
            g.slot_dat, g.slot_key, proj.slot_prebuild_dir, proj.build_dir,
            eboot_in, out_eboot=built_eboot, log=(lambda m: _log(log, m)),
            dry_run=dry_run)
    except Exception as e:  # surface routing/repack/cave errors
        raise RuntimeError(f"psp_slot_overflow failed: {e}")

    out_dat = proj.build_dir / "SLOT.DAT"
    if dry_run:
        _log(log, f"dry-run: would build {out_dat} "
                  f"(native={stats['native']} partial={stats['partial']} "
                  f"stock={stats['stock']} cached-entities={stats['cached']})")
        return out_dat
    _log(log, f"  pages: native={stats['native']} partial-native={stats['partial']} "
              f"full-cache={stats['full']} stock={stats['stock']}")
    _log(log, f"  cache: {stats['cached']} entity blobs -> build/sovr/ (+ sovr.idx), "
              f"{stats['count']} tags")
    ypk = stats.get("ypk") or {}
    if ypk:
        _log(log, f"  ypk overflow: {ypk['count']} full-length part(s) -> build/ypk_ovr.dat "
                  f"(biggest {ypk['biggest']:,} B); ypk hook chained onto EBOOT")
    _log(log, f"  built -> {out_dat} (+ SLOT.KEY, sovr.idx, sovr/"
              + (", ypk_ovr.dat" if ypk else "") + ", EBOOT.BIN)")
    _log(log, "  deploy: SLOT.DAT + SLOT.KEY + sovr.idx + sovr/"
              + (" + ypk_ovr.dat" if ypk else "") + " into USRDIR, EBOOT.BIN into SYSDIR")
    proj.set_status("slot", "built", True)
    return out_dat


def build_briefing(proj: "P.Project", csv_path: Optional[str] = None,
                   eboot_path: Optional[str] = None, no_reshape: bool = False,
                   log: Log = None) -> Path:
    """Build BRIEFING.DAT with unlimited translated text.

    If ``eboot_path`` (a DECRYPTED stock EBOOT, e.g. PPSSPP's
    memstick/PSP/SYSTEM/DUMP/ULUS10509_EBOOT.BIN) is given, uses the append + code-cave
    remap (psp_briefing_remap) → build/BRIEFING.DAT + build/EBOOT.BIN. Otherwise falls
    back to safe in-place injection (build/BRIEFING.DAT only; oversize records stay English).
    """
    g = proj.game
    csv = Path(csv_path) if csv_path else proj.briefing_csv
    if not csv.exists():
        raise FileNotFoundError(
            f"No briefing translation CSV at {csv} — translate in PSP Briefing Studio and Save first.")
    proj.build_dir.mkdir(parents=True, exist_ok=True)
    out = proj.build_dir / "BRIEFING.DAT"

    # default to the decrypted EBOOT carried over into the project (extracted/eboot/EBOOT.BIN)
    if not eboot_path and proj.eboot_decrypted.exists():
        eboot_path = str(proj.eboot_decrypted)

    if eboot_path and Path(eboot_path).exists():
        import psp_briefing_remap as R
        out_eboot = proj.build_dir / "EBOOT.BIN"
        _log(log, f"Unlimited-text build (append + EBOOT hook) using decrypted EBOOT: {eboot_path}")
        try:
            stats = R.build(str(g.briefing_dat), str(csv), str(eboot_path),
                            str(out), str(out_eboot), reshape=not no_reshape, verbose=False)
        except Exception as e:  # surface remap errors (wrong EBOOT, cave overflow, …)
            raise RuntimeError(f"psp_briefing_remap failed: {e}")
        _log(log, f"  radio: remapped {stats['records']} records "
                  f"(cave {stats['cave_used']}/{stats['cave_budget']} B)")
        _log(log, f"  menu: remapped {stats['menu_records']} records "
                  f"(cave {stats['menu_cave_used']}/{stats['menu_cave_budget']} B)"
                  + (f"; {stats['menu_skipped']} skipped (group growth exceeds 16 KB read)"
                     if stats.get('menu_skipped') else ""))
        _log(log, f"  BRIEFING.DAT → {out} (+{stats['dat_growth']:,} B); patched EBOOT → {out_eboot}")

        # If a SLOT overflow cache already exists, re-apply its EBOOT hook onto this fresh
        # briefing EBOOT so rebuilding briefing doesn't drop the SLOT patch (the cache files
        # sovr.idx/sovr/ are unchanged — only the disjoint hook needs re-stamping). Keeps the
        # combined EBOOT correct regardless of build order.
        if (proj.build_dir / "sovr.idx").exists():
            import psp_slot_overflow as O
            if not O.is_slot_patched(out_eboot):
                shutil.copy(out_eboot, proj.build_dir / "EBOOT.pre_slot.BIN")
                O.build_reinject(str(out_eboot), str(out_eboot), verbose=False)
                _log(log, "  re-chained existing SLOT overflow-cache hook onto the patched EBOOT")

        _log(log, "  deploy: swap USRDIR/BRIEFING.DAT + SYSDIR/EBOOT.BIN in the ISO (UMDGen)")
        proj.set_status("briefing", "built", True)
        return out

    # Fallback: no decrypted EBOOT → safe in-place (limited coverage, no EBOOT patch)
    _log(log, "No decrypted EBOOT provided — in-place injection only (records whose Arabic "
              "exceeds the stock slot stay English). Provide the PPSSPP-dumped EBOOT for full text.")
    cmd = [sys.executable, APP_DIR / "psp_briefing.py", "import", g.briefing_dat, csv, out]
    if no_reshape:
        cmd.append("--no-reshape")
    rc = _stream(cmd, APP_DIR, log)
    if rc != 0:
        raise RuntimeError(f"psp_briefing exited {rc}")
    proj.set_status("briefing", "built", True)
    _log(log, f"built → {out}")
    return out


def build_stagedat(proj: "P.Project", log: Log = None) -> Path:
    """Repack modded stage entities in prebuild/stage back into STAGEDAT.PDT → build/STAGEDAT.PDT.
    PSP STAGEDAT is format-identical to PS3, so this reuses psp_stage_build (stagedat + stage_build)."""
    g = proj.game
    mods = proj.stage_prebuild_dir
    if not (mods.exists() and any(mods.iterdir())):
        raise FileNotFoundError(
            "No modded STAGEDAT entities in prebuild/stage — stage a <hash>_dar/ folder or a loose "
            "<hash>.<ext> entity there first.")
    pdt_extract = proj.stagedat_extract_dir / "STAGEDAT_pdt"
    if not pdt_extract.exists():
        raise FileNotFoundError(
            "STAGEDAT isn't extracted (extracted/stagedat/STAGEDAT_pdt missing) — Extract STAGEDAT first.")
    proj.build_dir.mkdir(parents=True, exist_ok=True)
    out = proj.build_dir / "STAGEDAT.PDT"
    cmd = [sys.executable, APP_DIR / "psp_stage_build.py", mods, pdt_extract, g.stagedat_pdt, out]
    rc = _stream(cmd, APP_DIR, log)
    if rc != 0:
        raise RuntimeError(f"psp_stage_build exited {rc}")
    proj.set_status("stagedat", "built", True)
    _log(log, f"built → {out}")
    return out


# ── registry (drives a panel + CLI) ──────────────────────────────────────────
# briefing before slot: the SLOT overflow-cache patch chains onto the briefing-patched
# EBOOT, so briefing must produce build/EBOOT.BIN first for a combined `all` build.
BUILDERS = [
    ("briefing", "Build BRIEFING.DAT",    build_briefing),
    ("slot",     "Build SLOT.DAT / KEY",  build_slot),
    ("stagedat", "Build STAGEDAT.PDT",    build_stagedat),
]


def _cli(argv) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(argv) < 3:
        print(__doc__)
        return 1
    proj = P.Project.open(argv[1])
    which = argv[2].lower()
    for key, label, fn in BUILDERS:
        if which in (key, "all"):
            print(f"\n=== {label} ===")
            try:
                fn(proj)
            except Exception as e:  # noqa: BLE001
                print(f"  ERROR: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv))
