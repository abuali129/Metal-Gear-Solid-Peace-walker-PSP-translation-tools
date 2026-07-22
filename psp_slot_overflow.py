#!/usr/bin/env python3
"""
psp_slot_overflow.py — Direct entity injection for oversized SLOT.DAT translations
====================================================================================

Background (see SLOT_BLANK_TEXT_INVESTIGATION.md): PSP MGS:PW's SLOT.DAT loader requires
a page's DECOMPRESSED container to match its original stock byte size exactly — even a
16-byte increase blanks the whole page, regardless of available compressed-block budget.
Growing Arabic translations past a page's stock size is therefore impossible through
SLOT.DAT itself, and the exact EBOOT-side gate enforcing this proved extremely difficult
to isolate live (every candidate led into large, generic, shared UI/state-machine code).

This tool sidesteps the gate entirely, mirroring how the (PS3) BRIEFING system already
solves an analogous problem via "append+remap": instead of growing SLOT.DAT's own
container, the full-length Arabic translation for each oversized file is packaged into a
separate data file (slot_ovr.dat) and the EBOOT is patched to load it and inject its
entries directly into the shared 256-slot (+overflow chunks, see psp_slot_remap.py) text
cache table — completely bypassing SLOT.DAT's loading pipeline for those entries.

## Entity format

Empirically reverse-engineered from a live RAM dump this session (not guessed): the
cache table's "value" for a given tag is simply a pointer to the tag's **loaded .olang
file, sitting in memory in exactly the format olang.py already reads/writes** —
confirmed via magic bytes ("RBX\\0") and header fields (header_off/ref_off/body_off)
matching exactly, and a specific entity key (0x00132A46) matching a value independently
observed live as a WALKER search key in an earlier session. A synthetic "entity" for
injection is just the ordinary output of olang.write() — no new struct format needed.

## slot_ovr.dat layout (built by this tool, read by the EBOOT patch)

    0x00  uint32       count
    0x04  count *      { uint32 tag, uint32 offset }   -- offset relative to file start
    ...   count *      olang.write()-format blobs, back to back (4-byte aligned)

## EBOOT patch — hook point (revised)

**First attempt hooked the module's own entry point (e_entry) and crashed at launch.**
Root cause: that point runs before the game has done any of its own boot
initialization, and PSP file I/O / memory allocation almost certainly depend on kernel
services (filesystem mount, memory manager setup) that aren't ready yet — calling
sceIoOpen/sceKernelAllocPartitionMemory that early is unsafe regardless of the
instruction sequence being otherwise correct.

Fixed by hooking somewhere already PROVEN to do file I/O safely: the object-construct
function's own binary-search call (`jal 0x08807584` at runtime `0x08804F04`, inside
`0x08804EB8`, which the "table overflow" investigation this session already confirmed
fires repeatedly — once per SLOT.DAT page load, for pages that DO successfully use I/O).
A one-time flag (in cave memory) ensures the file-load-and-insert routine itself runs
exactly once, on the first call, while every call (including the first) replays the
displaced `jal` (there is no way around this — the original call's result, `v0`, is
needed immediately after by `addu s3,v0,zero`) before resuming normal execution.

**Relocation note**: this hook site replaces an *original* `jal` instruction. As
established earlier this session (see psp_slot_remap.py's `_jword_reloc`), the PSP PRX
loader has a relocation-table entry keyed to that exact file position and will reapply
`+LOAD_BASE` to whatever 26-bit target field sits there now, regardless of content — so
the redirect at the hook site must be encoded with `_jword_reloc`, not a plain absolute
target. The jumps *inside* the cave (to the replayed binary-search call, and back to the
resume point) are new instructions at a previously-all-zero file position with no
relocation entry, so those use the plain absolute encoding as usual.

If slot_ovr.dat is missing, sceIoOpen returns negative and the routine is a no-op after
that point — safe failure mode either way, and the displaced call is still replayed so
the SLOT.DAT page this call was already loading is unaffected.

All syscall addresses below were read directly from PPSSPP's own Funcs list (not
reverse-engineered) — HLE stub trampolines are global, callable regardless of which
module's import table they were found in.

Usage
-----
  python psp_slot_overflow.py build-dat OUT_slot_ovr.dat TAG1=FILE1.olang [TAG2=FILE2.olang ...]
  python psp_slot_overflow.py patch-eboot STOCK_EBOOT.BIN OUT_EBOOT.BIN
"""

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import olang  # noqa: E402
from psp_slot_remap import _Asm, fo, LOAD_BASE, _jword, _jword_reloc  # noqa: E402

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
# Hook site: the object-construct function's own binary-search call. Confirmed live
# this session to fire repeatedly (once per SLOT.DAT page load).
HOOK_SITE_RUNTIME = 0x08804F04           # "jal 0x08807584" (binary search)
HOOK_DELAY_SLOT_RUNTIME = 0x08804F08     # nop -- auto-executes, nothing to replay
RESUME_AFTER_RUNTIME = 0x08804F0C        # "addu s3,v0,zero" -- needs the replayed call's v0
BINARY_SEARCH_FUNCTION = 0x08807584

SCE_IO_OPEN = 0x08DAFB48
SCE_IO_READ = 0x08DAFB28
SCE_IO_CLOSE = 0x08DAFB38
SCE_IO_LSEEK = 0x08DAFB50              # sceIoLseek (64-bit; o32: a0=fd, a2/a3=offset, [sp+0x10]=whence)
SCE_KERNEL_ALLOC_PARTITION_MEMORY = 0x08B535D8
SCE_KERNEL_GET_BLOCK_HEAD_ADDR = 0x08B535E0
SCE_KERNEL_FREE_PARTITION_MEMORY = 0x08B535E8   # NID 0xB6D61D02, adjacent stub to alloc/gethead

STUB_MAGIC = 0x5A                       # top byte of a partial-native stub's olang unk2 field (off 8).
                                        # Real olangs always have unk2 == 0 (verified across 1196
                                        # files), so we stamp cached-entity stubs with unk2 =
                                        # (0x5A << 24) | id. The override reads that id from the
                                        # CURRENT PAGE's stub (v0+8) -> the same reused tag on
                                        # different pages maps to each page's own cache blob (id),
                                        # fixing cross-page name collisions (95b1ae on p20/25/30/50...).

SCENE_FLAG = 0x08BE7FD4                 # in-game flag: 0 = menu, 2 = in a mission/cutscene (set EARLY,
                                        # during the load). The obvious 0x08BE752C is useless here (it
                                        # reads 1 for BOTH menus and cutscenes, and only becomes 2 AFTER
                                        # a mission finishes loading). 0x08BE7FD4 reads 0 in every menu
                                        # dump and 2 in mission-load, cutscene, AND settled-mission dumps
                                        # -> hook1 frees the cache the moment we enter a mission/cutscene
                                        # (before the game's thread-stack alloc) and re-allocs on return.

INSERT_FUNCTION = 0x088F7E5C            # psp_slot_remap.py's own INSERT function

# The one large zero-padding gap in the code segment is 0x350B10..0x3519E5 (3797 B). The BRIEFING
# EBOOT patch (psp_briefing_remap.py) also needs it, so we PARTITION it: briefing keeps the START
# (0x350B10, its hook jump-targets unchanged), SLOT takes the TAIL. Both patches can then be applied
# to the same decrypted EBOOT without clobbering each other. psp_briefing_remap.CAVES[0] is capped
# to end at CAVE_INIT (kept in sync there).
CAVE_INIT = 0x351310                    # vaddr (4-byte aligned!); tail of the 0x350B10 gap
CAVE_INIT_SIZE = 0x6D0                  # 1744 B (gap end 0x3519E5); briefing owns 0x350B10..0x351310

CACHE_SIZE = 0x40000                    # 256 KB — PERMANENT, NON-FREED (see hook1). Freeing is unsafe
                                        # (game caches our pointers across scenes). 256 KB coexists
                                        # with mission/cutscene thread stacks. [prev 0xC0000 free-for-
                                        # context abandoned: freeing stranded the game's cached pointers
                                        # -> blank menus after cutscenes + unreliable free timing.]
                                        # The partial-native build only needs the cache in MENUS (all
                                        # cutscene/mission subtitles are native in SLOT.DAT now). Total
                                        # menu overflow content is ~685 KB, so 768 KB holds it ALL ->
                                        # no overflow -> no blank, and no ring/reset needed -> no lag or
                                        # stale-pointer glitch. 768 KB would normally starve a mission /
                                        # cutscene thread stack (256 KB), so hook1 FREES this arena when
                                        # the scene flag leaves "menu" (subtitles are native, nothing is
                                        # lost) and RE-ALLOCS on menu return. A permanent bump arena
                                        # (never moved) is required: the game caches our pointer in its
                                        # own tree, so a moved/recycled blob would render garbage.
MAX_BLOB = 0x26000                     # 152 KB read/reserve ceiling per blob (biggest real blob
                                        # ~149 KB). Tightened from 163 KB to buy back threshold. The
                                        # cache reset guarantees this much free space before each
                                        # read, so a read never overflows the cache.
MAX_READ_SIZE = 0x100000               # 1 MB — legacy (v1 whole-file load); unused

# Per-string file layout (sceIoLseek is broken in this build — see notes — so we CANNOT seek into
# one big file; instead each string is its own file, always read from offset 0 with open/read/close):
#   disc0:/PSP_GAME/USRDIR/sovr.idx           uint32 count + count*uint32 tag   (which tags are ours)
#   disc0:/PSP_GAME/USRDIR/sovr/<hhhhhh>.olang  one olang.write() blob per tag (hhhhhh = tag&0xFFFFFF)
INDEX_FILENAME = b"disc0:/PSP_GAME/USRDIR/sovr.idx\x00"
# Template patched at runtime with the 6-hex low-24 of the tag at TEMPLATE_HEX_OFF:
BLOB_TEMPLATE = b"disc0:/PSP_GAME/USRDIR/sovr/______.olang\x00"
TEMPLATE_HEX_OFF = BLOB_TEMPLATE.index(b"______")   # offset of the 6 hex chars
HEXCHARS = b"0123456789abcdef"
# A relative path ("slot_ovr.dat") fails from this hook point: PPSSPP's own HLE log showed
# "NOCWD ... no current working directory" -- this call site has no cwd context (likely
# because it's deep inside the SLOT loading pipeline, not the normal game-thread context).
# Use an absolute PSP path instead, alongside EBOOT.BIN/SLOT.DAT.
OVERFLOW_FILENAME = b"disc0:/PSP_GAME/USRDIR/slot_ovr.dat\x00"
ALLOC_BLOCK_NAME = b"slotovf\x00"


