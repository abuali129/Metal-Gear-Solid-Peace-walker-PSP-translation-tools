"""
psp_ypk_overflow.py — build-side of the "ypk overflow" fix (sovr-style, for full-length ypk text).

Why: MGS:PW addresses each ypk (GTT) multi-part subtitle as `ypk_base + stock_offset`, and gates
rendering on the GTT magic being at that address (resolver `0x089F23E0`, extractor `0x089F1F80` — both
via the choke-point `z_un_089f1e8c` @ `0x089F1E8C`). A translated ypk grows, later entities shift off
their stock offsets, and every part after the first goes dead. See SLOT_BLANK_TEXT_INVESTIGATION.md.

Fix (this module = the build side; the EBOOT hook is separate): keep the ypk STOCK-SIZED so every
part's stock offset still lands on a valid entity, but for parts whose Arabic doesn't fit stock, write
a tiny STUB entity there carrying `YPK!` + the id as 4 ASCII hex chars. Each real full-length part is
its own file `USRDIR/yo/<id:04x>.b` (deduped across pages). At runtime the EBOOT hook at the GTT
extractor read spots the marker, opens that file, reads it into a slot, and points the entity pointer
there — so both resolver and extractor render the full text. Parts that fit stock are kept inline.

NB: this build's `sceIoLseek` is broken, so companions are per-file (read from offset 0), NOT one
seekable blob. The EBOOT hook + memory/lifetime lessons are in SLOT_BLANK_TEXT_INVESTIGATION.md.
"""
import struct
from pathlib import Path
from typing import Dict, List, Tuple

import ypk_ohd
from psp_slot_remap import _Asm, fo, LOAD_BASE, _assert_word, _assert_zero, _write_words

# ── ypk / companion format constants ──────────────────────────────────────────
MAGIC_GTT = ypk_ohd.MAGIC_GTT                 # 0x00545447  "GTT\0"
STUB_MARKER = b"YPK!"                         # sits at stub text (entity + STUB_MARK_OFF)
STUB_MARK_OFF = 0x24                          # header(0x10) + one 0x14 line-table entry

# ── EBOOT hook constants (verified against the stock decrypted EBOOT + p85_radio.dump) ─────
# The GTT resolver/extractor compose the entity address as `*(s2+0x8C) [offset] + z_un_return
# [base]`, so z_un returns only the ypk BASE (constant) — the per-part identity is the composed
# address. We therefore hook the EXTRACTOR's entity read (where s0 = the real entity address),
# NOT z_un's return. The resolver only magic-checks the (valid) stub and dispatches; the text
# comes from the extractor, so remapping s0 here is the single fix and avoids the base/offset trap.
HOOK_SITE = 0x089F1FCC          # extractor read: `lbu v1,0(s0)` (s0 = entity address)
HOOK_ORIG = 0x92030000          # the displaced `lbu v1,0(s0)` (re-executed in the cave)
HOOK_RETURN = 0x089F1FD4        # resume after the hook's delay slot (0x089F1FD0 `addiu v0,0x47`)
CAVE_YPK  = 0x08B6C41C          # vaddr 0x36841C, 0x140 (320 B) natural gap in the no-man's-land BETWEEN
                                # psp_slot_remap's chunk region (0x367C1C-0x36801C) and briefing's
                                # radio/menu caves (0x36F..-0x379..). NB: 0x36FF0C/0x3793CC (my earlier
                                # picks) are briefing MENU_CAVES — reserved even when they read as zero,
                                # so they MUST NOT be used. Keep this in sync with psp_briefing_remap.CAVES
                                # / MENU_CAVES and psp_slot_remap.DATA_CHUNKS.
