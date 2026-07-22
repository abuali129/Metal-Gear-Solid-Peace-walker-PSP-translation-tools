#!/usr/bin/env python3
# This file is hereby licensed under the GNU General Public License.
# See COPYING for details.
#
# skylark@mips.for.ever  (original C)
# Python port of ttf2pgf.c -- TTF -> PSP PGF font renderer.
#
# Requires: freetype-py  (pip install freetype-py)
#
# usage: ttf2pgf.py <source.ttf> <dest.pgf> [<face-options> [<shadow-options>]]

import sys
import math
import ctypes

import freetype

from _pgfdata import FONTHDR, MAGIC

# --- global options (mirrors the C globals) ---------------------------------

face_size = 24
face_embolden = 0
face_italicize = 0
face_hscale = 1.0
face_advscale = 1.0

shadow_do = 1
shadow_blur = 2.0
shadow_shade = 0.8


def die(msg):
    sys.stderr.write(msg)
    sys.exit(1)


# --- option parsing ---------------------------------------------------------

def _read_float(s, i):
    """Emulate strtod starting at s[i]; return (value, next_index)."""
    j = i
    n = len(s)
    if j < n and s[j] in '+-':
        j += 1
    seen = False
    while j < n and s[j].isdigit():
        j += 1
        seen = True
    if j < n and s[j] == '.':
        j += 1
        while j < n and s[j].isdigit():
            j += 1
            seen = True
    if seen and j < n and s[j] in 'eE':
        k = j + 1
        if k < n and s[k] in '+-':
            k += 1
        if k < n and s[k].isdigit():
            k += 1
            while k < n and s[k].isdigit():
                k += 1
            j = k
    if not seen:
        return 0.0, i
    return float(s[i:j]), j


def _read_long(s, i):
    """Emulate strtol(...,0) for the leading integer; return (value, next)."""
    j = i
    n = len(s)
    while j < n and s[j].isdigit():
        j += 1
    return int(s[i:j]), j


def parseface(s):
    global face_size, face_embolden, face_italicize, face_hscale, face_advscale
    i = 0
    while i < len(s):
        c = s[i]
        if c.isdigit():
            face_size, i = _read_long(s, i)
            if face_size < 8:
                die("Face size cannot be less than 8.\n")
        elif c == 'b':
            face_embolden = 1
            i += 1
        elif c == 'i':
            face_italicize = 1
            i += 1
        elif c == 'h':
            i += 1
            face_hscale, i = _read_float(s, i)
            if face_hscale < 0.25:
                die("Face H-scale cannot be less than 0.25.\n")
            if face_hscale > 2.0:
                die("Face H-scale cannot be greater than 2.0.\n")
        elif c == 'a':
            i += 1
            face_advscale, i = _read_float(s, i)
            if face_advscale < 0.25:
                die("Face advance-scale cannot be less than 0.25.\n")
            if face_advscale > 2.0:
                die("Face advance-scale cannot be greater than 2.0.\n")
        else:
            die("Invalid face option '%c'.\n" % c)


def parseshadow(s):
    global shadow_do, shadow_blur, shadow_shade
    i = 0
    while i < len(s):
        c = s[i]
        if c == 'n':
            shadow_do = 0
            i += 1
        elif c == 'b':
            i += 1
            shadow_blur, i = _read_float(s, i)
            if shadow_blur < 0.1:
                die("Shadow blur cannot be less than 0.1.\n")
            if shadow_blur > 4.0:
                die("Shadow blur cannot be greater than 4.0.\n")
        elif c == 'i':
            i += 1
            shadow_shade, i = _read_float(s, i)
            if shadow_shade < 0.0:
                die("Shadow intensity cannot be less than 0.0.\n")
            if shadow_shade > 4.0:
                die("Shadow intensity cannot be greater than 4.0.\n")
        else:
            die("Invalid shadow option '%c'.\n" % c)


# --- nibble RLE -------------------------------------------------------------

class _Cursor:
    __slots__ = ('i',)

    def __init__(self):
        self.i = 0


