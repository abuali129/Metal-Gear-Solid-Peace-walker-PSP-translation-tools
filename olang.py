"""
olang.py  â€”  Read / write .olang files for MGS: Peace Walker (PS3)

Binary layout (all values little-endian):
  Bytes 0x00â€“0x1F  : file header
    [0x00] magic       : 4 bytes  ("RBX\0")
    [0x04] unknown1â€“3  : 3 Ã— int32
    [0x10] header_off  : int32   â†’ offset of entity section
    [0x14] unknown4    : int32
    [0x18] ref_off     : int32   â†’ offset of reference section
    [0x1C] body_off    : int32   â†’ offset of text body

  At header_off:
    unknown5   : int32
    entity_cnt : int16
    unknown6   : int16
    entities   : entity_cnt Ã— { key:int32, ref_idx:int16, unk:int16 }
      (entity_cnt is also derivable as (ref_off - header_off - 8) // 8)

  At ref_off:
    references : ref_cnt Ã— { lang_id:int32, text_off:int32, flag:int32 }
      (ref_cnt = (body_off - ref_off) // 12)
      text_off is relative to body_off

  At body_off:
    UTF-8 null-terminated strings, each padded to 2-byte alignment

Language lang_id constants (uk0 field):
  EN = 0x0d0e   FR = 0x0d32   DE = 0x0d45
  IT = 0x0d94   JP = 0x0db0   ES = 0x0ed0
"""

import struct
import csv
import os
from dataclasses import dataclass, field
from typing import List, Dict, Tuple


LANG_EN = 0x0d0e
LANG_FR = 0x0d32
LANG_DE = 0x0d45
LANG_IT = 0x0d94
LANG_JP = 0x0db0
LANG_ES = 0x0ed0

LANG_NAMES = {
    LANG_EN: "EN", LANG_FR: "FR", LANG_DE: "DE",
    LANG_IT: "IT", LANG_JP: "JP", LANG_ES: "ES",
}


@dataclass
class Entity:
    key: int
    ref_idx: int
    unk: int


@dataclass
class Reference:
    lang_id: int   # uk0 â€” identifies the language for this slot
    text_off: int  # offset into body (relative to body_off); recalculated on write
    flag: int
    # Derived: index into the ordered text list
    text_idx: int = 0


@dataclass
class OlangFile:
    # Raw header fields preserved for exact roundtrip
    magic: bytes
    unk1: int; unk2: int; unk3: int
    header_off: int; unk4: int; ref_off: int; body_off: int
    # At header_off: unk5(4), entity_count_stored(2), unk6(2)
    # entity_count_stored may differ from len(entities); we preserve it verbatim.
    unk5: int; entity_count_stored: int; unk6: int

    entities:   List[Entity]    = field(default_factory=list)
    references: List[Reference] = field(default_factory=list)
    # Ordered list of unique texts (ordered by original body offset).
    # Indices here correspond to Reference.text_idx.
    texts: List[str] = field(default_factory=list)
    # Raw bytes after the text body (audio-cue hashes or similar engine data).
    # Must be preserved verbatim; dropping them silences voice/music tracks.
    trailer: bytes = field(default_factory=bytes)


