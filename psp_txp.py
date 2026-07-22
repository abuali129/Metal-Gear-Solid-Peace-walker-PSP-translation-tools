"""
psp_txp.py — PSP MGS:PW .txp texture codec (TXP <-> PNG).

Ported from PeaceWalkerTools' TXP.cs + ImageUtility.cs (whose PNG path was disabled with an
early `Dump(); return;`). Handles the palettized formats the game uses: Indexed4 (16-colour,
4 bits/px) and Indexed8 (256-colour, 8 bits/px), with the PSP 16-byte×8 swizzle and optional
zlib-compressed pixel blocks. Non-palettized masters (direct RGBA/DXT) are reported and skipped.

TXP layout (all little-endian):
  header (32 B): typeFlag, key, count, metaCount, colorCount, header1Start, header2Start, paletteStart
  master image  (count × 20 B): u0, u1, u2, then (u3, pixelStart) if (u0&0xFF)>0x10 else (pixelStart, u3)
                 compressed if (u0>>4)&0xF != 0 ; rawHeight = u1 & 0xFFF
  sub image     (metaCount × 40 B): u4, u5, u6, paletteStart, X,Y,RatioX,RatioY (float),
                 W,H,OffsetX,OffsetY (int16) ; PixelDataIndex = (u6-0x20)/0x14
  palettes:     RGBA bytes from subs[0].paletteStart up to masters[0].pixelStart
  pixel data:   at each master.pixelStart; if compressed: [int32 compSize][zlib(data)]

Encode is IN-PLACE (like TXP.cs Pack): dimensions/palette-size stay the same, so pixel blocks
and palettes are rewritten at their original offsets. A compressed block must still fit its
original slot (we escalate zlib level / try zopfli; oversize masters are warned + left stock).
"""
import struct
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


# ── format table (mirrors TextureFormat.Formats: storage -> bytes/px for swizzle) ──
SIZE_I4 = 0      # Indexed4  — 16 colours, 4 bits/px
SIZE_I8 = 1      # Indexed8  — 256 colours, 8 bits/px


@dataclass
class Master:
    u0: int; u1: int; u2: int; u3: int
    pixel_start: int
    raw: bytes = b""           # decompressed pixel bytes
    comp_slot: int = 0         # bytes available at pixel_start in the file (for re-compress fit)

    @property
    def compressed(self) -> bool:
        return ((self.u0 >> 4) & 0xF) != 0

    @property
    def raw_height(self) -> int:
        return self.u1 & 0xFFF


@dataclass
class Sub:
    u4: int; u5: int; u6: int
    palette_start: int
    x: float; y: float; ratio_x: float; ratio_y: float
    w: int; h: int; off_x: int; off_y: int
    colors: List[tuple] = field(default_factory=list)   # [(r,g,b,a)]

    @property
    def pixel_index(self) -> int:
        return (self.u6 - 0x20) // 0x14


@dataclass
class Txp:
    data: bytearray
    type_flag: int; key: int
    count: int; meta_count: int; color_count: int
    h1: int; h2: int; pal_start: int
    masters: List[Master]
    subs: List[Sub]


# ── swizzle (PSP 16-byte × 8-row blocks) ─────────────────────────────────────
def _block_params(data_len: int, width_px: int, size: int):
    row_width = width_px // 2 if size == SIZE_I4 else width_px * size
    height_v = data_len // (row_width if row_width else 1)
    bxc = row_width // 16
    byc = height_v // 4 if size == SIZE_I4 else height_v // 8
    return row_width, bxc, byc


def unswizzle(data: bytes, width_px: int, size: int) -> bytes:
    """Stored (swizzled, sequential blocks) -> linear image bytes."""
    row_width, bxc, byc = _block_params(len(data), width_px, size)
    if bxc == 0 or byc == 0:
        return bytes(data)
    out = bytearray(len(data))
    src = 0
    ydest = 0
    for _by in range(byc):
        for bx in range(bxc):
            dest = ydest + bx * 16
            for _n in range(8):
                out[dest:dest + 16] = data[src:src + 16]
                src += 16
                dest += row_width
        ydest += row_width * 8
    return bytes(out)


