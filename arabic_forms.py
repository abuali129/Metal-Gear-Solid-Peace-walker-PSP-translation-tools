"""
arabic_forms.py - the single Arabic shaping pipeline for MGS Peace Walker (PS3 + PSP).

BOTH engines only draw Unicode 0xFE70-0xFEFF (Arabic Presentation Forms-B) plus ASCII/Latin,
and BOTH mangle the base block 0x0600-0x06FF -- PS3 cellFont drops it silently, the PSP
engine substitutes a '-' placeholder (PROVEN in-game: every 06xx came out as a dash while
every FExx letter rendered fine).  So on both platforms every Arabic codepoint must arrive
as something in 0xFE70-0xFEFF.  shape(text) does exactly that:

  1. arabic_reshaper.reshape  with delete_harakat=False  -> letters become Form-B, harakat KEPT
  2. python-bidi get_display                              -> visual (LTR) order; bidi positions
                                                             the real marks (comma, harakat) first
  3. to_renderable                                        -> map leftover base codepoints into
                                                             the range the engines draw:
     HARAKAT     -> Form-B: 064B->FE70 064C->FE72 064D->FE74 064E->FE76
                            064F->FE78 0650->FE7A 0651->FE7C 0652->FE7E
     PUNCTUATION -> CARRIERS (no Form-B exists): 060C->FE75  061B->FEFD  061F->FEFE

The mapping is applied AFTER reshape+bidi on purpose: bidi must see the real marks to place
them correctly, then we swap the codepoint only for rendering.

Which GLYPH those codepoints draw is a per-platform FONT job, not a text job:
  PS3  tools/font_punct_fix.py cmap-maps the carrier slots onto the punctuation glyphs.
  PSP  ttf2pgf_ext.GLYPH_ALIAS parks the right glyph on each slot as the PGF is built --
       carriers -> punctuation glyphs, and the Form-B haraka slots -> the 0x064x COMBINING
       marks, which keep their ZERO advance and therefore stack over the letter instead of
       taking a cell of their own (the PS3 FE7x spacing forms cannot do this).

shape() is idempotent: text whose LETTERS are already Form-B is only re-mapped, never
re-reshaped/re-bidi'd (re-running bidi would silently REVERSE the line).

to_base() is the inverse (FE -> real 06xx).  Neither engine can render its output; it is
kept only for inspecting/normalising text outside the game.
"""

import re

try:
    from arabic_reshaper import ArabicReshaper
    from bidi.algorithm import get_display
    # keep harakat (we map them to Form-B); drop tatweel/kashida — it has no Form-B and would
    # render blank (pure elongation, no meaning change).
    _RESHAPER = ArabicReshaper({"delete_harakat": False, "delete_tatweel": True})
    AVAILABLE = True
except Exception:
    AVAILABLE = False

# base Unicode codepoint -> rendered codepoint (in the 0xFE70-0xFEFF range the engine draws)
PUNCT_CARRIERS = {0x060C: 0xFE75, 0x061B: 0xFEFD, 0x061F: 0xFEFE}
HARAKAT_FORMB = {
    0x064B: 0xFE70,  # fathatan
    0x064C: 0xFE72,  # dammatan
    0x064D: 0xFE74,  # kasratan
    0x064E: 0xFE76,  # fatha
    0x064F: 0xFE78,  # damma
    0x0650: 0xFE7A,  # kasra
    0x0651: 0xFE7C,  # shadda
    0x0652: 0xFE7E,  # sukun
}
_TRANS_FE = {k: chr(v) for k, v in {**PUNCT_CARRIERS, **HARAKAT_FORMB}.items()}

# PSP: the inverse -- rendered FE codepoints -> real base Arabic.  Covers both the
# isolated and the tatweel/medial haraka forms, plus the PS3 punctuation carriers.
# U+FE73 is ARABIC TAIL FRAGMENT (not a haraka) -> deliberately absent.
# Form-B LETTERS are intentionally NOT in this map: they must stay shaped.
FE_TO_BASE = {
    0xFE75: 0x060C, 0xFEFD: 0x061B, 0xFEFE: 0x061F,   # carriers    -> punctuation
    0xFE70: 0x064B, 0xFE71: 0x064B,                   # fathatan  (isolated, tatweel)
    0xFE72: 0x064C,                                   # dammatan  (no medial form)
    0xFE74: 0x064D,                                   # kasratan  (no medial form)
    0xFE76: 0x064E, 0xFE77: 0x064E,                   # fatha
    0xFE78: 0x064F, 0xFE79: 0x064F,                   # damma
    0xFE7A: 0x0650, 0xFE7B: 0x0650,                   # kasra
    0xFE7C: 0x0651, 0xFE7D: 0x0651,                   # shadda
    0xFE7E: 0x0652, 0xFE7F: 0x0652,                   # sukun
}
_TRANS_BASE = {k: chr(v) for k, v in FE_TO_BASE.items()}

