#!/usr/bin/env python3
"""
psp_slot_remap.py — Fix the SLOT.DAT blank-text bug (global 256-slot table overflow)
=====================================================================================

Root cause (SLOT_BLANK_TEXT_INVESTIGATION.md): the PSP engine keeps a single GLOBAL,
fixed-size 256-slot linear-scan table (8 B/slot: 4 B key + 4 B value) at guest address
0x08CF2D60, shared by every UI text element in the whole game. An INSERT function
silently fails once all 256 slots are occupied; a later lookup for a tag that failed to
insert also fails, which zeroes that text's render slot — blanking it on screen.

## Design — chunk-chained caves, original table untouched

The original 256-slot table is left exactly where it is (no relocation — a first attempt
at relocating it into the BSS gap looked statically perfect but broke ALL in-game text,
most likely via a collision with some other unknown global in that memory region). Instead,
the three loops that walk the table (INSERT's two loops, DELETE's one loop) and the render
WALKER's iteration are taught to continue into extra, disjoint "chunk" buffers once the
original 256 slots are exhausted, reusing each loop's existing per-slot body unmodified.

### Hook technique

Every hook site is patched by replacing exactly one instruction with an unconditional
`j <cave>`. Two different cave patterns are used depending on what was originally there:

- **Plain jump sites** (INSERT/DELETE's `j <loop-entry>` at each loop's start): simply
  redirect to a small prologue that loads the chunk-table cursor into a scratch register
  and jumps back into the original, untouched loop body. Cheap, no semantics to replicate.

- **Conditional-exit sites** (INSERT/DELETE's `beq <counter>,<bound>,<exit>` bound checks;
  the WALKER's `slti v0,s0,0x100` bound check): these CANNOT simply have their branch
  offset retargeted to the cave — the cave is ~2.5 MB away from the hook site, far outside
  a MIPS conditional branch's +-128 KB range. So the whole instruction is replaced with an
  unconditional `j <cave>`, and the cave re-implements the original comparison itself
  (`bne`/`beq` against the same registers) before deciding whether to continue the existing
  loop, advance to the next chunk, or fall through to the ORIGINAL exhausted-table exit.
  Each hook site's existing delay-slot instruction (the word physically following it) is
  left completely untouched and keeps executing automatically as the delay slot of the new
  `j` — exactly reproducing its original effect (e.g. INSERT's `addiu v1,v1,8` pointer
  bump) with no need to replicate it in the cave.

### Register safety

INSERT and DELETE's loops call no subroutine internally, so any temporary register
(t2, t3, a2, a3, v1...) already confirmed unused elsewhere in those functions (verified by
full disassembly of the stock function bodies) is safe to repurpose as chunk-cursor state
for the whole duration of one call.

The render WALKER is different: its per-slot body calls another function
(`jal 0x088768A0`, tag -> entity resolution) every iteration, and — critically — static
disassembly of the WALKER's full body shows **all eight** callee-saved registers (s0-s7)
already hold live, meaningful state for the whole function (s0=loop index, s1=slot
address, s2=a0 param, s3=table-base high part, s4=running counter, s5=a3 "limit" param,
s6/s7=a1/a2 output-pointer params). None are free. So the WALKER's chunk-tracking state
(a cursor pointing at the current chunk-table entry) is kept in a small memory cell inside
the same cave that holds the chunk table itself, loaded into scratch registers only at the
exact two hook points (never needing to survive across the internal `jal`).

### The `s3` "+0x2D60" adjustment

The WALKER's per-slot body computes the table's base address by combining `s3` (loaded
once at function entry via `lui s3,0x0017`, then subject to the PSP PRX loader's load-time
HI16/LO16 relocation fixup) with a hardcoded `addiu v0,s3,+0x2D60` — confirmed against a
live RAM dump (`p25RAM.dump`/`p25_oversize_blank.dump`) showing the relocated runtime bytes
`3C1308CF` (`lui s3,0x08CF`) + `26622D60` (`addiu v0,s3,0x2D60`), which combine to exactly
0x08CF2D60 (the table). Since this body instruction is never touched, redirecting the
WALKER into a new chunk means finding an `s3` value that makes that SAME instruction land
on the new chunk instead: `s3 = chunk_base - 0x2D60`.

Usage
-----
  python psp_slot_remap.py build STOCK_EBOOT.BIN OUT_EBOOT.BIN

STOCK_EBOOT.BIN must be the decrypted mgp_main ELF (load base 0x08804000).
"""

