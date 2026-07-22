"""
stage_build.py — turn modded stage entities into a modded STAGEDAT.PDT, in one command.

It accepts, inside <mods_dir>, any mix of:
  * <hash>_dar / <hash>_qar  FOLDERS  — repacked with PeaceWalkerTools (from <hash>.dar.inf /
    <hash>.qar.inf in STAGEDAT_pdt), e.g. the studio's "Export pages" output for stage olang.
  * <hash>.<ext>  FILES               — a fully-modded entity (e.g. 175FEBA8.qar, 1341FA44.dar,
    a .geom, etc.); patched in DIRECTLY (the file already IS the decompressed entity, no repack).
Every entity hash is validated against the PDT; unknown ones are skipped with a warning. All other
entities stay byte-for-byte (faithful patch). Source folders are never modified.

usage:
  python stage_build.py <mods_dir> <STAGEDAT_pdt> <orig_STAGEDAT.PDT> <out_STAGEDAT.PDT>
"""
import sys, os, shutil, tempfile, subprocess
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import stagedat

def _default_pwt():
    """Resolve the bundled PeaceWalkerTools.exe (app bin/) for standalone use.
    The PSP wrapper (psp_stage_build.py) passes its own path and never relies on this."""
    try:
        import pw_project
        return str(pw_project.AppPaths.peacewalkertools() or "PeaceWalkerTools.exe")
    except Exception:
        return "PeaceWalkerTools.exe"


PWT = _default_pwt()


def _repack_folder(folder, stem, ext, stagedat_pdt, tmp, pwt):
    """Repack a <hash>_dar/_qar folder via PeaceWalkerTools; return the rebuilt archive bytes."""
    src = stagedat_pdt / folder.name
    inf = stagedat_pdt / ("%s.%s.inf" % (stem, ext))
    if not src.is_dir() or not inf.exists():
        print("  skip %s (original folder or %s.%s.inf missing in STAGEDAT_pdt)" % (folder.name, stem, ext))
        return None
    work = tmp / folder.name
    if work.exists():
        shutil.rmtree(work)
    shutil.copytree(src, work)                       # original extracted archive
    for f in folder.glob('*'):                       # overlay the modded files
        if f.is_file():
            shutil.copy2(f, work / f.name)
    shutil.copy2(inf, tmp / ("%s.%s.inf" % (stem, ext)))
    r = subprocess.run([pwt, str(tmp / ("%s.%s.inf" % (stem, ext)))],
                       cwd=str(tmp), capture_output=True, text=True)
    built = tmp / ("%s.%s" % (stem, ext))
    if r.returncode != 0 or not built.exists():
        print("  FAILED repack %s: %s" % (folder.name, (r.stderr or r.stdout)[:200]))
        return None
    return built.read_bytes()


def build(mods_dir, stagedat_pdt, orig_pdt, out_pdt, pwt=PWT):
    mods_dir = Path(mods_dir)
    stagedat_pdt = Path(stagedat_pdt)
    sd = stagedat.StageDat(str(orig_pdt))
    valid = {e[1] for e in sd.entities}              # entity hashes present in this PDT
    replace = {}
    tmp = None
    try:
        for item in sorted(mods_dir.iterdir()):
            name = item.name
            if item.is_dir() and name.lower()[-4:] in ('_dar', '_qar'):
                ext = name[-3:].lower()
                stem = name[:-4]
                try:
                    h = int(stem, 16)
                except ValueError:
                    print("  skip folder %s (not <hex>_%s)" % (name, ext)); continue
                if tmp is None:
                    tmp = Path(tempfile.mkdtemp(prefix="stage_build_"))
                data = _repack_folder(item, stem, ext, stagedat_pdt, tmp, pwt)
                if data is not None:
                    replace[h] = data
                    print("  repacked %s.%s -> %d bytes" % (stem, ext, len(data)))
            elif item.is_file() and name.count('.') == 1 and not name.lower().endswith('.inf'):
                stem = name.split('.')[0]
                try:
                    h = int(stem, 16)
                except ValueError:
                    continue                          # not a <hash>.<ext> entity file
                replace[h] = item.read_bytes()
                print("  loose entity %s -> patch directly (%d bytes)" % (name, len(replace[h])))

        for h in [h for h in replace if h not in valid]:
            print("  *** WARNING: %08X is not an entity in this STAGEDAT.PDT — skipping" % h)
            del replace[h]
        if not replace:
            raise SystemExit(
                "Nothing to replace. Put your modded entity in %s as either a <hash>_dar/_qar folder "
                "or a loose <hash>.<ext> file (e.g. 175FEBA8.qar)." % mods_dir)
        n = sd.patch(replace, str(out_pdt))
        print("patched STAGEDAT.PDT -> %s  (%d bytes, %d entit%s replaced: %s)"
              % (out_pdt, n, len(replace), 'y' if len(replace) == 1 else 'ies',
                 ', '.join('%08X' % h for h in sorted(replace))))
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == '__main__':
    if len(sys.argv) != 5:
        print(__doc__)
        sys.exit(1)
    build(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4])