CAVE_SIZE = 0x140
# Second cave (init routine), one gap up from CAVE_YPK — also free (slot_remap DATA_CHUNKS end at
# 0x36801C; briefing MENU_CAVES are at 0x36F+). Keep both in sync with those.
CAVE_INIT_ADDR = 0x08B6C61C     # vaddr 0x36861C, 0x140 gap
# HLE syscall trampolines (shared globally; same list psp_slot_overflow.py uses)
SCE_IO_OPEN  = 0x08DAFB48
SCE_IO_READ  = 0x08DAFB28
SCE_IO_CLOSE = 0x08DAFB38
SCE_KERNEL_ALLOC   = 0x08B535D8
SCE_KERNEL_GETHEAD = 0x08B535E0
# sceIoLseek is BROKEN in this build (sovr's finding, re-confirmed live: it returns bad-fd with a
# 0xDEADBEEF whence). So NO seeking — each companion entity is its OWN file, read from offset 0. The
# stub copies the id's 4 ASCII hex chars (from the stub payload) into DIGIT_OFF of this template.
SLOT_SIZE = 0x2000              # per-entity read slot (one blob; biggest entity ~2 KB)
OVR_PATH = b"disc0:/PSP_GAME/USRDIR/yo/0000.b\x00"   # writable: 4 digits at DIGIT_OFF
DIGIT_OFF = OVR_PATH.index(b"0000")                  # offset of the 4-hex-digit field in OVR_PATH
OVR_BLOCKNAME = b"ypkovf\x00"
MARKER_WORD = struct.unpack("<I", STUB_MARKER)[0]   # 'YPK!' as LE u32


def _jal(addr):
    return (3 << 26) | ((addr & 0x0FFFFFFF) >> 2)


def _build_entity_block(entity, texts: List[str]) -> bytes:
    """Serialise ONE GTT entity from `texts` (one per line), tightly (no stock padding).
    Mirrors ypk_ohd.YpkFile.build's per-entity layout so the output is a valid standalone entity."""
    lc = len(entity.lines)
    text_start = max(entity.text_start, 0x10 + 0x14 * lc)
    block = bytearray(text_start)
    struct.pack_into("<I", block, 0, MAGIC_GTT)
    struct.pack_into("<I", block, 4, lc)
    struct.pack_into("<I", block, 8, text_start)
    off = 0
    for i, line in enumerate(entity.lines):
        raw_text = texts[i].replace("\r\n", "\n").replace("\r", "\n")
        raw = line.prefix + raw_text.replace("\n", "\\n").encode("utf-8") + b"\0" + line.suffix
        if off + len(raw) > 0xFFFF:
            raise ValueError("ypk entity text exceeded 16-bit offset range")
        fields = list(line.fields)
        for fi in range(3, line.start_field + 1):
            fields[fi] = off
        off += len(raw)
        for fi in line.end_fields:
            fields[fi] = off
        struct.pack_into("<10h", block, 0x10 + i * 0x14, *[ypk_ohd._to_i16(v) for v in fields])
        block.extend(raw)
    struct.pack_into("<I", block, 12, len(block))
    return bytes(block)


def _stub_block(stub_id: int, stock_total_length: int) -> bytes:
    """A stock-sized stub GTT entity carrying STUB_MARKER + stub_id at STUB_MARK_OFF.
    line_count=1 so text_start is exactly STUB_MARK_OFF (0x24); padded to the stock total_length."""
    lc = 1
    text_start = 0x10 + 0x14 * lc            # 0x24 == STUB_MARK_OFF
    block = bytearray(text_start)
    struct.pack_into("<I", block, 0, MAGIC_GTT)
    struct.pack_into("<I", block, 4, lc)
    struct.pack_into("<I", block, 8, text_start)
    payload = STUB_MARKER + b"%04x" % stub_id            # marker(4) + id as 4 ASCII hex chars @0x28
    # single line spanning the payload
    fields = [0] * 10
    for fi in range(3, 6):
        fields[fi] = 0
    for fi in (6, 7, 8, 9):
        fields[fi] = len(payload)
    struct.pack_into("<10h", block, 0x10, *[ypk_ohd._to_i16(v) for v in fields])
    block.extend(payload)
    struct.pack_into("<I", block, 12, len(block))
    if len(block) > stock_total_length:
        raise ValueError(f"stub {len(block)}B exceeds stock entity {stock_total_length}B")
    block.extend(b"\0" * (stock_total_length - len(block)))
    struct.pack_into("<I", block, 12, stock_total_length)   # report stock length (walk stays aligned)
    return bytes(block)


