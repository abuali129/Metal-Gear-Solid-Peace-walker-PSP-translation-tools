"""
psp_stage_build.py — repack a modded PSP STAGEDAT.PDT.

The PSP STAGEDAT.PDT is byte-identical in format to the PS3 one (verified: same 3-key LCG
cipher, same encrypted header, entity table, lookup table, per-entity zlib). So this is a
thin wrapper that reuses the proven, platform-agnostic `stagedat.py` + `stage_build.py`,
fixing only the one PS3-specific detail: the hardcoded PeaceWalkerTools.exe path, which we
resolve from the bundled bin/ via psp_project.AppPaths.

Accepts (inside <mods_dir>) the same mix stage_build does:
  * <hash>_dar / <hash>_qar FOLDERS — repacked via PeaceWalkerTools (<hash>.dar.inf in STAGEDAT_pdt)
  * <hash>.<ext> FILES              — a fully-modded entity, patched in directly

usage:
  python psp_stage_build.py <mods_dir> <STAGEDAT_pdt> <orig_STAGEDAT.PDT> <out_STAGEDAT.PDT>
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import stage_build
import psp_project as P


def build(mods_dir, stagedat_pdt, orig_pdt, out_pdt):
    pwt = P.AppPaths.peacewalkertools()
    if not pwt:
        raise FileNotFoundError("PeaceWalkerTools.exe not found (needed to repack .dar/.qar folders)")
    return stage_build.build(mods_dir, stagedat_pdt, orig_pdt, out_pdt, pwt=str(pwt))


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(sys.argv) != 5:
        print(__doc__)
        sys.exit(1)
    build(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])
