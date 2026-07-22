#!/usr/bin/env python3
"""
psp_briefing.py  —  MGS Peace Walker **PSP** BRIEFING.DAT text extractor / injector
===================================================================================

PSP fork of `briefing.py` (PS3).  The PSP BRIEFING.DAT is the same sequential
record container as the PS3 file, with two differences, both confirmed by
byte-exact round-trip against the real PSP MLG file (3,427,072 B, 2,290 records):

  1. Record magic is ``06 3B 5D 4B`` (not ``oEbN``).
  2. The header is shifted **-4 bytes** vs PS3 — the PSP record has ONE pad word
     where the PS3 port has two.  Everything else (UTF-8 text, null-terminated
     strings, ``\n`` line breaks, the str[0]==str[1] duplicate-pointer pattern,
     the FON\\0 audio suffix, 16-byte record alignment) is identical.

  PSP record layout
  ─────────────────
  [0x00] magic        b"\x06\x3B\x5D\x4B"  (4 bytes)
  [0x04] pad          0xFFFFFFFF  (4 bytes)        <- PS3 has a 2nd pad here
  [0x08] fon_off      u32 LE — offset from record start to the FON marker area
  [0x0C] hdr_const    u32 LE = 0x14  (always)
  [0x10] u5           u32 LE — (text_base - 0x08), byte count from 0x08 to body
  [0x14] fon_off_m4   u32 LE = fon_off - 4  (always)
  [0x18 .. text_base) string offset table: nstr × u32 LE offsets from text_base
  [text_base ..)      null-terminated UTF-8 strings
  [text_end ..)       suffix — zero pad + optional "FON\\0" + audio cue data
                      (preserved verbatim on re-injection)

  text_base = record_base + 0x08 + u5
  nstr      = (u5 - 0x10) // 4

PSP vs PS3 growth behaviour
───────────────────────────
On PS3 the engine breaks when records shift position (a downstream-cascade
hang), so the PS3 tool is in-place-only.  The PSP engine **walks BRIEFING.DAT
dynamically** — growing a record does NOT break following records (confirmed
in PPSSPP, "Architecture G").  So PSP supports a real ``--grow`` mode: full
Arabic translation with no per-record size cap.  BRIEFING.DAT is a standalone
file in USRDIR, so testing is a direct file swap (no SLOT.DAT repack).

Usage
─────
  python psp_briefing.py export  BRIEFING.DAT  out.csv
  python psp_briefing.py import  BRIEFING.DAT  translations.csv  out.DAT  [--grow] [--no-reshape]
  python psp_briefing.py verify  BRIEFING.DAT

CSV columns: rec_idx, str_idx, fn_hint, source_text, translation
  fn_hint     = audio filename from the FON section (empty if none)
  source_text = original text (read-only reference)
  translation = replacement text (empty = keep original)
  (column name `source_text` matches translation_editor.py, so that GUI edits this CSV directly.)
"""

import csv
import io
import struct
import sys
from pathlib import Path
from typing import List, NamedTuple

# ---------------------------------------------------------------------------
# Constants — PSP layout
# ---------------------------------------------------------------------------
MAGIC     = b"\x06\x3B\x5D\x4B"     # PSP record magic (PS3 was b"oEbN")
HDR_CONST = 0x14
PAD_U32   = 0xFFFFFFFF
FON_MAGIC = b"FON\x00"

# Header field offsets (shifted -4 from PS3)
OFF_FON     = 0x08      # fon_off            (PS3 0x0C)
OFF_HDRC    = 0x0C      # hdr_const = 0x14   (PS3 0x10)
OFF_U5      = 0x10      # u5                 (PS3 0x14)
OFF_FONM4   = 0x14      # fon_off - 4        (PS3 0x18)
OFF_TABLE   = 0x18      # string offset table(PS3 0x1C)
TEXT_BASE_C = 0x08      # text_base = rec + 0x08 + u5   (PS3 0x0C)


