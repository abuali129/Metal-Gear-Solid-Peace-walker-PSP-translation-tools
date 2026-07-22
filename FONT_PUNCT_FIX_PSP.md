# Arabic punctuation + harakat on PSP (PGF)

**TL;DR** — The engine only draws `U+FE70–FEFF` (+ ASCII/Latin); every `U+0600–06FF`
codepoint is turned into a `-` placeholder. Because *we* build the PGF (via
`ttf2pgf2/ttf2pgf_ext.py`), we don't patch a TTF cmap — we **park the right glyph on a
codepoint the engine accepts**, and we reserve a zero-advance slot so combining marks
stack. The obvious fix ("just use the real `06xx` codepoints") cannot work: the engine
gates them out before rendering.

This is the PSP analogue of the PS3 `FONT_PUNCT_FIX.md`. Same gate, different mechanism:
PS3 patches the TTF cmap + FONT_UTF16; PSP aliases glyphs directly inside the PGF.

## The gate

MGS:PW's PSP text engine renders only:

- ASCII / the 324 base Latin/Cyrillic glyphs, and
- Arabic **Presentation Forms-B**, `U+FE70–FEFF`.

Anything in the base Arabic block `U+0600–06FF` is replaced with `-` before it ever
reaches the glyph lookup. `arabic_forms.shape()` already routes joining letters into the
FE range, so letters are fine — the problem is the characters that have **no letter form**:
punctuation and the harakat (vowel marks).

## The fix — glyph aliasing (`GLYPH_ALIAS` in `ttf2pgf_ext.py`)

The PGF charmap maps a codepoint → a glyph *slot*. Nothing forces the slot at codepoint
`X` to contain the glyph *of* `X`. So for each FE-range codepoint the engine will draw, we
render the glyph of a **different** source codepoint into it:

| PGF slot (engine draws) | glyph actually rendered | why |
|---|---|---|
| `FE75` (unassigned carrier) | `060C` arabic comma      | punctuation has no Form-B of its own |
| `FEFD` (unassigned carrier) | `061B` arabic semicolon  | " |
| `FEFE` (unassigned carrier) | `061F` arabic question   | " |
| `FE70` fathatan | `064B` **combining** fathatan | Form-B marks are *spacing* (own cell); the combining mark keeps a zero advance |
| `FE72` dammatan | `064C` combining dammatan | " |
| `FE74` kasratan | `064D` combining kasratan | " |
| `FE76` fatha    | `064E` combining fatha    | " |
| `FE78` damma    | `064F` combining damma    | " |
| `FE7A` kasra    | `0650` combining kasra    | " |
| `FE7C` shadda   | `0651` combining shadda   | " |
| `FE7E` sukun    | `0652` combining sukun    | " |

- **Punctuation** rides on the unassigned carrier slots (`FE75/FEFD/FEFE`) — no font has a
  glyph *at* those codepoints, so we borrow the `060C/061B/061F` glyph.
- **Harakat** do have spacing Form-B glyphs, but a spacing form takes its own cell *beside*
  the letter. Rendering the **combining** `064x` glyph instead keeps the mark's **zero
  advance**, so it stacks over the preceding letter.

## Why harakat need a zero-advance slot (`choose_zero_slot`)

The PGF advance is a 6-bit code into a fixed, nonlinear calibration table (36 usable
entries). The stock table has **no zero** — its narrowest entry is ~4.03 px — so a
combining mark clamped to ~4 px and sat *beside* its letter instead of over it.

`choose_zero_slot()` fixes this before any glyph is rendered:

1. Measure the real advance of every spacing glyph in the build.
2. Find an advance slot no spacing glyph lands on, and patch its table entry to **0**.
3. `advance_v()` routes every zero-advance (combining) mark to that reserved slot.

Because the reserved slot was one nobody used, no real glyph loses a pixel. Fallback: if a
font somehow occupies all 36 slots, the narrowest is zeroed and its glyphs widen ~0.6 px —
correct stacking is worth more than 0.6 px.

## What this means for you

- Feed the **Arabic build** an Arabic TTF that contains the base block `U+0600–06FF` (the
  punctuation/harakat glyphs are sourced from there, not from Forms-B).
- Don't try to "clean up" the aliasing by using real `06xx` codepoints — the gate turns
  them into `-`.
- The shaping (`arabic_forms.py`) and the aliasing (`GLYPH_ALIAS`) are two halves of one
  system: shaping puts letters on FE slots, aliasing puts marks/punctuation on FE slots.

See also `PSP_SLOT_FORMAT.md` (where the text lives) and `SLOT_BLANK_TEXT_INVESTIGATION.md`
(how oversized translated text is delivered).