# â”€â”€â”€ Reader â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def read(path: str) -> OlangFile:
    with open(path, "rb") as f:
        data = f.read()

    magic = data[0:4]
    unk1, unk2, unk3 = struct.unpack_from("<iii", data, 4)
    header_off, unk4, ref_off, body_off = struct.unpack_from("<iiii", data, 16)

    entity_count = (ref_off - header_off - 8) // 8
    ref_count    = (body_off - ref_off)    // 12

    unk5, entity_count_stored, unk6 = struct.unpack_from("<iHH", data, header_off)

    # Entities
    entities: List[Entity] = []
    pos = header_off + 8
    for _ in range(entity_count):
        key, ref_idx, unk = struct.unpack_from("<iHH", data, pos)
        entities.append(Entity(key, ref_idx, unk))
        pos += 8

    # References
    references: List[Reference] = []
    pos = ref_off
    for _ in range(ref_count):
        lang_id, text_off, flag = struct.unpack_from("<iii", data, pos)
        references.append(Reference(lang_id, text_off, flag))
        pos += 12

    # Build ordered text list (sorted by body offset, deduplicated)
    unique_offsets = sorted(set(r.text_off for r in references))
    texts: List[str] = []
    off_to_idx: Dict[int, int] = {}
    for off in unique_offsets:
        p = body_off + off
        end = data.index(b'\x00', p)
        texts.append(data[p:end].decode('utf-8', errors='replace'))
        off_to_idx[off] = len(texts) - 1

    # Assign text_idx to each reference
    for r in references:
        r.text_idx = off_to_idx[r.text_off]

    # Capture any bytes that follow the text body (audio-cue hashes, engine
    # data, etc.).  These must be written back unchanged; omitting them drops
    # voice/music tracks from cutscenes.
    body_cursor = 0
    for off in unique_offsets:
        p = body_off + off
        end = data.index(b'\x00', p)
        entry_len = (end - p) + 1          # string + null terminator
        if entry_len % 2:
            entry_len += 1                  # 2-byte alignment pad
        body_cursor = max(body_cursor, off + entry_len)
    trailer = data[body_off + body_cursor:]

    return OlangFile(
        magic=magic, unk1=unk1, unk2=unk2, unk3=unk3,
        header_off=header_off, unk4=unk4, ref_off=ref_off, body_off=body_off,
        unk5=unk5, entity_count_stored=entity_count_stored, unk6=unk6,
        entities=entities, references=references, texts=texts,
        trailer=trailer,
    )


# â”€â”€â”€ Writer â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def write(olang: OlangFile, path: str) -> None:
    # Serialise text body; build idxâ†’new_offset map
    body_parts: List[bytes] = []
    idx_to_new_off: Dict[int, int] = {}
    cursor = 0
    for idx, text in enumerate(olang.texts):
        idx_to_new_off[idx] = cursor
        encoded = text.encode('utf-8') + b'\x00'
        if len(encoded) % 2 == 1:
            encoded += b'\x00'           # 2-byte alignment padding
        body_parts.append(encoded)
        cursor += len(encoded)
    body_bytes = b''.join(body_parts)

    entity_count = len(olang.entities)
    ref_count    = len(olang.references)

    # Recalculate section sizes / offsets
    # We preserve header_off, ref_off, body_off as-is so long as
    # the header & reference sections haven't changed size.
    # (Adding/removing entities or references would require updating these.)
    new_body_off = olang.ref_off + ref_count * 12

    trailer = olang.trailer if olang.trailer else b''

    # Pad body with null bytes so total file size is a multiple of 16.
    # PS3 DMA transfers data in 16-byte aligned blocks; without this
    # padding the last few bytes of the trailer (audio-cue hashes) may
    # be silently dropped, causing voice/music to disappear.
    total_unpadded = new_body_off + len(body_bytes) + len(trailer)
    align_pad = (16 - total_unpadded % 16) % 16
    if align_pad:
        body_bytes += b'\x00' * align_pad  # null bytes after last string — invisible to game's string reader

    out = bytearray(new_body_off + len(body_bytes) + len(trailer))

    # File header (32 bytes)
    struct.pack_into("<4siii", out, 0, olang.magic, olang.unk1, olang.unk2, olang.unk3)
    struct.pack_into("<iiii", out, 16,
                     olang.header_off, olang.unk4, olang.ref_off, new_body_off)

    # Entity section â€” write stored entity_count verbatim (may differ from len(entities))
    struct.pack_into("<iHH", out, olang.header_off, olang.unk5,
                     olang.entity_count_stored, olang.unk6)
    pos = olang.header_off + 8
    for e in olang.entities:
        struct.pack_into("<iHH", out, pos, e.key, e.ref_idx, e.unk)
        pos += 8

    # Reference section (text_off recalculated from text_idx)
    pos = olang.ref_off
    for r in olang.references:
        new_off = idx_to_new_off[r.text_idx]
        struct.pack_into("<iii", out, pos, r.lang_id, new_off, r.flag)
        pos += 12

    # Text body
    out[new_body_off:new_body_off + len(body_bytes)] = body_bytes

    # Trailer (audio-cue hashes / engine data after the body — must be preserved)
    if trailer:
        tail_off = new_body_off + len(body_bytes)
        out[tail_off:tail_off + len(trailer)] = trailer

    with open(path, "wb") as f:
        f.write(out)


