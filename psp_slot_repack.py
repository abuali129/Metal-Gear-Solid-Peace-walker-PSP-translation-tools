"""
psp_slot_repack.py — Repack the PSP MGS:PW SLOT.DAT after editing extracted olang/sub-files.

PSP differs from the PS3 repacker (slot_repack.py):
  * SLOT.KEY entries are 12 bytes (rawStart, rawEnd, itemHash) — NO unk_a/unk_b.
  * Block address = (raw & 0x000FFFFF) << 11   (PSP sector = 0x800). rawStart/rawEnd are
    NEVER modified (blocks are fixed-size, in-place only), so the recompressed payload
    must fit (blockLength - 16).
  * itemHash IS a CRC32-of-decrypted-block the loader validates (verified: matches stock
    SLOT.KEY exactly for every unmodified page) — it is recomputed and written back for
    every repacked page, or the page blanks in-game even with byte-perfect content.

The .slot container (decompressed block payload) header lives in the first 0x800 bytes:
    0x00 int32  count = N + 3
    0x04 int32  0x7F000002
    0x08 int32  totalDataSize
    0x0C        N * (int32 key, int32 offset)
    ...  int32  0x7F000000   int32 totalDataSize     (sentinel)
    ...  int32  0            int32 0
    0x800        sub-file data, each padded up to a 16-byte boundary
  key: upper byte = type/extension id, lower 24 bits = file id (the filename hex).

Block layout (after decrypt, before zlib):
    0x00 int32 0x00100004   0x04 int32 0   0x08 int32 compressedSize   0x0C int32 uncompressedSize
    0x10        zlib(container)

Workflow:
  1. Extract originals with Chrysalis:  Chrysalis.exe SLOT.DAT   (-> slot/<pageIndex>/*.olang ...)
  2. Edit sub-files in a parallel mod dir: <moddir>/slot/<pageIndex>/<file>
  3. Repack:  python psp_slot_repack.py <orig SLOT.DAT> --mod-dir <moddir> [--dry-run]

Only sub-files that differ from the original block are spliced in. The original SLOT.DAT/KEY
are read (never written); results go to --out (default: alongside, SLOT.DAT/SLOT.KEY there).
"""

import struct, zlib, os, shutil, argparse, sys
from pathlib import Path
from typing import Dict, List, Tuple, Optional

SECTOR     = 0x800          # PSP sector (block granularity)
ADDR_SHIFT = 0xB           # rawAddr << 11
ADDR_MASK  = 0x000FFFFF
KEY_HDR    = 12            # 3 x int32 hashes
KEY_STRIDE = 12            # rawStart, rawEnd, itemHash
KEY_CONST  = 0x02E90EDD
HDR_SIZE   = 0x800

# extension id (upper byte of key) -> name, matching PeaceWalkerTools EXT_TABLE subset
EXT_TABLE = {
    0x5D: "olang", 0x14: "txp", 0x60: "slot", 0x02: "gcx", 0x13: "mdp",
    0x68: "png",  0x1E: "ohd",  0x1C: "ypk",  0x01: "bin", 0xF2: "cnf",
}


