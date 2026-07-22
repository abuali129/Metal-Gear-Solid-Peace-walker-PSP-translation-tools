# PSP Mod Studio — MGS: Peace Walker (PSP)

A PSP port of PW Mod Studio for translating **Metal Gear Solid: Peace Walker** (PSP / ULUS10509,
MLG multi-language build) — briefings, menu/UI text, in‑mission stage text, textures and font.
Deploy by rebuilding the UMD ISO with **UMDGen**.

> ⚠️ **Compatibility — read this.** The Arabic mod has been tested on the **PPSSPP** emulator
> **only**. Whether it behaves the same — or at all — on **real PSP hardware**, or on the PSP
> emulators built into other PlayStation consoles (PS Vita, PS3, PSP Go, etc.), is **unknown and
> untested**. The mod relies on EBOOT code‑cave hooks and PGF font tricks that were verified
> against PPSSPP's behaviour; other environments may differ. Use outside PPSSPP at your own risk.

> One‑window app: **`python psp_mod_studio.py`** → New Project → point at your `PSP_GAME` folder →
> work top‑to‑bottom (rip ISO → Extract → Import/Translate → Build → Textures/Font → repack ISO
> with UMDGen). Every step is also a standalone CLI tool (below). Python **3.11**;
> `pip install -r requirements.txt`.

---

## How PSP differs from PS3 (why this exists)

| Area | PS3 | PSP |
|---|---|---|
| SLOT.KEY entry | 20 bytes (`unk_a`/`unk_b`) | **12 bytes**, no unk_a |
| SLOT block | 0x1000 sectors | **0x800**, fixed size, in‑place (zopfli to fit) |
| BRIEFING magic | `oEbN`, hard cascade on growth | `06 3B 5D 4B`; growth needs an **EBOOT hook** (engine seeks stale offsets — see below) |
| Deploy | PKG / EBOOT sign | **UMDGen ISO** — Import `sovr`, `yo`, `BRIEFING.DAT`, `STAGEDAT.PDT`, `sovr.idx`, `SLOT.KEY`, `SLOT.DAT` **and** patched `EBOOT.BIN` |
| Fonts | cellFont + FONT_UTF16 | **PGF** (built with `ttf2pgf_ext`) |
| Arabic marks | carriers via TTF cmap patch; harakat can't stack | same `FE70-FEFF`-only gate (`06xx` → `-`), but glyphs are aliased **in the PGF** — harakat **stack** (`FONT_PUNCT_FIX_PSP.md`) |
| Textures (.txp) | DDS-based | **custom PSP‑GU** format (`psp_txp.py`) |