def _assert_word(e, vaddr, expected, label):
    off = fo(vaddr)
    got = struct.unpack_from('<I', e, off)[0]
    if got != expected:
        raise ValueError(f"{label} at elf vaddr 0x{vaddr:X}: expected 0x{expected:08X}, "
                          f"got 0x{got:08X}. Wrong/already-patched EBOOT?")


def _assert_zero(e, vaddr, length, label):
    off = fo(vaddr)
    if any(b != 0 for b in e[off:off + length]):
        raise ValueError(f"cave '{label}' (elf 0x{vaddr:X}, {length} B) is not all-zero — "
                          f"wrong/already-patched EBOOT?")


def _write_words(e, vaddr, words):
    off = fo(vaddr)
    for i, w in enumerate(words):
        struct.pack_into('<I', e, off + i * 4, w)


def _write_bytes(e, vaddr, data):
    off = fo(vaddr)
    e[off:off + len(data)] = data


def _patch_word(e, vaddr, new_word):
    struct.pack_into('<I', e, fo(vaddr), new_word & 0xFFFFFFFF)


# ---------------------------------------------------------------------------
# slot_ovr.dat builder
# ---------------------------------------------------------------------------
def build_overflow_dat(entries, out_path, verbose=True):
    """entries: list of (tag:int, olang_path:str). Reads each translated .olang file and
    packages it verbatim via olang.py's own writer. Deduplicates by tag (pages share files;
    same tag == same content). Format v2 (for the on-demand cache):
        0x00 uint32 count
        0x04 count * { uint32 tag, uint32 file_offset, uint32 length }   -- 12 B/entry
        ...  blobs, back to back, 4-byte aligned, at their file_offset
    file_offset is absolute from the start of the file (so the EBOOT can sceIoLseek to it)."""
    seen = {}
    blobs = []
    for tag, path in entries:
        if tag in seen:
            continue
        seen[tag] = True
        blobs.append((tag, _serialize(olang.read(path))))

    count = len(blobs)
    index_size = 4 + count * 12
    out = bytearray()
    out += struct.pack('<I', count)
    cursor = index_size
    for tag, blob in blobs:
        out += struct.pack('<III', tag, cursor, len(blob))
        cursor += len(blob) + ((-len(blob)) % 4)
    assert len(out) == index_size

    for tag, blob in blobs:
        out += blob
        out += b'\x00' * ((-len(blob)) % 4)

    Path(out_path).write_bytes(bytes(out))
    if verbose:
        biggest = max((len(b) for _, b in blobs), default=0)
        print(f"wrote {out_path}: {count} distinct entr{'y' if count == 1 else 'ies'}, "
              f"{len(out):,} bytes, index {index_size:,} B, biggest blob {biggest:,} B")
        if biggest > CACHE_SIZE:
            print(f"  *** WARNING: biggest blob {biggest:,} B > cache {CACHE_SIZE:,} B — won't fit!")
    return {'count': count, 'total': len(out), 'index_size': index_size}


def build_overflow_files(entries, out_dir, verbose=True):
    """entries: list of (tag, olang_path). Writes, under out_dir:
        sovr.idx          uint32 count + count*{uint32 tag, uint32 size}  (deduped)
        sovr/<hhhhhh>.olang  one olang.write() blob per tag  (hhhhhh = tag & 0xFFFFFF, 6 lc hex)
    The per-tag size lets the EBOOT do an EXACT-fit check (WADDR+size <= CACHEEND) and read
    exactly `size` bytes, so the permanent arena packs tightly (no MAX_BLOB reserve waste) and
    reads no more than needed. Deploy sovr.idx and the sovr/ folder into PSP_GAME/USRDIR/."""
    out = Path(out_dir)
    blobdir = out / 'sovr'
    blobdir.mkdir(parents=True, exist_ok=True)
    seen = set()
    pairs = []                                   # (tag, size)
    biggest = 0
    for tag, path in entries:
        if tag in seen:
            continue
        seen.add(tag)
        blob = _serialize(olang.read(path))
        (blobdir / f"{tag & 0xFFFFFF:06x}.olang").write_bytes(blob)
        pairs.append((tag, len(blob)))
        biggest = max(biggest, len(blob))
    idx = struct.pack('<I', len(pairs)) + b''.join(struct.pack('<II', t, s) for t, s in pairs)
    (out / 'sovr.idx').write_bytes(idx)
    if verbose:
        print(f"wrote {len(pairs)} blob files -> {blobdir}")
        print(f"wrote index -> {out / 'sovr.idx'} ({len(idx):,} B, {len(pairs)} tags, tag+size pairs)")
        print(f"biggest blob {biggest:,} B (MAX_BLOB {MAX_BLOB:,} B): "
              f"{'OK' if biggest <= MAX_BLOB else '*** EXCEEDS MAX_BLOB — bump it'}")
    return {'count': len(pairs), 'biggest': biggest}


def build_overflow_byid(blobs, out_dir, verbose=True):
    """entries[id] = (arabic_bytes, page, name).  ID-keyed cache with HUMAN-READABLE files laid out
    as sovr/<page>/<name>.olang (e.g. sovr/25/95b1ae.olang).  Index carries each blob's full path so
    the override opens it directly (no runtime filename building):
        sovr.idx : uint32 count ; uint32 idx_bytes ; count*{uint32 size, uint32 path_off} ; path pool
                   (path_off = byte offset, from the start of the read-in index, to a NUL-terminated
                   full path 'disc0:/PSP_GAME/USRDIR/sovr/<page>/<name>.olang').
    The id (index into this table) is stamped into each page's stub olang unk2, so the override reads
    the id from the CURRENT PAGE's stub -> per-page-correct even for reused names."""
    out = Path(out_dir)
    blobdir = out / 'sovr'
    blobdir.mkdir(parents=True, exist_ok=True)
    count = len(blobs)
    sizes = []
    paths = []
    for i, (b, page, name) in enumerate(blobs):
        pdir = blobdir / str(page)
        pdir.mkdir(exist_ok=True)
        (pdir / f"{name}.olang").write_bytes(b)
        sizes.append(len(b))
        paths.append(f"disc0:/PSP_GAME/USRDIR/sovr/{page}/{name}.olang".encode('ascii') + b'\x00')
    entries_size = count * 8
    pool = b''
    path_offs = []
    for p in paths:
        path_offs.append(entries_size + len(pool))    # offset from the start of the read-in index
        pool += p
    idx_bytes = entries_size + len(pool)
    ent = b''.join(struct.pack('<II', sizes[i], path_offs[i]) for i in range(count))
    idx = struct.pack('<II', count, idx_bytes) + ent + pool
    (out / 'sovr.idx').write_bytes(idx)
    biggest = max(sizes) if sizes else 0
    if verbose:
        print(f"wrote {count} blobs -> {blobdir}/<page>/<name>.olang")
        print(f"wrote index -> {out / 'sovr.idx'} ({len(idx):,} B; {idx_bytes:,} in-RAM: "
              f"{entries_size} entries + {len(pool)} path pool)")
        print(f"biggest blob {biggest:,} B (CACHE_SIZE {CACHE_SIZE:,} B): "
              f"{'OK' if biggest <= CACHE_SIZE else '*** EXCEEDS CACHE_SIZE'}")
    return {'count': count, 'biggest': biggest, 'idx_bytes': idx_bytes}


def stub_with_id(original_olang_bytes, cache_id):
    """Make a partial-native stub (empty text) and stamp its olang unk2 (off 8) with (STUB_MAGIC<<24
    | cache_id) so the override can identify it and pick the right per-page cache blob."""
    import make_minimal_olang as _MM
    b = bytearray(_MM.make_minimal(original_olang_bytes))
    struct.pack_into('<I', b, 8, ((STUB_MAGIC << 24) | (cache_id & 0xFFFFFF)))
    return bytes(b)


def _serialize(olang_file):
    """olang.write() writes to a path; capture the bytes via a temp file instead of
    modifying olang.py (keeps this tool self-contained, no upstream changes needed)."""
    import tempfile
    import os
    fd, tmp = tempfile.mkstemp(suffix='.olang')
    os.close(fd)
    try:
        olang.write(olang_file, tmp)
        return Path(tmp).read_bytes()
    finally:
        os.unlink(tmp)


def tag_for(type_byte, filename_hex_id):
    return (type_byte << 24) | (filename_hex_id & 0xFFFFFF)