def buildrle_add(x, v, cur):
    if x is None:
        cur.i += 1
        return
    if cur.i & 1:
        x[cur.i // 2] |= (v << 4) & 0xFF
    else:
        x[cur.i // 2] |= v & 15
    cur.i += 1


def buildrle_int(x, p, l):
    cur = _Cursor()
    j = 0
    while j < l:
        k = j
        while (k < l) and ((k - j) < 8):
            if p[k] != p[j]:
                break
            k += 1
        k -= j
        if k > 1:  # smear
            buildrle_add(x, k - 1, cur)
            buildrle_add(x, p[j], cur)
            j += k
        else:      # copy
            k = j
            while (k < (l - 1)) and ((k - j) < 8):
                if p[k] == p[k + 1]:
                    break
                k += 1
            if (k == l - 1) and ((k - j) < 8):
                k += 1
            if k == j:
                sys.stderr.write("I AM NOT AMUSED\n")
            buildrle_add(x, 16 - (k - j), cur)
            while j < k:
                buildrle_add(x, p[j], cur)
                j += 1
    return (cur.i + 1) // 2


def buildrle(p, l):
    s = buildrle_int(None, p, l)
    x = bytearray(s)
    buildrle_int(x, p, l)
    return x, s


# --- LSB-first bit packing --------------------------------------------------

def putv(p, cur, n, v):
    for _ in range(n):
        if v & 1:
            p[cur.i // 8] |= 1 << (cur.i % 8)
        else:
            p[cur.i // 8] &= ~(1 << (cur.i % 8)) & 0xFF
        v >>= 1
        cur.i += 1


# --- character record -------------------------------------------------------

class Vchar:
    __slots__ = ('idx', 'ch', 'bmp', 'w', 'h', 'd', 'a', 'v',
                 't', 'rle', 'rlen', 'hdr', 'hlen', 'sh')

    def __init__(self):
        self.idx = 0
        self.ch = 0
        self.bmp = None
        self.w = self.h = self.d = self.a = self.v = 0
        self.t = 0
        self.rle = None
        self.rlen = 0
        self.hdr = None
        self.hlen = 0
        self.sh = None


def packchar(v):
    w, h = v.w, v.h
    tbmp = bytearray(w * h)
    for j in range(h):
        for i in range(w):
            tbmp[i * h + j] = v.bmp[j * w + i]
    v.rle, v.rlen = buildrle(v.bmp, w * h)
    trle, trlen = buildrle(tbmp, w * h)
    if v.rlen > trlen:
        v.rle = trle
        v.rlen = trlen
        v.t = 2
    else:
        v.t = 1

    cur = _Cursor()
    v.hlen = 12 if v.idx >= 0 else 6
    v.hdr = bytearray(v.hlen)
    if v.v >= 35:
        v.v = 35
    putv(v.hdr, cur, 14, v.rlen + v.hlen)
    putv(v.hdr, cur, 7, v.w)
    putv(v.hdr, cur, 7, v.h)
    putv(v.hdr, cur, 7, v.d)
    putv(v.hdr, cur, 7, v.a)
    putv(v.hdr, cur, 2, v.t)
    if v.hlen == 12:
        putv(v.hdr, cur, 1, 1)
        putv(v.hdr, cur, 4, 7)
        putv(v.hdr, cur, 6, MAGIC[v.idx])
        putv(v.hdr, cur, 9, v.idx)
        putv(v.hdr, cur, 8, 0x00)
        putv(v.hdr, cur, 8, 0x00)
        putv(v.hdr, cur, 8, 0x00)
        putv(v.hdr, cur, 2, 0x0)
        putv(v.hdr, cur, 6, v.v)
    else:
        putv(v.hdr, cur, 1, 0)
        putv(v.hdr, cur, 3, 0)
    if v.sh:
        if shadow_do:
            packchar(v.sh)
        else:
            v.sh.hdr = bytearray(6)
            v.hlen = 6


# --- gaussian blur ----------------------------------------------------------

def sqrf(x):
    return x * x


def blurpass(b, w, h, r, s):
    c = [0.0] * (w * h)
    d = [0.0] * (w * h)
    rf = s / (r * 1.77245)
    m = int(2.0 * r + 0.5)
    k = [0.0] * (2 * m + 1)
    for idx in range(w * h):
        c[idx] = float(b[idx])
    for t in range(-m, m + 1):
        k[t + m] = rf * math.exp(-sqrf(t / r))
    for j in range(h):
        base = j * w
        for i in range(w):
            x = 0.0
            for t in range(-m, m + 1):
                ti = t + i
                if 0 <= ti < w:
                    x += c[base + ti] * k[t + m]
            d[base + i] = x
    for j in range(h):
        for i in range(w):
            x = 0.0
            for t in range(-m, m + 1):
                tj = t + j
                if 0 <= tj < h:
                    x += d[tj * w + i] * k[t + m]
            c[j * w + i] = x
    for idx in range(w * h):
        val = c[idx] + 0.5
        if val < 0.0:
            val = 0.0
        if val > 15.0:
            val = 15.0
        b[idx] = int(val)


# --- glyph loading ----------------------------------------------------------

ftface = None
ftshfc = None


def _load_render(face, ch, tag):
    gl = face.get_char_index(ch)
    try:
        face.load_glyph(gl, freetype.FT_LOAD_DEFAULT)
    except freetype.FT_Exception:
        die("FreeType load glyph failed [%s:U#%04X].\n" % (tag, ch & 0xFFFF))
    if face_embolden:
        freetype.FT_GlyphSlot_Embolden(face.glyph._FT_GlyphSlot)
    if face_italicize:
        freetype.FT_GlyphSlot_Oblique(face.glyph._FT_GlyphSlot)
    try:
        face.glyph.render(freetype.FT_RENDER_MODE_NORMAL)
    except freetype.FT_Exception:
        die("FreeType render glyph failed [%s:U#%04X].\n" % (tag, ch & 0xFFFF))


def loadchar(v):
    _load_render(ftface, v.ch, 'F')
    _load_render(ftshfc, v.ch, 'S')

    g = ftface.glyph
    bm = g.bitmap
    v.w = bm.width
    v.h = bm.rows
    v.a = g.bitmap_top
    v.d = g.bitmap_left
    v.v = int(g.advance.x * face_advscale / 32.0 + 0.5)
    if not v.w or not v.h:
        v.bmp = bytearray(1)
    else:
        v.bmp = bytearray(v.w * v.h)
        buf = bm.buffer
        pitch = bm.pitch
        for j in range(v.h):
            row = j * pitch
            out = j * v.w
            for i in range(v.w):
                v.bmp[out + i] = buf[row + i] >> 4

    sg = ftshfc.glyph
    sbm = sg.bitmap
    sh = v.sh
    sh.w = sbm.width + 8
    sh.h = sbm.rows + 8
    sh.a = 4 + sg.bitmap_top
    sh.d = -4 + sg.bitmap_left
    sh.bmp = bytearray(sh.w * sh.h)
    sbuf = sbm.buffer
    spitch = sbm.pitch
    for j in range(sh.h - 8):
        row = j * spitch
        out = (j + 4) * sh.w + 4
        for i in range(sh.w - 8):
            sh.bmp[out + i] = sbuf[row + i] >> 4
    blurpass(sh.bmp, sh.w, sh.h, shadow_blur, shadow_shade)


# --- assembling the file ----------------------------------------------------

def createchars(fonthdr):
    n = int.from_bytes(fonthdr[0x14:0x18], 'little')
    chars = []
    for i in range(n):
        v = Vchar()
        v.idx = i
        v.ch = int.from_bytes(fonthdr[0x1760 + 2 * i:0x1762 + 2 * i],
                              'little', signed=True)
        sh = Vchar()
        sh.idx = -1
        sh.ch = 0
        v.sh = sh
        loadchar(v)
        packchar(v)
        chars.append(v)
    return chars, n


def createptrs(chars, n):
    ds = 0
    for v in chars:
        ds += v.rlen + v.hlen + v.sh.rlen + v.sh.hlen
        ds = (ds + 3) & ~3
    pl = 0
    while (4 << pl) < ds:
        pl += 1
    s = (((pl * n) + 31) // 32) * 4
    p = bytearray(s)
    cur = _Cursor()
    ds = 0
    for v in chars:
        putv(p, cur, pl, ds // 4)
        ds += v.rlen + v.hlen + v.sh.rlen + v.sh.hlen
        ds = (ds + 3) & ~3
    return p, s, pl


def fixupheader(fonthdr, name, style, l):
    # strcpy(fonthdr+0x35, name); strcpy(fonthdr+0x75, style)
    fonthdr[0x35:0x35 + len(name)] = name
    fonthdr[0x35 + len(name)] = 0
    fonthdr[0x75:0x75 + len(style)] = style
    fonthdr[0x75 + len(style)] = 0
    fonthdr[0x1C:0x20] = l.to_bytes(4, 'little')


def main(argv):
    global ftface, ftshfc

    if len(argv) < 3:
        sys.stderr.write(
            "usage: ttf2pgf <source.ttf> <dest.pgf> "
            "[<face-options> [<shadow-options>]]\n")
        return 1

    try:
        ftface = freetype.Face(argv[1])
        ftshfc = freetype.Face(argv[1])
    except freetype.FT_Exception:
        sys.stderr.write("FreeType load '%s' failed.\n" % argv[1])
        return 1

    if len(argv) > 3:
        parseface(argv[3])
    if len(argv) > 4:
        parseshadow(argv[4])

    try:
        ftface.set_pixel_sizes(0, face_size)
    except freetype.FT_Exception:
        sys.stderr.write("FreeType set pixel sizes failed [F].\n")
        return 1
    try:
        ftshfc.set_pixel_sizes(0, face_size // 2)
    except freetype.FT_Exception:
        sys.stderr.write("FreeType set pixel sizes failed [S].\n")
        return 1

    if face_hscale != 1.0:
        tm = freetype.FT_Matrix(int(0x10000 * face_hscale), 0, 0, 0x10000)
        freetype.FT_Set_Transform(ftface._FT_Face, ctypes.byref(tm), None)
        freetype.FT_Set_Transform(ftshfc._FT_Face, ctypes.byref(tm), None)

    chars, n = createchars(bytearray(FONTHDR))
    p, s, l = createptrs(chars, n)

    ts = ftface.style_name
    if face_embolden:
        ts = b"Bold Italic" if face_italicize else b"Bold"
    elif face_italicize:
        ts = b"Italic"

    fonthdr = bytearray(FONTHDR)
    fixupheader(fonthdr, ftface.family_name, ts, l)

    with open(argv[2], "wb") as f:
        f.write(fonthdr[:16504])
        f.write(p[:s])
        for v in chars:
            f.write(v.hdr[:v.hlen])
            if v.rle is not None:
                f.write(v.rle[:v.rlen])
            f.write(v.sh.hdr[:v.sh.hlen])
            if v.sh.rle is not None:
                f.write(v.sh.rle[:v.sh.rlen])
            pad = (4 - ((v.rlen + v.hlen + v.sh.rlen + v.sh.hlen) & 3)) & 3
            f.write(b"\x00" * pad)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