def crypt(data: bytes, h0: int, h1: int, h2: int) -> bytes:
    """Symmetric XOR stream cipher (encrypt == decrypt). Matches DecryptionUtility.Decrypt."""
    page_key = (h0 ^ h1) & 0xFFFFFFFF
    high = ((page_key ^ 0x6576) << 16 | page_key) & 0xFFFFFFFF   # initial keystream word
    low  = (page_key * h2) & 0xFFFFFFFF
    arr = bytearray(data)
    for pos in range(0, (len(arr) // 4) * 4, 4):
        val = struct.unpack_from('<I', arr, pos)[0] ^ high
        struct.pack_into('<I', arr, pos, val)
        high = (low + high * KEY_CONST) & 0xFFFFFFFF
    return bytes(arr)


def ext_name(key: int) -> str:
    t = (key >> 24) & 0xFF
    return EXT_TABLE.get(t, f"unk{t:02x}")


def parse_container(blob: bytes) -> Tuple[int, List[dict]]:
    """Parse a decompressed .slot container. Returns (marker, [ {key,offset,length,data} ])."""
    count, marker, total = struct.unpack_from('<iii', blob, 0)
    items: List[dict] = []
    pos = 0x0C
    pairs: List[Tuple[int, int]] = []
    while True:
        key, off = struct.unpack_from('<Ii', blob, pos)
        pos += 8
        pairs.append((key, off))
        if key == 0x7F000000:
            break
    # last real pair is the sentinel (key 0x7F000000, off=total); files precede it
    for i in range(len(pairs) - 1):
        key, off = pairs[i]
        nxt_off  = pairs[i + 1][1]
        length   = nxt_off - off
        data     = blob[HDR_SIZE + off: HDR_SIZE + off + length]
        items.append({'key': key, 'offset': off, 'length': length, 'data': data})
    return marker, items, total


def build_container(marker: int, items: List[dict]) -> bytes:
    """Re-serialise sub-files into a .slot container, recomputing offsets (16-byte aligned)."""
    out_data = bytearray()
    rebuilt: List[Tuple[int, int]] = []   # (key, offset)
    for it in items:
        raw = it['data']
        padded = (len(raw) + 15) & ~15
        rebuilt.append((it['key'], len(out_data)))
        out_data += raw + b'\x00' * (padded - len(raw))
    total = len(out_data)

    hdr = bytearray()
    hdr += struct.pack('<iii', len(items) + 3, marker, total)
    for key, off in rebuilt:
        hdr += struct.pack('<Ii', key, off)
    hdr += struct.pack('<Ii', 0x7F000000, total)
    hdr += struct.pack('<ii', 0, 0)
    if len(hdr) > HDR_SIZE:
        raise ValueError(f"container header {len(hdr)} bytes exceeds 0x800 (too many sub-files)")
    hdr += b'\x00' * (HDR_SIZE - len(hdr))
    return bytes(hdr) + bytes(out_data)


def _zopfli(container: bytes) -> Optional[bytes]:
    """Best-effort maximal deflate via zopfli (produces a standard zlib stream). None if unavailable."""
    try:
        import zopfli
    except ImportError:
        return None
    c = zopfli.ZopfliCompressor(zopfli.ZOPFLI_FORMAT_ZLIB, iterations=50)
    return c.compress(container) + c.flush()


def compress_fit(container: bytes, max_payload: int) -> Tuple[Optional[bytes], str]:
    """Compress as tightly as needed to fit max_payload. Returns (payload|None, method)."""
    for level in (6, 9):
        comp = zlib.compress(container, level)
        if len(comp) <= max_payload:
            return comp, f"zlib-{level}"
    z = _zopfli(container)
    if z is not None and len(z) <= max_payload:
        return z, "zopfli"
    return None, ""


class SlotKey:
    def __init__(self, path: str):
        raw = Path(path).read_bytes()
        self.h0, self.h1, self.h2 = struct.unpack_from('<iii', raw, 0)
        self.n = (len(raw) - KEY_HDR) // KEY_STRIDE
        self._raw = bytearray(raw)

    def entry(self, idx: int) -> Tuple[int, int, int, int, int]:
        off = KEY_HDR + idx * KEY_STRIDE
        raw_start, raw_end, item_hash = struct.unpack_from('<IIi', self._raw, off)
        start = (raw_start & ADDR_MASK) << ADDR_SHIFT
        end   = (raw_end   & ADDR_MASK) << ADDR_SHIFT
        return start, end, item_hash, raw_start, raw_end

    def set_item_hash(self, idx: int, decrypted_block: bytes) -> None:
        """itemHash is CRC32 of the DECRYPTED block (verified: matches stock SLOT.KEY exactly
        for every unmodified page). The engine validates it before rendering — a stale hash
        after repack (recompression changes the decrypted bytes) blanks the page even when the
        content itself is fine."""
        crc = zlib.crc32(decrypted_block) & 0xFFFFFFFF
        off = KEY_HDR + idx * KEY_STRIDE + 8
        struct.pack_into('<i', self._raw, off, struct.unpack('<i', struct.pack('<I', crc))[0])

    def to_bytes(self) -> bytes:
        return bytes(self._raw)


def repack(dat_path: str, key_path: str, mod_dir: str, out_dir: str,
           dry_run: bool, only_pages: Optional[List[int]]) -> int:
    key = SlotKey(key_path)
    dat = bytearray(Path(dat_path).read_bytes())
    mod_root = Path(mod_dir)
    slot_root = mod_root / 'slot' if (mod_root / 'slot').is_dir() else mod_root

    print(f"SLOT.DAT : {dat_path}  ({len(dat):,} bytes)")
    print(f"SLOT.KEY : {key_path}  ({key.n} entries)")
    print(f"mod slot : {slot_root}")
    print(f"dry run  : {dry_run}\n")

    page_dirs = sorted((p for p in slot_root.iterdir() if p.is_dir() and p.name.isdigit()),
                       key=lambda p: int(p.name))
    changed = 0
    overflow_pages: List[int] = []
    decomp_overflow_pages: List[int] = []

    for pdir in page_dirs:
        idx = int(pdir.name)
        if only_pages is not None and idx not in only_pages:
            continue
        if idx >= key.n:
            continue
        mod_files = {f.name: f.read_bytes() for f in pdir.iterdir() if f.is_file()}
        if not mod_files:
            continue

        start, end, item_hash, _rs, _re = key.entry(idx)
        block_len = end - start
        if block_len <= 0:
            continue
        raw = bytes(dat[start:end])
        dec = crypt(raw, key.h0, key.h1, key.h2)
        comp_sz, uncomp_sz = struct.unpack_from('<II', dec, 8)
        try:
            container = zlib.decompress(dec[16:16 + comp_sz])
        except Exception as e:
            print(f"  page {idx}: decompress failed ({e}) — skipped")
            continue

        marker, items, _total = parse_container(container)
        orig_container_len = len(container)

        # Map sub-files by their on-disk filename ({low24:x6}.{ext})
        by_name = {f"{it['key'] & 0xFFFFFF:06x}.{ext_name(it['key'])}": it for it in items}

        applied = []
        for fname, new_data in mod_files.items():
            it = by_name.get(fname.lower())
            if it is None:
                print(f"  page {idx}: '{fname}' not in container — skipped")
                continue
            if it['data'][:len(new_data)] == new_data and len(it['data']) == ((len(new_data) + 15) & ~15):
                continue  # unchanged (account for padding)
            old = len(it['data'])
            it['data'] = new_data
            applied.append((fname, old, len(new_data)))

        if not applied:
            continue

        new_container = build_container(marker, items)

        # The engine requires the DECOMPRESSED container to be the exact original byte
        # size (verified in-game: any deviation — even +16 bytes — blanks the whole page,
        # while an exact-size match renders fine regardless of content changes). Pad up
        # to match; a container that's already larger can't be padded and must be trimmed.
        if len(new_container) < orig_container_len:
            new_container = new_container + b'\x00' * (orig_container_len - len(new_container))
        elif len(new_container) > orig_container_len:
            over = len(new_container) - orig_container_len
            print(f"  page {idx}: *** DECOMPRESSED OVERFLOW *** container {len(new_container):,}b "
                  f"> stock {orig_container_len:,}b (+{over:,}b) — engine requires exact size — SKIPPED")
            decomp_overflow_pages.append(idx)
            continue

        max_payload = block_len - 16
        comp, method = compress_fit(new_container, max_payload)

        for fname, old, new in applied:
            print(f"  page {idx}: '{fname}'  {old:,} -> {new:,} bytes")

        if comp is None:
            z = _zopfli(new_container)
            best = len(z) if z is not None else len(zlib.compress(new_container, 9))
            tag = "zopfli" if z is not None else "zlib9"
            print(f"  page {idx}: *** COMPRESSED OVERFLOW *** payload {best:,}b ({tag}) "
                  f"> block budget {max_payload:,}b (+{best - max_payload:,}b) — SKIPPED")
            overflow_pages.append(idx)
            continue

        block = bytearray(block_len)
        struct.pack_into('<IIII', block, 0, 0x00100004, 0, len(comp), len(new_container))
        block[16:16 + len(comp)] = comp
        enc = crypt(bytes(block), key.h0, key.h1, key.h2)

        head = max_payload - len(comp)
        print(f"  page {idx}: OK  container {len(container):,} -> {len(new_container):,}b  "
              f"compressed {comp_sz:,} -> {len(comp):,}b ({method}) / {max_payload:,}b budget  headroom={head:,}b")

        if not dry_run:
            dat[start:end] = enc
            key.set_item_hash(idx, bytes(block))   # itemHash = CRC32(decrypted block); keep it consistent
                                                    # even though live testing showed the engine does NOT
                                                    # gate rendering on it (the real gate is exact decomp size)
        changed += 1

    print()
    if decomp_overflow_pages:
        print(f"*** {len(decomp_overflow_pages)} page(s) overflowed the DECOMPRESSED size: {decomp_overflow_pages}")
        print("***   The engine requires the exact stock decompressed size — these need shorter")
        print("***   translations (trim strings) until they fit at or under the original size.\n")
    if overflow_pages:
        print(f"*** {len(overflow_pages)} page(s) overflowed the compressed block budget: {overflow_pages}")
        print("***   These need shorter translations (trim strings) — the PSP block size is fixed.\n")

    if dry_run:
        print(f"Dry run: {changed} page(s) would be repacked.")
        return changed

    if changed == 0:
        print("No pages changed — nothing written.")
        return 0

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    out_dat = out / 'SLOT.DAT'
    out_key = out / 'SLOT.KEY'
    out_dat.write_bytes(dat)
    out_key.write_bytes(key.to_bytes())
    print(f"Written: {out_dat}  ({len(dat):,} bytes)")
    print(f"Written: {out_key}  (itemHash recomputed for {changed} repacked page(s))")
    print(f"Done. {changed} page(s) repacked.")
    return changed


if __name__ == '__main__':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass
    ap = argparse.ArgumentParser(description='Repack PSP MGS:PW SLOT.DAT (SLOT.KEY untouched).')
    ap.add_argument('dat', help='Path to the ORIGINAL SLOT.DAT (SLOT.KEY must be alongside)')
    ap.add_argument('--mod-dir', required=True,
                    help='Folder holding modified pages (contains slot/<pageIndex>/<file> or <pageIndex>/<file>)')
    ap.add_argument('--out', default=None,
                    help='Output folder for the new SLOT.DAT/SLOT.KEY (default: <mod-dir>/out)')
    ap.add_argument('--pages', default=None, help='Comma-separated page indexes to restrict to')
    ap.add_argument('--dry-run', action='store_true', help='Report fit without writing')
    args = ap.parse_args()

    dat_path = str(Path(args.dat).resolve())
    key_path = str(Path(dat_path).parent / 'SLOT.KEY')
    if not os.path.exists(dat_path): ap.error(f'SLOT.DAT not found: {dat_path}')
    if not os.path.exists(key_path): ap.error(f'SLOT.KEY not found next to SLOT.DAT: {key_path}')
    out_dir = args.out or str(Path(args.mod_dir).resolve() / 'out')
    only = [int(x) for x in args.pages.split(',')] if args.pages else None
    repack(dat_path, key_path, args.mod_dir, out_dir, args.dry_run, only)