# â”€â”€â”€ Export to CSV â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def export_csv(olang: OlangFile, csv_path: str,
               source_lang: int = LANG_EN) -> None:
    """
    Write a translation CSV with columns:
      entity_key, ref_idx, text_idx, source_text, translation

    source_lang selects which language slot to use as the source column.
    translation column is left empty for the translator to fill in.
    """
    rows: List[Dict] = []
    ref_count = len(olang.references)

    # Build the set of ref_idx positions claimed by unk==1 (leaf) entities.
    # Any non-leaf entity at the same ref_idx is an umbrella/parent node that
    # must be skipped; it would otherwise produce a duplicate translation row.
    # Note: non-unk=1 entities at UNIQUE ref_idx positions are kept — they
    # can be standalone dialogue entries with real text (e.g. unk==2 in some
    # cutscene files).
    leaf_ref_set = {e.ref_idx for e in olang.entities if e.unk == 1}

    for entity in olang.entities:
        # Skip umbrella entities: non-leaf entities that share ref_idx with a
        # unk==1 leaf (unk values seen: 4, 5, and others).
        if entity.unk != 1 and entity.ref_idx in leaf_ref_set:
            continue

        start = entity.ref_idx
        # Guard: entities whose ref_idx equals or exceeds ref_count are invalid
        if start >= ref_count:
            continue

        # Find end of this entity's block (next entity's ref_idx or total refs)
        next_starts = sorted(
            e.ref_idx for e in olang.entities if e.ref_idx > start
        )
        end = min(next_starts[0], ref_count) if next_starts else ref_count

        source_text = ""
        for i in range(start, end):
            if olang.references[i].lang_id == source_lang:
                source_text = olang.texts[olang.references[i].text_idx]
                break

        rows.append({
            "entity_key":   f"{entity.key:#010x}",
            "ref_idx":      start,
            "text_idx":     olang.references[start].text_idx if start < ref_count else -1,
            "source_text":  source_text,
            "translation":  "",
        })

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "entity_key", "ref_idx", "text_idx", "source_text", "translation"
        ])
        writer.writeheader()
        writer.writerows(rows)


# â”€â”€â”€ Import from CSV â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def import_csv(olang: OlangFile, csv_path: str,
               target_lang: int = LANG_EN) -> None:
    """
    Read translations from CSV and replace the target_lang slot text in-place.
    Rows with an empty 'translation' column are skipped (source text kept).
    Modifies olang in-place.
    """
    with open(csv_path, "r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    ref_count = len(olang.references)

    for row in rows:
        translation = row.get("translation", "")
        if not translation.strip():   # skip empty / whitespace-only cells
            continue

        start = int(row["ref_idx"])
        next_starts = sorted(
            e.ref_idx for e in olang.entities if e.ref_idx > start
        )
        end = next_starts[0] if next_starts else ref_count

        for i in range(start, end):
            ref = olang.references[i]
            if ref.lang_id == target_lang:
                old_idx = ref.text_idx
                # Check if this text_idx is shared by other references
                shared = [
                    j for j, r in enumerate(olang.references)
                    if r.text_idx == old_idx and j != i
                ]
                if shared:
                    # Add a new text entry to avoid clobbering shared text
                    new_idx = len(olang.texts)
                    olang.texts.append(translation)
                    ref.text_idx = new_idx
                else:
                    olang.texts[old_idx] = translation
                break


# â"€â"€â"€ CLI â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€â"€

if __name__ == "__main__":
    import argparse, sys

    parser = argparse.ArgumentParser(
        prog="olang.py",
        description="Extract / inject text in MGS Peace Walker .olang files",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python olang.py -e lang_start_ps3.olang translations.csv\n"
            "  python olang.py -i original.olang translations.csv modded.olang"
        ),
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("-e", dest="export", action="store_true",
                      help="Export English strings to CSV  (olang -> csv)")
    mode.add_argument("-i", dest="do_import", action="store_true",
                      help="Import translations from CSV, overwrite the .olang file  (csv -> olang)")
    parser.add_argument("olang_file",  help="Path to the source .olang file")
    parser.add_argument("csv_file",    help="CSV file path")
    parser.add_argument("output_file", nargs="?", default=None,
                        help="Output .olang path for -i (default: overwrite source)")

    args = parser.parse_args()

    if args.export:
        o = read(args.olang_file)
        export_csv(o, args.csv_file)
        print(f"Exported {len(o.entities)} strings  ->  {args.csv_file}")

    elif args.do_import:
        out = args.output_file or args.olang_file
        o = read(args.olang_file)
        import_csv(o, args.csv_file)
        write(o, out)
        print(f"Imported translations  ->  {out}")

