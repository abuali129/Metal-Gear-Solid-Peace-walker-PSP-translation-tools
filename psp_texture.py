"""
psp_texture.py — batch PSP .txp <-> PNG over a folder tree, for the STAGEDAT texture workflow.

Pipeline (textures live in STAGEDAT's .qar archives, which extract leaves packed by default):
  1. Unpack the .qar you want (PeaceWalkerTools) -> <hash>_qar/<name>.txp
  2. decode-tree  <stagedat_pdt>  <png_dir>          (every .txp -> <png_dir>/<hash>_qar/<name>/*.png)
  3. edit the PNGs in any image editor (keep the same dimensions)
  4. encode-tree  <stagedat_pdt>  <png_dir>  <prebuild/stage>   (modded .txp -> prebuild/stage/<hash>_qar/<name>.txp)
  5. Build STAGEDAT (psp_stage_build repacks the _qar folder via its .inf and patches STAGEDAT.PDT)

decode/encode of a single .txp is in psp_txp.py; this just walks a tree.

CLI:
  python psp_texture.py decode-tree <src_root> <png_dir>
  python psp_texture.py encode-tree <src_root> <png_dir> <out_root>
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_txp as TXP

Log = Optional[Callable[[str], None]]


def _log(cb: Log, msg: str) -> None:
    (cb or print)(msg)


def unpack_qars(stagedat_pdt: str, pwt: str, log: Log = None) -> int:
    """Unpack the .qar texture archives in STAGEDAT_pdt (PeaceWalkerTools) into <hash>_qar folders.
    Textures are opt-in, so extract leaves .qar packed; this is the opt-in step before decoding."""
    import subprocess
    root = Path(stagedat_pdt)
    qars = sorted(root.glob("*.qar"))
    done = 0
    for q in qars:
        folder = root / (q.stem + "_qar")
        if folder.is_dir():
            continue                                      # already unpacked
        r = subprocess.run([str(pwt), str(q)], cwd=str(root), capture_output=True, text=True)
        if r.returncode == 0 and folder.is_dir():
            done += 1
            if log and done % 20 == 0:
                _log(log, f"   …unpacked {done} .qar")
    _log(log, f"unpacked {done} new .qar archive(s) ({len(qars)} total) in {root}")
    return done


def decode_tree(src_root: str, png_dir: str, log: Log = None) -> dict:
    """Decode every .txp under src_root into <png_dir>/<txp-relpath-without-ext>/*.png."""
    src = Path(src_root)
    out = Path(png_dir)
    txps = sorted(src.rglob("*.txp"))
    files = imgs = 0
    for t in txps:
        rel = t.relative_to(src).with_suffix("")          # <hash>_qar/<name>
        dst = out / rel
        try:
            written = TXP.decode(str(t), str(dst))
        except Exception as e:                            # noqa: BLE001
            _log(log, f"  decode FAILED {rel}: {e}")
            continue
        if written:
            files += 1
            imgs += len(written)
    _log(log, f"decoded {imgs} image(s) from {files}/{len(txps)} txp → {png_dir}")
    return {"txp": files, "images": imgs, "total_txp": len(txps)}


def encode_tree(src_root: str, png_dir: str, out_root: str, log: Log = None) -> dict:
    """Re-encode each original .txp using edited PNGs, writing modded .txp under out_root
    (only for .txp that actually have PNGs present)."""
    src = Path(src_root)
    png = Path(png_dir)
    out = Path(out_root)
    txps = sorted(src.rglob("*.txp"))
    edited_files = edited_masters = 0
    for t in txps:
        rel = t.relative_to(src).with_suffix("")
        pdir = png / rel
        if not pdir.is_dir() or not any(pdir.glob("*.png")):
            continue
        dst = out / t.relative_to(src)                    # out_root/<hash>_qar/<name>.txp
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            res = TXP.encode(str(t), str(pdir), str(dst), log=lambda m: _log(log, m))
        except Exception as e:                            # noqa: BLE001
            _log(log, f"  encode FAILED {rel}: {e}")
            continue
        if res["edited"]:
            edited_files += 1
            edited_masters += res["edited"]
    _log(log, f"encoded {edited_masters} master(s) across {edited_files} txp → {out_root}")
    return {"files": edited_files, "masters": edited_masters}


def _cli(argv) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(argv) >= 4 and argv[1] == "decode-tree":
        decode_tree(argv[2], argv[3]); return 0
    if len(argv) >= 5 and argv[1] == "encode-tree":
        encode_tree(argv[2], argv[3], argv[4]); return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv))
