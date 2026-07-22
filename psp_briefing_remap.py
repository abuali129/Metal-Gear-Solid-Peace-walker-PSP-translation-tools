#!/usr/bin/env python3
"""
psp_briefing_remap.py  —  Unlimited PSP briefing text (append + EBOOT code-cave hook)
=====================================================================================

PSP fork of the PS3 ``briefing_window_remap.py`` "window model" fix.  Growing a
BRIEFING.DAT record in place shifts every later record, and the engine seeks each
briefing to a **precomputed offset** (a packed word ``(size_code<<24)|(file_off>>4)``)
so it reads the wrong place.  Instead we never move a stock record:

  1.  **Append** each translated record, grown to full length, as a page-aligned
      window at the end of BRIEFING.DAT (16-byte aligned, 32 KB end-pad so every
      window read stays in-bounds).
  2.  **Patch the EBOOT** (decrypted ``mgp_main``, load base 0x08804000): a code-cave
      hook at the packed-word reader (the unaligned LE-u32 accessor whose result is
      assembled at guest 0x088790B8) compares the value against a small remap table
      ``{stock_off>>4 -> new_packed}`` and substitutes the appended window's packed
      word.  Match is on the **offset bits only** (size-code agnostic) with a
      neighbour guard so it only fires on real packed-word table reads.

That covers the **in-mission radio briefings** (rec read through the EBOOT
accessor at 0x07508C).

The **menu/database briefings** (rec 0-356, one language block) are read by a
*different* EBOOT function (0x118C) that ``mgp_stage`` calls with a fixed 16 KB
read starting at a record's stock 2 KB-granular sector. A stock sector can hold
**multiple sibling records** (a UI category + its children, e.g. "Offshore plant"
+ "New plant" + "Queen bee") — confirmed via live PPSSPP logging that siblings
share the exact same read. So the fix is a **per-sector-group window**: copy the
whole 16 KB stock read verbatim (covering every sibling), then splice in only the
translated members' grown bytes at their own preserved sub-offset; untranslated
siblings pass through unchanged. One remap table entry per group (not per record).

Reverse-engineering notes live in memory (``psp_eboot_briefing_re``).  Verified
in-game (PPSSPP): rec 1785-1885 (radio) and rec 1/2/3 (menu, a 3-way sibling
group) all render correctly simultaneously — translated members in Arabic,
untranslated siblings in their original stock text.

Usage
─────
  python psp_briefing_remap.py build STOCK_BRIEFING.DAT TRANSLATIONS.csv \\
        STOCK_EBOOT.BIN  OUT_BRIEFING.DAT  OUT_EBOOT.BIN  [--no-reshape]

CSV columns: rec_idx, str_idx, source_text, translation  (same file the studio edits).
Deploy: swap USRDIR/BRIEFING.DAT and SYSDIR/EBOOT.BIN in the ISO (UMDGen); the
patched EBOOT is a decrypted ELF, which PPSSPP loads directly.
"""

import io
import struct
import sys
from pathlib import Path

import psp_briefing as b

# ---------------------------------------------------------------------------
# EBOOT patch constants — ULUS10509 decrypted mgp_main (load base 0x08804000)
# ---------------------------------------------------------------------------
LOAD_BASE = 0x08804000
SEG0_FILE = 0xA0          # elf vaddr V  ->  file offset  SEG0_FILE + V   (segment 0)

HOOK_VA        = 0x0750BC  # 'jr $ra' right after the packed word is assembled in $v0
HOOK_ORIG_JR   = 0x03E00008
HOOK_DELAY_VA  = 0x0750C0  # 'sw $v0,($a3)'  (accessor store; moved into the cave)
HOOK_ORIG_SW   = 0xACE20000

