# ttf2pgf2 (bundled)

PSP **PGF** font builder used by PW Mod Studio's font tool (`psp_font.py` → `ttf2pgf_ext.py`).

## Attribution

Based on the open-source **ttf2pgf** — https://github.com/PSP-Archive/ttf2pgf

This is a **modified, extended** port. On top of the original tool it:

- rebuilds the PGF character tables from scratch (instead of reusing the fixed template) so extra
  scripts can be added on top of the 324 base Latin/Cyrillic glyphs;
- inverts the advance calibration table for accurate proportional spacing;
- reserves a zero-advance slot so Arabic combining marks (harakat) stack over their letter;
- **Arabic mode** (`--arabic`, default): adds `U+0600-06FF` + `U+FE70-FEFF` with Form-B aliasing so
  the engine's `FE70-FEFF`-only gate still renders punctuation + stacking harakat;
- **Other-languages mode** (`--codepoints <file>`): adds exactly the listed codepoints straight
  from a TTF, no aliasing.

## Files

- `ttf2pgf_ext.py` — the extended builder (entry point).
- `ttf2pgf.py`, `_pgfdata.py` — support modules it imports.

Requires `freetype-py` (`pip install freetype-py`), already in the project's `requirements.txt`.

Retain the upstream project's license terms for the portions derived from it.