# ---------------------------------------------------------------------------
# EBOOT patch
# ---------------------------------------------------------------------------
def _build_init_routine(cave_runtime, filename_addr=0, blockname_addr=0, flag_addr=0):
    """Built with placeholder (0) addresses first to measure code size (doesn't depend
    on the VALUES lui_ori_abs encodes, only on instruction count), then rebuilt once
    more with the real addresses once cave layout is known."""
    a = _Asm(cave_runtime)
    a.label('START')

    # --- one-time flag check (fast path on every call after the first) ---
    a.lui_ori_abs('t0', flag_addr)
    a.lw('t1', 0, 't0')
    a.branch(5, 't1', 'zero', 'REPLAY')  # bne t1,zero,REPLAY (already loaded -> skip)
    a.nop()
    a.li('t1', 1)
    a.sw('t1', 0, 't0')

    # --- open our own nested frame (safe: this function's own frame is already
    # established by the time this hook site runs); preserve a0 (the search key,
    # needed by the replayed call) and ra ---
    a.addiu('sp', 'sp', -64)
    a.sw('a0', 0, 'sp')
    a.sw('ra', 4, 'sp')
    a.sw('s4', 16, 'sp')
    a.sw('s5', 20, 'sp')
    a.sw('s6', 24, 'sp')
    a.sw('s7', 28, 'sp')

    # --- open the overflow file ---
    a.lui_ori_abs('a0', filename_addr)
    a.li('a1', 1)           # PSP_O_RDONLY
    a.li('a2', 0)           # mode
    a.word((3 << 26) | ((SCE_IO_OPEN & 0x0FFFFFFF) >> 2))  # jal sceIoOpen
    a.move('s4', 'v0')      # s4 = fd
    a.branch(1, 's4', 'zero', 'CLEANUP')  # bltz s4, CLEANUP (open failed)
    a.nop()

    # --- allocate a buffer ---
    a.li('a0', 2)            # partition id (user)
    a.lui_ori_abs('a1', blockname_addr)
    a.li('a2', 0)            # PSP_SMEM_LOW
    a.lui_ori_abs('a3', MAX_READ_SIZE)
    a.sw('zero', 32, 'sp')   # 5th arg (addr) on stack, ignored for PSP_SMEM_LOW
    a.word((3 << 26) | ((SCE_KERNEL_ALLOC_PARTITION_MEMORY & 0x0FFFFFFF) >> 2))
    a.move('s5', 'v0')       # s5 = block UID
    a.branch(1, 's5', 'zero', 'CLOSE_ONLY')  # bltz s5, CLOSE_ONLY (alloc failed)
    a.nop()

    a.move('a0', 's5')
    a.word((3 << 26) | ((SCE_KERNEL_GET_BLOCK_HEAD_ADDR & 0x0FFFFFFF) >> 2))
    a.move('s6', 'v0')       # s6 = buffer pointer

    # --- read the file ---
    a.move('a0', 's4')
    a.move('a1', 's6')
    a.lui_ori_abs('a2', MAX_READ_SIZE)
    a.word((3 << 26) | ((SCE_IO_READ & 0x0FFFFFFF) >> 2))
    a.nop()

    # --- close the file (buffer stays allocated/live for the game's lifetime) ---
    a.label('CLOSE_ONLY')
    a.move('a0', 's4')
    a.word((3 << 26) | ((SCE_IO_CLOSE & 0x0FFFFFFF) >> 2))
    a.nop()

    # if alloc failed (s5 < 0), s6 was never validly set -- skip straight to cleanup
    a.branch(1, 's5', 'zero', 'CLEANUP')  # bltz s5, CLEANUP
    a.nop()

    # --- parse index and insert every entry ---
    a.lw('s7', 0, 's6')          # s7 = count
    a.addiu('t8', 's6', 4)       # t8 = cursor into index
    a.li('t9', 0)                # t9 = loop counter
    a.label('LOOP')
    a.branch(4, 't9', 's7', 'CLEANUP')  # beq t9,s7,CLEANUP
    a.nop()
    a.lw('a0', 0, 't8')          # a0 = tag
    a.lw('t0', 4, 't8')          # t0 = offset
    a.rtype(0x21, 'a1', 's6', 't0')  # addu a1,s6,t0  (entity pointer)
    a.word((3 << 26) | ((INSERT_FUNCTION & 0x0FFFFFFF) >> 2))  # jal INSERT
    a.nop()
    a.addiu('t8', 't8', 8)
    a.addiu('t9', 't9', 1)
    a.branch(4, 'zero', 'zero', 'LOOP')  # beq zero,zero,LOOP == unconditional
    a.nop()

    a.label('CLEANUP')
    a.lw('s7', 28, 'sp')
    a.lw('s6', 24, 'sp')
    a.lw('s5', 20, 'sp')
    a.lw('s4', 16, 'sp')
    a.lw('ra', 4, 'sp')
    a.lw('a0', 0, 'sp')
    a.addiu('sp', 'sp', 64)

    a.label('REPLAY')
    a.word((3 << 26) | ((BINARY_SEARCH_FUNCTION & 0x0FFFFFFF) >> 2))  # jal (replay)
    a.nop()
    a.j(RESUME_AFTER_RUNTIME)
    a.nop()

    return a


def build(stock_eboot, out_eboot, verbose=True):
    e = bytearray(Path(stock_eboot).read_bytes())

    _assert_word(e, HOOK_SITE_RUNTIME - LOAD_BASE, 0x0C000D61, "hook site (jal binary search)")
    _assert_word(e, HOOK_DELAY_SLOT_RUNTIME - LOAD_BASE, 0x00000000, "hook delay slot (nop)")
    _assert_zero(e, CAVE_INIT, CAVE_INIT_SIZE, "CAVE_INIT")

    # pass 1: placeholder addresses, just to learn the code size
    a1 = _build_init_routine(LOAD_BASE + CAVE_INIT)
    code_size = len(a1.assemble()) * 4

    strings_addr = LOAD_BASE + CAVE_INIT + code_size
    filename_addr = strings_addr
    filename_pad = (-len(OVERFLOW_FILENAME)) % 4
    blockname_addr = strings_addr + len(OVERFLOW_FILENAME) + filename_pad
    blockname_pad = (-len(ALLOC_BLOCK_NAME)) % 4
    flag_addr = blockname_addr + len(ALLOC_BLOCK_NAME) + blockname_pad

    total_needed = (code_size + len(OVERFLOW_FILENAME) + filename_pad
                    + len(ALLOC_BLOCK_NAME) + blockname_pad + 4)
    if total_needed > CAVE_INIT_SIZE:
        raise ValueError(f"CAVE_INIT needs {total_needed} bytes but only {CAVE_INIT_SIZE} available")

    # pass 2: real addresses
    a2 = _build_init_routine(LOAD_BASE + CAVE_INIT, filename_addr, blockname_addr, flag_addr)
    words = a2.assemble()
    if len(words) * 4 != code_size:
        raise ValueError(f"internal error: code size changed between passes "
                          f"({code_size} -> {len(words) * 4})")

    _write_words(e, CAVE_INIT, words)
    _write_bytes(e, filename_addr - LOAD_BASE, OVERFLOW_FILENAME)
    _write_bytes(e, blockname_addr - LOAD_BASE, ALLOC_BLOCK_NAME)
    _write_words(e, flag_addr - LOAD_BASE, [0])  # one-time flag, starts at 0

    # this hook site replaces an ORIGINAL jal -- must use the relocation-aware encoding
    _patch_word(e, HOOK_SITE_RUNTIME - LOAD_BASE, _jword_reloc(LOAD_BASE + CAVE_INIT))

    Path(out_eboot).write_bytes(bytes(e))
    if verbose:
        print(f"init routine: {code_size} bytes at cave 0x{CAVE_INIT:X} "
              f"(of {CAVE_INIT_SIZE} available)")
        print(f"EBOOT -> {out_eboot}")
        print(f"Deploy '{OVERFLOW_FILENAME.rstrip(chr(0).encode()).decode()}' "
              f"alongside EBOOT.BIN/SLOT.DAT on the target.")
    return {'code_size': code_size, 'filename_addr': filename_addr,
            'blockname_addr': blockname_addr, 'flag_addr': flag_addr}


# ===========================================================================
# v2 "re-inject after clear" bridge  (the forced-bridge fix)
# ===========================================================================
# Why v2: v1 (above) hooked deep inside the SLOT async-load pipeline (object
# construct, 0x08804F04) — a nested/HLE-adjacent context where file I/O misbehaved
# (NOCWD, syscall returns didn't propagate) AND injected only once (the shared text
# table is CLEARED per-scene, so a one-shot injection is wiped before the target
# screen renders). v2 fixes BOTH:
#   * Hook the GLOBAL text-table CLEAR function (0x088F7F00, memset(0x08CF2D60,0,0x800))
#     right after the memset — a normal game-thread UI context (confirmed via the
#     INSERT callstack this session: it sits in the same 088F86B8/08805530 UI flow),
#     so file I/O should behave normally.
#   * Re-INSERT our overflow entries after EVERY clear, so page-25's entries are always
#     present again by the time the walker renders — surviving the per-scene wipe.
# The file is loaded once into a persistent allocation (retried each clear until I/O
# succeeds; flag set only on success), pointer cached in a cave cell; every clear then
# just replays the INSERT loop from that buffer. If the file is missing, bufcell stays
# 0 and the inject loop is a no-op — safe.
# --- Hook 1: LOAD once, at the rare full-table-clear (proven safe for file I/O) ---
CLEAR_HOOK_SITE_RUNTIME = 0x088F7F1C     # "addiu v0,zero,1" (plain ALU, NOT relocated)
CLEAR_HOOK_STOCK_WORD = 0x24020001
CLEAR_RESUME_RUNTIME = 0x088F7F20        # "lw ra,(sp)" -> jr ra -> addiu sp,0x10 (epilogue)

# --- Hook 2: INJECT every render, in the text render WALKER's prologue (runs once per
# walker call, before the table read loop at 0x088F7FE8). Needed because the table is
# managed per-entry (INSERT/DELETE), NOT mass-cleared per scene — a one-shot injection at
# hook 1 is evicted/deleted before the target screen renders (confirmed: 0/19 survived).
# The walker keeps ALL of s0-s7 live, so this routine uses only t-regs + cave state cells
# (INSERT preserves s-regs) and replays the displaced "sw ra,0x20(sp)". ---
WALKER_HOOK_SITE_RUNTIME = 0x088F7FE0    # "sw ra,0x20(sp)" (plain store, NOT relocated)
WALKER_HOOK_STOCK_WORD = 0xAFBF0020
WALKER_RESUME_RUNTIME = 0x088F7FE8       # "sll v1,s0,3" -- loop body start