# Control codes embedded in the text that MUST survive bidi verbatim:
#   bracket tags   <I=R1> <I=△> <C=FF4040> <$1>
#   printf specs   %d %s %02d %04d %2d ...
#   variable refs  $1 $2 $3 $4 ...
# Otherwise bidi mangles them: <I=△>->`<△=I>`, %d->`d%`, %02d->`02d%`, $1->`1$`.
# NOTE: only VERBATIM codes - free-text bracket LABELS (<Add Stage>, <SKILLS>, <Hunting Quest:...>)
# are TRANSLATABLE text, excluded so they reshape/translate normally and aren't falsely flagged.
CODE_RE = re.compile(r"<I=[^<>]*>|<C=[^<>]*>|<\$[^<>]*>|%[0-9]*[diouxXcsfeEgG]|\$\d+")


def to_renderable(s: str) -> str:
    """PS3: map harakat -> Form-B and punctuation -> carriers, i.e. into the 0xFE70-0xFEFF
    range cellFont draws.  Apply AFTER reshape+bidi (or on already-visual-order Form-B text)."""
    return s.translate(_TRANS_FE)


def to_base(s: str) -> str:
    """PSP: the inverse of to_renderable -- PS3 carriers and Form-B harakat back to real base
    Arabic (060C/061B/061F, 064B-0652), which the PSP PGF renders natively.

    No-op on text that never went through the PS3 map, and leaves Form-B *letters* alone
    (they must stay shaped), so it is safe to apply unconditionally on the PSP path."""
    return s.translate(_TRANS_BASE)


def shape(text: str, map_punct: bool = True) -> str:
    """Full pipeline: reshape (keep harakat) -> bidi visual order -> platform codepoints.

    map_punct=True  (BOTH PS3 and PSP -- the default): marks -> FE range (Form-B harakat +
                    punctuation carriers), the only range either engine draws.
    map_punct=False: marks -> real base 060C/061B/061F + 064B-0652.  NEITHER engine can
                    render this (PS3 drops it, PSP draws '-'); for offline use only.

    Idempotent on both: text whose LETTERS are already Form-B is only re-mapped, never
    reshaped/re-bidi'd again -> safe to reshape in the editor AND auto-reshape on export.
    Returns text unchanged if arabic_reshaper / python-bidi are unavailable."""
    if not AVAILABLE or not text or not text.strip():
        return text
    conv = to_renderable if map_punct else to_base
    # Only base LETTERS (0621-064A) mean "not shaped yet".  Harakat (064B-0652) must NOT count:
    # on PSP they stay as base marks, so including them would make every already-shaped line
    # look unshaped and get re-bidi'd -- which silently REVERSES it on each re-export.
    has_base_letters = any(0x0621 <= ord(c) <= 0x064A for c in text)
    if not has_base_letters and any(0xFE70 <= ord(c) <= 0xFEFF for c in text):
        return conv(text)   # already shaped -> remap codepoints only, never re-bidi
    # mask each control code (tag / printf / $var) as a single strong-LTR PUA placeholder
    # (bidi-stable, reshape-ignored) so bidi can't reverse <I=△>, %d, $1 or collide adjacent ones
    codes = CODE_RE.findall(text)
    for i, c in enumerate(codes):
        text = text.replace(c, chr(0xE000 + i), 1)
    out = conv(get_display(_RESHAPER.reshape(text)))
    for i, c in enumerate(codes):                  # restore exact code text at its placeholder
        out = out.replace(chr(0xE000 + i), c)
    return out


if __name__ == "__main__":
    # self-test: Muhammad fully voweled  m u H a m (sh)(a) d (an)
    sample = "".join(chr(c) for c in [0x645, 0x64F, 0x62D, 0x64E, 0x645, 0x651, 0x64E, 0x62F, 0x64C])
    out = shape(sample)
    print("available:", AVAILABLE)
    print("in  :", [hex(ord(c)) for c in sample])
    print("out :", [hex(ord(c)) for c in out])
    base_left = [c for c in out if 0x0600 <= ord(c) <= 0x06FF]
    print("leftover base 0x06xx (should be none):", [hex(ord(c)) for c in base_left])
