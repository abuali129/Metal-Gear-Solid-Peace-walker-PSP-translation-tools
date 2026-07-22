"""
psp_import_ps3.py — import existing PS3 translations into a PSP project.

The PS3 and PSP layouts differ (slot page numbers, briefing record counts), but the translatable
content is the same game text. The reliable cross-platform key is the **English source text**
(plus, for slot, the **olang hash** — the olang filename, which is shared PS3↔PSP even though the
page number differs). This builds a translation memory (TM) from the PS3 CSV exports and fills the
PSP project's translation CSVs by matching source text.

PS3 inputs (point --ps3 at the folder holding them):
  briefing_studio_project.csv          cols: …, source_text, translation, …
  slot/<page>/<hash>.olang.csv         cols: entity_key, ref_idx, text_idx, source_text, translation

PSP outputs (filled, ready to open in the studios + build):
  <project>/translations/slot/csv/<page>/<name>.csv       (per-olang, psp_slot_translation_studio format)
  <project>/translations/briefing_studio_project.csv     (psp_briefing format)

Matching: slot strings match by (olang-hash, source) first, then a global source fallback
(menu text is rarely context-dependent). Briefing matches by source globally (briefing lines are
long and unique). Translations are imported verbatim — the PSP build reshapes Basic Arabic to
Form-B and leaves already-Form-B text alone, so importing either form is safe.

Requires the PSP channels to be EXTRACTED first (so we know which olangs/records exist and their
source strings). Review the filled CSVs in the studios, then Build.

CLI:  python psp_import_ps3.py --project <dir> --ps3 <PS3 folder> [--slot] [--briefing] [--hash-only]
      (no --slot/--briefing → do both)
"""
from __future__ import annotations

import csv
import glob
import os
import sys
from pathlib import Path
from typing import Dict, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import psp_project as P
import psp_briefing as B
import olang as OL


def _norm(s: str) -> str:
    """Normalise a source string for matching: drop trailing newlines + surrounding spaces."""
    return (s or "").rstrip("\n").strip()


def _rel_to_csv(rel: str) -> str:
    """olang relpath -> CSV relpath (mirrors psp_slot_translation_studio._rel_to_csv)."""
    return (rel[:-6] if rel.endswith(".olang") else rel) + ".csv"


# ── build translation memory from PS3 CSVs ───────────────────────────────────
def build_slot_tm(ps3_dir: Path) -> Tuple[Dict[Tuple[str, str], str], Dict[str, str]]:
    """Return (tm_by_hash[(hash, src)] -> tr, tm_global[src] -> tr) from PS3 slot CSVs."""
    tm_hash: Dict[Tuple[str, str], str] = {}
    tm_global: Dict[str, str] = {}
    for f in glob.glob(str(ps3_dir / "slot" / "*" / "*.olang.csv")):
        h = os.path.basename(f).replace(".olang.csv", "").lower()
        with open(f, encoding="utf-8-sig") as fh:
            for row in csv.DictReader(fh):
                tr = (row.get("translation") or "").strip()
                if not tr:
                    continue
                src = _norm(row.get("source_text", ""))
                tm_hash[(h, src)] = tr
                tm_global.setdefault(src, tr)
    return tm_hash, tm_global