import struct
import sys
from pathlib import Path

LOAD_BASE = 0x08804000
SEG0_FILE = 0xA0

ORIG_TABLE_RUNTIME = 0x08CF2D60   # original 256-slot table — untouched by this patch
ORIG_CAPACITY = 0x100

# ---------------------------------------------------------------------------
# Overflow chunks for this increment: 3 verified-zero code-cave gaps used purely
# as extra (key,value) slot storage. 320 bytes = 40 slots each. +120 slots total
# (256 -> 376), first low-risk test per the incremental build strategy.
# ---------------------------------------------------------------------------
DATA_CHUNKS = [
    (0x367C1C, 320),
    (0x367E1C, 320),
    (0x36801C, 320),
]

# Small dedicated code caves (all independently confirmed all-zero this session).
CAVE_INS1  = 0x367A44   # INSERT loop1: PROLOGUE1 + ADV1
CAVE_INS2  = 0x367B1C   # INSERT loop2: PROLOGUE2 + ADV2
CAVE_DEL   = 0x36F8BC   # DELETE:       PROLOGUE_DEL + ADV_DEL
CAVE_WLK   = 0x37010C   # WALKER:       PROLOGUE_WALKER + CAVE_CHECK
CAVE_TABLE = 0x3701A8   # shared chunk-descriptor table + WALKER state cell

# Chunk-descriptor table layout inside CAVE_TABLE (8 bytes/entry: base, capacity):
#   entry0 (offset 0):  virtual "original table" marker, capacity=256 (WALKER starts here)
#   entry1 (offset 8):  chunk0  (base, 40)                (INSERT/DELETE start here)
#   entry2 (offset 16): chunk1  (base, 40)
#   entry3 (offset 24): chunk2  (base, 40)
#   entry4 (offset 32): terminator (0, 0)
#   offset 40: WALKER state cell (4 bytes: cursor, i.e. pointer to the CURRENT entry)
TABLE_ENTRY0_OFF = 0
TABLE_ENTRY1_OFF = 8          # first real chunk entry — INSERT/DELETE cursor starts here
TABLE_TERM_OFF = 8 + 8 * len(DATA_CHUNKS)
TABLE_STATE_OFF = TABLE_TERM_OFF + 8
TABLE_TOTAL_SIZE = TABLE_STATE_OFF + 4

# ---------------------------------------------------------------------------
# Hook sites — ELF vaddr = runtime_address - LOAD_BASE (all confirmed via direct
# read of the stock decrypted EBOOT this session; see the disassembly excerpts
# in SLOT_BLANK_TEXT_INVESTIGATION.md for the full surrounding context).
# ---------------------------------------------------------------------------
def _va(runtime):
    return runtime - LOAD_BASE

# INSERT (function entry runtime 0x088F7E5C)
INS_L1_ENTRY_JUMP   = _va(0x088F7E6C)   # "j 0x088F7E7C"
INS_L1_ENTRY_TARGET = _va(0x088F7E7C)   # loop1 body entry: "lw v0,0(v1)"
INS_L1_BOUND        = _va(0x088F7E74)   # "beq a2,a3,0x088F7EA0"  (a2=counter,a3=bound=256)
INS_L2_START        = _va(0x088F7EA0)   # loop2 setup start (unchanged)
INS_L2_ENTRY_JUMP   = _va(0x088F7EA8)   # "j 0x088F7EB8"
INS_L2_ENTRY_TARGET = _va(0x088F7EB8)   # loop2 body entry: "lw v0,0(a3)"
INS_L2_BOUND        = _va(0x088F7EB0)   # "beq v1,a2,0x088F7E94"  (v1=counter,a2=bound=256)
INS_NOTFOUND        = _va(0x088F7E94)   # true "insert failed" exit (unchanged)