# Code-cave chain: inter-function zero-padding gaps in the executable segment
# (safe scratch — never executed, never read as data by stock code). The hook
# code lives entirely in CAVES[0]; the remap table fills CAVES[0]'s remaining
# space and spills into the following caves via a chained "continue" pointer,
# so table size isn't capped by any single gap. (elf vaddr, byte length)
CAVES = [
    (0x350B10, 0x351310 - 0x350B10),          # 2048 B (primary — holds the code). SHARED gap: the
                                              # tail 0x351310..0x3519E5 is reserved for the SLOT
                                              # overflow patch (psp_slot_overflow.CAVE_INIT) so both
                                              # EBOOT patches coexist. Keep this cap in sync.
    (0x36F91A, 0x344),                        #  836 B
    (0x374A6A, 0x1F4),                        #  500 B
    (0x36FCBD, 0x1A1),                        #  417 B
    # Extra zero-runs added to make up for the SLOT reservation (this file's own overflow guidance:
    # "Add another zero-run to the cave list"). All in the SAME validated-safe data-padding
    # neighbourhood (0x36F.. / 0x370.. / 0x378..) the caves above already draw from; verified free
    # & all-zero. Gives ~680 radio table entries. If a briefing screen shows garbage after this,
    # one of these runs is live -> drop it and pick another.
    (0x378FD4, 0x148),                        #  328 B
    (0x36F01C, 0x140),                        #  320 B
    (0x36F21C, 0x140),                        #  320 B
    (0x36F41C, 0x140),                        #  320 B
    (0x37031C, 0x140),                        #  320 B
    (0x37051C, 0x140),                        #  320 B
]
CAVE_VA = CAVES[0][0]

_TABLE_TERM = 0xFFFFFFFF     # real end of the whole chained table
_TABLE_CONT = 0xFFFFFFFE     # "value" holds the next cave's table base — keep walking

PAGE   = 0x1000
NEW_SC = 1                 # size_code for appended windows (32 KB buffer holds any record)
BUFSZ  = (NEW_SC * 4 + 4) * PAGE

# ---------------------------------------------------------------------------
# Phase 2 — menu/database briefings (module mgp_stage, sector-based read).
# rec 0-356 is the confirmed "menu block" (one 357-record language block); its
# read goes through a SEPARATE EBOOT function (elf 0x118C) that mgp_stage calls
# with (buf, sector, size_sectors) — sector = stock_off>>11 (2 KB granularity),
# size_sectors confirmed constant = 8 (16 KB) via live PPSSPP logging.
# A stock sector can hold MULTIPLE menu records (siblings in a UI tree, e.g. a
# category + its children) — they share the exact same read. Fix: remap the
# whole GROUP's sector to a window containing every sibling (translated ones
# spliced with grown bytes, others copied verbatim) — see build()'s menu
# section. Details + the collision test that found this: memory
# psp_eboot_briefing_re.
# ---------------------------------------------------------------------------
MENU_BLOCK_MAX_REC = 356     # confirmed menu-block upper bound (rec 0..356)
SECTOR_SIZE = 0x800          # 2 KB
MENU_READ_SIZE = 8 * SECTOR_SIZE   # 16 KB — confirmed via live PPSSPP log (a2=8 sectors, constant)
MENU_READ_SIZE_MAX = 64 * SECTOR_SIZE   # 128 KB safety cap for oversize groups (untested beyond this)

MENU_HOOK_VA        = 0x118C    # 'addiu sp,sp,-0x20' — function entry (a0=buf,a1=sector,a2=size)
MENU_HOOK_ORIG      = 0x27BDFFE0
MENU_HOOK_RETURN_VA = 0x1190    # first instruction after the displaced one

# Separate cave chain from the radio hook's CAVES (distinct zero-padding gaps).
MENU_CAVES = [
    (0x379590, 0x18E),  # 398 B (primary — holds the code)
    (0x36F718, 0x188),  #  392 B
    (0x379960, 0x17E),  #  382 B
    (0x378DDC, 0x160),  #  352 B
    (0x3797C0, 0x15F),  #  351 B
    (0x3791C4, 0x15A),  #  346 B
    (0x36FF0C, 0x152),  #  338 B
    (0x3793CC, 0x152),  #  338 B
]
MENU_CAVE_VA = MENU_CAVES[0][0]

_REG = {'zero': 0, 'at': 1, 'v0': 2, 'v1': 3, 'a0': 4, 'a1': 5, 'a2': 6, 'a3': 7,
        't0': 8, 't1': 9, 't2': 10, 't3': 11, 'ra': 31}