def swizzle(image: bytes, width_px: int, size: int) -> bytes:
    """Linear image bytes -> stored (swizzled) bytes. Inverse of unswizzle()."""
    row_width, bxc, byc = _block_params(len(image), width_px, size)
    if bxc == 0 or byc == 0:
        return bytes(image)
    out = bytearray(len(image))
    dst = 0
    ysrc = 0
    for _by in range(byc):
        for bx in range(bxc):
            src = ysrc + bx * 16
            for _n in range(8):
                out[dst:dst + 16] = image[src:src + 16]
                dst += 16
                src += row_width
        ysrc += row_width * 8
    return bytes(out)


# ── parse ────────────────────────────────────────────────────────────────────
def parse(data: bytes) -> Txp:
    d = bytearray(data)
    type_flag, key, count, meta, color_count, h1, h2, pal = struct.unpack_from("<8i", d, 0)

    masters: List[Master] = []
    for i in range(count):
        o = h1 + i * 20
        u0, u1, u2 = struct.unpack_from("<3i", d, o)
        if (u0 & 0xFF) > 0x10:
            u3, pixel_start = struct.unpack_from("<2i", d, o + 12)
        else:
            pixel_start, u3 = struct.unpack_from("<2i", d, o + 12)
        masters.append(Master(u0, u1, u2, u3, pixel_start))

    subs: List[Sub] = []
    for i in range(meta):
        o = h2 + i * 40
        u4, u5, u6, ps = struct.unpack_from("<4i", d, o)
        x, y, rx, ry = struct.unpack_from("<4f", d, o + 16)
        w, h, ox, oy = struct.unpack_from("<4h", d, o + 32)
        subs.append(Sub(u4, u5, u6, ps, x, y, rx, ry, w, h, ox, oy))

    # palettes: contiguous RGBA from subs[0].palette_start up to masters[0].pixel_start
    pos = subs[0].palette_start
    cur = 0
    end = masters[0].pixel_start
    while pos < end:
        if cur + 1 < len(subs) and subs[cur + 1].palette_start == pos:
            cur += 1
        r, g, b, a = d[pos], d[pos + 1], d[pos + 2], d[pos + 3]
        subs[cur].colors.append((r, g, b, a))
        pos += 4

    # pixel data per master (decompress; record the on-disk slot size for re-fit)
    for i, m in enumerate(masters):
        nxt = masters[i + 1].pixel_start if i + 1 < count else len(d)
        slot = nxt - m.pixel_start
        m.comp_slot = slot
        if slot <= 0:
            m.raw = b""
            continue
        raw = bytes(d[m.pixel_start:nxt])
        if m.compressed:
            comp_size = struct.unpack_from("<i", raw, 0)[0]
            m.raw = zlib.decompress(raw[4:4 + comp_size])
        else:
            m.raw = raw

    return Txp(d, type_flag, key, count, meta, color_count, h1, h2, pal, masters, subs)


def _sub_for_master(txp: Txp, mi: int) -> Optional[Sub]:
    """The sub-image that defines master mi's palette/format (prefer the whole X=0,Y=0 one)."""
    cands = [s for s in txp.subs if s.pixel_index == mi and s.colors]
    if not cands:
        return None
    whole = [s for s in cands if s.x == 0.0 and s.y == 0.0]
    return whole[0] if whole else cands[0]


def master_size(txp: Txp, mi: int) -> Optional[int]:
    """Swizzle 'size' for master mi from its palette (16->I4, 256->I8); None if unsupported."""
    s = _sub_for_master(txp, mi)
    if s is None:
        return None
    if len(s.colors) <= 16:
        return SIZE_I4
    if len(s.colors) <= 256:
        return SIZE_I8
    return None


