"""
stagedat.py — read/repack Peace Walker STAGEDAT.PDT (PS3).

Format (from PeaceWalkerTools StageData.cs + DecryptionUtility.cs; cipher is the SAME
LCG keystream as SLOT.DAT crypt_page, KEY_CONST 0x02E90EDD):

  +0x00  3 x int32  hash keys (k1,k2,k3) -- PLAINTEXT
  +0x0C  20 B       encrypted header: Unknown1/2/3 (u32), EntityCount (u16) @+12,
                    flag u16 @+14 (=5), LookupStart (int32) @+16
  +0x20  entity table : EntityCount x 12 B (Size, Hash, Position)
  +LookupStart        : lookup table : EntityCount x 16 B (Key, Index, Unk1, Unk2)
  + entities          : at each Position -> [decompSize int32] + zlib(data), all encrypted

Keystream: the 20B header + entity table + lookup table are ONE continuous stream from the
initial key_a; EACH entity blob is its own stream restarting from the initial key_a.
"""
import struct, zlib, glob, os
from pathlib import Path

KEY_CONST = 0x02E90EDD
M32 = 0xFFFFFFFF


def derive_keys(k1, k2, k3):
    h0 = (k1 ^ k2) & M32
    key_a = (h0 | (((h0 ^ 0x6576) << 16) & M32)) & M32     # Hash.High
    key_b = (h0 * (k3 & M32)) & M32                         # Hash.Low
    return key_a, key_b


def crypt(buf, offset, length, key_a, key_b):
    """XOR keystream in place over buf[ (offset+3)&~3 : +(length&~3) ]; returns advanced key_a.
    Mirrors DecryptionUtility.Decrypt exactly (4-byte words; tail 1-3 bytes untouched)."""
    pos = (offset + 3) & ~3
    length &= ~3
    while length > 0:
        nxt = (key_b + key_a * KEY_CONST) & M32
        v = struct.unpack_from('<I', buf, pos)[0] ^ key_a
        struct.pack_into('<I', buf, pos, v & M32)
        key_a = nxt
        pos += 4
        length -= 4
    return key_a