# DELETE (function entry runtime 0x088F7F60)
DEL_ENTRY_JUMP   = _va(0x088F7F6C)      # "j 0x088F7F7C"
DEL_ENTRY_TARGET = _va(0x088F7F7C)      # loop body entry: "lw v0,0(v1)"
DEL_BOUND        = _va(0x088F7F74)      # "beq a1,a2,0x088F7F98"  (a1=counter,a2=bound=256)
DEL_NOTFOUND     = _va(0x088F7F98)      # true "not found" exit (unchanged)

# WALKER (function entry runtime 0x088F7FA4)
WLK_S0_INIT       = _va(0x088F7FDC)     # "addu s0,zero,zero" (s0 = loop index = 0)
WLK_RESUME_AFTER  = _va(0x088F7FE4)     # instruction AFTER the displaced instruction's own
                                        # delay slot (0x088F7FE0) has already run
WLK_BODY_ENTRY    = _va(0x088F7FE8)     # per-slot body start: "sll v1,s0,3"
WLK_BOUND_SLTI    = _va(0x088F80B0)     # "slti v0,s0,0x100"
WLK_BOUND_DELAY   = _va(0x088F80B4)     # "bnel v0,zero,-5" -- MUST be neutralized (see below):
                                        # replacing WLK_BOUND_SLTI with an unconditional `j`
                                        # makes this physically-next instruction into that j's
                                        # delay slot. Left as the original bnel (a branch), this
                                        # is an illegal branch-in-delay-slot that broke PPSSPP's
                                        # JIT (confirmed live: "Branch in RSRTComp delay slot at
                                        # 088f80b0" error). Patched to nop.
WLK_CONTINUE_TGT  = _va(0x088F80A4)     # original "keep looping" back-edge site
WLK_EXHAUSTED_TGT = _va(0x088F80B8)     # original "table exhausted" fallthrough

_REG = {'zero': 0, 'at': 1, 'v0': 2, 'v1': 3, 'a0': 4, 'a1': 5, 'a2': 6, 'a3': 7,
        't0': 8, 't1': 9, 't2': 10, 't3': 11, 't4': 12, 't5': 13, 't6': 14, 't7': 15,
        's0': 16, 's1': 17, 's2': 18, 's3': 19, 's4': 20, 's5': 21, 's6': 22, 's7': 23,
        't8': 24, 't9': 25, 'gp': 28, 'sp': 29, 'fp': 30, 'ra': 31}