# --- Hook 3: RESOLVE our tags at the walker's post-lookup branch. The main table
# 0x08CF2D60 is only a render QUEUE; the walker re-resolves every key through a hash-tree
# registry (lookup 0x088768A0 -> tree @0x08C4D4A8) each frame and overwrites the table
# value with the result (sw v0,4(s1) @0x088F801C). Our tags aren't in that tree, so the
# lookup returns null and the walker zeroes the slot (confirmed: 0/19 survived). This hook
# replaces the "beqz v0 -> zero path" branch: if the lookup missed AND the key (at (s1)) is
# one of ours, set v0=a3=our entity (slot_ovr.dat blob = same RBX\0 format as the in-memory
# entity, verified: count@+0xe, subentry-offset 0x20@+0x10) and fall into the normal path;
# otherwise behave exactly as stock. Only scratch t-regs + v0/a3 used; s-regs untouched;
# no jal (no frame needed). ---
LOOKUP_MISS_HOOK_SITE_RUNTIME = 0x088F8014   # "beqz v0,0x088F80E8" (branch, NOT relocated)
LOOKUP_MISS_HOOK_STOCK_WORD = 0x10400034
LOOKUP_MISS_PROCEED_RUNTIME = 0x088F801C     # "sw v0,4(s1)" -- normal (entity found) path
LOOKUP_MISS_ZERO_RUNTIME = 0x088F80E8        # original zero-the-slot path


def _jal(addr):
    return (3 << 26) | ((addr & 0x0FFFFFFF) >> 2)


def _build_load_routine(cave_runtime, filename_addr=0, blockname_addr=0, C=None, ypk_init_addr=0):
    """Hook 1 body (table-clear site): open sovr.idx, allocate the CACHE_SIZE cache (High), read the
    tag index into the cache's front, close the file, zero the loaded-state array, set cursors.

    Cache buffer layout (at C['BUF']):
        [0 .. count*4)          tag index  (uint32 tag each)
        [count*4 .. count*12)   loaded {gen, ptr}  (runtime, zeroed; parallel to the tag index)
        [count*12 .. 512K)      blob cache (bump-allocated)
    C['BUF']==0 means 'not loaded yet' (retry each clear)."""
    a = _Asm(cave_runtime)
    a.addiu('sp', 'sp', -0x40)
    for i, r in enumerate(['s0', 's1', 's2', 's3', 's4', 's5', 's6', 's7']):
        a.sw(r, 0x10 + i * 4, 'sp')

    # NON-FREED cache: allocated once (biggest that fits, <= CACHE_SIZE) and kept for the whole
    # session. Freeing it is unsafe -- the game caches our returned entity pointers in its own text
    # tree ACROSS scenes, so freeing the buffer strands those pointers (blank/garbage on return).
    # So CACHE_SIZE must be small enough to coexist with mission/cutscene thread stacks (256 KB is
    # confirmed safe); the cost is that the heaviest cross-screen browsing can exhaust it (blank).
    a.lui_ori_abs('t0', C['BUF'])
    a.lw('t1', 0, 't0')
    a.branch(5, 't1', 'zero', 'L_DONE')          # already loaded -> done
    a.nop()

    a.lui_ori_abs('a0', filename_addr)           # open sovr.idx
    a.li('a1', 1)
    a.li('a2', 0)
    a.word(_jal(SCE_IO_OPEN))
    a.nop()
    a.move('s4', 'v0')                           # fd
    a.branch(1, 's4', 'zero', 'L_DONE')          # open failed -> retry
    a.nop()

    a.move('a0', 's4')                           # read count (4) into CNT cell
    a.lui_ori_abs('a1', C['CNT'])
    a.li('a2', 4)
    a.word(_jal(SCE_IO_READ))
    a.nop()
    a.move('a0', 's4')                           # read idx_bytes (4) into IDXBYTES cell
    a.lui_ori_abs('a1', C['IDXBYTES'])
    a.li('a2', 4)
    a.word(_jal(SCE_IO_READ))
    a.nop()

    # GRACEFUL alloc (High): try CACHE_SIZE, then progressively smaller, and use the biggest that
    # fits. A memory-tight menu (e.g. the mission selector, which loads mission previews) may not
    # have room for the full 768 KB -> without this it would fail and blank the partial-native page.
    # s7 = actual allocated size (used for CACHEEND).
    def _alloc_try(sz, fail_label):
        a.li('a0', 2)
        a.lui_ori_abs('a1', blockname_addr)
        a.li('a2', 1)                            # PSP_SMEM_High
        a.lui_ori_abs('a3', sz)
        a.sw('zero', 0x10, 'sp')
        a.word(_jal(SCE_KERNEL_ALLOC_PARTITION_MEMORY))
        a.nop()
        a.move('s5', 'v0')
        a.branch(1, 's5', 'zero', fail_label)    # bltz s5 -> failed, try next (smaller)
        a.nop()
        a.lui_ori_abs('s7', sz)                  # s7 = actual size that succeeded
    for sz, nxt in ((CACHE_SIZE, 'A_512'), (0x80000, 'A_384'), (0x60000, 'A_256')):
        _alloc_try(sz, nxt)
        a.branch(4, 'zero', 'zero', 'A_GOT')
        a.nop()
        a.label(nxt)
    _alloc_try(0x40000, 'L_CLOSE')               # smallest (256 KB); if even this fails -> give up
    a.label('A_GOT')
    a.lui_ori_abs('t0', C['BLOCKID'])            # remember the block id so we can free it in-mission
    a.sw('s5', 0, 't0')
    a.move('a0', 's5')
    a.word(_jal(SCE_KERNEL_GET_BLOCK_HEAD_ADDR))
    a.nop()
    a.move('s6', 'v0')                           # buf

    a.lui_ori_abs('t0', C['CNT'])                # read the index (entries {size,path_off} + path pool):
    a.lw('s0', 0, 't0')                          # s0 = count ;  idx_bytes bytes into buf front
    a.lui_ori_abs('t0', C['IDXBYTES'])
    a.lw('s1', 0, 't0')                          # s1 = idx_bytes
    a.move('a0', 's4')
    a.move('a1', 's6')
    a.move('a2', 's1')
    a.word(_jal(SCE_IO_READ))
    a.nop()
    a.move('a0', 's4')                           # close index file (blobs open their own fds)
    a.word(_jal(SCE_IO_CLOSE))
    a.nop()

    # entries {size,path_off} at buf[0..count*8) ; path pool follows ; LOADEDB = buf + idx_bytes (the
    # loaded array, count x {_, addr}) ; BLOBSTART = LOADEDB + count*8 ; WADDR = BLOBSTART
    a.rtype(0x21, 's2', 's6', 's1')              # s2 = LOADEDB = buf + idx_bytes
    a.lui_ori_abs('t0', C['LOADEDB'])
    a.sw('s2', 0, 't0')
    a.rtype(0x00, 't1', 'zero', 's0', 3)         # count*8
    a.rtype(0x21, 's3', 's2', 't1')              # s3 = blob start = LOADEDB + count*8
    a.lui_ori_abs('t0', C['BLOBSTART'])
    a.sw('s3', 0, 't0')
    a.lui_ori_abs('t0', C['WADDR'])
    a.sw('s3', 0, 't0')                          # WADDR = blobstart (bump cursor)
    a.rtype(0x21, 't2', 's6', 's7')              # t2 = buf + ACTUAL allocated size (s7)
    a.lui_ori_abs('t0', C['CACHEEND'])
    a.sw('t2', 0, 't0')                          # CACHEEND
    a.li('t2', 1)
    a.lui_ori_abs('t0', C['GEN'])
    a.sw('t2', 0, 't0')                          # GEN = 1 (ring generation; ++ on reset-when-full)

    a.rtype(0x00, 's7', 'zero', 's0', 1)         # zero loaded array: count*2 words from s2
    a.move('t3', 's2')
    a.li('t4', 0)
    a.label('ZLOOP')
    a.branch(4, 't4', 's7', 'ZDONE')
    a.nop()
    a.sw('zero', 0, 't3')
    a.addiu('t3', 't3', 4)
    a.addiu('t4', 't4', 1)
    a.branch(4, 'zero', 'zero', 'ZLOOP')
    a.nop()
    a.label('ZDONE')

    a.lui_ori_abs('t0', C['BUF'])
    a.sw('s6', 0, 't0')                          # BUF set LAST -> marks 'loaded'
    a.branch(4, 'zero', 'zero', 'L_DONE')
    a.nop()

    a.label('L_CLOSE')
    a.move('a0', 's4')
    a.word(_jal(SCE_IO_CLOSE))
    a.nop()

    a.label('L_DONE')
    for i, r in enumerate(['s0', 's1', 's2', 's3', 's4', 's5', 's6', 's7']):
        a.lw(r, 0x10 + i * 4, 'sp')
    a.addiu('sp', 'sp', 0x40)
    if ypk_init_addr:
        # early ypk-overflow init: alloc its buffer at THIS clean-partition menu point (idempotent),
        # so it lands at a top edge like our cache instead of fragmenting mid-mission module loads.
        a.word((3 << 26) | ((ypk_init_addr & 0x0FFFFFFF) >> 2))   # jal ypk_init
        a.nop()
    a.li('v0', 1)                                # displaced 'addiu v0,zero,1' (AFTER the jal: v0 clobbered)
    a.j(CLEAR_RESUME_RUNTIME)
    a.nop()
    return a