class StageDat:
    def __init__(self, path):
        self.path = Path(path)
        self.raw = bytearray(Path(path).read_bytes())
        self._parse()

    def _parse(self):
        d = self.raw
        self.k1, self.k2, self.k3 = struct.unpack_from('<iii', d, 0)
        key_a, key_b = derive_keys(self.k1, self.k2, self.k3)
        self.key_a0, self.key_b = key_a, key_b
        hdr = bytearray(d[12:32])
        key_a = crypt(hdr, 0, 20, key_a, key_b)
        self.unk1, self.unk2, self.unk3 = struct.unpack_from('<III', hdr, 0)
        self.entity_count = struct.unpack_from('<H', hdr, 12)[0]
        self.flag = struct.unpack_from('<H', hdr, 14)[0]
        self.lookup_start = struct.unpack_from('<i', hdr, 16)[0]

        et = bytearray(d[32:32 + self.entity_count * 12])
        key_a = crypt(et, 0, len(et), key_a, key_b)
        self.entities = [list(struct.unpack_from('<III', et, i * 12))   # [Size, Hash, Position]
                         for i in range(self.entity_count)]

        lt = bytearray(d[self.lookup_start:self.lookup_start + self.entity_count * 16])
        key_a = crypt(lt, 0, len(lt), key_a, key_b)
        self.lookups = [list(struct.unpack_from('<IIII', lt, i * 16))   # [Key, Index, Unk1, Unk2]
                        for i in range(self.entity_count)]

    def decompress_entity(self, idx):
        size, _hash, pos = self.entities[idx]
        blob = bytearray(self.raw[pos:pos + size])
        ka = crypt(blob, 0, 4, self.key_a0, self.key_b)
        crypt(blob, 4, size - 4, ka, self.key_b)
        return zlib.decompress(bytes(blob[4:]))

    def find(self, hash_val):
        for i, e in enumerate(self.entities):
            if e[1] == (hash_val & M32):
                return i
        return -1

    def repack(self, entities_dir, out_path, replace=None, level=6):
        """Rebuild STAGEDAT.PDT from the extracted entity files in entities_dir
        (named <Hash:08X>.<ext>, single-extension). `replace`: optional
        {hash:int -> decompressed bytes} to override specific entities
        (e.g. the modded 1341FA44.dar). Entities are 16-aligned like the original."""
        replace = replace or {}
        ec = self.entity_count
        lookup_start = 32 + ec * 12
        data_start = (lookup_start + ec * 16 + 15) & ~15
        out = bytearray(data_start)
        new_ents = []
        cur = data_start
        for _size, h, _old in self.entities:
            data = replace.get(h)
            if data is None:
                cands = [c for c in glob.glob(os.path.join(entities_dir, "%08X.*" % h))
                         if os.path.isfile(c) and os.path.basename(c).count('.') == 1]
                if not cands:
                    raise FileNotFoundError("entity %08X not found in %s" % (h, entities_dir))
                data = Path(cands[0]).read_bytes()
            blob = bytearray(struct.pack('<i', len(data)) + zlib.compress(bytes(data), level))
            ka = crypt(blob, 0, 4, self.key_a0, self.key_b)
            crypt(blob, 4, len(blob) - 4, ka, self.key_b)
            if len(out) < cur:
                out.extend(b'\0' * (cur - len(out)))
            out.extend(blob)
            new_ents.append((len(blob), h, cur))
            cur = (len(out) + 15) & ~15
        struct.pack_into('<iii', out, 0, self.k1, self.k2, self.k3)
        key_a, key_b = self.key_a0, self.key_b
        hdr = bytearray(20)
        struct.pack_into('<IIIHHi', hdr, 0, self.unk1 & M32, self.unk2 & M32, self.unk3 & M32,
                         ec, self.flag, lookup_start)
        key_a = crypt(hdr, 0, 20, key_a, key_b); out[12:32] = hdr
        et = bytearray(ec * 12)
        for i, (s, h, p) in enumerate(new_ents):
            struct.pack_into('<III', et, i * 12, s & M32, h & M32, p & M32)
        key_a = crypt(et, 0, len(et), key_a, key_b); out[32:32 + ec * 12] = et
        lt = bytearray(ec * 16)
        for i, (k, idx, u1, u2) in enumerate(self.lookups):
            struct.pack_into('<IIII', lt, i * 16, k & M32, idx & M32, u1 & M32, u2 & M32)
        key_a = crypt(lt, 0, len(lt), key_a, key_b); out[lookup_start:lookup_start + ec * 16] = lt
        Path(out_path).write_bytes(out)
        return len(out)

    def patch(self, replace, out_path, level=6):
        """Faithful rebuild: copy every original entity blob byte-for-byte EXCEPT those whose
        hash is in `replace` ({hash:int -> new DECOMPRESSED bytes}), which get recompressed.
        Only the changed entities differ from the original; the directory is recomputed.
        This is the path for translation: replace={0x1341FA44: modded_dar_bytes}."""
        ec = self.entity_count
        lookup_start = 32 + ec * 12
        data_start = (lookup_start + ec * 16 + 15) & ~15
        out = bytearray(data_start)
        new_ents = []
        cur = data_start
        for size, h, oldpos in self.entities:
            if h in replace:
                data = replace[h]
                blob = bytearray(struct.pack('<i', len(data)) + zlib.compress(bytes(data), level))
                ka = crypt(blob, 0, 4, self.key_a0, self.key_b)
                crypt(blob, 4, len(blob) - 4, ka, self.key_b)
            else:
                blob = self.raw[oldpos:oldpos + size]          # original encrypted blob, untouched
            if len(out) < cur:
                out.extend(b'\0' * (cur - len(out)))
            out.extend(blob)
            new_ents.append((len(blob), h, cur))
            cur = (len(out) + 15) & ~15
        struct.pack_into('<iii', out, 0, self.k1, self.k2, self.k3)
        key_a, key_b = self.key_a0, self.key_b
        hdr = bytearray(20)
        struct.pack_into('<IIIHHi', hdr, 0, self.unk1 & M32, self.unk2 & M32, self.unk3 & M32,
                         ec, self.flag, lookup_start)
        key_a = crypt(hdr, 0, 20, key_a, key_b); out[12:32] = hdr
        et = bytearray(ec * 12)
        for i, (s, h, p) in enumerate(new_ents):
            struct.pack_into('<III', et, i * 12, s & M32, h & M32, p & M32)
        key_a = crypt(et, 0, len(et), key_a, key_b); out[32:32 + ec * 12] = et
        lt = bytearray(ec * 16)
        for i, (k, idx, u1, u2) in enumerate(self.lookups):
            struct.pack_into('<IIII', lt, i * 16, k & M32, idx & M32, u1 & M32, u2 & M32)
        key_a = crypt(lt, 0, len(lt), key_a, key_b); out[lookup_start:lookup_start + ec * 16] = lt
        Path(out_path).write_bytes(out)
        return len(out)