def build_ypk_overflow(orig, new_texts: List[str],
                       pool: Dict[bytes, int] = None,
                       companion: List[Tuple[int, bytes]] = None) -> bytes:
    """Return the STOCK-SIZED stub ypk. Entities whose translation fits stock stay inline (padded
    to stock); oversized entities become a marker+id stub at the same offset.

    `orig` is the STOCK ypk (a path or raw bytes, e.g. straight from the SLOT container).
    `pool` (content->id) + `companion` ([(id, entity)]) are shared across ALL ypk pages and MUTATED
    here so that byte-identical full entities (very common — the same ypk repeats across pages, and UI
    strings repeat) get **one shared id** → the companion file is deduped (~2.5x smaller here). If not
    given, a fresh pair is used (single-file use)."""
    y = (ypk_ohd.YpkFile("<mem>", bytes(orig)) if isinstance(orig, (bytes, bytearray))
         else ypk_ohd.YpkFile.read(orig))
    if len(new_texts) != len(y.texts):
        raise ValueError(f"ypk needs {len(y.texts)} texts, got {len(new_texts)}")
    if pool is None:
        pool = {}
    if companion is None:
        companion = []
    out = bytearray()
    cursor = 0
    aligned = lambda b: b + b"\0" * ((16 - len(b) % 16) % 16)
    for entity in y.entities:
        lc = len(entity.lines)
        ent_texts = new_texts[cursor:cursor + lc]
        cursor += lc
        full = _build_entity_block(entity, ent_texts)
        if len(full) <= entity.total_length:
            blk = bytearray(full)
            blk.extend(b"\0" * (entity.total_length - len(full)))
            struct.pack_into("<I", blk, 12, entity.total_length)
            out.extend(aligned(bytes(blk)))
        else:
            eid = pool.get(full)                 # dedup: identical full entity -> shared id
            if eid is None:
                eid = len(companion)             # contiguous 0..N-1 (hook does buf+id*12 direct lookup)
                pool[full] = eid
                companion.append((eid, full))
            out.extend(aligned(_stub_block(eid, entity.total_length)))
    return bytes(out)


def write_ypk_blobs(entries: List[Tuple[int, bytes]], out_dir: str) -> dict:
    """Write each companion entity as its OWN file `out_dir/yo/<id:04x>.b` (no index, no seeking —
    the id IS the filename, matching the stub's ASCII id + the EBOOT path template). Deploy the whole
    `yo/` folder into USRDIR. Returns {count, biggest, total}."""
    yo = Path(out_dir) / "yo"
    yo.mkdir(parents=True, exist_ok=True)
    biggest = total = 0
    for eid, blob in entries:
        if eid > 0xFFFF:
            raise ValueError(f"ypk companion id {eid} exceeds 0xFFFF (4-hex-digit filename limit)")
        if len(blob) > SLOT_SIZE:
            raise ValueError(f"ypk companion {eid} is {len(blob)}B > SLOT_SIZE {SLOT_SIZE}")
        (yo / ("%04x.b" % eid)).write_bytes(blob)
        biggest = max(biggest, len(blob)); total += len(blob)
    return {"count": len(entries), "biggest": biggest, "total": total}


