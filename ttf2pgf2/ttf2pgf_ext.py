#!/usr/bin/env python3
# Extended ttf2pgf: builds a PGF that keeps the original 324 Latin/Cyrillic
# glyphs (with drop shadows) AND adds a second script from another TTF, by
# regenerating the PGF tables from scratch instead of reusing the fixed template.
#
# Two modes:
#   Arabic (default)  -- adds U+0600-06FF and U+FE70-FEFF with the Form-B
#                        aliasing + zero-advance harakat trick (see below).
#   Other languages   -- adds an explicit list of codepoints straight from the
#                        second TTF, no aliasing (--codepoints <file>).
#
# The constant metric tables (dimension / bearing / advance) are copied
# verbatim from the template; the charmap, shadowmap, char-pointer table and
# glyph data are generated.  Added glyphs are emitted WITHOUT a shadow,
# because the format limits shadows to <=511 entries (9-bit shadowID).
#
#   usage: ttf2pgf_ext.py <base.ttf> <extra.ttf> <dest.pgf>
#                         [<face-options> [<shadow-options>]]
#                         [--arabic | --codepoints <file>]
#
# Pass the same path twice if one font covers both the base Latin and the
# added script.  Face/shadow options are identical to the original tool.
# --codepoints <file>: newline/comma/space-separated hex codepoints (e.g.
# "0E01" or "U+0E01"); '#' starts a comment.

import sys
import struct
import ctypes

import freetype

import ttf2pgf as T   # reuse putv, buildrle, blurpass, _Cursor, parse*, options
from _pgfdata import FONTHDR, MAGIC

ARABIC_RANGES = [(0x0600, 0x06FF), (0xFE70, 0xFEFF)]

# The game's text engine only draws 0xFE70-0xFEFF (plus ASCII/Latin); anything in the base
# 0x0600-0x06FF block comes out as a '-' placeholder, exactly like the PS3 cellFont gate
# (see FONT_PUNCT_FIX.md).  But *we* build this PGF, so rather than patch a TTF cmap we can
# simply park the right GLYPH on a codepoint the engine will accept:
#
#   punctuation  has no Form-B of its own      -> carry it on unassigned FE slots
#   harakat      do have Form-B, but those are SPACING forms (own cell, beside the letter).
#                Render the 0x064x COMBINING mark into the Form-B slot instead: it keeps the
#                mark's ZERO advance (see choose_zero_slot) so it stacks over its letter.
#
# charmap codepoint -> codepoint whose glyph is actually rendered into that slot.
GLYPH_ALIAS = {
    0xFE75: 0x060C,   # carrier    -> arabic comma
    0xFEFD: 0x061B,   # carrier    -> arabic semicolon
    0xFEFE: 0x061F,   # carrier    -> arabic question mark
    0xFE70: 0x064B,   # fathatan   -> combining fathatan
    0xFE72: 0x064C,   # dammatan   -> combining dammatan
    0xFE74: 0x064D,   # kasratan   -> combining kasratan
    0xFE76: 0x064E,   # fatha      -> combining fatha
    0xFE78: 0x064F,   # damma      -> combining damma
    0xFE7A: 0x0650,   # kasra      -> combining kasra
    0xFE7C: 0x0651,   # shadda     -> combining shadda
    0xFE7E: 0x0652,   # sukun      -> combining sukun
}

HEADER_LEN = 0x188            # 392

# The advance table is a fixed, nonlinear calibration table (143 pairs of
# signed longs in 1/64 px).  The original tool picks index v*4 with
# v=round(advance_px*2), which does NOT match the table -> every glyph is
# advanced far too wide.  We instead invert the table: choose the v (0..35)
# whose table entry is closest to the glyph's real advance, giving accurate,
# proportional spacing.
_ADV_OFF = HEADER_LEN + (255 + 220 + 81) * 8          # 0x12E8
_ADV_PAIRS = struct.unpack_from('<%di' % (143 * 2), FONTHDR, _ADV_OFF)
_ADV_BY_V = [_ADV_PAIRS[(v * 4) * 2] for v in range(36)]   # 1/64 px per v