def _build_walker_inject_routine(cave_runtime, bufcell_addr=0, wstate_addr=0,
                                 insert_addr=INSERT_FUNCTION):
    """Hook 2 body (walker prologue): replay INSERT(tag, buf+offset) for every slot_ovr.dat
    entry, so page-25's entries are present every time the table is walked for rendering.
    Uses only t-regs + two cave state cells (wstate = [cursor, remaining]) so nothing the
    walker keeps live in s0-s7 is disturbed (INSERT preserves s-regs). Preserves/replays
    the displaced 'sw ra,0x20(sp)'. Loop reloads state from wstate each iteration because
    t-regs don't survive the INSERT call."""
    a = _Asm(cave_runtime)
    a.addiu('sp', 'sp', -0x10)
    a.sw('ra', 0, 'sp')                      # INSERT clobbers ra

    a.lui_ori_abs('t0', bufcell_addr)
    a.lw('t1', 0, 't0')                      # t1 = buffer
    a.branch(4, 't1', 'zero', 'WI_DONE')     # beq buf,zero -> nothing loaded
    a.nop()
    a.lw('t2', 0, 't1')                      # t2 = count
    a.addiu('t3', 't1', 4)                   # t3 = cursor
    a.lui_ori_abs('t0', wstate_addr)
    a.sw('t3', 0, 't0')                      # wstate.cursor
    a.sw('t2', 4, 't0')                      # wstate.remaining

    a.label('WI_LOOP')
    a.lui_ori_abs('t0', wstate_addr)
    a.lw('t2', 4, 't0')                      # remaining
    a.branch(4, 't2', 'zero', 'WI_DONE')
    a.nop()
    a.lw('t3', 0, 't0')                      # cursor
    a.lui_ori_abs('t4', bufcell_addr)
    a.lw('t4', 0, 't4')                      # buffer (reload; t-regs died across INSERT)
    a.lw('a0', 0, 't3')                      # tag
    a.lw('t5', 4, 't3')                      # offset
    a.rtype(0x21, 'a1', 't4', 't5')          # addu a1,t4,t5  (entity ptr)
    a.addiu('t3', 't3', 8)                   # advance cursor
    a.addiu('t2', 't2', -1)                  # decrement remaining
    a.lui_ori_abs('t0', wstate_addr)
    a.sw('t3', 0, 't0')                      # persist cursor
    a.sw('t2', 4, 't0')                      # persist remaining
    a.word((3 << 26) | ((insert_addr & 0x0FFFFFFF) >> 2))  # jal INSERT
    a.nop()
    a.branch(4, 'zero', 'zero', 'WI_LOOP')
    a.nop()

    a.label('WI_DONE')
    a.lw('ra', 0, 'sp')
    a.addiu('sp', 'sp', 0x10)
    a.sw('ra', 0x20, 'sp')                   # replay displaced "sw ra,0x20(sp)" (walker frame)
    a.j(WALKER_RESUME_RUNTIME)               # -> sll v1,s0,3 (loop start)
    a.nop()
    return a


def _nibble_to_hex(a, low24_reg, hexbase_reg, tmplbase_reg, i, shift, scratch_n, scratch_c):
    """Emit: template[i] = hexchars[(low24 >> shift) & 0xF]."""
    if shift:
        a.rtype(0x02, scratch_n, 'zero', low24_reg, shift)   # srl scratch_n, low24, shift
        a.itype(0x0C, scratch_n, scratch_n, 0xF)             # andi scratch_n, scratch_n, 0xF
    else:
        a.itype(0x0C, scratch_n, low24_reg, 0xF)             # andi scratch_n, low24, 0xF
    a.rtype(0x21, scratch_c, hexbase_reg, scratch_n)         # addu scratch_c, hexbase, nibble
    a.itype(0x20, scratch_c, scratch_c, 0)                   # lb scratch_c, 0(scratch_c)
    a.itype(0x28, scratch_c, tmplbase_reg, i)                # sb scratch_c, i(tmplbase)


def _build_override_routine(cave_runtime, C=None, template_addr=0, hexchars_addr=0):
    """Hook 3 body (walker post-lookup @0x088F8014) — OVERRIDE + on-demand PERMANENT per-file cache.
    On entry v0 = tree lookup result, delay 'move a3,v0' has run (a3=v0), s1 = slot addr.
    Linear-search the resident tag index (buf, count x uint32) for the key at (s1):
      - not loaded / not ours -> exact stock behavior.
      - ours & already loaded (le[1] != 0) -> return the PERMANENT cached pointer. Blobs are never
        moved: the game caches our returned pointer in its own tree and reuses it for thousands of
        frames without re-calling this (cold) hook, so a recycled address would render garbage
        (proven in a live RAM dump). Hence a plain permanent bump allocator, no ring/eviction.
      - ours & not loaded -> if the arena can't fit another MAX_BLOB (WADDR+MAX_BLOB > CACHEEND),
        fall back to stock English (FULL). Otherwise build 'disc0:/.../sovr/<hhhhhh>.olang',
        sceIoOpen / sceIoRead into the arena at WADDR / sceIoClose, record le[1]=addr, bump WADDR.
    Fast path (hit / not-ours / full) uses only t-regs, no frame. A real load opens a frame and
    saves s0-s7+ra around the syscalls; transient state crosses them via cave cells."""
    a = _Asm(cave_runtime)
    a.lui_ori_abs('t0', C['BUF'])
    a.lw('t7', 0, 't0')                          # t7 = buf (0 = cache not allocated)
    a.branch(4, 't7', 'zero', 'ORIG')            # no cache -> stock behaviour
    a.nop()
    a.branch(4, 'v0', 'zero', 'ORIG')            # tree miss (no entity) -> stock
    a.nop()
    # v0 = resolved entity (olang). Partial-native STUBS carry unk2 (off 8) = (STUB_MAGIC<<24)|id;
    # real/loaded olangs have unk2 == 0. Read the id from the CURRENT PAGE's stub so the same reused
    # tag on different pages maps to that page's own cache blob (fixes cross-page name collisions).
    a.lw('t9', 8, 'v0')                          # unk2
    a.rtype(0x02, 't8', 'zero', 't9', 24)        # srl t8, unk2, 24 -> magic byte
    a.li('t5', STUB_MAGIC)
    a.branch(5, 't8', 't5', 'ORIG')              # bne: not our stub -> stock / native Arabic
    a.nop()
    a.itype(0x0F, 'at', 'zero', 0xFF)
    a.itype(0x0D, 'at', 'at', 0xFFFF)            # at = 0x00FFFFFF
    a.rtype(0x24, 't6', 't9', 'at')              # t6 = id = unk2 & 0xFFFFFF
    a.lui_ori_abs('t0', C['N_CALL'])             # DIAG: count override calls that are ours
    a.lw('at', 0, 't0')
    a.addiu('at', 'at', 1)
    a.sw('at', 0, 't0')
    a.rtype(0x00, 't8', 'zero', 't6', 3)         # id*8
    a.rtype(0x21, 't3', 't7', 't8')              # &entry[id] = buf + id*8  ({size, path_off})
    a.lw('t9', 0, 't3')                          # size
    a.lui_ori_abs('t0', C['S_SIZE'])
    a.sw('t9', 0, 't0')                          # stash size (t-regs won't survive the syscalls)
    a.lw('t9', 4, 't3')                          # path_off (from start of the read-in index)
    a.rtype(0x21, 't9', 't7', 't9')              # path addr = buf + path_off
    a.lui_ori_abs('t0', C['S_PATH'])
    a.sw('t9', 0, 't0')                          # stash the full open path for this id
    a.lui_ori_abs('t0', C['LOADEDB'])
    a.lw('t0', 0, 't0')
    a.rtype(0x00, 't8', 'zero', 't6', 3)         # id*8
    a.rtype(0x21, 't1', 't0', 't8')              # le = LOADEDB + id*8  ( {_, addr} )
    a.lw('t5', 4, 't1')                          # addr = le[1]  (0 => never loaded)
    a.branch(4, 't5', 'zero', 'MISS')
    a.nop()
    a.lui_ori_abs('t0', C['N_HIT'])              # DIAG: count cache hits
    a.lw('at', 0, 't0')
    a.addiu('at', 'at', 1)
    a.sw('at', 0, 't0')
    a.move('v0', 't5')                           # HIT: our permanent cached ptr for this id
    a.move('a3', 't5')
    a.branch(4, 'zero', 'zero', 'PROCEED')
    a.nop()

    a.label('MISS')
    # full-check (cheap, no frame): if WADDR + size > CACHEEND the arena has no room -> FULL (fall
    # back to the tree result = stock English / partial-native stub). Permanent arena: never move a
    # loaded blob (the game caches our pointer in its own tree -> a moved/recycled blob = garbage,
    # and a ring reset that invalidates the whole arena causes reload-lag + stale-pointer glitch).
    a.lui_ori_abs('t0', C['WADDR'])
    a.lw('t8', 0, 't0')                          # waddr (bump cursor)
    a.lui_ori_abs('t0', C['S_SIZE'])
    a.lw('t9', 0, 't0')                          # size (this blob)
    a.rtype(0x21, 't9', 't8', 't9')              # waddr + size
    a.lui_ori_abs('t0', C['CACHEEND'])
    a.lw('t0', 0, 't0')
    a.rtype(0x2B, 'at', 't0', 't9')              # at = (cacheend < waddr+size) -> won't fit
    a.branch(5, 'at', 'zero', 'FULL')            # bne: won't fit -> FULL
    a.nop()
    a.lui_ori_abs('t0', C['S_TREEV0'])
    a.sw('v0', 0, 't0')                          # save tree result for the open-fail fallback
    a.lui_ori_abs('t0', C['S_LOADED'])
    a.sw('t1', 0, 't0')                          # save loaded-entry addr

    a.addiu('sp', 'sp', -0x60)
    a.sw('ra', 0, 'sp')
    for i, r in enumerate(['s0', 's1', 's2', 's3', 's4', 's5', 's6', 's7']):
        a.sw(r, 0x20 + i * 4, 'sp')
    # open(S_PATH, RDONLY) -- the full per-id path 'disc0:/.../sovr/<page>/<name>.olang' from the index
    a.lui_ori_abs('t0', C['S_PATH'])
    a.lw('a0', 0, 't0')
    a.li('a1', 1)
    a.li('a2', 0)
    a.word(_jal(SCE_IO_OPEN))
    a.nop()
    a.branch(1, 'v0', 'zero', 'OPEN_FAIL')       # bltz v0 -> open failed
    a.nop()
    a.lui_ori_abs('t0', C['S_FD'])
    a.sw('v0', 0, 't0')
    # write target = current bump (WADDR); the exact full-check above guarantees room for `size`
    a.lui_ori_abs('t0', C['WADDR'])
    a.lw('t8', 0, 't0')
    a.lui_ori_abs('t0', C['S_WRITE'])
    a.sw('t8', 0, 't0')                          # write = waddr
    # read(fd, write, size)   — exact byte count from the index
    a.lui_ori_abs('t0', C['S_FD'])
    a.lw('a0', 0, 't0')
    a.lui_ori_abs('t0', C['S_WRITE'])
    a.lw('a1', 0, 't0')
    a.lui_ori_abs('t0', C['S_SIZE'])
    a.lw('a2', 0, 't0')
    a.word(_jal(SCE_IO_READ))
    a.nop()
    a.move('s0', 'v0')                           # size (survives close via saved s0)
    # close(fd)
    a.lui_ori_abs('t0', C['S_FD'])
    a.lw('a0', 0, 't0')
    a.word(_jal(SCE_IO_CLOSE))
    a.nop()
    # record: le[1] = write (the PERMANENT address, also the 'loaded' marker) ;
    #         WADDR = write + align4(size)   (bump forward; the blob is never moved again)
    a.lui_ori_abs('t0', C['S_LOADED'])
    a.lw('t1', 0, 't0')                          # le
    a.lui_ori_abs('t0', C['GEN'])
    a.lw('t2', 0, 't0')
    a.sw('t2', 0, 't1')                          # le[0] = current generation
    a.lui_ori_abs('t0', C['S_WRITE'])
    a.lw('t3', 0, 't0')                          # write
    a.sw('t3', 4, 't1')                          # le[1] = write (address in the ring)
    a.addiu('t4', 's0', 3)
    a.addiu('t5', 'zero', -4)                    # ~3
    a.rtype(0x24, 't4', 't4', 't5')              # adv = align4(size)
    a.rtype(0x21, 't7', 't3', 't4')              # new waddr = write + adv
    a.lui_ori_abs('t0', C['WADDR'])
    a.sw('t7', 0, 't0')
    a.lui_ori_abs('t0', C['N_LOAD'])             # DIAG: count disk loads (misses that read a file)
    a.lw('at', 0, 't0')
    a.addiu('at', 'at', 1)
    a.sw('at', 0, 't0')
    a.move('v0', 't3')
    a.move('a3', 't3')
    a.lw('ra', 0, 'sp')
    for i, r in enumerate(['s0', 's1', 's2', 's3', 's4', 's5', 's6', 's7']):
        a.lw(r, 0x20 + i * 4, 'sp')
    a.addiu('sp', 'sp', 0x60)
    a.branch(4, 'zero', 'zero', 'PROCEED')
    a.nop()

    a.label('FULL')                              # arena full -> keep tree result (English/stub); to ORIG
    a.lui_ori_abs('t0', C['N_FULL'])
    a.lw('at', 0, 't0')
    a.addiu('at', 'at', 1)
    a.sw('at', 0, 't0')
    a.branch(4, 'zero', 'zero', 'ORIG')          # v0 = tree result (unchanged), a3 = v0
    a.nop()

    a.label('OPEN_FAIL')                         # couldn't open -> fall back to the tree result
    a.lw('ra', 0, 'sp')
    for i, r in enumerate(['s0', 's1', 's2', 's3', 's4', 's5', 's6', 's7']):
        a.lw(r, 0x20 + i * 4, 'sp')
    a.addiu('sp', 'sp', 0x60)
    a.lui_ori_abs('t0', C['S_TREEV0'])
    a.lw('v0', 0, 't0')
    a.move('a3', 'v0')
    # fall through to ORIG

    a.label('ORIG')
    a.branch(4, 'v0', 'zero', 'ZERO')            # stock: beqz v0 -> zero path
    a.nop()
    a.label('PROCEED')
    a.j(LOOKUP_MISS_PROCEED_RUNTIME)
    a.nop()
    a.label('ZERO')
    a.j(LOOKUP_MISS_ZERO_RUNTIME)
    a.nop()
    return a


