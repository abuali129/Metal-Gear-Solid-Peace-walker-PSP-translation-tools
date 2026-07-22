"""
psp_font.py — build a PSP PGF font (Latin base + a second script) via the bundled ttf2pgf2 tool.

Wraps `ttf2pgf2/ttf2pgf_ext.py` (skylark's ttf2pgf port, extended). That tool rebuilds the PGF
character tables to add glyphs on top of the 324 base Latin/Cyrillic glyphs. We run it as a
subprocess in its own folder so its imports (ttf2pgf, _pgfdata, freetype) resolve.

Two build modes:
  • Arabic (default)        — adds U+0600–06FF and U+FE70–FEFF with Form-B aliasing + harakat.
  • Other languages         — adds an explicit list of codepoints straight from your TTF.

  python psp_font.py <base.ttf> <font.ttf> <out.pgf> [face] [shadow]
                     [--codepoints <hexfile>] [--tool <ttf2pgf2 dir>]

face/shadow are the ttf2pgf option strings (e.g. "24bi", "b3.0i1.2"); see the ttf2pgf2 README.
The ttf2pgf2 tool ships inside the app (./ttf2pgf2) — no external download needed. You can still
override with --tool or the PSP_TTF2PGF env var.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Iterable, Optional

Log = Optional[Callable[[str], None]]
# The tool now ships with the app: <app>/ttf2pgf2/ttf2pgf_ext.py
BUNDLED_TOOL = Path(__file__).resolve().parent / "ttf2pgf2"
DEFAULT_TOOL = BUNDLED_TOOL


def _log(cb: Log, msg: str) -> None:
    (cb or print)(msg)


def find_tool(tool_dir: Optional[str] = None) -> Optional[Path]:
    for cand in (tool_dir, os.environ.get("PSP_TTF2PGF"), BUNDLED_TOOL):
        if cand:
            p = Path(cand)
            if (p / "ttf2pgf_ext.py").exists():
                return p
    return None


def build_pgf(base_ttf: str, font_ttf: str, dest_pgf: str,
              face: Optional[str] = None, shadow: Optional[str] = None,
              tool_dir: Optional[str] = None,
              codepoints: Optional[Iterable[int]] = None,
              log: Log = None) -> Path:
    """Build a .pgf. With codepoints=None (default) the Arabic ranges + aliasing are added;
    pass an iterable of codepoints (ints) to instead add exactly those glyphs from `font_ttf`
    with no aliasing (the "other languages" mode)."""
    tool = find_tool(tool_dir)
    if tool is None:
        raise FileNotFoundError(
            "ttf2pgf2 tool not found — it should ship in the app at ./ttf2pgf2 "
            "(pass --tool <dir> or set PSP_TTF2PGF to override).")
    dest = Path(dest_pgf)
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, str(tool / "ttf2pgf_ext.py"), str(base_ttf), str(font_ttf), str(dest)]
    if face:
        cmd.append(face)
    if shadow:
        cmd.append(shadow)

    cp_file = None
    if codepoints is not None:
        cps = sorted(set(codepoints))
        if not cps:
            raise ValueError("no codepoints given for the 'other languages' build "
                             "(pick some characters first).")
        fd, cp_file = tempfile.mkstemp(suffix=".txt", prefix="psp_cps_")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(" ".join("%04X" % c for c in cps))
        cmd += ["--codepoints", cp_file]
    else:
        cmd.append("--arabic")

    try:
        _log(log, "ttf2pgf_ext: " + " ".join(cmd) + f"   (cwd={tool})")
        r = subprocess.run(cmd, cwd=str(tool), capture_output=True, text=True)
        if r.stdout:
            _log(log, r.stdout.strip())
        if r.returncode != 0 or not dest.exists():
            _log(log, (r.stderr or "").strip()[-1500:])
            raise RuntimeError(f"ttf2pgf_ext failed (rc={r.returncode}). "
                               f"Is freetype-py installed in this Python? (pip install freetype-py)")
    finally:
        if cp_file:
            try:
                os.unlink(cp_file)
            except OSError:
                pass
    _log(log, f"PGF written → {dest}  ({dest.stat().st_size:,} bytes)")
    return dest


def _cli(argv) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    pos, tool, cp_file = [], None, None
    i = 1
    while i < len(argv):
        if argv[i] == "--tool" and i + 1 < len(argv):
            tool = argv[i + 1]; i += 2
        elif argv[i] == "--codepoints" and i + 1 < len(argv):
            cp_file = argv[i + 1]; i += 2
        else:
            pos.append(argv[i]); i += 1
    if len(pos) < 3:
        print(__doc__)
        return 1
    base, font, dest = pos[0], pos[1], pos[2]
    face = pos[3] if len(pos) > 3 else None
    shadow = pos[4] if len(pos) > 4 else None
    codepoints = None
    if cp_file:
        # reuse the tool's own parser for consistency
        sys.path.insert(0, str(find_tool(tool) or BUNDLED_TOOL))
        import ttf2pgf_ext  # noqa: E402
        codepoints = ttf2pgf_ext.parse_codepoints_file(cp_file)
    build_pgf(base, font, dest, face, shadow, tool_dir=tool, codepoints=codepoints)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv))