if __name__ == '__main__':
    import sys
    pdt = sys.argv[1] if len(sys.argv) > 1 else r"C:\Users\HP\Downloads\rpcs3-v0.0.40\dev_hdd0\game\NPUB30611\USRDIR\MLG\disc0_rel\STAGEDAT.PDT"
    sd = StageDat(pdt)
    print("hashkeys: %08x %08x %08x" % (sd.k1 & M32, sd.k2 & M32, sd.k3 & M32))
    print("EntityCount=%d  flag=%d  LookupStart=0x%x (expect 0x%x)"
          % (sd.entity_count, sd.flag, sd.lookup_start, 32 + sd.entity_count * 12))
    pos = [e[2] for e in sd.entities]
    print("positions ascending:", all(pos[i] <= pos[i+1] for i in range(len(pos)-1)),
          " all 4-aligned:", all(p % 4 == 0 for p in pos),
          " 16-aligned:", all(p % 16 == 0 for p in pos),
          " max end <= file:", max(e[2]+e[0] for e in sd.entities) <= len(sd.raw))
    # strongest check: decode entity 1341FA44 and compare to the PeaceWalkerTools .dar extract
    i = sd.find(0x1341FA44)
    print("entity 1341FA44 at idx", i, " size", sd.entities[i][0] if i >= 0 else None)
    if i >= 0:
        got = sd.decompress_entity(i)
        ref_path = r"C:\MGSPWclaude\tools\STAGEDAT_pdt\1341FA44.dar"
        ref = Path(ref_path).read_bytes() if os.path.exists(ref_path) else None
        print("decompressed %d bytes; matches extracted .dar: %s"
              % (len(got), ref is not None and got == ref))

    # repack roundtrip: rebuild from STAGEDAT_pdt, re-parse, verify a sample entity decodes the same
    ent_dir = r"C:\MGSPWclaude\tools\STAGEDAT_pdt"
    test_out = r"C:\MGSPWclaude\tools\_stagedat_roundtrip.PDT"
    print("\n-- repack roundtrip --")
    try:
        n = sd.repack(ent_dir, test_out)
        sd2 = StageDat(test_out)
        ok_struct = (sd2.entity_count == sd.entity_count and sd2.lookup_start == sd.lookup_start)
        j = sd2.find(0x1341FA44)
        ok_entity = (j >= 0 and sd2.decompress_entity(j) == sd.decompress_entity(sd.find(0x1341FA44)))
        print("repacked %d bytes (orig %d); struct ok: %s; entity 1341FA44 matches: %s"
              % (n, len(sd.raw), ok_struct, ok_entity))
    except Exception as e:
        import traceback; traceback.print_exc()
    finally:
        if os.path.exists(test_out):
            os.remove(test_out)

    # patch mode: replace 1341FA44 with grown data, copy every other entity byte-for-byte
    print("\n-- patch mode --")
    test_out2 = r"C:\MGSPWclaude\tools\_stagedat_patch.PDT"
    try:
        idx = sd.find(0x1341FA44)
        grown = sd.decompress_entity(idx) + b'\x00' * 4096      # simulate translation growth
        n = sd.patch({0x1341FA44: grown}, test_out2)
        sd3 = StageDat(test_out2)
        j = sd3.find(0x1341FA44)
        ok_repl = (sd3.decompress_entity(j) == grown)
        k = 0 if sd.entities[0][1] != 0x1341FA44 else 1          # an entity before the change
        s0, h0, p0 = sd.entities[k]; s1, h1, p1 = sd3.entities[k]
        ok_copy = (h0 == h1 and s0 == s1 and sd.raw[p0:p0 + s0] == sd3.raw[p1:p1 + s1])
        print("patched %d bytes (orig %d); replaced grew+matches: %s; unchanged entity byte-identical: %s"
              % (n, len(sd.raw), ok_repl, ok_copy))
    except Exception:
        import traceback; traceback.print_exc()
    finally:
        if os.path.exists(test_out2):
            os.remove(test_out2)