# ---------------------------------------------------------------------------
# Tiny label-aware MIPS assembler (little-endian)
# ---------------------------------------------------------------------------
class _Asm:
    def __init__(self, base):
        self.base = base
        self.ins = []   # list of ('w', word) or ('b', op, rs, rt, label_or_addr)
        self.lbl = {}

    def label(self, name):
        self.lbl[name] = self.base + len(self.ins) * 4

    def here(self):
        return self.base + len(self.ins) * 4

    def word(self, w):
        self.ins.append(('w', w & 0xFFFFFFFF))

    def itype(self, op, rt, rs, imm):
        self.word((op << 26) | (_REG[rs] << 21) | (_REG[rt] << 16) | (imm & 0xFFFF))

    def rtype(self, funct, rd, rs, rt, sa=0):
        self.word((_REG[rs] << 21) | (_REG[rt] << 16) | (_REG[rd] << 11) | (sa << 6) | funct)

    def jtype(self, target_addr):
        self.word((2 << 26) | ((target_addr & 0x0FFFFFFF) >> 2))

    def branch(self, op, rs, rt, label):
        self.ins.append(('b', op, rs, rt, label))

    def j(self, target_addr):
        self.jtype(target_addr)

    def li(self, rt, imm):
        self.itype(0x09, rt, 'zero', imm)

    def move(self, rd, rs):
        self.rtype(0x21, rd, rs, 'zero')

    def nop(self):
        self.word(0)

    def lw(self, rt, offset, rs):
        self.itype(0x23, rt, rs, offset)

    def sw(self, rt, offset, rs):
        self.itype(0x2B, rt, rs, offset)

    def addiu(self, rt, rs, imm):
        self.itype(0x09, rt, rs, imm)

    def lui_ori_abs(self, reg, value):
        """Load an absolute 32-bit value via lui+ori — safe for our own cave data,
        which is never subject to the PRX loader's relocation fixups."""
        hi = (value >> 16) & 0xFFFF
        lo = value & 0xFFFF
        self.itype(0x0F, reg, 'zero', hi)
        self.itype(0x0D, reg, reg, lo)

    def assemble(self):
        out = []
        for i, x in enumerate(self.ins):
            if x[0] == 'w':
                out.append(x[1])
            else:
                _, op, rs, rt, label = x
                target = self.lbl[label] if isinstance(label, str) else label
                pc = self.base + i * 4
                off = ((target - (pc + 4)) >> 2) & 0xFFFF
                out.append((op << 26) | (_REG[rs] << 21) | (_REG[rt] << 16) | off)
        return out


def fo(vaddr):
    return SEG0_FILE + vaddr


def _write_words(e, vaddr, words):
    off = fo(vaddr)
    for i, w in enumerate(words):
        struct.pack_into('<I', e, off + i * 4, w)


def _assert_zero(e, vaddr, length, label):
    off = fo(vaddr)
    if any(b != 0 for b in e[off:off + length]):
        raise ValueError(f"cave '{label}' (elf 0x{vaddr:X}, {length} B) is not all-zero — "
                          f"wrong/already-patched EBOOT?")


def _assert_word(e, vaddr, expected, label):
    off = fo(vaddr)
    got = struct.unpack_from('<I', e, off)[0]
    if got != expected:
        raise ValueError(f"{label} at elf vaddr 0x{vaddr:X} (fo 0x{off:X}): "
                          f"expected 0x{expected:08X}, got 0x{got:08X}. "
                          f"Wrong/already-patched EBOOT? Always pass the STOCK decrypted EBOOT.")


def _patch_word(e, vaddr, new_word):
    struct.pack_into('<I', e, fo(vaddr), new_word & 0xFFFFFFFF)


def _jword(target_runtime):
    return (2 << 26) | ((target_runtime & 0x0FFFFFFF) >> 2)


def _jword_reloc(target_runtime):
    """For hook sites that REPLACE an original `j`/`jal` instruction: the PSP PRX loader's
    relocation table has an entry keyed to that file position (since the stock instruction
    there was itself an absolute jump needing fixup at load time), and it reapplies `+LOAD_
    BASE` to whatever 26-bit target field occupies that word now, regardless of content —
    confirmed empirically (a first build crashed with "Bad Execution Address", jump target
    truncated exactly as this double-relocation predicts). So here we must encode the target
    as an ELF vaddr (pre-relocation placeholder), matching what the stock compiler itself
    would have emitted, and let the loader add LOAD_BASE for us — do NOT use this for jumps
    written entirely within our own cave code (those sit at file positions that were always
    zero, have no relocation entry, and must use the plain absolute runtime target instead)."""
    return _jword(target_runtime - LOAD_BASE)


