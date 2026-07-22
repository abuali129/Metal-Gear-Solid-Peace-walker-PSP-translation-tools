# PSP SLOT format (SLOT.DAT / SLOT.KEY)

Binary notes for MGS: Peace Walker (PSP, ULUS10509). All values little-endian. This is the
PSP counterpart of the PS3 SLOT format; the differences are called out throughout.

Source of truth: `psp_slot_repack.py`, `olang.py`, `ypk_ohd.py` (all verified byte-identical
roundtrip on this game's files).

## SLOT.KEY — 12-byte entries (PSP)

Each page has one SLOT.KEY entry, **12 bytes** (the PS3 entry is 20 bytes with extra
`unk_a`/`unk_b` — PSP has none):

```
0x00  int32  rawStart      block address, encoded  (see below)
0x04  int32  rawEnd        block end, encoded
0x08  int32  itemHash      CRC32 of the DECRYPTED block
```

- **Block address** = `(raw & 0x000FFFFF) << 11` — i.e. the low 20 bits times the PSP
  sector size `0x800`. `rawStart`/`rawEnd` are **never modified**: blocks are fixed-size and
  repacked in place, so the recompressed payload must fit `blockLength − 16`.
- **`itemHash`** is a CRC32 of the decrypted block that the loader validates (matches stock
  SLOT.KEY exactly for every unmodified page). Repacking a page **must recompute and write it
  back**, or the page renders blank even with byte-perfect content.

## Block layout (SLOT.DAT, per page)

Each page's block, after locating it via the KEY address:

```
0x00  int32  0x00100004
0x04  int32  0
0x08  int32  compressedSize
0x0C  int32  uncompressedSize
0x10  ...    zlib(container)          # the .slot container below
```

## The `.slot` container (decompressed block payload)

The first `0x800` bytes are a directory header; sub-file data follows:

```
0x00  int32  count = N + 3
0x04  int32  0x7F000002
0x08  int32  totalDataSize
0x0C         N × { int32 key, int32 offset }
...   int32  0x7F000000   int32 totalDataSize      # sentinel record
...   int32  0            int32 0                   # terminator
0x800        sub-file data, each padded up to a 16-byte boundary
```

- **`key`**: upper byte = type / extension id; lower 24 bits = file id (the filename hex,
  e.g. `90d5f3`).
- Decompressed-container size is **size-locked** by the loader — see
  `SLOT_BLANK_TEXT_INVESTIGATION.md`. Growth needs the EBOOT-hook overflow path.

## Translatable sub-file kinds

A SLOT page can carry three translatable sub-file types (STAGEDAT carries olang + ohd, no
ypk):

### `.olang` — menu / spirit text (`olang.py`)

```
0x00  magic "RBX\0"
0x04  3 × int32   (unknown)
0x10  int32  header_off   -> entity section
0x14  int32  (unknown)
0x18  int32  ref_off      -> reference section
0x1C  int32  body_off     -> text body

header_off:  int32 unk; int16 entity_cnt; int16 unk;
             entity_cnt × { int32 key, int16 ref_idx, int16 unk }
ref_off:     ref_cnt × { int32 lang_id, int32 text_off, int32 flag }   # text_off rel. body_off
body_off:    UTF-8 NUL-terminated strings, each padded to 2-byte alignment
```

Language ids (`lang_id`): EN `0x0d0e`, FR `0x0d32`, DE `0x0d45`, IT `0x0d94`, JP `0x0db0`,
ES `0x0ed0`.

### `.ypk` — GTT UI / tutorial text (`ypk_ohd.py`)

Per-line GTT records (`GTT\0` magic = `0x00545447`). The editable English lives in the
`fields[5]→[6]` slot; bytes after the first NUL (other-language scraps) are preserved as an
opaque suffix. Each English SLOT page (`page % 6 == 0`) holds its own copy. **No fixed length
cap** — but growth shifts later parts off their stock offsets, handled by the ypk-overflow
EBOOT hook (see the investigation doc).

### `.ohd` — spirit subtitles (`ypk_ohd.py`)

Fixed-stride records: text at `+0x4C`, stride `0x80`, **max 63 UTF-8 bytes + NUL** per
record. Always repacks natively in place — shorten oversized lines to fit.

## Tooling

- **Extract** — `Chrysalis.exe SLOT.DAT` → `slot/<pageIndex>/*.olang …`
- **Repack (in-place)** — `psp_slot_repack.py` (zopfli to fit the fixed block; KEY `itemHash`
  recomputed).
- **Overflow (with decrypted EBOOT)** — `psp_slot_overflow.py` (olang) + `psp_ypk_overflow.py`
  (ypk). See `SLOT_BLANK_TEXT_INVESTIGATION.md`.