# ---------------------------------------------------------------------------
# Tiny label-aware MIPS assembler (little-endian, for the code cave)
# ---------------------------------------------------------------------------
class _Asm:
    def __init__(self, base):
        self.base = base
        self.ins = []       # ('w', word) | ('b', op, rs, rt, label)
        self.lbl = {}

    def label(self, name):
        self.lbl[name] = self.base + len(self.ins) * 4

    def word(self, w):
        self.ins.append(('w', w & 0xFFFFFFFF))

    def rtype(self, funct, rd, rs, rt, sa=0):
        self.word((_REG[rs] << 21) | (_REG[rt] << 16) | (_REG[rd] << 11) | (sa << 6) | funct)

    def itype(self, op, rt, rs, imm):
        self.word((op << 26) | (_REG[rs] << 21) | (_REG[rt] << 16) | (imm & 0xFFFF))

    def branch(self, op, rs, rt, label):
        self.ins.append(('b', op, rs, rt, label))

    def assemble(self):
        out = []
        for i, x in enumerate(self.ins):
            if x[0] == 'w':
                out.append(x[1])
            else:
                _, op, rs, rt, label = x
                off = ((self.lbl[label] - (self.base + i * 4 + 4)) >> 2) & 0xFFFF
                out.append((op << 26) | (_REG[rs] << 21) | (_REG[rt] << 16) | off)
        return out


def _build_cave(table_run_addr):
    """Assemble the remap cave (code only; lives entirely in CAVES[0]).  Registers
    on entry: $v0=packed word just read, $v1=source address, $a3=store target,
    $ra=return. Scratch: at,t0,t1,t2,t3,a0-a2 (all dead here in the stock accessor).
    The table may be split across multiple caves: an entry whose key equals
    _TABLE_CONT means "value is the next cave's table base — keep walking"."""
    a = _Asm(LOAD_BASE + CAVE_VA)
    hi = (table_run_addr >> 16) & 0xFFFF
    lo = table_run_addr & 0xFFFF
    # prefilter: size_code (high byte) must be 1..15
    a.rtype(2, 'at', 'zero', 'v0', 24)        # srl  at, v0, 24
    a.branch(4, 'at', 'zero', 'DONE')         # beq  at, zero, DONE
    a.itype(0x0B, 't2', 'at', 16)             # sltiu t2, at, 16   (delay)
    a.branch(4, 't2', 'zero', 'DONE')         # beq  t2, zero, DONE
    a.word(0)
    # neighbour guard: previous table entry looks packed?
    a.itype(0x23, 't2', 'v1', -4)             # lw   t2, -4(v1)
    a.rtype(2, 't2', 'zero', 't2', 24)        # srl  t2, t2, 24
    a.branch(4, 't2', 'zero', 'TRYNEXT')      # beq  t2, zero, TRYNEXT
    a.itype(0x0B, 't3', 't2', 16)             # sltiu t3, t2, 16   (delay)
    a.branch(5, 't3', 'zero', 'DOLOOKUP')     # bne  t3, zero, DOLOOKUP
    a.word(0)
    a.label('TRYNEXT')                        # else check the next entry
    a.itype(0x23, 't2', 'v1', 4)              # lw   t2, 4(v1)
    a.rtype(2, 't2', 'zero', 't2', 24)        # srl  t2, t2, 24
    a.branch(4, 't2', 'zero', 'DONE')         # beq  t2, zero, DONE   (lone value)
    a.itype(0x0B, 't3', 't2', 16)             # sltiu t3, t2, 16      (delay)
    a.branch(4, 't3', 'zero', 'DONE')         # beq  t3, zero, DONE
    a.word(0)
    a.label('DOLOOKUP')                        # t3 = v0 & 0xFFFFFF  (offset bits)
    a.rtype(0, 't3', 'zero', 'v0', 8)         # sll  t3, v0, 8
    a.rtype(2, 't3', 'zero', 't3', 8)         # srl  t3, t3, 8
    a.itype(0x0F, 'at', 'zero', hi)           # lui  at, hi
    a.itype(0x0D, 'at', 'at', lo)             # ori  at, at, lo
    a.itype(9, 't2', 'zero', -1)              # addiu t2, zero, -1    (TERM const)
    a.itype(9, 'a0', 'zero', -2)              # addiu a0, zero, -2    (CONT const)
    a.label('LOOP')
    a.itype(0x23, 't0', 'at', 0)              # lw   t0, 0(at)        (key)
    a.branch(4, 't0', 't2', 'DONE')           # beq  t0, t2, DONE     (real end)
    a.itype(0x23, 't1', 'at', 4)              # lw   t1, 4(at)        (value)  (delay)
    a.branch(4, 't0', 'a0', 'JUMPNEXT')       # beq  t0, a0, JUMPNEXT (chain to next cave)
    a.word(0)
    a.branch(5, 't3', 't0', 'NEXT')           # bne  t3, t0, NEXT
    a.word(0)
    a.rtype(0x25, 'v0', 'zero', 't1')         # or   v0, zero, t1     (substitute)
    a.branch(4, 'zero', 'zero', 'DONE')       # b    DONE
    a.word(0)
    a.label('JUMPNEXT')
    a.rtype(0x25, 'at', 'zero', 't1')         # or   at, zero, t1     (at = next table base)
    a.branch(4, 'zero', 'zero', 'LOOP')       # b    LOOP
    a.word(0)
    a.label('NEXT')
    a.itype(9, 'at', 'at', 8)                 # addiu at, at, 8
    a.branch(4, 'zero', 'zero', 'LOOP')       # b    LOOP
    a.word(0)
    a.label('DONE')
    a.word(HOOK_ORIG_JR)                       # jr   ra
    a.word(HOOK_ORIG_SW)                       # sw   v0, (a3)         (delay)
    return a.assemble()


