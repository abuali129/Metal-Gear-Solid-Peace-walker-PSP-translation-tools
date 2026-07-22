# Translator Notes — read this first

> Field notes from translating **MGS: Peace Walker** (PSP, **ULUS10509**, MLG multi‑language
> build) to **Arabic**. Arabic was chosen as a stress test: in raw bytes it exceeds even the
> Japanese text lengths, so these notes describe the **worst‑case** size pressure you are ever
> likely to hit. Everything here is hands‑on experience; sections marked **WIP** are still being
> worked out.
>
> ⚠️ **Tested on PPSSPP only.** Behaviour on real PSP hardware or other consoles' PSP emulators is
> unknown (see the README compatibility note). Always test in **PPSSPP**, and fully close it between
> tests so nothing is cached.
>
> ⚠️ **Spoilers** are tucked inside collapsible *click‑to‑reveal* blocks on GitHub — they name a
> couple of late‑game cutscenes.
>
> 🔁 **Cross‑platform note.** Much of the per‑file map below was first worked out on the PS3 HD
> remaster. The **olang filenames are shared** between PSP and PS3 (the studio's *Import PS3
> translations* matches slot text by the shared olang **hash**), so those file‑level notes transfer.
> What does **not** transfer is PSP's page numbering, per‑page byte budgets, and the growth mechanism
> — PSP is fixed‑size‑in‑place with EBOOT overflow, **not** the PS3 `unk_a` scheme. Treat the file
> map as a starting point and re‑verify budgets on PSP (the studio prints them on export).

---