# Arabic combining marks (harakat) carry a ZERO advance in the TTF -- that zero is exactly
# what makes a mark stack over its letter instead of taking a cell of its own.  The
# template's table has no zero (narrowest entry = 4.031px), so a haraka clamped to 4.03px
# and sat BESIDE the letter.  choose_zero_slot() reserves one advance slot to mean ZERO.
_ZERO_V = 0                                  # re-picked per build by choose_zero_slot()
CONST_TABLES = FONTHDR[HEADER_LEN:0x1760]    # dim+xadj+yadj+advance; patched by the same


def _nearest_v(advance_64, slots):
    """The slot in `slots` whose table entry is closest to advance_64 (1/64 px)."""
    best, bestd = None, None
    for v in slots:
        d = abs(_ADV_BY_V[v] - advance_64)
        if bestd is None or d < bestd:
            best, bestd = v, d
    return best


def choose_zero_slot(chars):
    """Reserve one advance slot to mean ZERO and patch it into CONST_TABLES.

    `chars` is [(face, codepoint), ...] for the whole font, measured BEFORE rendering.
    We take the advance of every SPACING glyph and then zero a slot that none of them
    lands on, so reserving the zero costs no real glyph a single pixel.  (Zeroing the
    narrowest slot instead would widen alef/lam/comma/'i' by ~0.6px each.)

    Fallback: if the font somehow uses all 36 slots, take slot 0 (the narrowest) and
    accept ~0.6px on its glyphs -- correct marks are worth more than 0.6px there.
    Must be called before any render_main(), which encodes advances via advance_v()."""
    global _ZERO_V, CONST_TABLES
    used = set()
    for face, cp in chars:
        gi = face.get_char_index(cp)
        if not gi:
            continue
        face.load_glyph(gi, freetype.FT_LOAD_DEFAULT)
        if face.glyph.advance.x > 0:
            used.add(_nearest_v(face.glyph.advance.x, range(36)))
    free = [v for v in range(36) if v not in used]
    _ZERO_V = free[-1] if free else 0
    _ADV_BY_V[_ZERO_V] = 0                   # keep the in-memory table in sync
    t = bytearray(FONTHDR[HEADER_LEN:0x1760])
    struct.pack_into('<ii', t, _ADV_OFF - HEADER_LEN + (_ZERO_V * 4) * 8, 0, 0)
    CONST_TABLES = bytes(t)
    print("advance slot v=%d reserved as zero-advance for combining marks "
          "(%d/36 slots free%s)"
          % (_ZERO_V, len(free), "" if free else " -- FALLBACK: narrowest glyphs +0.6px"))
    return _ZERO_V


def advance_v(advance_64):
    """Pick the 6-bit advance code v (0..35) whose table entry best matches advance_64
    (a real advance in 1/64 px).

    Zero-advance combining marks get the reserved zero slot; spacing glyphs never land
    on it (it is excluded from the search, and choose_zero_slot() picked one no glyph
    wanted anyway)."""
    if advance_64 <= 0:
        return _ZERO_V
    return _nearest_v(advance_64, [v for v in range(36) if v != _ZERO_V])


# ----------------------------------------------------------------------------
# glyph rendering (per-glyph face + optional shadow) -- mirrors ttf2pgf.loadchar
# ----------------------------------------------------------------------------

def render_main(face, ch):
    v = T.Vchar()
    v.ch = ch
    T._load_render = T._load_render  # noqa (keep linter calm)
    gl = face.get_char_index(ch)
    face.load_glyph(gl, freetype.FT_LOAD_DEFAULT)
    if T.face_embolden:
        freetype.FT_GlyphSlot_Embolden(face.glyph._FT_GlyphSlot)
    if T.face_italicize:
        freetype.FT_GlyphSlot_Oblique(face.glyph._FT_GlyphSlot)
    face.glyph.render(freetype.FT_RENDER_MODE_NORMAL)
    g = face.glyph
    bm = g.bitmap
    v.w, v.h = bm.width, bm.rows
    v.a, v.d = g.bitmap_top, g.bitmap_left
    v.v = advance_v(int(g.advance.x * T.face_advscale + 0.5))
    if not v.w or not v.h:
        v.bmp = bytearray(1)
    else:
        v.bmp = bytearray(v.w * v.h)
        buf, pitch = bm.buffer, bm.pitch
        for j in range(v.h):
            row, out = j * pitch, j * v.w
            for i in range(v.w):
                v.bmp[out + i] = buf[row + i] >> 4
    return v