class BriefRecord(NamedTuple):
    rec_idx:        int
    rec_off:        int
    fon_off:        int
    u5:             int
    str_offsets:    List[int]
    strings:        List[bytes]     # raw UTF-8, no null
    text_body_size: int
    suffix:         bytes
    fn_hint:        str


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------
def _find_records(data: bytes) -> List[int]:
    offsets: List[int] = []
    start = 0
    while True:
        pos = data.find(MAGIC, start)
        if pos == -1:
            break
        offsets.append(pos)
        start = pos + 4
    return offsets


def _u32(data: bytes, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


def _p32(val: int) -> bytes:
    return struct.pack("<I", val & 0xFFFFFFFF)


def _extract_fn_hint(suffix: bytes) -> str:
    """Return the audio filename following FON\\0 (printable run >= 8 chars)."""
    pos = suffix.find(FON_MAGIC)
    if pos == -1:
        return ""
    buf = bytearray()
    in_run = False
    for b in suffix[pos + 4:]:
        if 0x30 <= b <= 0x7A:
            buf.append(b)
            in_run = True
        elif in_run and b == 0 and len(buf) >= 8:
            break
        elif in_run:
            buf.clear()
            in_run = False
    return buf.decode("ascii", errors="replace") if len(buf) >= 8 else ""


def _decode_strings(data: bytes, text_base: int, str_offsets: List[int]) -> List[bytes]:
    out: List[bytes] = []
    for soff in str_offsets:
        start = text_base + soff
        end   = data.index(b"\x00", start)
        out.append(data[start:end])
    return out


# ---------------------------------------------------------------------------
# Parse
# ---------------------------------------------------------------------------
def parse_file(data: bytes) -> List[BriefRecord]:
    rec_offsets = _find_records(data)
    records: List[BriefRecord] = []

    for idx, roff in enumerate(rec_offsets):
        fon_off   = _u32(data, roff + OFF_FON)
        u5        = _u32(data, roff + OFF_U5)
        text_base = roff + TEXT_BASE_C + u5
        nstr      = (u5 - 0x10) // 4

        str_offsets = [_u32(data, roff + OFF_TABLE + i * 4) for i in range(nstr)]
        strings     = _decode_strings(data, text_base, str_offsets)

        body_size = 0
        seen: set = set()
        for soff, s in zip(str_offsets, strings):
            if soff not in seen:
                seen.add(soff)
                body_size = max(body_size, soff + len(s) + 1)
        text_body_size = body_size if body_size else 1

        text_end  = text_base + text_body_size
        next_roff = rec_offsets[idx + 1] if idx + 1 < len(rec_offsets) else len(data)
        suffix    = data[text_end:next_roff]

        records.append(BriefRecord(
            rec_idx=idx, rec_off=roff, fon_off=fon_off, u5=u5,
            str_offsets=str_offsets, strings=strings,
            text_body_size=text_body_size, suffix=suffix,
            fn_hint=_extract_fn_hint(suffix),
        ))
    return records


# ---------------------------------------------------------------------------
# Rebuild one record
# ---------------------------------------------------------------------------
def _resolve_new_by_off(rec: BriefRecord, new_strings: List[bytes]) -> dict:
    """Map each unique original offset -> chosen bytes (translation or original)."""
    orig_by_off: dict = {}
    for soff, s in zip(rec.str_offsets, rec.strings):
        orig_by_off.setdefault(soff, s)
    new_by_off: dict = {}
    for i, soff in enumerate(rec.str_offsets):
        if soff in new_by_off:
            continue
        cand = new_strings[i] if i < len(new_strings) else b""
        new_by_off[soff] = cand if cand else orig_by_off[soff]
    return new_by_off


def _header(rec: BriefRecord, fon_off: int, new_offsets: List[int]) -> bytes:
    hdr = (MAGIC
           + _p32(PAD_U32)
           + _p32(fon_off)
           + _p32(HDR_CONST)
           + _p32(rec.u5)
           + _p32(fon_off - 4))
    for no in new_offsets:
        hdr += _p32(no)
    return hdr


def _rebuild_record(rec: BriefRecord, new_strings: List[bytes]) -> bytes:
    """Full rebuild with growth allowed (fon_off shifts by the body delta)."""
    new_by_off = _resolve_new_by_off(rec, new_strings)
    uniq = sorted(set(rec.str_offsets))
    pos_map: dict = {}
    body = bytearray()
    for soff in uniq:
        pos_map[soff] = len(body)
        body += new_by_off[soff] + b"\x00"

    new_offsets = [pos_map[soff] for soff in rec.str_offsets]
    delta       = len(body) - rec.text_body_size
    new_fon_off = rec.fon_off + delta

    record = _header(rec, new_fon_off, new_offsets) + bytes(body) + rec.suffix
    pad = (16 - (len(record) % 16)) % 16
    return record + b"\x00" * pad


def _rebuild_record_inplace(rec: BriefRecord, new_strings: List[bytes]) -> bytes:
    """Fixed-size rewrite: body stays exactly text_body_size; fon_off unchanged.
    Oversize translations fall back to the original strings for that record."""
    new_by_off = _resolve_new_by_off(rec, new_strings)
    uniq = sorted(set(rec.str_offsets))

    pos_map: dict = {}
    body = bytearray()
    for soff in uniq:
        pos_map[soff] = len(body)
        body += new_by_off[soff] + b"\x00"

    if len(body) > rec.text_body_size:        # too big -> revert to originals
        orig_by_off: dict = {}
        for soff, s in zip(rec.str_offsets, rec.strings):
            orig_by_off.setdefault(soff, s)
        pos_map = {}
        body = bytearray()
        for soff in uniq:
            pos_map[soff] = len(body)
            body += orig_by_off[soff] + b"\x00"

    body += b"\x00" * (rec.text_body_size - len(body))
    new_offsets = [pos_map[soff] for soff in rec.str_offsets]

    record = _header(rec, rec.fon_off, new_offsets) + bytes(body) + rec.suffix
    assert len(record) % 16 == 0, f"rec {rec.rec_idx}: not 16-byte aligned"
    return record


# ---------------------------------------------------------------------------
# Arabic Form-B reshaping (shared with PS3 pipeline via arabic_forms.py)
# ---------------------------------------------------------------------------
def _reshape_arabic(text: str) -> str:
    if not any('؀' <= c <= 'ۿ' for c in text):
        return text
    try:
        import arabic_forms
    except ImportError:
        return text
    # PSP: keep real Arabic punctuation (U+060C/061B/061F) — the PGF font has those glyphs,
    # unlike the PS3 FE75/FEFD/FEFE carriers which a normal Arabic TTF leaves blank.
    return arabic_forms.shape(text)


def _load_translations(csv_path: str, reshape_arabic: bool):
    """Return (trans map, attempted, succeeded)."""
    trans: dict = {}
    attempted = succeeded = 0
    with open(csv_path, "r", newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            try:
                ri = int(row["rec_idx"]); si = int(row["str_idx"])
            except (KeyError, ValueError):
                continue
            val = (row.get("translation") or "").strip()
            if not val:
                continue
            if reshape_arabic and any('؀' <= c <= 'ۿ' for c in val):
                attempted += 1
                shaped = _reshape_arabic(val)
                if any('ﹰ' <= c <= '﻿' for c in shaped):
                    succeeded += 1
                val = shaped
            trans[(ri, si)] = val.encode("utf-8")
    return trans, attempted, succeeded


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------
def export_csv(dat_path: str, csv_path: str) -> None:
    data = Path(dat_path).read_bytes()
    records = parse_file(data)
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["rec_idx", "str_idx", "fn_hint", "source_text", "translation"])
        total = 0
        for rec in records:
            for si, raw in enumerate(rec.strings):
                w.writerow([rec.rec_idx, si, rec.fn_hint,
                            raw.decode("utf-8", errors="replace"), ""])
                total += 1
    print(f"Exported {len(records)} records, {total} strings -> {csv_path}")


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------
def import_csv(dat_path: str, csv_path: str, out_path: str,
               reshape_arabic: bool = True, grow: bool = False) -> None:
    data = Path(dat_path).read_bytes()
    records = parse_file(data)
    trans, attempted, succeeded = _load_translations(csv_path, reshape_arabic)

    out = bytearray()
    changed = skipped = grown = 0
    total_delta = 0
    for rec in records:
        new_strings: List[bytes] = []
        has_tr = False
        for si in range(len(rec.str_offsets)):
            key = (rec.rec_idx, si)
            if key in trans:
                new_strings.append(trans[key]); has_tr = True
            else:
                new_strings.append(b"")

        body_size = 0
        if has_tr:
            new_by_off = _resolve_new_by_off(rec, new_strings)
            body_size = sum(len(new_by_off[soff]) + 1 for soff in sorted(set(rec.str_offsets)))

        if grow:
            out += _rebuild_record(rec, new_strings)
            if has_tr:
                changed += sum(1 for s in new_strings if s)
                if body_size > rec.text_body_size:
                    grown += 1
                    total_delta += body_size - rec.text_body_size
        else:
            if has_tr and body_size <= rec.text_body_size:
                changed += sum(1 for s in new_strings if s)
            elif has_tr:
                skipped += 1
                new_strings = []
            out += _rebuild_record_inplace(rec, new_strings)

    if not grow:
        assert len(out) == len(data), f"BUG: {len(out)} != {len(data)}"
    Path(out_path).write_bytes(bytes(out))

    print(f"Injected {changed} translated strings -> {out_path}")
    if reshape_arabic and attempted:
        if succeeded:
            print(f"Reshaped {succeeded}/{attempted} Arabic translation(s) to Presentation Forms-B.")
        else:
            print(f"WARNING: {attempted} Arabic translation(s) not reshaped "
                  f"(pip install arabic-reshaper python-bidi).")
    if grow:
        delta = len(out) - len(data)
        print(f"Grew {grown} record(s) by {total_delta:,} B of text.")
        print(f"File size: {len(out):,} bytes (original {len(data):,}, delta {delta:+,}).")
        print("PSP engine walks BRIEFING.DAT dynamically — growth is expected to be safe "
              "(verify in PPSSPP). BRIEFING.DAT is standalone in USRDIR: swap the file to test.")
    else:
        if skipped:
            print(f"Skipped {skipped} record(s) — translation too large for in-place slot.")
            print("  Use --grow for unlimited PSP text (file size will change).")
        print(f"File size: {len(out):,} bytes (UNCHANGED).")


# ---------------------------------------------------------------------------
# Verify round-trip
# ---------------------------------------------------------------------------
def verify_roundtrip(dat_path: str) -> None:
    data = Path(dat_path).read_bytes()
    records = parse_file(data)
    out = bytearray()
    for rec in records:
        out += _rebuild_record(rec, [b""] * len(rec.str_offsets))
    if bytes(out) == data:
        print(f"Round-trip OK — byte-identical ({len(records)} records, {len(data):,} bytes).")
    else:
        for i, (a, b) in enumerate(zip(data, bytes(out))):
            if a != b:
                print(f"First diff at 0x{i:X}: original={a:02X} rebuilt={b:02X}")
                break
        print(f"Round-trip FAILED. original={len(data)} rebuilt={len(out)}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main() -> None:
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    except Exception:
        pass

    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return
    cmd = args[0].lower()

    if cmd == "export" and len(args) >= 3:
        export_csv(args[1], args[2])
    elif cmd == "import" and len(args) >= 4:
        import_csv(args[1], args[2], args[3],
                   reshape_arabic="--no-reshape" not in args,
                   grow="--grow" in args)
    elif cmd == "verify" and len(args) >= 2:
        verify_roundtrip(args[1])
    else:
        print("Usage:")
        print("  python psp_briefing.py export  BRIEFING.DAT  out.csv")
        print("  python psp_briefing.py import  BRIEFING.DAT  translations.csv  out.DAT  [--grow] [--no-reshape]")
        print("  python psp_briefing.py verify  BRIEFING.DAT")
        print()
        print("Modes:")
        print("  default : in-place; oversize records skipped; file size unchanged (safest).")
        print("  --grow  : full rebuild; unlimited text; file size changes. PSP-safe (engine")
        print("            walks records dynamically). Verify in PPSSPP after a file swap.")
        sys.exit(1)


if __name__ == "__main__":
    main()