def _build_override_routine_OLD(cave_runtime, C=None):
    """Hook 3 body (walker post-lookup branch @0x088F8014) — OVERRIDE + on-demand cache.

    On entry v0 = tree lookup result, delay 'move a3,v0' has run (a3=v0), s1 = slot addr.
    Linear-search the resident index (at buf, count entries x12B) for the key at (s1):
      - not loaded / not ours -> exact stock behavior (beqz v0 -> zero/proceed).
      - ours and its blob is already cached this generation -> return the cached pointer.
      - ours but not cached -> reset the bump cache if the blob won't fit, then sceIoLseek +
        sceIoRead just this blob into the cache, record it, and return its pointer.
    Fast path (hit / not-ours) uses only t-regs, no frame. Slow path (miss) opens a frame and
    saves s0-s7 around the syscalls (defensive: don't trust HLE to preserve them) — the walker
    keeps all of s0-s7 live. Transient state crosses the syscalls via cave cells, not regs."""
    a = _Asm(cave_runtime)
    a.lw('t6', 0, 's1')                          # key
    a.lui_ori_abs('t0', C['BUF'])
    a.lw('t7', 0, 't0')                          # buf (0 = not loaded)
    a.branch(4, 't7', 'zero', 'ORIG')
    a.nop()
    a.lui_ori_abs('t0', C['CNT'])
    a.lw('t2', 0, 't0')                          # count
    a.move('t3', 't7')                           # index cursor = buf
    a.li('t4', 0)                                # i
    a.label('SRCH')
    a.branch(4, 't4', 't2', 'ORIG')              # exhausted -> not ours
    a.nop()
    a.lw('t5', 0, 't3')                          # entry.tag
    a.branch(4, 't5', 't6', 'FOUND')
    a.nop()
    a.addiu('t3', 't3', 12)
    a.addiu('t4', 't4', 1)
    a.branch(4, 'zero', 'zero', 'SRCH')
    a.nop()

    a.label('FOUND')                             # t3 = index entry, t4 = i
    a.lui_ori_abs('t0', C['LOADEDB'])
    a.lw('t0', 0, 't0')                          # loaded base
    a.rtype(0x00, 't8', 'zero', 't4', 3)         # i*8
    a.rtype(0x21, 't1', 't0', 't8')              # t1 = loaded entry
    a.lw('t5', 0, 't1')                          # entry.gen
    a.lui_ori_abs('t0', C['GEN'])
    a.lw('t9', 0, 't0')                          # cur gen
    a.branch(5, 't5', 't9', 'MISS')              # gen mismatch -> not cached
    a.nop()
    a.lw('v0', 4, 't1')                          # cached ptr
    a.move('a3', 'v0')
    a.branch(4, 'zero', 'zero', 'PROCEED')
    a.nop()

    a.label('MISS')
    a.lw('t5', 4, 't3')                          # file offset
    a.lw('t6', 8, 't3')                          # length
    a.lui_ori_abs('t0', C['S_OFF'])
    a.sw('t5', 0, 't0')
    a.lui_ori_abs('t0', C['S_LEN'])
    a.sw('t6', 0, 't0')
    a.lui_ori_abs('t0', C['S_LOADED'])
    a.sw('t1', 0, 't0')
    # reset if bump + length would overflow the cache
    a.lui_ori_abs('t0', C['BUMP'])
    a.lw('t8', 0, 't0')                          # bump
    a.rtype(0x21, 't9', 't8', 't6')              # bump + len
    a.lui_ori_abs('t0', C['BUF'])
    a.lw('t0', 0, 't0')                          # buf
    a.itype(0x0F, 'at', 'zero', (CACHE_SIZE >> 16))  # at = CACHE_SIZE (0x80000 hi=8)
    a.rtype(0x21, 't0', 't0', 'at')              # buf_end
    a.rtype(0x2B, 'at', 't9', 't0')              # at = (bump+len) < buf_end
    a.branch(5, 'at', 'zero', 'NORESET')         # fits -> no reset
    a.nop()
    a.lui_ori_abs('t0', C['GEN'])                # reset: gen++
    a.lw('t9', 0, 't0')
    a.addiu('t9', 't9', 1)
    a.sw('t9', 0, 't0')
    a.lui_ori_abs('t0', C['BLOBSTART'])
    a.lw('t8', 0, 't0')                          # bump = blob start
    a.lui_ori_abs('t0', C['BUMP'])
    a.sw('t8', 0, 't0')
    a.label('NORESET')
    a.lui_ori_abs('t0', C['S_WRITE'])
    a.sw('t8', 0, 't0')                          # write addr = bump

    a.addiu('sp', 'sp', -0x60)
    a.sw('ra', 0, 'sp')
    for i, r in enumerate(['s0', 's1', 's2', 's3', 's4', 's5', 's6', 's7']):
        a.sw(r, 0x20 + i * 4, 'sp')
    # sceIoLseek(fd, offset:s64, whence=SEEK_SET). o32 aligns the s64 offset to a2:a3 (a1 is
    # PADDING) with whence on the stack — BUT this PPSSPP build reads WHENCE FROM a1 (the padding
    # reg), confirmed live: sceIoLseek returned error 0x80020324 whenever a1 was nonzero (both the
    # a2-offset and a1-offset attempts). So: a1=0 (whence=SEEK_SET), a2=offset low, a3=0 (high).
    # (sp+0x10=0 too, for a correct reader — harmless.)
    a.lui_ori_abs('t0', C['FD'])
    a.lw('a0', 0, 't0')
    a.li('a1', 0)                                # a1 = whence (SEEK_SET) — PPSSPP reads whence here
    a.lui_ori_abs('t0', C['S_OFF'])
    a.lw('a2', 0, 't0')                          # a2 = offset low
    a.li('a3', 0)                                # a3 = offset high
    a.sw('zero', 0x10, 'sp')
    a.word(_jal(SCE_IO_LSEEK))
    a.nop()
    a.lui_ori_abs('t0', C['LSRET_LO'])           # DIAG: capture sceIoLseek return (v0/v1)
    a.sw('v0', 0, 't0')
    a.lui_ori_abs('t0', C['LSRET_HI'])
    a.sw('v1', 0, 't0')
    # sceIoRead(fd, write, length)
    a.lui_ori_abs('t0', C['FD'])
    a.lw('a0', 0, 't0')
    a.lui_ori_abs('t0', C['S_WRITE'])
    a.lw('a1', 0, 't0')
    a.lui_ori_abs('t0', C['S_LEN'])
    a.lw('a2', 0, 't0')
    a.word(_jal(SCE_IO_READ))
    a.nop()
    a.lui_ori_abs('t0', C['RDRET'])              # DIAG: capture sceIoRead return (bytes read)
    a.sw('v0', 0, 't0')
    # record: loaded.gen = gen ; loaded.ptr = write ; bump += length
    a.lui_ori_abs('t0', C['S_LOADED'])
    a.lw('t1', 0, 't0')
    a.lui_ori_abs('t0', C['GEN'])
    a.lw('t2', 0, 't0')
    a.sw('t2', 0, 't1')
    a.lui_ori_abs('t0', C['S_WRITE'])
    a.lw('t3', 0, 't0')
    a.sw('t3', 4, 't1')
    a.lui_ori_abs('t0', C['S_LEN'])
    a.lw('t4', 0, 't0')
    a.rtype(0x21, 't5', 't3', 't4')              # new bump
    a.lui_ori_abs('t0', C['BUMP'])
    a.sw('t5', 0, 't0')
    a.move('v0', 't3')
    a.move('a3', 't3')
    a.lw('ra', 0, 'sp')
    for i, r in enumerate(['s0', 's1', 's2', 's3', 's4', 's5', 's6', 's7']):
        a.lw(r, 0x20 + i * 4, 'sp')
    a.addiu('sp', 'sp', 0x60)

    a.label('PROCEED')
    a.j(LOOKUP_MISS_PROCEED_RUNTIME)             # sw v0,4(s1) ; walk sub-entries
    a.nop()
    a.label('ORIG')
    a.branch(4, 'v0', 'zero', 'ZERO')            # stock: beqz v0 -> zero path
    a.nop()
    a.j(LOOKUP_MISS_PROCEED_RUNTIME)             # else proceed with tree entity (a3 = v0)
    a.nop()
    a.label('ZERO')
    a.j(LOOKUP_MISS_ZERO_RUNTIME)
    a.nop()
    return a