def render_shadow(shface, ch):
    sh = T.Vchar()
    sh.idx = -1
    gl = shface.get_char_index(ch)
    shface.load_glyph(gl, freetype.FT_LOAD_DEFAULT)
    if T.face_embolden:
        freetype.FT_GlyphSlot_Embolden(shface.glyph._FT_GlyphSlot)
    if T.face_italicize:
        freetype.FT_GlyphSlot_Oblique(shface.glyph._FT_GlyphSlot)
    shface.glyph.render(freetype.FT_RENDER_MODE_NORMAL)
    sg = shface.glyph
    sbm = sg.bitmap
    sh.w, sh.h = sbm.width + 8, sbm.rows + 8
    sh.a, sh.d = 4 + sg.bitmap_top, -4 + sg.bitmap_left
    sh.bmp = bytearray(sh.w * sh.h)
    sbuf, spitch = sbm.buffer, sbm.pitch
    for j in range(sh.h - 8):
        row, out = j * spitch, (j + 4) * sh.w + 4
        for i in range(sh.w - 8):
            sh.bmp[out + i] = sbuf[row + i] >> 4
    T.blurpass(sh.bmp, sh.w, sh.h, T.shadow_blur, T.shadow_shade)
    return sh


# ----------------------------------------------------------------------------
# packing -- mirrors ttf2pgf.packchar but with explicit shadowID and the
# option to omit the shadow sub-record entirely.
# ----------------------------------------------------------------------------

def build_rle_pick(v):
    w, h = v.w, v.h
    tbmp = bytearray(w * h)
    for j in range(h):
        for i in range(w):
            tbmp[i * h + j] = v.bmp[j * w + i]
    rle, rlen = T.buildrle(v.bmp, w * h)
    trle, trlen = T.buildrle(tbmp, w * h)
    if rlen > trlen:
        v.rle, v.rlen, v.t = trle, trlen, 2
    else:
        v.rle, v.rlen, v.t = rle, rlen, 1


def pack_glyph(v, idx, shadow_id, magic):
    """Pack a CHARGLYPH header (12 bytes)."""
    build_rle_pick(v)
    if v.v >= 35:
        v.v = 35
    v.hlen = 12
    v.hdr = bytearray(12)
    c = T._Cursor()
    p = v.hdr
    T.putv(p, c, 14, v.rlen + v.hlen)
    T.putv(p, c, 7, v.w)
    T.putv(p, c, 7, v.h)
    T.putv(p, c, 7, v.d)
    T.putv(p, c, 7, v.a)
    T.putv(p, c, 2, v.t)
    T.putv(p, c, 1, 1)
    T.putv(p, c, 4, 7)
    T.putv(p, c, 6, magic)
    T.putv(p, c, 9, shadow_id)
    T.putv(p, c, 8, 0)
    T.putv(p, c, 8, 0)
    T.putv(p, c, 8, 0)
    T.putv(p, c, 2, 0)
    T.putv(p, c, 6, v.v)


def pack_shadow(sh):
    """Pack a 6-byte shadow sub-record header."""
    build_rle_pick(sh)
    sh.hlen = 6
    sh.hdr = bytearray(6)
    c = T._Cursor()
    p = sh.hdr
    T.putv(p, c, 14, sh.rlen + sh.hlen)
    T.putv(p, c, 7, sh.w)
    T.putv(p, c, 7, sh.h)
    T.putv(p, c, 7, sh.d)
    T.putv(p, c, 7, sh.a)
    T.putv(p, c, 2, sh.t)
    T.putv(p, c, 1, 0)
    T.putv(p, c, 3, 0)


# ----------------------------------------------------------------------------
# bit-packed table writer (32-bit aligned), matching intraFontGetTable
# ----------------------------------------------------------------------------