Game files live in `…\PSP_GAME\USRDIR\` (SLOT.DAT/KEY, STAGEDAT.PDT, BRIEFING.DAT) and
`…\PSP_GAME\SYSDIR\` (EBOOT.BIN). All text is UTF‑8 (briefing) / olang (slot+stage). Your original
ISO is never modified — deployment imports the built files into the ISO with UMDGen (below).

---

## Workflow

### 0. Get the game files out of the ISO
Open your MGS:PW UMD ISO in **UMDGen** (or any ISO extraction tool) and extract the disc so you have
the `PSP_GAME` folder on disk (`PSP_GAME\USRDIR`, `PSP_GAME\SYSDIR`, …). Point New Project at that
`PSP_GAME` folder. Keep the **original ISO** — you'll import the built files back into a copy of it
at the end (step 7).

Launch the app from **run.bat**
### 1. Extract — `psp_extract.py`  (Hub ▸ Extract game files)
Brings game files into the project's `extracted/`. SLOT and STAGEDAT are unpacked (STAGEDAT also
unpacks its translatable `.dar`; `.qar` **textures stay packed** — opt‑in), BRIEFING is copied.
```
python psp_extract.py <project> slot|stagedat|briefing|all
```

### 2. Reuse existing PS3 translations (optional) — `psp_import_ps3.py`  (Hub ▸ Import PS3 translations)
Fills the project's translation CSVs by matching **English source text** (slot also matches by the
shared olang **hash**). ~half of slot strings and nearly all briefings transfer.
```
python psp_import_ps3.py --project <project> --ps3 <PS3 folder> [--slot] [--briefing]
```

### 3. Translate
- **Briefing Studio** — `psp_briefing_studio.py` — record list with **Kind** (bri/cst/mrd) and
  **Source‑lang** filters (EN/FR/DE/IT/ES, from the file's 357/101 block layout). Per‑record or
  **Translate empty (all viewed)**. Export → `BRIEFING.DAT` **+ patched `EBOOT.BIN`** (unlimited text).
- **SLOT / STAGEDAT Translation** — `psp_slot_translation_studio.py --mode slot|stage` — collapsible
  page/archive tree with progress, **Source‑lang** filter, per‑file or **Translate empty (all viewed)**.
  Edits **all translatable sub‑files**: `.olang`, `.ypk` (GTT UI/tutorial text) and `.ohd` (spirit
  subtitles) — SLOT has all three, STAGEDAT has olang+ohd (no ypk). Right‑click rows for multi‑select
  translate / copy / paste / **Empty** / **Make stub** (fill with `.` to free page budget), or a file/
  page in the tree to stub/empty a whole file; Shift+Enter inserts a line break. Exports to `prebuild/`.
- CLI text engines: `psp_briefing.py` (export/import/verify), `psp_briefing_remap.py`
  (BRIEFING.DAT + EBOOT patch for unlimited text), `olang.py`, `ypk_ohd.py` (ypk/ohd read/build).

> **One-time setup for unlimited briefing text:** drop the **decrypted** EBOOT into the project at
> **`extracted/eboot/EBOOT.BIN`**. PPSSPP writes it to `memstick/PSP/SYSTEM/DUMP/ULUS10509_EBOOT.BIN`
> after you boot the game once — copy that file there (rename to `EBOOT.BIN`). Build/Export then
> patches it automatically; without it, they fall back to safe in-place (oversize records stay English).

CSVs are interoperable (`source_text`,`translation` columns) and open in `translation_editor.py`.

> **On launch each studio offers to reload your saved translations** ("Load" / "Start empty",
> defaults to Load). Save/Export already default into `translations/`, but nothing read it back,
> so a studio opened empty and the work looked lost until you Loaded it by hand. Each studio reads
> its own default location — Briefing `translations/briefing_studio_project.csv`, SLOT
> `translations/slot/csv/`, STAGEDAT `translations/stage/csv/` — and the prompt is skipped when
> there is nothing saved there. Answering "Start empty" leaves Save pointed at the same place.
> (`psp_studio_common.saved_translations_summary` / `ask_load_saved`.)

### 4. Build — `psp_build.py`  (Hub ▸ Build game files) → `build/`
```
python psp_build.py <project> slot|briefing|stagedat|all
```
- **SLOT.DAT/KEY** — the engine requires each page's **decompressed container to stay its exact stock
  size** (see `SLOT_BLANK_TEXT_INVESTIGATION.md`), so growth needs an EBOOT hook like briefing:
  - *With a decrypted EBOOT* — `psp_slot_overflow.py`: small entities repack natively into SLOT.DAT;
    oversized Arabic **olang** is offloaded to an id‑keyed override cache (`sovr.idx` + `sovr/`) and
    injected via an EBOOT code‑cave hook. Oversized **ypk** has its own overflow (`psp_ypk_overflow.py`,
    a second chained EBOOT hook): the page stays stock‑sized with a `YPK!`+id **stub** per oversized
    part, and each full part is written as its own file **`yo/<id>.b`** (deduped across pages); at the
    GTT extractor read the hook opens `yo/<id>.b` and renders the full text — so **ypk is no longer
    length‑capped**. Deploy → `SLOT.DAT, SLOT.KEY, sovr.idx, sovr/, `**`yo/`**`, EBOOT.BIN`. Only
    **`.ohd`** still repacks natively in place (fixed‑stride, **max 63 bytes/record**) — shorten to fit.
  - *Without a decrypted EBOOT* — `psp_slot_repack.py` in‑place per page (zopfli to fit the fixed block;
    KEY untouched); oversized pages stay English. All three sub‑file kinds (olang/ypk/ohd) fold in.
- **BRIEFING.DAT + EBOOT.BIN** — `psp_briefing_remap.py` (unlimited text). Naive growth breaks
  (the engine seeks each briefing to a precomputed offset/sector and reads the wrong place), so this
  **appends** each translated record as an aligned window at EOF and **patches the decrypted EBOOT**
  with two code‑cave hooks that remap the read to the appended window. Needs the decrypted EBOOT
  (PPSSPP dumps it to `memstick/PSP/SYSTEM/DUMP/ULUS10509_EBOOT.BIN`); pass it to Build.
  - **In‑mission radio briefings** — fully covered.
  - **Menu/database block** (rec 0‑356, one language block) — fully covered. Records sharing a stock
    2 KB read (sibling UI‑tree items, e.g. a category + its children) are remapped as one combined
    window per group; untranslated siblings pass through verbatim. Window size grows automatically for
    long entries (verified beyond the initial 16 KB baseline).

  Without a decrypted EBOOT, Build falls back to safe in‑place (oversize records stay English).
- **STAGEDAT.PDT** — `psp_stage_build.py` (repacks `.dar`/`.qar` via PeaceWalkerTools, patches PDT).

### 5. Textures (optional) — `psp_texture.py` / `psp_txp.py`  (Hub ▸ Textures)
```
python psp_texture.py decode-tree <…/STAGEDAT_pdt> <png_dir>        # .qar must be unpacked first
# edit PNGs (keep dimensions; palettized 16/256-colour only)
python psp_texture.py encode-tree <…/STAGEDAT_pdt> <png_dir> <prebuild/stage>
```
Then **Build STAGEDAT** folds the modded `.txp` back in.

### 6. Font (optional) — `psp_font.py`  (Hub ▸ Build font) → `build/ltn0.pgf`
```
# Arabic (built-in aliasing + stacking harakat):
python psp_font.py <base.ttf> <arabic.ttf> build/ltn0.pgf 16 b3.0i1.2
# Other languages (add exactly the codepoints you list, straight from your TTF):
python psp_font.py <base.ttf> <lang.ttf>   build/ltn0.pgf 16 b3.0i1.2 --codepoints <hexfile>
```
The **ttf2pgf2** tool now ships inside the app (`./ttf2pgf2`) — no external download; override with
`--tool <dir>` or `PSP_TTF2PGF` if needed. Two modes, mirroring the PS3 font tool:
- **Arabic (auto — built in)** — adds `U+0600-06FF` + `U+FE70-FEFF` on the 324 base Latin glyphs,
  with the Form-B aliasing + zero-advance harakat (see `FONT_PUNCT_FIX_PSP.md`).
- **Other languages** — in the Hub, pick your TTF, tick the characters you need (visual picker), and
  build a PGF that adds exactly those glyphs with no Arabic patching.

Deploy as the PSP system font (PPSSPP `flash0/font/ltn0.pgf`) **and** into the ISO.

**Shipping config is `16` + shadow `b3.0i1.2`** (721 glyphs). The Arabic TTF must contain the base
block `U+0600-06FF` — the punctuation/harakat glyphs are sourced from there.

> **Arabic punctuation + harakat: see `FONT_PUNCT_FIX_PSP.md`.** The engine only draws
> `U+FE70-FEFF` + ASCII and turns every `U+0600-06FF` into a `-`, so `arabic_forms.shape()`
> routes all marks into the FE range and `ttf2pgf_ext.GLYPH_ALIAS` parks the right glyph on
> each slot (carriers → punctuation; Form-B haraka slots → the *combining* marks, which keep a
> zero advance and stack). Read it before touching the font or the shaping — the obvious fix
> ("just use the real `06xx` codepoints") is the one that cannot work.

### 7. Deploy — rebuild the ISO with UMDGen
Build (step 4) leaves the finished files in the project's `build/` folder. Import them into a copy of
your original ISO:

1. Open the **original ISO** in **UMDGen**.
2. Into **`PSP_GAME\SYSDIR`** — import **`EBOOT.BIN`**, **replacing** the original.
3. Into **`PSP_GAME\USRDIR`** — import the following (replacing originals; `sovr/` and `yo/` are
   folders, so import the whole folder):

   ```
   sovr
   yo
   BRIEFING.DAT
   STAGEDAT.PDT
   sovr.idx
   SLOT.KEY
   SLOT.DAT
   ```

4. Save the ISO under a new name and run it in **PPSSPP**.

> Not every build produces every file — import whatever `build/` contains. `sovr/` + `sovr.idx` and
> `yo/` only appear when SLOT/ypk translations overflowed (needs a decrypted EBOOT); `STAGEDAT.PDT`
> only if you built stage text/textures; `BRIEFING.DAT` only if you built briefings. `EBOOT.BIN` is
> required whenever any overflow (SLOT, ypk, or briefing) was used.

> **PPSSPP folder‑boot (quick testing):** instead of rebuilding the ISO you can point PPSSPP straight
> at the extracted `PSP_GAME` folder and copy the same `build/` files into its `USRDIR`/`SYSDIR`.

---

## Tool map

| Stage | Studio / panel | CLI engine |
|---|---|---|
| Project / game detect | `psp_mod_studio.py` | `psp_project.py` |
| Extract | extract panel | `psp_extract.py` |
| Import PS3 | import panel | `psp_import_ps3.py` |
| Briefing text | `psp_briefing_studio.py` | `psp_briefing.py` |
| Slot/stage text (olang · ypk · ohd) | `psp_slot_translation_studio.py` | `olang.py` · `ypk_ohd.py` |
| Build | build panel | `psp_build.py` → `psp_slot_overflow.py` (+ `psp_ypk_overflow.py` for ypk) (or `psp_slot_repack.py` in‑place) · `psp_briefing_remap.py` (BRIEFING + EBOOT) · `psp_stage_build.py` |
| Textures | texture panel | `psp_texture.py` · `psp_txp.py` |
| Font | font panel | `psp_font.py` (bundled `ttf2pgf2/`) |
| Deploy (ISO) | UMDGen (manual import — step 7) | `psp_install.py` (optional folder‑boot copy) |

Built on the bundled **Chrysalis** (SLOT extract) and **PeaceWalkerTools** (STAGEDAT/.dar/.qar).
See `PSP_SLOT_FORMAT.md`, `SLOT_BLANK_TEXT_INVESTIGATION.md` and `FONT_PUNCT_FIX_PSP.md` for the
binary details.