def build_reinject(stock_eboot, out_eboot, verbose=True, ypk_init_addr=0):
    e = bytearray(Path(stock_eboot).read_bytes())

    _assert_word(e, CLEAR_HOOK_SITE_RUNTIME - LOAD_BASE, CLEAR_HOOK_STOCK_WORD,
                 "clear-hook site (addiu v0,zero,1)")
    _assert_word(e, LOOKUP_MISS_HOOK_SITE_RUNTIME - LOAD_BASE, LOOKUP_MISS_HOOK_STOCK_WORD,
                 "override hook site (beqz v0,0x088F80E8)")
    _assert_zero(e, CAVE_INIT, CAVE_INIT_SIZE, "CAVE_INIT")

    CELL_NAMES = ['BUF', 'CNT', 'IDXBYTES', 'LOADEDB', 'BLOBSTART', 'CACHEEND', 'WADDR', 'GEN',
                  'BLOCKID', 'S_FD', 'S_LOADED', 'S_WRITE', 'S_SIZE', 'S_PATH', 'S_TREEV0',
                  'N_CALL', 'N_HIT', 'N_LOAD', 'N_FULL']   # DIAG counters (cumulative)
    dummy = {n: 0 for n in CELL_NAMES}

    # pass 1: size the routines (lui_ori_abs / li are fixed-size, so addrs don't matter)
    load_size = len(_build_load_routine(LOAD_BASE + CAVE_INIT, C=dummy, ypk_init_addr=ypk_init_addr).assemble()) * 4
    override_cave = LOAD_BASE + CAVE_INIT + load_size
    override_size = len(_build_override_routine(override_cave, C=dummy).assemble()) * 4

    def pad4(n):
        return (-n) % 4
    addr = LOAD_BASE + CAVE_INIT + load_size + override_size
    idxname_addr = addr
    addr += len(INDEX_FILENAME) + pad4(len(INDEX_FILENAME))
    template_addr = addr                          # WRITABLE (patched with hex per tag at runtime)
    addr += len(BLOB_TEMPLATE) + pad4(len(BLOB_TEMPLATE))
    hexchars_addr = addr
    addr += len(HEXCHARS) + pad4(len(HEXCHARS))
    blockname_addr = addr
    addr += len(ALLOC_BLOCK_NAME) + pad4(len(ALLOC_BLOCK_NAME))
    cells_base = addr
    C = {n: cells_base + i * 4 for i, n in enumerate(CELL_NAMES)}

    total = (cells_base + len(CELL_NAMES) * 4) - (LOAD_BASE + CAVE_INIT)
    if total > CAVE_INIT_SIZE:
        raise ValueError(f"CAVE_INIT needs {total} bytes but only {CAVE_INIT_SIZE} available")

    # pass 2: real addresses
    lw2 = _build_load_routine(LOAD_BASE + CAVE_INIT, idxname_addr, blockname_addr, C=C,
                              ypk_init_addr=ypk_init_addr).assemble()
    ov2 = _build_override_routine(override_cave, C=C,
                                  template_addr=template_addr, hexchars_addr=hexchars_addr).assemble()
    if len(lw2) * 4 != load_size or len(ov2) * 4 != override_size:
        raise ValueError("internal error: code size changed between passes")

    _write_words(e, CAVE_INIT, lw2)
    _write_words(e, override_cave - LOAD_BASE, ov2)
    _write_bytes(e, idxname_addr - LOAD_BASE, INDEX_FILENAME)
    _write_bytes(e, template_addr - LOAD_BASE, BLOB_TEMPLATE)
    _write_bytes(e, hexchars_addr - LOAD_BASE, HEXCHARS)
    _write_bytes(e, blockname_addr - LOAD_BASE, ALLOC_BLOCK_NAME)
    _write_words(e, cells_base - LOAD_BASE, [0] * len(CELL_NAMES))

    _patch_word(e, CLEAR_HOOK_SITE_RUNTIME - LOAD_BASE, _jword(LOAD_BASE + CAVE_INIT))
    _patch_word(e, LOOKUP_MISS_HOOK_SITE_RUNTIME - LOAD_BASE, _jword(override_cave))

    Path(out_eboot).write_bytes(bytes(e))
    if verbose:
        print(f"bridge v7 (2 hooks, per-file cache / stock SLOT.DAT, no sceIoLseek):")
        print(f"  load {load_size}B @0x{CAVE_INIT:X}, override {override_size}B @0x{override_cave - LOAD_BASE:X}"
              f"  (cave {total}/{CAVE_INIT_SIZE} B)")
        print(f"  hook1 0x{CLEAR_HOOK_SITE_RUNTIME:08X} -> open sovr.idx, alloc {CACHE_SIZE // 1024}KB cache, read tag index")
        print(f"  hook2 0x{LOOKUP_MISS_HOOK_SITE_RUNTIME:08X} -> cached blob, else open/read/close sovr/<hex>.olang")
        print(f"  template@0x{template_addr - LOAD_BASE:X} cells@0x{cells_base - LOAD_BASE:X}")
        print(f"EBOOT -> {out_eboot}   (use with STOCK SLOT.DAT/SLOT.KEY)")
        print(f"Deploy sovr.idx + the sovr/ folder into PSP_GAME/USRDIR/")
    return {'load_size': load_size, 'override_size': override_size, 'cells': C,
            'template_addr': template_addr}


def is_slot_patched(eboot_path):
    """True if this EBOOT already carries the SLOT overflow-cache patch (idempotency guard
    so a re-build doesn't try to re-patch an already-patched EBOOT and trip the stock-site
    assert). Checks whether the clear-hook site holds our jump-to-cave instead of stock."""
    try:
        e = Path(eboot_path).read_bytes()
    except OSError:
        return False
    off = fo(CLEAR_HOOK_SITE_RUNTIME - LOAD_BASE)   # same file-offset mapping as _patch_word
    if off + 4 > len(e):
        return False
    return struct.unpack_from('<I', e, off)[0] == (_jword(LOAD_BASE + CAVE_INIT) & 0xFFFFFFFF)