def _build_menu_cave(table_run_addr):
    """Assemble the menu/sector-remap cave (lives at MENU_CAVES[0]). Hooked at
    function ENTRY (elf 0x118C), so $a0=buf, $a1=sector, $a2=size, $ra=caller's
    return are all LIVE parameters — must be preserved except the intentional
    $a1 substitution on match. Scratch: $at,$v0,$v1 (dead until overwritten by
    the function's own first instructions) and $t0,$a3 (both unused before the
    function re-initializes them — $a3 is zeroed by the original code right
    after we resume, so clobbering it here is safe)."""
    a = _Asm(LOAD_BASE + MENU_CAVE_VA)
    hi = (table_run_addr >> 16) & 0xFFFF
    lo = table_run_addr & 0xFFFF
    ret_hi = (LOAD_BASE + MENU_HOOK_RETURN_VA) >> 16 & 0xFFFF
    ret_lo = (LOAD_BASE + MENU_HOOK_RETURN_VA) & 0xFFFF

    a.word(MENU_HOOK_ORIG)                    # addiu sp, sp, -0x20   (displaced)
    a.itype(0x0F, 'at', 'zero', hi)           # lui  at, hi(table)
    a.itype(0x0D, 'at', 'at', lo)             # ori  at, at, lo(table)
    a.itype(9, 't0', 'zero', -1)              # addiu t0, zero, -1    (TERM const)
    a.itype(9, 'a3', 'zero', -2)              # addiu a3, zero, -2    (CONT const)
    a.label('LOOP')
    a.itype(0x23, 'v0', 'at', 0)              # lw   v0, 0(at)        (key = stock sector)
    a.branch(4, 'v0', 't0', 'DONE')           # beq  v0, t0, DONE     (real end)
    a.itype(0x23, 'v1', 'at', 4)              # lw   v1, 4(at)        (value)  (delay)
    a.branch(4, 'v0', 'a3', 'JUMPNEXT')       # beq  v0, a3, JUMPNEXT (chain to next cave)
    a.word(0)
    a.branch(5, 'a1', 'v0', 'NEXT')           # bne  a1, v0, NEXT
    a.word(0)
    a.rtype(0x25, 'a1', 'v1', 'zero')         # or   a1, v1, zero     (substitute sector)
    a.branch(4, 'zero', 'zero', 'DONE')       # b    DONE
    a.word(0)
    a.label('JUMPNEXT')
    a.rtype(0x25, 'at', 'v1', 'zero')         # or   at, v1, zero     (at = next table base)
    a.branch(4, 'zero', 'zero', 'LOOP')       # b    LOOP
    a.word(0)
    a.label('NEXT')
    a.itype(9, 'at', 'at', 8)                 # addiu at, at, 8
    a.branch(4, 'zero', 'zero', 'LOOP')       # b    LOOP
    a.word(0)
    a.label('DONE')
    a.itype(0x0F, 'at', 'zero', ret_hi)       # lui  at, hi(return)
    a.itype(0x0D, 'at', 'at', ret_lo)         # ori  at, at, lo(return)
    a.word(0x00200008)                         # jr   at
    a.word(0)                                  # nop  (delay)
    return a.assemble()


