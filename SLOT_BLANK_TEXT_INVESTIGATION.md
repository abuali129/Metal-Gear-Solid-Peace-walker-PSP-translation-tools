# SLOT blank-text investigation (why growth needs an EBOOT hook)

**Core finding:** the PSP MGS:PW SLOT loader requires a page's **decompressed container to
match its original stock byte size exactly**. Even a **16-byte** increase blanks the whole
page in-game — regardless of how much compressed-block budget is free. Growing Arabic text
past a page's stock size is therefore impossible through SLOT.DAT itself.

This is the constraint the whole SLOT build pipeline is designed around.

## What the loader enforces

Two independent gates, both verified against the stock files this game ships:

1. **Fixed decompressed size.** Blocks are fixed-size and in-place: `SLOT.KEY`'s
   `rawStart`/`rawEnd` are never modified, so the recompressed payload must fit within
   `blockLength − 16`. But even when it fits the *compressed* budget, the *decompressed*
   container must still be its exact stock length or the page renders blank.

2. **`itemHash` = CRC32 of the decrypted block.** The third field of each 12-byte SLOT.KEY
   entry is a CRC32 the loader validates (confirmed: it matches the stock SLOT.KEY exactly
   for every unmodified page). Any repacked page must recompute and write it back, or the
   page blanks even with byte-perfect content. `psp_slot_repack.py` does this.

The exact EBOOT-side instruction enforcing the size gate was never cleanly isolated live —
every candidate led into large, shared UI/state-machine code — so the pipeline **sidesteps
the gate** rather than defeating it.

## The two overflow strategies

### olang (spirit/menu text) — append + inject (`psp_slot_overflow.py`)

Mirrors how the PS3 BRIEFING system solves the analogous problem ("append + remap"):

- Keep SLOT.DAT's own container untouched; package the full-length Arabic `.olang` for each
  oversized file into a separate id-keyed override cache (`sovr.idx` + `sovr/`, or the
  earlier single-file `slot_ovr.dat`).
- An EBOOT **code-cave hook** loads that cache and injects each entry's pointer directly
  into the shared text-cache table — bypassing SLOT.DAT's loading pipeline for those
  entries entirely.

The "entity" written for injection is just ordinary `olang.write()` output — reverse-engineered
from a live RAM dump, the cache value for a tag is simply a pointer to the tag's loaded
`.olang` sitting in memory in exactly the format `olang.py` reads/writes (confirmed via the
`RBX\0` magic and the `header_off`/`ref_off`/`body_off` fields, and a known entity key
`0x00132A46` matching a value observed live). No new struct format is needed.

**Hook lesson:** the first attempt hooked the module entry point (`e_entry`) and crashed at
launch — that point runs before the game's own boot init, and PSP file I/O / allocation
depend on kernel state that isn't ready yet. The hook must sit after boot initialization.

### ypk (GTT UI/tutorial text) — stock-sized stub + companion file (`psp_ypk_overflow.py`)

ypk is addressed differently: the engine composes each part's address as
`ypk_base + stock_offset` and gates rendering on the `GTT\0` magic being at that address
(resolver `0x089F23E0`, extractor `0x089F1F80`, choke-point `z_un_089f1e8c @ 0x089F1E8C`).
If a translated ypk grows, later parts shift off their stock offsets and go dead.

Fix: keep the ypk **stock-sized** so every part's stock offset still lands on a valid
entity. For parts whose Arabic doesn't fit, write a tiny **stub** entity there carrying
`YPK!` + the id (4 ASCII hex chars, marker at `entity + 0x24`). Each real full-length part
is written as its own file `USRDIR/yo/<id>.b` (deduped across pages). A second chained
EBOOT hook at the extractor's entity read (`0x089F1FCC`, `lbu v1,0(s0)`) spots the marker,
opens `yo/<id>.b`, reads it into a slot, and repoints the entity pointer — so both resolver
and extractor render the full text. Parts that fit stock stay inline.

- The hook targets the **extractor** read (`s0` = real entity address), not `z_un`'s return
  (which yields only the constant base). Remapping `s0` there is the single needed fix and
  avoids the base/offset trap.
- This build's `sceIoLseek` is broken, so companions are **per-file** (read from offset 0),
  not one seekable blob.

### ohd (spirit subtitles) — no overflow

`.ohd` is a fixed-stride format (text at `+0x4C`, stride `0x80`, **max 63 UTF-8 bytes** +
NUL per record). It always repacks natively in place — there is no overflow path; oversized
lines must be shortened to fit.

## Without a decrypted EBOOT

All overflow paths need the decrypted `EBOOT.BIN` (PPSSPP dumps it to
`memstick/PSP/SYSTEM/DUMP/ULUS10509_EBOOT.BIN`). Without it, Build falls back to safe
in-place repack (`psp_slot_repack.py`, zopfli to fit the fixed block) and **oversized pages
stay English**.

See `PSP_SLOT_FORMAT.md` for the container/key binary layout and `FONT_PUNCT_FIX_PSP.md`
for the font side.