# ── EBOOT hook (PER-FILE, NO SEEK): at the extractor read (0x089F1FCC), open this stub's companion
#    FILE (yo/<id>.b), read it into a slot, and point s0 at it. sceIoLseek is broken in this build, so
#    each entity is its own file read from offset 0 — no seeking, no index. Two caves (free 0x368xxx):
#      CAVE_YPK (per-stub): marker check FIRST (briefing/menu GTT exit with ZERO IO); else copy the
#        stub's 4 ASCII id chars into the path template, OPEN yo/<id>.b, READ into the slot, CLOSE, s0=slot.
#      CAVE_INIT (once, from sovr's early clear-hook): alloc the small slot High at a clean-partition
#        edge. NO file IO here (nothing to go stale). buf==0 -> stub reads its own marker (safe).
def _build_stub_cave(stub_rt, init_rt, buf_cell, slot_cell, filename_addr, digit_addr):
    a = _Asm(stub_rt)
    # s0 = entity address; v0 = 0x47 (displaced delay slot 0x089F1FD0 already ran).
    a.lw('t0', STUB_MARK_OFF, 's0')                     # marker check FIRST
    a.lui_ori_abs('t1', MARKER_WORD)
    a.branch(0x05, 't0', 't1', 'do_read')               # bne -> not our stub (briefing/menu): read as-is
    a.nop()
    a.addiu('sp', 'sp', -0x30)                           # frame: a0-a3@0..0xC, v0@0x14, ra@0x18, fd@0x20
    a.sw('a0', 0, 'sp'); a.sw('a1', 4, 'sp'); a.sw('a2', 8, 'sp'); a.sw('a3', 0xC, 'sp')
    a.sw('v0', 0x14, 'sp'); a.sw('ra', 0x18, 'sp')
    a.lui_ori_abs('t9', buf_cell); a.lw('t8', 0, 't9')  # slot ready? (0 = not alloc'd)
    a.branch(0x05, 't8', 'zero', 'have_init')           # bnez -> ready
    a.nop()
    a.word(_jal(init_rt)); a.nop()                       # jal CAVE_INIT (idempotent fallback alloc)
    a.lui_ori_abs('t9', buf_cell); a.lw('t8', 0, 't9')
    a.branch(0x04, 't8', 'zero', 'unframe')             # beqz -> alloc failed -> read stub (safe)
    a.nop()
    a.label('have_init')
    # copy the 4 ASCII id chars from the stub payload (s0+0x28) into the path template digit field
    a.lui_ori_abs('t6', digit_addr)
    a.itype(0x24, 't0', 's0', STUB_MARK_OFF + 4 + 0); a.itype(0x28, 't0', 't6', 0)   # lbu/sb digit 0
    a.itype(0x24, 't0', 's0', STUB_MARK_OFF + 4 + 1); a.itype(0x28, 't0', 't6', 1)
    a.itype(0x24, 't0', 's0', STUB_MARK_OFF + 4 + 2); a.itype(0x28, 't0', 't6', 2)
    a.itype(0x24, 't0', 's0', STUB_MARK_OFF + 4 + 3); a.itype(0x28, 't0', 't6', 3)
    a.lui_ori_abs('a0', filename_addr); a.li('a1', 1); a.li('a2', 0)   # sceIoOpen(yo/<id>.b, RDONLY, 0)
    a.word(_jal(SCE_IO_OPEN)); a.nop()
    a.sw('v0', 0x20, 'sp')                              # fd
    a.branch(0x01, 'v0', 'zero', 'unframe')             # bltz fd -> open failed -> read stub (safe)
    a.nop()
    a.lw('a0', 0x20, 'sp'); a.lui_ori_abs('t9', slot_cell); a.lw('a1', 0, 't9')
    a.lui_ori_abs('a2', SLOT_SIZE)                      # sceIoRead(fd, slot, SLOT_SIZE) — reads whole blob
    a.word(_jal(SCE_IO_READ)); a.nop()
    a.lw('a0', 0x20, 'sp'); a.word(_jal(SCE_IO_CLOSE)); a.nop()
    a.lui_ori_abs('t9', slot_cell); a.lw('s0', 0, 't9') # s0 = slot (the companion entity, now in RAM)
    a.label('unframe')
    a.lw('a0', 0, 'sp'); a.lw('a1', 4, 'sp'); a.lw('a2', 8, 'sp'); a.lw('a3', 0xC, 'sp')
    a.lw('v0', 0x14, 'sp'); a.lw('ra', 0x18, 'sp'); a.addiu('sp', 'sp', 0x30)
    a.label('do_read')
    a.word(HOOK_ORIG)                                   # displaced `lbu v1,0(s0)`
    a.j(HOOK_RETURN); a.nop()                           # resume at 0x089F1FD4 (v0 already = 0x47)
    return a.assemble()


def _build_init_cave(init_rt, buf_cell, slot_cell, blockname_addr, slot_size):
    a = _Asm(init_rt)
    a.addiu('sp', 'sp', -0x20); a.sw('ra', 0x1C, 'sp')
    a.lui_ori_abs('t0', buf_cell); a.lw('t0', 0, 't0')
    a.branch(0x05, 't0', 'zero', 'init_done')          # bnez -> already alloc'd (IDEMPOTENT: called every
    a.nop()                                            #   scene from sovr's clear-hook)
    # AllocPartitionMemory High, driven from sovr's CLEAR-HOOK (runs EARLY, clean menu partition), so
    # the slot lands at a top edge and persists there — the game's mid-mission ~1.44 MB module loads
    # then find contiguous room below (a LATE alloc would land mid-partition and fragment them -> loop).
    a.li('a0', 2); a.lui_ori_abs('a1', blockname_addr); a.li('a2', 1); a.lui_ori_abs('a3', slot_size)
    a.sw('zero', 0x10, 'sp')                           # 5th arg (addr) on stack = 0 (ignored for High)
    a.word(_jal(SCE_KERNEL_ALLOC)); a.nop()
    a.branch(0x01, 'v0', 'zero', 'init_done')          # bltz -> alloc failed, buf stays 0 (safe)
    a.nop()
    a.move('a0', 'v0'); a.word(_jal(SCE_KERNEL_GETHEAD)); a.nop()
    a.lui_ori_abs('t0', slot_cell); a.sw('v0', 0, 't0')                   # slot_cell = slot
    a.lui_ori_abs('t0', buf_cell); a.sw('v0', 0, 't0')                    # buf_cell = slot (ready, LAST)
    a.label('init_done')
    a.lw('ra', 0x1C, 'sp'); a.addiu('sp', 'sp', 0x20)
    a.word(0x03E00008); a.nop()                        # jr ra
    return a.assemble()