def _chain_table(caves, code_bytes, pairs, label):
    """Lay `pairs` (key,value u32 tuples) out across `caves`, 8 B/entry, 1 slot/cave
    reserved for a TERM/CONT sentinel. `code_bytes` occupies the start of caves[0].
    Returns (first_table_addr, {cave_index: table_bytes})."""
    caps = []
    for i, (va, sz) in enumerate(caves):
        avail = sz - (code_bytes if i == 0 else 0)
        caps.append(max(avail // 8 - 1, 0))
    total_capacity = sum(caps)
    if len(pairs) > total_capacity:
        raise ValueError(
            f"{label} remap table too large: {len(pairs)} records need "
            f"{len(pairs) * 8 + 8} B, only {total_capacity} entries "
            f"({total_capacity * 8} B) fit across the {len(caves)} configured code caves. "
            f"Add another zero-run to the cave list in psp_briefing_remap.py.")

    chunks = []  # (cave_index, [pairs...], is_last)
    idx = 0
    for ci in range(len(caves)):
        remaining = len(pairs) - idx
        if remaining <= 0:
            break
        take = min(caps[ci], remaining)
        idx += take
        chunks.append((ci, pairs[idx - take:idx], idx >= len(pairs)))

    def cave_base(ci):
        va, _ = caves[ci]
        return LOAD_BASE + va + (code_bytes if ci == 0 else 0)

    cave_bytes = {}
    for k, (ci, chunk_pairs, is_last) in enumerate(chunks):
        blob = bytearray()
        for key, val in chunk_pairs:
            blob += struct.pack('<II', key, val)
        if is_last:
            blob += struct.pack('<II', _TABLE_TERM, 0)
        else:
            next_ci = chunks[k + 1][0]
            blob += struct.pack('<II', _TABLE_CONT, cave_base(next_ci))
        cave_bytes[ci] = blob
    return cave_base(0), cave_bytes


def _patch_hook_and_caves(e, fo, hook_va, hook_words, caves, code, cave_bytes):
    """Verify + patch one hook site (`j cave` + nop-out any extra displaced words)
    and write the code + chained table bytes into `caves`. Returns bytes used."""
    for i, expect in enumerate(hook_words):
        got = struct.unpack_from('<I', e, fo(hook_va + i * 4))[0]
        if got != expect:
            raise ValueError(
                f"EBOOT hook site mismatch at 0x{hook_va + i * 4:X} (got 0x{got:08X}, "
                f"expected 0x{expect:08X}). Wrong/patched EBOOT? Always pass the STOCK decrypted EBOOT.")
    code_bytes = len(code) * 4
    for ci, (va, sz) in enumerate(caves):
        if ci not in cave_bytes:
            continue
        start = va
        span = (code_bytes if ci == 0 else 0) + len(cave_bytes[ci])
        if any(x != 0 for x in e[fo(start):fo(start) + span]):
            raise ValueError(f"code cave (elf 0x{va:X}) is not zero — wrong/patched EBOOT.")

    cave_run = LOAD_BASE + caves[0][0]
    struct.pack_into('<I', e, fo(hook_va), (2 << 26) | ((cave_run & 0x0FFFFFFF) >> 2))  # j cave
    for i in range(1, len(hook_words)):
        struct.pack_into('<I', e, fo(hook_va + i * 4), 0)                              # nop
    for i, w in enumerate(code):
        struct.pack_into('<I', e, fo(caves[0][0] + i * 4), w)
    total = code_bytes
    for ci, blob in cave_bytes.items():
        va, _ = caves[ci]
        off = va + (code_bytes if ci == 0 else 0)
        e[fo(off):fo(off) + len(blob)] = blob
        total += len(blob)
    return total


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
def build(stock_dat, csv, stock_eboot, out_dat, out_eboot, reshape=True, verbose=True):
    """Produce a modded BRIEFING.DAT + patched EBOOT. Idempotent (starts from stock)."""
    data = bytearray(Path(stock_dat).read_bytes())
    recs = b.parse_file(bytes(data))
    trans, attempted, succeeded = b._load_translations(csv, reshape)

    by_rec = {}
    for (ri, si), val in trans.items():
        by_rec.setdefault(ri, {})[si] = val

    # ---- group menu-block records by stock 2 KB sector: the engine reads a fixed
    # MENU_READ_SIZE-byte window starting at a record's own sector, so records
    # sharing a sector (a UI tree group, e.g. a category + its children) are all
    # served from the SAME physical read. Confirmed via live PPSSPP logging
    # (memory psp_eboot_briefing_re): the fix is a per-GROUP window — copy the
    # whole stock read verbatim, splice ONLY translated members' grown bytes at
    # their own preserved sub-offset — not a per-record window.
    by_sector = {}
    for r in recs:
        by_sector.setdefault(r.rec_off >> 11, []).append(r.rec_idx)

    # ---- radio (in-mission) windows: unchanged mechanism, all translated records ----
    pairs = []          # (stock_off>>4, new_packed)
    largest = 0
    for ri in sorted(by_rec):
        rec = recs[ri]
        grown = b._rebuild_record(rec, [by_rec[ri].get(i, b'') for i in range(len(rec.str_offsets))])
        while len(data) % 16:
            data.append(0)
        new_off = len(data)
        data += grown
        largest = max(largest, len(grown))
        pairs.append((rec.rec_off >> 4, (NEW_SC << 24) | (new_off >> 4)))

    # ---- menu (sector-group) windows: one window per stock sector that contains
    # at least one translated record, covering every sibling sharing that sector.
    # MENU_READ_SIZE is the minimum; groups needing more get a bigger window —
    # confirmed live (PPSSPP) that oversize solo records read correctly beyond
    # 16 KB, so the engine's real read scales with content, not a hard cap.
    stock_bytes = bytes(data[:len(data)])   # snapshot before any appends
    menu_groups = sorted({recs[ri].rec_off >> 11 for ri in by_rec if ri <= MENU_BLOCK_MAX_REC})
    menu_pairs = []      # (stock_sector, new_sector)
    menu_largest = 0
    menu_oversize_skipped = 0
    menu_records_covered = 0
    for sector in menu_groups:
        members = sorted(by_sector[sector], key=lambda ri: recs[ri].rec_off)
        window_start = sector * SECTOR_SIZE

        def splice(window_size):
            stock_window = stock_bytes[window_start:window_start + window_size]
            stock_window += b'\x00' * (window_size - len(stock_window))  # pad if near EOF
            out = bytearray()
            cursor = 0
            for i, ri in enumerate(members):
                rec = recs[ri]
                local_start = rec.rec_off - window_start
                local_end = ((recs[members[i + 1]].rec_off - window_start)
                             if i + 1 < len(members) else window_size)
                out += stock_window[cursor:local_start]
                if ri in by_rec:
                    out += b._rebuild_record(rec, [by_rec[ri].get(k, b'')
                                                    for k in range(len(rec.str_offsets))])
                else:
                    out += stock_window[local_start:local_end]
                cursor = local_end
            out += stock_window[cursor:window_size]
            return out

        out = splice(MENU_READ_SIZE)
        if len(out) > MENU_READ_SIZE:
            grown_size = ((len(out) + SECTOR_SIZE - 1) // SECTOR_SIZE) * SECTOR_SIZE
            if grown_size > MENU_READ_SIZE_MAX:
                menu_oversize_skipped += sum(1 for ri in members if ri in by_rec)
                continue     # even the generous cap isn't enough — leave as English
            out = splice(grown_size)

        while len(data) % SECTOR_SIZE:
            data.append(0)
        new_off = len(data)
        data += out
        menu_largest = max(menu_largest, len(out))
        menu_pairs.append((sector, new_off >> 11))
        menu_records_covered += sum(1 for ri in members if ri in by_rec)

    while len(data) % PAGE:
        data.append(0)
    data += b'\x00' * BUFSZ                      # end-pad: keep every window read in-bounds

    # ---- radio hook: assemble code + chain the table across CAVES (2-pass: table
    # position depends on code length) ----
    code = _build_cave(LOAD_BASE + CAVE_VA)
    table_base0, cave_bytes = _chain_table(CAVES, len(code) * 4, pairs, "radio")
    code = _build_cave(table_base0)

    # ---- menu hook: same pattern, its own cave chain ----
    menu_code = _build_menu_cave(LOAD_BASE + MENU_CAVE_VA)
    menu_table_base0, menu_cave_bytes = _chain_table(
        MENU_CAVES, len(menu_code) * 4, menu_pairs, "menu")
    menu_code = _build_menu_cave(menu_table_base0)

    # ---- patch the EBOOT (both hooks) ----
    e = bytearray(Path(stock_eboot).read_bytes())

    def fo(vaddr):
        return SEG0_FILE + vaddr

    radio_used = _patch_hook_and_caves(
        e, fo, HOOK_VA, [HOOK_ORIG_JR, HOOK_ORIG_SW], CAVES, code, cave_bytes)
    menu_used = _patch_hook_and_caves(
        e, fo, MENU_HOOK_VA, [MENU_HOOK_ORIG], MENU_CAVES, menu_code, menu_cave_bytes)

    Path(out_dat).write_bytes(bytes(data))
    Path(out_eboot).write_bytes(bytes(e))

    stats = {
        'records': len(pairs),
        'menu_records': menu_records_covered,
        'menu_groups': len(menu_pairs),
        'menu_skipped': menu_oversize_skipped,
        'dat_size': len(data),
        'dat_growth': len(data) - Path(stock_dat).stat().st_size,
        'largest_record': largest,
        'menu_largest_record': menu_largest,
        'cave_used': radio_used,
        'cave_budget': sum(sz for _, sz in CAVES),
        'menu_cave_used': menu_used,
        'menu_cave_budget': sum(sz for _, sz in MENU_CAVES),
        'reshape_attempted': attempted,
        'reshape_succeeded': succeeded,
    }
    if verbose:
        print(f"Radio (in-mission) records remapped: {stats['records']} "
              f"(largest grown {largest} B, window {BUFSZ} B). Cave "
              f"{stats['cave_used']}/{stats['cave_budget']} B.")
        print(f"Menu (database) records remapped: {stats['menu_records']} "
              f"across {stats['menu_groups']} sector-group window(s) "
              f"(largest window {menu_largest} B). Cave "
              f"{stats['menu_cave_used']}/{stats['menu_cave_budget']} B.")
        if menu_oversize_skipped:
            print(f"  Skipped {menu_oversize_skipped} menu record(s) — their sector-group's "
                  f"combined growth exceeds the fixed {MENU_READ_SIZE} B read size. Left as English.")
        print(f"BRIEFING.DAT -> {out_dat}  ({len(data):,} B, +{stats['dat_growth']:,}).")
        print(f"EBOOT        -> {out_eboot}")
        if reshape and attempted:
            print(f"Reshaped {succeeded}/{attempted} Arabic string(s) to Presentation Forms-B.")
        print("Deploy: swap USRDIR/BRIEFING.DAT + SYSDIR/EBOOT.BIN (UMDGen).")
    return stats


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main():
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    except Exception:
        pass
    args = sys.argv[1:]
    if len(args) >= 6 and args[0].lower() == 'build':
        build(args[1], args[2], args[3], args[4], args[5],
              reshape='--no-reshape' not in args)
    else:
        print("Usage:")
        print("  python psp_briefing_remap.py build STOCK_BRIEFING.DAT TRANSLATIONS.csv \\")
        print("        STOCK_EBOOT.BIN  OUT_BRIEFING.DAT  OUT_EBOOT.BIN  [--no-reshape]")
        sys.exit(1)


if __name__ == '__main__':
    main()