## Contents
1. [The one thing that matters most: EBOOT patching](#1--eboot-patching-is-essential)
2. [What each text container holds](#2-what-each-text-container-holds)
3. [The easy wins (STAGEDAT & spirit text)](#3-the-easy-wins)
4. [SLOT.DAT / KEY — the hard part](#4-slotdat--key--the-hard-part)
   - [When you have a decrypted EBOOT (the easy road)](#when-you-have-a-decrypted-eboot)
   - [When you don't: stubbing to fit](#when-you-dont-stubbing-to-fit)
   - [Field map (carried over from the PS3 run)](#field-map-carried-over-from-the-ps3-run)
   - [Still open](#still-open)

---

## 1. ⚠ EBOOT patching is essential

**A decrypted `EBOOT.BIN` is what lets you grow `BRIEFING.DAT` and `SLOT.DAT`/`KEY` beyond their
stock limits.** Drop it into the project at `extracted/eboot/EBOOT.BIN` (PPSSPP dumps it to
`memstick/PSP/SYSTEM/DUMP/ULUS10509_EBOOT.BIN` after you boot the game once — copy + rename). Build
then patches it automatically. Without it, everything oversized stays **English**.

| Channel | With a decrypted EBOOT | Without one (stock EBOOT fallback) |
|---|---|---|
| **BRIEFING.DAT** | **Unlimited** text. `psp_briefing_remap.py` appends each record at EOF and patches the EBOOT to remap the read (naïve growth would make the engine seek stale offsets and read the wrong place). | Each line must fit **within or below** its original size, or oversized records stay English. |
| **SLOT olang** | Oversized Arabic olang is **offloaded** to an id‑keyed override cache (`sovr.idx` + `sovr/`) and injected by an EBOOT code‑cave hook — no stubbing needed. | In‑place repack only (`psp_slot_repack.py`, zopfli to fit the fixed block); **oversized pages stay English**. |
| **SLOT ypk** (GTT UI/tutorial) | Its own overflow (`psp_ypk_overflow.py`): the page stays stock‑sized with a `YPK!` stub, and each full part is written as `yo/<id>.b`. **No length cap.** | Must fit stock, or later parts of the ypk go dead. |
| **SLOT ohd** (spirit subtitles) | Always in‑place, **max 63 UTF‑8 bytes/record** — shorten to fit. | Same 63‑byte cap. |

> **The PSP "line" is different from PS3.** There is no `unk_a`. PSP's loader requires each page's
> **decompressed container to stay its exact stock byte size** — even a 16‑byte increase blanks the
> whole page — and validates an **`itemHash` (CRC32 of the decrypted block)** in SLOT.KEY. The
> overflow tools sidestep both by keeping the container stock‑sized and delivering the real text out
> of band. See `SLOT_BLANK_TEXT_INVESTIGATION.md`.

---

## 2. What each text container holds

On PSP everything lives directly under `PSP_GAME` — there is **no** `MLG\disc0_rel` / `MLG\Text`
split (that was the PS3 HD remaster).

| Container | Location | What's inside | Growth |
|---|---|---|---|
| **BRIEFING.DAT** | `PSP_GAME\USRDIR` | All missions' radio briefings **and** the menu/database block (rec 0‑356) | Unlimited **with EBOOT**; else fit stock |
| **SLOT.DAT / KEY** | `PSP_GAME\USRDIR` | Cutscene subtitles, UI text, in‑game + codec subtitles, CO‑OP comms — as `.olang`, `.ypk`, `.ohd` sub‑files | olang/ypk offload **with EBOOT**; ohd capped at 63 B |
| **STAGEDAT.PDT** | `PSP_GAME\USRDIR` | In‑mission stage text (`.olang` + `.ohd`, no ypk); also textures (`.txp` in `.qar`) | Growable (repacked via PeaceWalkerTools) |
| **EBOOT.BIN** | `PSP_GAME\SYSDIR` | The executable that Build patches for all overflow above | Deploy the patched copy |

---

## 3. The easy wins

**STAGEDAT stage text** — the only subtitle olang actually used live sit inside **`1341FA44.dar`**:

- `lang_v_theater010_en.olang`
- `lang_v_theater020_en.olang`
→ **Snake's speech after the credits.** (These filenames are shared with the PS3 build.)

- other olang files cover simple UI texts, the heavy and important ones are in SLOT.DAT, they contain some identical texts shown in motherbase & mission selector menu, but from my tests, they are just setting there for nothing, but it is not harm translating them, you could then just copy & paste their contents in the identical SLOT.DAT ones, I might develop list of them in the futre.

**`.ohd` files** —  **untested**. The tool reads them wrong, might not be important, for future follow up.

Do these first: they need no EBOOT tricks and no budget juggling.

---

## 4. SLOT.DAT / KEY — the hard part

SLOT needs the most attention. Everything below is from the Arabic effort, applied on the **English**
language slot. When you extract `SLOT.DAT` (Chrysalis) you get a folder of **subfolders = "pages"**;
each page has its own compressed and decompressed budget, which the studio prints on export.

### When you have a decrypted EBOOT

This is the easy road, and the whole reason the overflow system exists: **you rarely need to stub
anything.** Oversized olang is offloaded to `sovr/`, oversized ypk to `yo/`, and the page's stock
container is left untouched. Translate freely; only `.ohd` (63 B) is a hard cap. Deploy the extra
files (`sovr`, `sovr.idx`, `yo`, plus `SLOT.DAT`/`SLOT.KEY` and the patched `EBOOT.BIN`) per the
README step 7. However, you might face issue in-game if the overflow gone too big, the game would
then revert back to SLOT.DAT and read the olang from it, which is already stubbed, that would mean
the texts would be blank, I faced that in page 55, the tutorial mission, the trainer was speaking
texts from 99aa0e.olang and no subtitles is showing, then I had to get rid of all `harakat` in that
olang to get them working.

### When you don't: stubbing to fit

On a stock EBOOT you must make every page's **decompressed container fit its stock size**. The tactic
is to reclaim space from text you don't need, using the studio's row/file actions:

- **Empty** — clears an entry completely (frees the most space). The build's *slot repack* can also
  auto‑empty the **other‑language** olangs (JP/FR/DE/IT/ES copies) that pad each page. **But some
  olangs must NOT be emptied** — doing so can hang a cutscene or kill its BGM (see the map below).
- **Make stub (`"."`)** — fill an entry with a single dot. Use it within the **target language
  (English)** and on unused **Japanese** entries. A dotted entry shows either nothing or a literal
  dot on screen, depending on the olang.

Right‑click rows (multi‑select) or a whole file/page in the tree to Empty / Make stub. Watch the
decompressed headroom the studio prints — when it's ≥ 0, the page will build in place.

### Field map (carried over from the PS3 run)

> ⚠️ These file lists come from the PS3 translation. The **olang filenames are shared** with PSP, so
> "which file holds which cutscene" and "don't empty these" still apply. The **page numbers and byte
> budgets do not** — PSP pages are numbered differently and you have the EBOOT overflow road above.
> Use this as a map of *where the risky content is*, not as PSP repack figures.

**Comic‑cutscene subtitles** live in these olang (shown as PS3 `page\file`; on PSP look the file up by
its hash):

```
2132\982692   2127\882692   2125\0aa691   2123\082691   2121\f82690
2119\daa690   2115\d82690   2113\c82690   2111\a82690   2106\982690
2092\882690   2092\18268f   2092\08268f   2084\f8268e   2084\e8268e
2084\d8268e   2075\c8268e   2063\8aa68e   2052\88268e   2036\18268d
2018\f8268c   2018\08268d   2015\b8268c   2002\a8268c   1983\98268c
1967\88268c   1962\f8268a   1950\e8268a   1937\caa68a   1933\d8268a
1933\c8268a   1931\b8268a   1929\aaa68a   1921\98268a   1905\88268a
1905\182689   1891\e82688   1891\082689   1888\e82688   1876\d82688
1876\c82688   1876\b82688   1874\a82688   1863\982688   1846\e59a6a
1846\e301ea   1846\86e5d6   1846\059349    984\7176d8    982\7176d8
```

**Do NOT empty these** (emptying them hung the cutscene or dropped its BGM). Keyed by PS3 page — the
olang filenames are what matter:

```python
1905: ["3af62d.olang", "3af90d.olang", "1826ad.olang", "1826c0.olang", "8826ae.olang", "8826c1.olang", "18270f.olang", "18284b.olang", "88284c.olang", "882710.olang"],
1921: ["9826ae.olang", "9826c1.olang"],
1950: ["e826ae.olang", "e826c1.olang"],
1962: ["f826ae.olang", "f826c1.olang"],
1967: ["8826b0.olang", "8826c3.olang", "88284e.olang"],
1983: ["9826b0.olang", "9826c3.olang"],
2002: ["a826b0.olang", "a826c3.olang"],
2015: ["b826b0.olang", "b826c3.olang", "3afd6d.olang", "b8284e.olang", "b82712.olang"],
2018: ["f826b0.olang", "f826c3.olang"],
2036: ["18284f.olang", "182713.olang", "3afe2d.olang"],
2075: ["c826b2.olang", "c826c5.olang"],
2084: ["d826b2.olang", "d826c5.olang", "d82714.olang", "d82850.olang",
       "e826b2.olang", "e826c5.olang", "e82714.olang", "e82850.olang",
       "f826b2.olang", "f826c5.olang", "f82714.olang", "f82850.olang"],
2092: ["0826b3.olang", "0826c6.olang", "1826b3.olang", "1826c6.olang",
       "8826b4.olang", "8826c7.olang", "082715.olang", "082851.olang",
       "182715.olang", "182851.olang", "882716.olang", "882852.olang",
       "3b050d.olang", "3b020d.olang", "3b022d.olang"],
```

**Engine‑cutscene subtitles** — the key file is **`7176d8.olang`**, which holds in‑game engine‑type
cutscene subtitles and appears on **multiple pages** (PS3: 72, 336, 354). Working out which cutscene
drives which page is slow and still **WIP**. On PSP this same file turns up too (e.g. it and
`90d5f3.olang` appear on the intro/tutorial pages). Notable sibling files seen alongside it:
`0b1ca2`, `1fc9b0`, `23b793`, `47e5c6`, `49dbc6`, `4ea6ab`, `90d5f3`, `99aa0e`, `b96897`, `da0e3c`,
`551314`, `998e46`, `c3b63b`, `121ecc`.

<details><summary>⚠ spoiler — the most problematic engine‑cutscene page (PS3 354)</summary>

Used in **Zadornov's last escape** cutscene. On PS3 it needed the most aggressive trimming: all other
olang entries reduced to `.` (only `121ecc.olang` left), and in `7176d8.olang` the first 23 and last
10 entries reduced to `.`. If the corresponding PSP page fights you, this is where to look.

</details>

**UI pages** (Motherbase menu, Mission selector) — single‑language and tight. General tactics that
help before anything page‑specific:

- Japanese **unused** entries → `.`
- The unused PSP‑era string `Memory<I=BL>Stick<I=TM>` → `.`
- Extended weapon/item **descriptions** are the biggest sinks — on PS3, `90fff3.olang` (weapon
  descriptions) and `815134.olang` (item descriptions) were trimmed hardest, keeping only the short
  mission‑prep descriptions and a couple of story‑relevant ones.
  <details><summary>⚠ spoiler — one letter worth keeping</summary>Huey's letter to Strangelove.</details>

### Still open

Even after all of the above, some **UI text, in‑game subtitles, codec subtitles, and CO‑OP comms
subtitles** could not be translated without issues on a stock EBOOT. With a decrypted EBOOT the
overflow road removes most of this pressure. **WIP.**

---

*These notes reflect one translator's experience (Arabic). Your language may need far less aggressive
stubbing — especially with a decrypted EBOOT. Always keep backups, and test in‑game after each page by
fully closing **PPSSPP** first.*