def build_ypk_hook(slot_size=SLOT_SIZE, stub_rt=CAVE_YPK, init_rt=CAVE_INIT_ADDR):
    """Assemble both caves + data. INIT gap: code + buf/slot cells + blockname. STUB gap: code + the
    (writable) path template. Returns (stub_words, init_words, (buf_cell,slot_cell), fn_addr, bn_addr,
    digit_addr, slot_size)."""
    init_n = len(_build_init_cave(init_rt, 0, 0, 0, slot_size))
    di = init_rt + init_n * 4
    buf_cell, slot_cell = di, di + 4
    bn_addr = di + 8
    if (bn_addr + len(OVR_BLOCKNAME)) - init_rt > CAVE_SIZE:
        raise ValueError("ypk INIT cave overflow")
    init_words = _build_init_cave(init_rt, buf_cell, slot_cell, bn_addr, slot_size)
    stub_n = len(_build_stub_cave(stub_rt, init_rt, buf_cell, slot_cell, 0, 0))
    fn_addr = stub_rt + stub_n * 4                      # writable path template right after STUB code
    digit_addr = fn_addr + DIGIT_OFF
    if (fn_addr + len(OVR_PATH)) - stub_rt > CAVE_SIZE:
        raise ValueError("ypk STUB cave overflow")
    stub_words = _build_stub_cave(stub_rt, init_rt, buf_cell, slot_cell, fn_addr, digit_addr)
    return stub_words, init_words, (buf_cell, slot_cell), fn_addr, bn_addr, digit_addr, slot_size


def patch_eboot(stock_eboot: str, out_eboot: str, slot_size: int = SLOT_SIZE) -> dict:
    """Install the per-file ypk-overflow hook (two caves) into a decrypted EBOOT — chains cleanly onto
    a briefing/slot-patched EBOOT (disjoint site + caves).

    NB: `fo()`/`_assert_*`/`_write_words` take ELF vaddrs (runtime - LOAD_BASE); the `_Asm` caves use
    runtime addresses — convert with `va()` only for the file writes."""
    va = lambda rt: rt - LOAD_BASE
    stub_words, init_words, cells, fn_addr, bn_addr, digit_addr, slot_size = build_ypk_hook(slot_size)
    buf_cell, slot_cell = cells
    e = bytearray(Path(stock_eboot).read_bytes())
    _assert_word(e, va(HOOK_SITE), HOOK_ORIG, "ypk hook site (lbu v1,0(s0))")
    _assert_zero(e, va(CAVE_YPK), CAVE_SIZE, "ypk stub cave")
    _assert_zero(e, va(CAVE_INIT_ADDR), CAVE_SIZE, "ypk init cave")
    _write_words(e, va(CAVE_YPK), stub_words)
    _write_words(e, va(CAVE_INIT_ADDR), init_words)
    _write_words(e, va(buf_cell), [0, 0])                      # buf / slot cells = 0
    e[fo(va(fn_addr)):fo(va(fn_addr)) + len(OVR_PATH)] = OVR_PATH        # writable path template
    e[fo(va(bn_addr)):fo(va(bn_addr)) + len(OVR_BLOCKNAME)] = OVR_BLOCKNAME
    _write_words(e, va(HOOK_SITE), [(2 << 26) | ((CAVE_YPK & 0x0FFFFFFF) >> 2)])   # j CAVE_YPK
    Path(out_eboot).write_bytes(bytes(e))
    return {"stub_cave": hex(CAVE_YPK), "init_cave": hex(CAVE_INIT_ADDR),
            "stub_used": len(stub_words) * 4 + len(OVR_PATH),
            "init_used": len(init_words) * 4 + 8 + len(OVR_BLOCKNAME),
            "slot_kb": slot_size // 1024, "out": out_eboot}