def master_width_px(txp: Txp, mi: int, size: int) -> int:
    """Pixel width of the stored master buffer."""
    m = txp.masters[mi]
    raw_w_bytes = len(m.raw) // m.raw_height if m.raw_height else 0
    return raw_w_bytes * 2 if size == SIZE_I4 else raw_w_bytes


# ── nibble (un)pack for Indexed4 ─────────────────────────────────────────────
def _expand_nibbles(data: bytes) -> bytes:
    out = bytearray(len(data) * 2)
    for j, b in enumerate(data):
        out[j * 2] = b & 0xF
        out[j * 2 + 1] = b >> 4
    return bytes(out)


def _pack_nibbles(idx: bytes) -> bytes:
    out = bytearray(len(idx) // 2)
    for k in range(len(out)):
        out[k] = (idx[2 * k] & 0xF) | ((idx[2 * k + 1] & 0xF) << 4)
    return bytes(out)


# ── decode TXP -> PNG files ──────────────────────────────────────────────────
def decode(txp_path: str, out_dir: str) -> list:
    """Write one indexed PNG per decodable master image. Returns the list of written paths."""
    from PIL import Image
    t = parse(Path(txp_path).read_bytes())
    stem = Path(txp_path).stem
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    written = []
    for mi, m in enumerate(t.masters):
        if not m.raw:
            continue
        size = master_size(t, mi)
        if size is None:
            continue
        w = master_width_px(t, mi, size)
        h = m.raw_height
        if w == 0 or h == 0:
            continue
        idx = unswizzle(m.raw, w, size)
        if size == SIZE_I4:
            idx = _expand_nibbles(idx)
        if len(idx) < w * h:
            continue
        sub = _sub_for_master(t, mi)
        colors = sub.colors
        img = Image.frombytes("P", (w, h), bytes(idx[:w * h]))
        pal = []
        for (r, g, b, _a) in colors:
            pal += [r, g, b]
        img.putpalette(pal)
        if any(a != 255 for (_r, _g, _b, a) in colors):
            img.info["transparency"] = bytes(a for (_r, _g, _b, a) in colors)
        p = out / f"{stem}__m{mi}.png"
        img.save(p)
        written.append(str(p))
    return written


# ── encode PNG files -> TXP (in-place pixel + palette rewrite) ────────────────
def encode(txp_path: str, png_dir: str, out_path: str, log=print) -> dict:
    from PIL import Image
    t = parse(Path(txp_path).read_bytes())
    stem = Path(txp_path).stem
    pdir = Path(png_dir)
    d = t.data
    edited = skipped = overflow = 0

    for mi, m in enumerate(t.masters):
        png = pdir / f"{stem}__m{mi}.png"
        if not png.exists() or not m.raw:
            continue
        size = master_size(t, mi)
        if size is None:
            continue
        w = master_width_px(t, mi, size)
        h = m.raw_height
        sub = _sub_for_master(t, mi)
        ncolors = len(sub.colors)

        im = Image.open(png)
        if im.mode != "P":
            im = im.convert("RGBA").quantize(colors=ncolors)
        idx = im.tobytes()
        if im.size != (w, h):
            log(f"  master {mi}: PNG size {im.size} != texture {(w, h)} — skipped (don't resize)")
            skipped += 1
            continue
        # palette (RGB) + per-index alpha. PIL stores transparency either as a per-index
        # bytes array OR (when exactly one index is fully transparent) as a single int.
        rgb = im.getpalette() or []
        tr = im.info.get("transparency")
        if isinstance(tr, (bytes, bytearray)):
            alphas = list(tr)
        elif isinstance(tr, int):
            alphas = [255] * ncolors
            if 0 <= tr < ncolors:
                alphas[tr] = 0
        else:
            alphas = []
        new_colors = []
        for c in range(ncolors):
            r = rgb[c * 3] if c * 3 + 2 < len(rgb) else 0
            g = rgb[c * 3 + 1] if c * 3 + 2 < len(rgb) else 0
            b = rgb[c * 3 + 2] if c * 3 + 2 < len(rgb) else 0
            a = alphas[c] if c < len(alphas) else 255
            new_colors.append((r, g, b, a))
        sub.colors = new_colors

        # pixels -> swizzle -> (compress) -> write at pixel_start
        pix = _pack_nibbles(idx) if size == SIZE_I4 else idx
        sw = swizzle(pix, w, size)
        if m.compressed:
            block = None
            for lvl in (6, 9):
                comp = zlib.compress(sw, lvl)
                if 4 + len(comp) <= m.comp_slot:
                    block = struct.pack("<i", len(comp)) + comp
                    break
            if block is None:
                try:
                    import zopfli
                    z = zopfli.ZopfliCompressor(zopfli.ZOPFLI_FORMAT_ZLIB, iterations=30)
                    comp = z.compress(sw) + z.flush()
                    if 4 + len(comp) <= m.comp_slot:
                        block = struct.pack("<i", len(comp)) + comp
                except Exception:
                    pass
            if block is None:
                log(f"  master {mi}: recompressed pixels exceed the original slot "
                    f"({m.comp_slot} B) — left stock. Use fewer/flatter colours.")
                overflow += 1
                continue
            d[m.pixel_start:m.pixel_start + len(block)] = block
        else:
            if len(sw) != len(m.raw):
                log(f"  master {mi}: size mismatch — skipped"); skipped += 1; continue
            d[m.pixel_start:m.pixel_start + len(sw)] = sw
        edited += 1

    # write back every sub-image palette (identity for untouched masters)
    for s in t.subs:
        pos = s.palette_start
        for (r, g, b, a) in s.colors:
            d[pos] = r; d[pos + 1] = g; d[pos + 2] = b; d[pos + 3] = a
            pos += 4

    Path(out_path).write_bytes(bytes(d))
    log(f"encoded {edited} master(s) → {out_path}"
        + (f"  ({skipped} skipped, {overflow} over slot)" if skipped or overflow else ""))
    return {"edited": edited, "skipped": skipped, "overflow": overflow, "out": out_path}


def _cli(argv) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if len(argv) >= 4 and argv[1] == "decode":
        paths = decode(argv[2], argv[3])
        print(f"decoded {len(paths)} image(s) → {argv[3]}")
        for p in paths:
            print("  " + p)
        return 0
    if len(argv) >= 5 and argv[1] == "encode":
        encode(argv[2], argv[3], argv[4])
        return 0
    print("usage:\n  python psp_txp.py decode <in.txp> <out_png_dir>\n"
          "  python psp_txp.py encode <orig.txp> <png_dir> <out.txp>\n"
          "  python psp_txp.py            (swizzle round-trip self-test)")
    return 1


if __name__ == "__main__":
    import sys, glob
    if len(sys.argv) > 1 and sys.argv[1] in ("decode", "encode"):
        raise SystemExit(_cli(sys.argv))
    # self-test: swizzle round-trip on every decodable master of the given (or sampled) txp(s)
    args = sys.argv[1:]
    files = args or glob.glob(
        r"C:/Users/HP/Downloads/psp/MGSPW/PSP_GAME/USRDIR/STAGEDAT_pdt/*_qar/*.txp")[:40]
    ok = bad = skip = 0
    for f in files:
        try:
            t = parse(Path(f).read_bytes())
        except Exception as e:
            print(f"parse FAIL {Path(f).name}: {e}"); bad += 1; continue
        for mi, m in enumerate(t.masters):
            if not m.raw:
                continue
            size = master_size(t, mi)
            if size is None:
                skip += 1; continue
            w = master_width_px(t, mi, size)
            if w == 0:
                skip += 1; continue
            img = unswizzle(m.raw, w, size)
            back = swizzle(img, w, size)
            if back == m.raw:
                ok += 1
            else:
                bad += 1
                print(f"  swizzle round-trip MISMATCH {Path(f).name} master {mi} "
                      f"(w={w} h={m.raw_height} size={size} len={len(m.raw)})")
    print(f"\nswizzle round-trip: ok={ok} bad={bad} skipped(non-palettized)={skip} over {len(files)} files")