def build_slot_overflow(slot_dat, slot_key, prebuild_slot, out_dir, eboot_in,
                        out_eboot=None, log=None, dry_run=False):
    """Full partial-native + id-keyed overflow-cache SLOT build (Studio entry point).

    Routes every prebuild page: pages whose Arabic fits are repacked natively into
    SLOT.DAT; oversized pages render their small entities natively and offload only the
    overflow (largest) translated entities to the id-keyed override cache, stubbing them
    in SLOT.DAT with an embedded cache id (unk2 = 0x5A<<24 | id). Filler-language ('other')
    entities on MLG pages are stubbed to make room. English-only SP/MDP scene pages that
    can't fit stay stock.

    Produces in ``out_dir``:  SLOT.DAT, SLOT.KEY, sovr.idx, sovr/<page>/<name>.olang,
    and the patched EBOOT (``out_eboot`` or ``out_dir/EBOOT.BIN``). ``eboot_in`` is the
    decrypted EBOOT to patch — pass the BRIEFING-patched EBOOT to chain both patches
    (SLOT's cave 0x351310+ is disjoint from briefing's 0x350B10..0x351310).

    Returns a stats dict.
    """
    import io, os, shutil, tempfile, zlib, contextlib
    import psp_slot_repack as R
    import make_minimal_olang as MM
    import psp_ypk_overflow as YPKO
    import ypk_ohd

    logf = (lambda m: log(m)) if log else print
    slot_dat = str(slot_dat); slot_key = str(slot_key)
    prebuild_slot = Path(prebuild_slot)
    if (prebuild_slot / "slot").is_dir():
        prebuild_slot = prebuild_slot / "slot"
    out_dir = Path(out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    out_eboot = Path(out_eboot) if out_eboot else (out_dir / "EBOOT.BIN")

    key = R.SlotKey(slot_key)
    dat = open(slot_dat, "rb").read()
    EN = olang.LANG_EN
    a16 = lambda n: (n + 15) & ~15
    RISKY = lambda b: b[:2] == b"SP" or b[:3] == b"MDP"

    def langset(blob):
        fd, tmp = tempfile.mkstemp(suffix=".olang"); os.close(fd)
        try:
            open(tmp, "wb").write(blob)
            return set(x.lang_id for x in olang.read(tmp).references)
        except Exception:
            return None
        finally:
            try: os.unlink(tmp)
            except OSError: pass

    native_mod = Path(tempfile.mkdtemp(prefix="sovr_nm_"))
    (native_mod / "slot").mkdir()
    blobs = []                                   # id-ordered (arabic_bytes, page, name)
    ypk_pool = {}                                # ypk-overflow: full_entity_bytes -> shared id (dedup)
    ypk_companion = []                           #               [(id, full_entity_bytes)]
    n_native = n_partial = n_full = n_stock = 0
    native_ent = cached_ent = 0
    try:
        pre = sorted(int(p.name) for p in prebuild_slot.iterdir()
                     if p.is_dir() and p.name.isdigit())
        for pg in pre:
            if pg >= key.n:
                continue
            try:
                s, e, ih, _, _ = key.entry(pg)
                if e - s <= 0:
                    n_stock += 1; continue
                dec = R.crypt(dat[s:e], key.h0, key.h1, key.h2)
                comp, unc = struct.unpack_from("<II", dec, 8)
                cont = zlib.decompress(dec[16:16 + comp])
                marker, items, tot = R.parse_container(cont)
                budget = len(cont)
                pd = prebuild_slot / str(pg)
                ar = {f.stem: f.read_bytes() for f in pd.glob("*.olang")}
                # Modified .ypk/.ohd for this page, keyed by container filename (hex.ext).
                # These aren't olang and can't ride the id-keyed override cache, so they are
                # overlaid into the NATIVE in-place repack (works as long as the page still fits).
                mod_extra = {}
                for f in pd.iterdir():
                    if not (f.is_file() and f.suffix.lower() in (".ypk", ".ohd")):
                        continue
                    if f.suffix.lower() == ".ohd":
                        mod_extra[f.name.lower()] = f.read_bytes()      # fixed-stride, position-stable
                        continue
                    # .ypk: translated ypk grows and shifts its parts off their stock offsets (the
                    # engine addresses parts as ypk_base+stock_offset), so keep it STOCK-SIZED with
                    # marker+id stubs and offload full parts to ypk_ovr.dat (see ypk overflow hook).
                    stock_ypk = next((it["data"] for it in items
                                      if f"{it['key'] & 0xFFFFFF:06x}.{R.ext_name(it['key'])}".lower()
                                      == f.name.lower()), None)
                    if stock_ypk is None:
                        mod_extra[f.name.lower()] = f.read_bytes()      # not in container — pass through
                        continue
                    new_texts = ypk_ohd.YpkFile("<mem>", f.read_bytes()).texts   # already Form-B
                    mod_extra[f.name.lower()] = YPKO.build_ypk_overflow(
                        bytes(stock_ypk), new_texts, ypk_pool, ypk_companion)   # dedup via shared pool
                risky = any(RISKY(it["data"]) for it in items)
                cls = {}; info = {}; has_tr = False; has_other = False
                for it in items:
                    b = it["data"]
                    if b[:4] != b"RBX\x00":
                        continue
                    nm = f"{it['key'] & 0xFFFFFF:06x}"; ls = langset(b)
                    if ls is None:
                        continue
                    if ls <= {EN}:
                        cls[nm] = "tr_en" if nm in ar else "en"
                        has_tr = has_tr or (nm in ar)
                    else:
                        cls[nm] = "other"; has_other = True
                    info[nm] = (b, ar.get(nm, b))
                if not has_tr and not mod_extra:
                    n_stock += 1; continue
                if risky and not has_other and not mod_extra:
                    n_full += 1; continue        # English-only scene page: leave stock

                def csize(cached):
                    t = R.HDR_SIZE
                    for it in items:
                        b = it["data"]; nm = f"{it['key'] & 0xFFFFFF:06x}"
                        if b[:4] != b"RBX\x00" or nm not in cls:
                            fn = f"{nm}.{R.ext_name(it['key'])}".lower()
                            t += a16(len(mod_extra.get(fn, b))); continue   # modified ypk/ohd size
                        c = cls[nm]
                        if c == "other" or nm in cached:
                            t += a16(len(MM.make_minimal(info[nm][0])))
                        elif c == "tr_en":
                            t += a16(len(info[nm][1]))
                        else:
                            t += a16(len(info[nm][0]))
                    return t

                cached = set()
                for nm, _sz in sorted(((nm, len(info[nm][1]))
                                       for nm, c in cls.items() if c == "tr_en"),
                                      key=lambda x: -x[1]):
                    if csize(cached) <= budget:
                        break
                    cached.add(nm)
                if csize(cached) > budget:
                    n_full += 1; continue        # can't fit even caching all -> stock

                od = native_mod / "slot" / str(pg); od.mkdir()
                for nm, c in cls.items():
                    if nm in cached:
                        cid = len(blobs); blobs.append((info[nm][1], pg, nm))
                        (od / f"{nm}.olang").write_bytes(stub_with_id(info[nm][0], cid))
                        cached_ent += 1
                    elif c == "other":
                        (od / f"{nm}.olang").write_bytes(MM.make_minimal(info[nm][0]))
                    elif c == "tr_en":
                        (od / f"{nm}.olang").write_bytes(info[nm][1])
                        native_ent += 1
                # overlay modified .ypk/.ohd so the native repack folds them into SLOT.DAT
                for fn, nb in mod_extra.items():
                    (od / fn).write_bytes(nb)
                if cached:
                    n_partial += 1
                else:
                    n_native += 1
            except Exception as ex:
                logf(f"  page {pg}: skipped ({ex})"); n_stock += 1

        logf(f"routed: native={n_native} partial-native={n_partial} "
             f"full-cache(English SP/MDP)={n_full} stock={n_stock}")
        logf(f"entities: native(SLOT.DAT)={native_ent} cached(override)={cached_ent}")

        # repack native + partial pages into out_dir/SLOT.DAT (+ SLOT.KEY)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ch = R.repack(slot_dat, slot_key, str(native_mod), str(out_dir),
                          dry_run=dry_run, only_pages=None)
        for l in buf.getvalue().splitlines():
            if "OVERFLOW" in l or "SKIPPED" in l or "fail" in l.lower():
                logf("  ! " + l.strip())
        logf(f"repacked {ch} native page(s) -> {out_dir / 'SLOT.DAT'} (+ SLOT.KEY)")

        if dry_run:
            return {"native": n_native, "partial": n_partial, "stock": n_stock,
                    "full": n_full, "cached": cached_ent, "count": len(blobs),
                    "dry_run": True, "out_dir": str(out_dir)}

        # id-keyed override cache -> out_dir/sovr.idx + out_dir/sovr/<page>/<name>.olang
        r = build_overflow_byid(blobs, str(out_dir), verbose=False)
        logf(f"cache: {r['count']} id-keyed blob(s), biggest {r['biggest']:,} B "
             f"-> {out_dir / 'sovr'}/ (+ sovr.idx)")

        # patch EBOOT (chains on the briefing-patched EBOOT if that's what eboot_in is). When ypk is
        # present, sovr's clear-hook also drives the ypk buffer's EARLY alloc (idempotent) so it lands
        # at a clean-partition edge instead of fragmenting mid-mission module loads.
        build_reinject(str(eboot_in), str(out_eboot), verbose=False,
                       ypk_init_addr=(YPKO.CAVE_INIT_ADDR if ypk_companion else 0))
        logf(f"patched EBOOT: {Path(eboot_in).name} -> {out_eboot} "
             f"(cache {CACHE_SIZE // 1024} KB)")

        # ypk overflow: full-length ypk parts -> out_dir/yo/<id>.b (one file per entity; sceIoLseek is
        # broken here, so NO single-file+seek) + chain the ypk hook onto the just-patched EBOOT (its
        # site 0x089F1FCC + caves 0x08B6C41C/61C are disjoint from briefing/slot).
        ypk_stats = {}
        if ypk_companion:
            ypk_stats = YPKO.write_ypk_blobs(ypk_companion, str(out_dir))
            YPKO.patch_eboot(str(out_eboot), str(out_eboot))
            logf(f"ypk overflow: {ypk_stats['count']} deduped companion file(s) -> {out_dir / 'yo'}/ "
                 f"(biggest {ypk_stats['biggest']:,} B); ypk hook chained onto EBOOT (per-file, no seek)")

        return {"native": n_native, "partial": n_partial, "stock": n_stock,
                "full": n_full, "cached": cached_ent, "count": r["count"],
                "biggest": r["biggest"], "out_dir": str(out_dir),
                "eboot": str(out_eboot), "ypk": ypk_stats}
    finally:
        shutil.rmtree(native_mod, ignore_errors=True)


def main():
    args = sys.argv[1:]
    if len(args) >= 2 and args[0] == 'patch-eboot-reinject':
        build_reinject(args[1], args[2])
        return
    if len(args) >= 2 and args[0] == 'patch-eboot':
        build(args[1], args[2])
        return
    if len(args) >= 2 and args[0] == 'build-files':
        # build-files OUT_DIR slot/  -> writes OUT_DIR/sovr.idx + OUT_DIR/sovr/<hex>.olang for
        # every olang under <prebuild>/slot/<page>/. (page dirs are numeric.)
        out_dir = args[1]
        slot_root = Path(args[2])
        if (slot_root / 'slot').is_dir():
            slot_root = slot_root / 'slot'
        entries = []
        for pd in sorted((p for p in slot_root.iterdir() if p.is_dir() and p.name.isdigit()),
                         key=lambda p: int(p.name)):
            for f in sorted(pd.glob('*.olang')):
                entries.append((0x5D000000 | int(f.stem, 16), str(f)))
        build_overflow_files(entries, out_dir)
        return
    if len(args) >= 2 and args[0] == 'build-dat':
        entries = []
        for spec in args[2:]:
            tag_str, path = spec.split('=', 1)
            entries.append((int(tag_str, 0), path))
        build_overflow_dat(entries, args[1])
        return
    print("Usage:")
    print("  python psp_slot_overflow.py build-files OUT_DIR PREBUILD_DIR   (-> sovr.idx + sovr/)")
    print("  python psp_slot_overflow.py patch-eboot-reinject STOCK_EBOOT.BIN OUT_EBOOT.BIN")
    sys.exit(1)


if __name__ == '__main__':
    main()