# ---------------------------------------------------------------------------
# Cave code builders
# ---------------------------------------------------------------------------
def _build_chunk_table_and_state(base_runtime):
    """entry0(virtual,256), entry1..3(chunk,40), entry4(term,0,0), state(cursor=base)."""
    a = _Asm(base_runtime)
    a.word(0xFFFFFFFF)
    a.word(ORIG_CAPACITY)
    for (vaddr, size) in DATA_CHUNKS:
        a.word(LOAD_BASE + vaddr)
        a.word(size // 8)
    a.word(0)
    a.word(0)
    a.word(base_runtime)   # initial state cursor value (also (re)written by PROLOGUE_WALKER)
    words = a.assemble()
    assert len(words) * 4 == TABLE_TOTAL_SIZE
    return words


def _build_ins_cave1(cave_runtime, table_base_runtime):
    a = _Asm(cave_runtime)
    a.label('PROLOGUE1')
    a.lui_ori_abs('t2', table_base_runtime + TABLE_ENTRY1_OFF)
    a.j(LOAD_BASE + INS_L1_ENTRY_TARGET)
    a.nop()
    a.label('ADV1')
    a.branch(0x05, 'a2', 'a3', 'DONE_CHECK1')          # bne a2,a3,DONE_CHECK1
    a.lw('t3', 0, 't2')                                 # delay slot (dual-purpose)
    a.branch(0x04, 't3', 'zero', 'GIVE_UP1')           # beq t3,zero,GIVE_UP1
    a.lw('a3', 4, 't2')                                 # delay slot (dual-purpose)
    a.move('v1', 't3')
    a.li('a2', 0)
    a.addiu('t2', 't2', 8)
    a.label('DONE_CHECK1')
    a.j(LOAD_BASE + INS_L1_ENTRY_TARGET)
    a.nop()
    a.label('GIVE_UP1')
    a.j(LOAD_BASE + INS_L2_START)
    a.nop()
    return a.assemble(), a.lbl


def _build_ins_cave2(cave_runtime, table_base_runtime):
    a = _Asm(cave_runtime)
    a.label('PROLOGUE2')
    a.lui_ori_abs('t2', table_base_runtime + TABLE_ENTRY1_OFF)
    a.j(LOAD_BASE + INS_L2_ENTRY_TARGET)
    a.nop()
    a.label('ADV2')
    a.branch(0x05, 'v1', 'a2', 'DONE_CHECK2')          # bne v1,a2,DONE_CHECK2
    a.lw('t3', 0, 't2')
    a.branch(0x04, 't3', 'zero', 'GIVE_UP2')           # beq t3,zero,GIVE_UP2
    a.lw('a2', 4, 't2')
    a.move('a3', 't3')
    a.li('v1', 0)
    a.addiu('t2', 't2', 8)
    a.label('DONE_CHECK2')
    a.j(LOAD_BASE + INS_L2_ENTRY_TARGET)
    a.nop()
    a.label('GIVE_UP2')
    a.j(LOAD_BASE + INS_NOTFOUND)
    a.nop()
    return a.assemble(), a.lbl


def _build_del_cave(cave_runtime, table_base_runtime):
    a = _Asm(cave_runtime)
    a.label('PROLOGUE_DEL')
    a.lui_ori_abs('t2', table_base_runtime + TABLE_ENTRY1_OFF)
    a.j(LOAD_BASE + DEL_ENTRY_TARGET)
    a.nop()
    a.label('ADV_DEL')
    a.branch(0x05, 'a1', 'a2', 'DONE_CHECK_DEL')       # bne a1,a2,DONE_CHECK_DEL
    a.lw('t3', 0, 't2')
    a.branch(0x04, 't3', 'zero', 'GIVE_UP_DEL')        # beq t3,zero,GIVE_UP_DEL
    a.lw('a2', 4, 't2')
    a.move('v1', 't3')
    a.li('a1', 0)
    a.addiu('t2', 't2', 8)
    a.label('DONE_CHECK_DEL')
    a.j(LOAD_BASE + DEL_ENTRY_TARGET)
    a.nop()
    a.label('GIVE_UP_DEL')
    a.j(LOAD_BASE + DEL_NOTFOUND)
    a.nop()
    return a.assemble(), a.lbl


def _build_walker_cave(cave_runtime, table_base_runtime):
    state_addr = table_base_runtime + TABLE_STATE_OFF
    a = _Asm(cave_runtime)
    a.label('PROLOGUE_WALKER')
    a.move('s0', 'zero')                                 # replicate displaced instruction
    a.lui_ori_abs('t8', state_addr)                       # t8 = &state.cursor
    a.lui_ori_abs('t9', table_base_runtime)                # t9 = &entry0 (table base)
    a.sw('t9', 0, 't8')                                     # state.cursor = &entry0
    a.j(LOAD_BASE + WLK_RESUME_AFTER)
    a.nop()
    a.label('CAVE_CHECK')
    a.lui_ori_abs('t8', state_addr)                       # t8 = &state.cursor
    a.lw('t9', 0, 't8')                                    # t9 = cursor (-> current entry)
    a.lw('t7', 4, 't9')                                     # t7 = current entry's capacity
    a.rtype(0x2A, 'v0', 's0', 't7')                          # slt v0,s0,t7
    a.branch(0x05, 'v0', 'zero', 'CONTINUE_LOOP')           # bne v0,zero,CONTINUE_LOOP
    a.nop()
    a.addiu('t9', 't9', 8)                                    # advance cursor to next entry
    a.lw('t6', 0, 't9')                                        # t6 = next entry's base (0=term)
    a.branch(0x04, 't6', 'zero', 'EXHAUSTED_ALL')              # beq t6,zero,EXHAUSTED_ALL
    a.sw('t9', 0, 't8')                                         # delay slot: persist advanced cursor
    a.addiu('s3', 't6', -0x2D60)                                  # repoint table-base reg at new chunk
    a.li('s0', 0)
    a.j(LOAD_BASE + WLK_BODY_ENTRY)
    a.nop()
    a.label('CONTINUE_LOOP')
    a.j(LOAD_BASE + WLK_CONTINUE_TGT)
    a.nop()
    a.label('EXHAUSTED_ALL')
    a.j(LOAD_BASE + WLK_EXHAUSTED_TGT)
    a.nop()
    return a.assemble(), a.lbl


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
def build(stock_eboot, out_eboot, verbose=True):
    e = bytearray(Path(stock_eboot).read_bytes())

    # ---- verify every hook site's stock instruction before touching anything ----
    _assert_word(e, INS_L1_ENTRY_JUMP, 0x0803CF9F, "INSERT loop1 entry jump")
    _assert_word(e, INS_L1_BOUND,      0x10C7000A, "INSERT loop1 bound check")
    _assert_word(e, INS_L2_ENTRY_JUMP, 0x0803CFAE, "INSERT loop2 entry jump")
    _assert_word(e, INS_L2_BOUND,      0x1066FFF8, "INSERT loop2 bound check")
    _assert_word(e, DEL_ENTRY_JUMP,    0x0803CFDF, "DELETE entry jump")
    _assert_word(e, DEL_BOUND,         0x10A60008, "DELETE bound check")
    _assert_word(e, WLK_S0_INIT,       0x00008021, "WALKER s0 init")
    _assert_word(e, WLK_BOUND_SLTI,    0x2A020100, "WALKER bound (slti)")
    _assert_word(e, WLK_BOUND_DELAY,   0x1440FFFB, "WALKER bound delay slot (bnel)")

    # ---- verify all target caves are genuinely unused (all-zero) ----
    _assert_zero(e, CAVE_INS1, 64, "CAVE_INS1")
    _assert_zero(e, CAVE_INS2, 64, "CAVE_INS2")
    _assert_zero(e, CAVE_DEL, 68, "CAVE_DEL")
    _assert_zero(e, CAVE_WLK, 108, "CAVE_WLK")
    _assert_zero(e, CAVE_TABLE, max(72, TABLE_TOTAL_SIZE), "CAVE_TABLE")
    for (vaddr, size) in DATA_CHUNKS:
        _assert_zero(e, vaddr, size, f"DATA_CHUNK@0x{vaddr:X}")

    table_runtime = LOAD_BASE + CAVE_TABLE

    # ---- assemble the shared chunk table + walker state cell, and every cave ----
    table_words = _build_chunk_table_and_state(table_runtime)
    ins1_words, ins1_lbl = _build_ins_cave1(LOAD_BASE + CAVE_INS1, table_runtime)
    ins2_words, ins2_lbl = _build_ins_cave2(LOAD_BASE + CAVE_INS2, table_runtime)
    del_words, del_lbl = _build_del_cave(LOAD_BASE + CAVE_DEL, table_runtime)
    wlk_words, wlk_lbl = _build_walker_cave(LOAD_BASE + CAVE_WLK, table_runtime)

    for words, cave, size_limit, name in [
        (ins1_words, CAVE_INS1, 64, "CAVE_INS1"),
        (ins2_words, CAVE_INS2, 64, "CAVE_INS2"),
        (del_words, CAVE_DEL, 68, "CAVE_DEL"),
        (wlk_words, CAVE_WLK, 108, "CAVE_WLK"),
    ]:
        nbytes = len(words) * 4
        if nbytes > size_limit:
            raise ValueError(f"{name} needs {nbytes} bytes but only {size_limit} available")

    _write_words(e, CAVE_TABLE, table_words)
    _write_words(e, CAVE_INS1, ins1_words)
    _write_words(e, CAVE_INS2, ins2_words)
    _write_words(e, CAVE_DEL, del_words)
    _write_words(e, CAVE_WLK, wlk_words)

    # ---- redirect hook sites ----
    # INS_L1_ENTRY_JUMP / INS_L2_ENTRY_JUMP / DEL_ENTRY_JUMP replace an original `j`
    # instruction (subject to load-time relocation at that file position) -> must use
    # _jword_reloc. The bound-check sites replace a `beq`/`addu`/`slti` (never relocated,
    # no table entry exists there) -> must use plain _jword with the absolute runtime target.
    _patch_word(e, INS_L1_ENTRY_JUMP, _jword_reloc(ins1_lbl['PROLOGUE1']))
    _patch_word(e, INS_L1_BOUND, _jword(ins1_lbl['ADV1']))
    _patch_word(e, INS_L2_ENTRY_JUMP, _jword_reloc(ins2_lbl['PROLOGUE2']))
    _patch_word(e, INS_L2_BOUND, _jword(ins2_lbl['ADV2']))
    _patch_word(e, DEL_ENTRY_JUMP, _jword_reloc(del_lbl['PROLOGUE_DEL']))
    _patch_word(e, DEL_BOUND, _jword(del_lbl['ADV_DEL']))
    _patch_word(e, WLK_S0_INIT, _jword(wlk_lbl['PROLOGUE_WALKER']))
    _patch_word(e, WLK_BOUND_SLTI, _jword(wlk_lbl['CAVE_CHECK']))
    _patch_word(e, WLK_BOUND_DELAY, 0x00000000)   # neutralize the illegal branch-in-delay-slot

    Path(out_eboot).write_bytes(bytes(e))

    total_slots = ORIG_CAPACITY + sum(size // 8 for (_, size) in DATA_CHUNKS)
    stats = {
        'orig_capacity': ORIG_CAPACITY,
        'extra_slots': sum(size // 8 for (_, size) in DATA_CHUNKS),
        'total_capacity': total_slots,
        'chunks': len(DATA_CHUNKS),
    }
    if verbose:
        print(f"SLOT global text-cache table: {ORIG_CAPACITY} -> {total_slots} slots "
              f"(+{stats['extra_slots']} via {stats['chunks']} chained overflow chunk(s), "
              f"original table left in place — no relocation).")
        print(f"EBOOT -> {out_eboot}")
    return stats


def main():
    args = sys.argv[1:]
    if len(args) >= 3 and args[0].lower() == 'build':
        build(args[1], args[2])
    else:
        print("Usage:")
        print("  python psp_slot_remap.py build STOCK_EBOOT.BIN OUT_EBOOT.BIN")
        sys.exit(1)


if __name__ == '__main__':
    main()