def pack_table(values, bpe):
    nbytes = ((len(values) * bpe + 31) // 32) * 4
    p = bytearray(nbytes)
    c = T._Cursor()
    for val in values:
        T.putv(p, c, bpe, val)
    return p


def parse_codepoints_file(path):
    """Read a list of hex codepoints from `path` (newline/comma/space separated;
    '#' starts a comment; 'U+' prefixes tolerated).  Returns a sorted unique list."""
    out = set()
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.split("#", 1)[0]
            for tok in line.replace(",", " ").split():
                t = tok.strip().lower()
                if t.startswith("u+"):
                    t = t[2:]
                if t.startswith("0x"):
                    t = t[2:]
                if not t:
                    continue
                try:
                    out.add(int(t, 16))
                except ValueError:
                    sys.stderr.write("skipping unparseable codepoint %r\n" % tok)
    return sorted(out)


def _build(base_path, extra_path, dest, extra_chars, alias):
    """Core builder.  `extra_chars` is the ordered list of codepoints to add on top of
    the 324 base glyphs; `alias` maps a slot codepoint -> the codepoint whose glyph is
    actually rendered into it (empty dict = render each codepoint as itself)."""
    # open faces (base: main+shadow; extra: main only)
    base = freetype.Face(base_path)
    base_sh = freetype.Face(base_path)
    extra = freetype.Face(extra_path)
    base.set_pixel_sizes(0, T.face_size)
    base_sh.set_pixel_sizes(0, T.face_size // 2)
    extra.set_pixel_sizes(0, T.face_size)
    if T.face_hscale != 1.0:
        tm = freetype.FT_Matrix(int(0x10000 * T.face_hscale), 0, 0, 0x10000)
        for f in (base, base_sh, extra):
            freetype.FT_Set_Transform(f._FT_Face, ctypes.byref(tm), None)

    # --- character set ------------------------------------------------------
    base_chars = [struct.unpack_from('<h', FONTHDR, 0x1760 + 2 * i)[0]
                  for i in range(324)]
    # keep only codepoints the extra face can actually render (an aliased slot needs
    # the glyph of its SOURCE codepoint, not its own)
    add_chars = [cp for cp in extra_chars
                 if extra.get_char_index(alias.get(cp, cp))]

    n_base = len(base_chars)                 # 324
    n_add = len(add_chars)
    n_chars = n_base + n_add
    all_chars = base_chars + add_chars
    print("base glyphs: %d   added glyphs: %d   total: %d"
          % (n_base, n_add, n_chars))
    if n_add == 0:
        raise RuntimeError("the extra TTF has none of the requested codepoints "
                           "(check the font actually covers the language you picked)")

    # Reserve a zero-advance slot so combining marks (harakat) stack over their letter
    # instead of each taking a cell.  Harmless for non-combining scripts (nothing has a
    # zero advance, so the reserved slot is simply unused).  Must precede rendering.
    choose_zero_slot([(base, cp) for cp in base_chars] +
                     [(extra, alias.get(cp, cp)) for cp in add_chars])

    # --- shadowmap ----------------------------------------------------------
    # PPSSPP resolves a glyph's shadow as shadowGlyphs[ shadowMap[shadowID] ],
    # i.e. shadowMap holds a GLYPH ID (not a unicode as intraFont assumes).
    # Identity-map base glyphs so each gets its own shadow; add a sentinel
    # slot (>= glyph count) that resolves to "no shadow" for the added glyphs.
    NOSHADOW = n_base                         # index of the sentinel slot
    shadowmap = list(range(n_base)) + [n_chars]
    assert len(shadowmap) <= 511, "too many shadows"

    # --- render + pack every glyph -----------------------------------------
    records = []   # each: (main Vchar, shadow Vchar or None)
    for i, cp in enumerate(all_chars):
        if i < n_base:
            v = render_main(base, cp)
            sh = render_shadow(base_sh, cp)
            pack_glyph(v, i, shadow_id=i, magic=MAGIC[i])
            pack_shadow(sh)
            records.append((v, sh))
        else:
            # render the aliased source glyph, but keep this slot's own codepoint in
            # the charmap (built from all_chars) so the engine finds it here
            v = render_main(extra, alias.get(cp, cp))
            pack_glyph(v, i, shadow_id=NOSHADOW, magic=0)
            records.append((v, None))

    # --- char-pointer table -------------------------------------------------
    def rec_size(rec):
        v, sh = rec
        s = v.rlen + v.hlen + (sh.rlen + sh.hlen if sh else 0)
        return (s + 3) & ~3
    total = sum(rec_size(r) for r in records)
    pl = 0
    while (4 << pl) < total:
        pl += 1
    charptr_vals, acc = [], 0
    for r in records:
        charptr_vals.append(acc // 4)
        acc += rec_size(r)
    charptr = pack_table(charptr_vals, pl)

    # --- charmap (contiguous U+0020 .. max) ---------------------------------
    cmin = 0x20
    cmax = max(c & 0xFFFF for c in all_chars)
    cmap_len = cmax - cmin + 1
    cbpe = 10
    while (1 << cbpe) <= n_chars:
        cbpe += 1
    sentinel = (1 << cbpe) - 1
    idmap = [sentinel] * cmap_len
    for gid, cp in enumerate(all_chars):
        idmap[(cp & 0xFFFF) - cmin] = gid
    charmap = pack_table(idmap, cbpe)

    # --- header (patch a copy of the template's 392-byte header) -----------
    hdr = bytearray(FONTHDR[:HEADER_LEN])
    struct.pack_into('<I', hdr, 0x10, cmap_len)
    struct.pack_into('<I', hdr, 0x14, n_chars)
    struct.pack_into('<I', hdr, 0x18, cbpe)
    struct.pack_into('<I', hdr, 0x1C, pl)
    struct.pack_into('<H', hdr, 0xB6, cmin)
    struct.pack_into('<H', hdr, 0xB8, cmax)
    struct.pack_into('<I', hdr, 0x16C, len(shadowmap))
    struct.pack_into('<I', hdr, 0x170, 16)
    # family / style (strcpy semantics)
    fam = base.family_name or b"Custom"
    ts = base.style_name or b"Regular"
    if T.face_embolden:
        ts = b"Bold Italic" if T.face_italicize else b"Bold"
    elif T.face_italicize:
        ts = b"Italic"
    hdr[0x35:0x35 + len(fam)] = fam
    hdr[0x35 + len(fam)] = 0
    hdr[0x75:0x75 + len(ts)] = ts
    hdr[0x75 + len(ts)] = 0

    # --- assemble file ------------------------------------------------------
    with open(dest, "wb") as f:
        f.write(hdr)
        f.write(CONST_TABLES)
        f.write(pack_table(shadowmap, 16))
        f.write(charmap)
        f.write(charptr)
        for v, sh in records:
            f.write(v.hdr)
            f.write(v.rle)
            if sh:
                f.write(sh.hdr)
                f.write(sh.rle)
            s = v.rlen + v.hlen + (sh.rlen + sh.hlen if sh else 0)
            f.write(b"\x00" * ((4 - (s & 3)) & 3))
    print("wrote %s  (charmap %d entries x %d bpe, charptr %d bpe)"
          % (dest, cmap_len, cbpe, pl))
    return 0


def main(argv):
    # split flags off the positional args
    pos, mode, cp_file = [], "arabic", None
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--arabic":
            mode = "arabic"; i += 1
        elif a == "--codepoints" and i + 1 < len(argv):
            mode, cp_file = "codepoints", argv[i + 1]; i += 2
        else:
            pos.append(a); i += 1

    if len(pos) < 3:
        sys.stderr.write(
            "usage: ttf2pgf_ext.py <base.ttf> <extra.ttf> <dest.pgf> "
            "[<face-options> [<shadow-options>]] [--arabic | --codepoints <file>]\n")
        return 1
    base_path, extra_path, dest = pos[0], pos[1], pos[2]
    if len(pos) > 3:
        T.parseface(pos[3])
    if len(pos) > 4:
        T.parseshadow(pos[4])

    if mode == "codepoints":
        if not cp_file:
            sys.stderr.write("--codepoints needs a file of hex codepoints\n")
            return 1
        extra_chars = parse_codepoints_file(cp_file)
        if not extra_chars:
            sys.stderr.write("no codepoints found in %s\n" % cp_file)
            return 1
        alias = {}
    else:  # arabic (default, backward compatible)
        extra_chars = [cp for lo, hi in ARABIC_RANGES for cp in range(lo, hi + 1)]
        alias = GLYPH_ALIAS

    return _build(base_path, extra_path, dest, extra_chars, alias)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