def build_briefing_tm(ps3_dir: Path) -> Dict[str, str]:
    btm: Dict[str, str] = {}
    f = ps3_dir / "briefing_studio_project.csv"
    if not f.exists():
        return btm
    with open(f, encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            tr = (row.get("translation") or "").strip()
            if tr:
                btm.setdefault(_norm(row.get("source_text", "")), tr)
    return btm


# ── apply to PSP ─────────────────────────────────────────────────────────────
def import_slot(proj: "P.Project", ps3_dir: Path, hash_only: bool = False, log=print) -> dict:
    src_root = proj.slot_extract_dir
    if not src_root.exists() or not any(src_root.rglob("*.olang")):
        raise FileNotFoundError(f"SLOT not extracted ({src_root}) — extract SLOT first.")
    tm_hash, tm_global = build_slot_tm(ps3_dir)
    log(f"slot TM: {len(tm_hash):,} (hash,src) entries, {len(tm_global):,} unique sources")

    # Group matched strings per olang so we can write the per-olang CSV tree the studio reads.
    by_olang: Dict[str, list] = {}     # olang relpath -> [(text_idx, source_text, translation)]
    olangs = matched = via_hash = via_global = strings = 0
    for f in sorted(src_root.rglob("*.olang")):
        rel = f.relative_to(src_root).as_posix()
        h = f.stem.lower()
        try:
            o = OL.read(str(f))
        except Exception:
            continue
        olangs += 1
        for idx, text in enumerate(o.texts):
            s = _norm(text)
            if not s:
                continue
            strings += 1
            tr = tm_hash.get((h, s))
            if tr is not None:
                via_hash += 1
            elif not hash_only:
                tr = tm_global.get(s)
                if tr is not None:
                    via_global += 1
            if tr:
                by_olang.setdefault(rel, []).append((idx, text, tr))
                matched += 1

    # Write one CSV per olang, mirroring the source tree, into <slot_tr>/csv/<page>/<name>.csv
    # with columns (text_idx, source_text, translation) — the exact format the slot studio
    # loads and saves, so imported translations open natively (the old monolithic
    # slot_olang_project.csv was written to a path the studio no longer reads).
    out_root = proj.slot_tr_dir / "csv"
    out_root.mkdir(parents=True, exist_ok=True)
    for rel, items in by_olang.items():
        dst = out_root / _rel_to_csv(rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        with open(dst, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["text_idx", "source_text", "translation"])
            for idx, src, tr in sorted(items):
                w.writerow([idx, src, tr])

    # Clean up a stale monolithic CSV left by the old import format, if present.
    legacy = proj.slot_tr_dir / "slot_olang_project.csv"
    if legacy.exists():
        try:
            legacy.unlink()
        except OSError:
            pass

    proj.set_status("slot", "translated", True)
    log(f"slot: {matched:,}/{strings:,} strings matched "
        f"({via_hash:,} by hash, {via_global:,} by global) across {olangs} olangs, "
        f"{len(by_olang)} olang CSV(s) → {out_root}")
    return {"matched": matched, "strings": strings, "via_hash": via_hash,
            "via_global": via_global, "out": str(out_root)}


def import_briefing(proj: "P.Project", ps3_dir: Path, log=print) -> dict:
    dat = proj.briefing_dat if proj.briefing_dat.exists() else proj.game.briefing_dat
    if not Path(dat).exists():
        raise FileNotFoundError("No PSP BRIEFING.DAT (extract briefing or check the game).")
    btm = build_briefing_tm(ps3_dir)
    log(f"briefing TM: {len(btm):,} unique sources")
    records = B.parse_file(Path(dat).read_bytes())

    rows = []
    matched = strings = 0
    for rec in records:
        for si, raw in enumerate(rec.strings):
            text = raw.decode("utf-8", errors="replace")
            s = _norm(text)
            tr = btm.get(s) if s else None
            strings += 1
            rows.append([rec.rec_idx, si, rec.fn_hint, text, tr or ""])
            if tr:
                matched += 1

    out = proj.briefing_csv
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["rec_idx", "str_idx", "fn_hint", "source_text", "translation"])
        w.writerows(rows)
    proj.set_status("briefing", "translated", True)
    log(f"briefing: {matched:,}/{strings:,} strings matched → {out}")
    return {"matched": matched, "strings": strings, "out": str(out)}


def _cli(argv) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = argv[1:]
    if "--project" not in args or "--ps3" not in args:
        print(__doc__)
        return 1
    proj = P.Project.open(args[args.index("--project") + 1])
    ps3 = Path(args[args.index("--ps3") + 1])
    if not ps3.exists():
        print(f"PS3 folder not found: {ps3}"); return 2
    do_slot = "--slot" in args or "--briefing" not in args
    do_brief = "--briefing" in args or "--slot" not in args
    hash_only = "--hash-only" in args

    if do_slot:
        print("\n=== Import SLOT translations ===")
        try:
            import_slot(proj, ps3, hash_only=hash_only)
        except Exception as e:  # noqa: BLE001
            print(f"  ERROR: {e}")
    if do_brief:
        print("\n=== Import BRIEFING translations ===")
        try:
            import_briefing(proj, ps3)
        except Exception as e:  # noqa: BLE001
            print(f"  ERROR: {e}")
    print("\nReview the filled CSVs in the PSP studios, then Build.")
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv))
