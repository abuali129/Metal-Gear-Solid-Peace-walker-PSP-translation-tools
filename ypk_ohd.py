"""
ypk_ohd.py — self-contained reader/builder for Peace Walker SLOT .ypk (GTT) and .ohd (spirit
subtitle) text, so the studio/pipeline doesn't depend on the MPW_GUI_Tool folder path.

Format logic derived from MPW_GUI_Tool/scripts/text_tool.py (YpkFile / SpiritOhdFile), verified
roundtrip byte-identical on this game's files.

.ypk  : per-line GTT records. English text lives in the fields[5]->[6] slot; the bytes after the
        first NUL (other-language scraps) are preserved as an opaque suffix.  Each English SLOT
        page (page % 6 == 0) holds its own copy.
.ohd  : fixed-stride records, text at +0x4C, stride 0x80, max 0x3F (63) UTF-8 bytes + NUL.

Public helpers (dispatch by extension):
    kind_of(path)            -> 'ypk' | 'ohd' | None
    read_texts(path)         -> list[str]            (the editable English strings)
    build(path, new_texts)   -> bytes                (rebuilt file; len must match read_texts)
    max_utf8_bytes(path)     -> int | None           (per-string cap; 63 for .ohd, None for .ypk)
"""
import struct
from pathlib import Path
from dataclasses import dataclass, field

MAGIC_GTT = 0x00545447


def _u32(data, off):
    return struct.unpack_from("<I", data, off)[0]


def _w32(buf, off, val):
    struct.pack_into("<I", buf, off, val)


def _to_i16(value):
    value &= 0xFFFF
    return value - 0x10000 if value >= 0x8000 else value


def _split_ypk_active_text(raw):
    """(prefix, active_text, suffix): active = bytes before first NUL; suffix = the rest."""
    if not raw:
        return b"", b"", b""
    first_end = raw.find(b"\0")
    if first_end < 0:
        return b"", raw, b""
    return b"", raw[:first_end], (raw[first_end + 1:] if first_end + 1 < len(raw) else b"")


@dataclass
class _YpkLine:
    fields: list
    text: str
    prefix: bytes = b""
    suffix: bytes = b""
    start_field: int = 5
    end_fields: tuple = (6, 7, 8, 9)


@dataclass
class _YpkEntity:
    start: int
    total_length: int
    text_start: int
    lines: list


class YpkFile:
    def __init__(self, path, data):
        self.path = Path(path)
        self.data = bytes(data)
        self.entities = []
        self.texts = []
        self._parse()

    @classmethod
    def read(cls, path):
        return cls(path, Path(path).read_bytes())

    def _parse(self):
        pos = 0
        d = self.data
        while pos < len(d):
            if d[pos:] and all(b == 0 for b in d[pos:]):
                break
            if pos + 16 > len(d) or _u32(d, pos) != MAGIC_GTT:
                raise ValueError(f"{self.path} not a valid .ypk at 0x{pos:X}")
            line_count = _u32(d, pos + 4)
            text_start = _u32(d, pos + 8)
            total_length = _u32(d, pos + 12)
            table_start = pos + 16
            if table_start + line_count * 0x14 > len(d) or pos + text_start > len(d):
                raise ValueError(f"{self.path} invalid .ypk table at 0x{pos:X}")
            lines = []
            for i in range(line_count):
                fields = list(struct.unpack_from("<10h", d, table_start + i * 0x14))
                start = pos + text_start + (fields[5] & 0xFFFF)
                end = pos + text_start + (fields[6] & 0xFFFF)
                if start > end or end > len(d):
                    raise ValueError(f"{self.path} invalid .ypk text offsets at 0x{pos:X}")
                _p, raw, suffix = _split_ypk_active_text(d[start:end])
                text = raw.decode("utf-8", errors="replace").replace("\\n", "\n")
                lines.append(_YpkLine(fields, text, b"", suffix))
                self.texts.append(text)
            self.entities.append(_YpkEntity(pos, total_length, text_start, lines))
            nxt = pos + total_length
            nxt += (16 - nxt % 16) % 16
            if nxt <= pos:
                raise ValueError(f"{self.path} invalid .ypk block length at 0x{pos:X}")
            pos = nxt

    def build(self, new_texts, pad_to_stock=False):
        """Rebuild the .ypk with new_texts (one per original text, in order).

        pad_to_stock (investigation aid): zero-pad each GTT entity back to its ORIGINAL
        total_length so every entity keeps its exact stock byte position — used to test
        whether the game locates multi-part subtitles by a precomputed byte offset (see
        SLOT_BLANK_TEXT_INVESTIGATION.md). Requires every entity's new content to fit within
        its stock size; raises listing any that overflow (their growth would still shift
        following entities, defeating the test)."""
        if len(new_texts) != len(self.texts):
            raise ValueError(f"{self.path} needs {len(self.texts)} texts, got {len(new_texts)}")
        if not pad_to_stock and list(new_texts) == self.texts:
            return self.data
        out = bytearray()
        cursor = 0
        overflow = []
        for ei, entity in enumerate(self.entities):
            line_count = len(entity.lines)
            text_start = max(entity.text_start, 0x10 + 0x14 * line_count)
            block = bytearray(text_start)
            _w32(block, 0, MAGIC_GTT)
            _w32(block, 4, line_count)
            _w32(block, 8, text_start)
            text_offset = 0
            for i, line in enumerate(entity.lines):
                text = new_texts[cursor]
                cursor += 1
                raw_text = text.replace("\r\n", "\n").replace("\r", "\n")
                raw = line.prefix + raw_text.replace("\n", "\\n").encode("utf-8") + b"\0" + line.suffix
                if text_offset + len(raw) > 0xFFFF:
                    raise ValueError(f"{self.path} .ypk text offsets exceeded 16-bit range")
                fields = list(line.fields)
                for fi in range(3, line.start_field + 1):
                    fields[fi] = text_offset
                text_offset += len(raw)
                for fi in line.end_fields:
                    fields[fi] = text_offset
                struct.pack_into("<10h", block, 0x10 + i * 0x14, *[_to_i16(v) for v in fields])
                block.extend(raw)
            _w32(block, 12, len(block))
            if pad_to_stock:
                if len(block) < entity.total_length:
                    block.extend(b"\0" * (entity.total_length - len(block)))
                    _w32(block, 12, entity.total_length)   # report the stock length
                elif len(block) > entity.total_length:
                    overflow.append((ei, len(block), entity.total_length))
            block.extend(b"\0" * ((16 - len(block) % 16) % 16))
            out.extend(block)
        if overflow:
            raise ValueError(
                f"{self.path}: pad_to_stock can't hold {len(overflow)} entit(y/ies) at stock size "
                f"(new>stock, positions would still shift) — trim them. (entity, new, stock): {overflow[:6]}")
        return bytes(out)


class SpiritOhdFile:
    TEXT_OFFSET = 0x4C
    RECORD_STRIDE = 0x80
    TEXT_SIZE = 0x40   # max 63 UTF-8 bytes + NUL

    def __init__(self, path, data):
        self.path = Path(path)
        self.data = bytes(data)
        self.texts = []
        self._parse()

    @classmethod
    def read(cls, path):
        return cls(path, Path(path).read_bytes())

    def _parse(self):
        off = self.TEXT_OFFSET
        while off < len(self.data):
            raw = self.data[off:min(off + self.TEXT_SIZE, len(self.data))]
            end = raw.find(b"\0")
            if end >= 0:
                raw = raw[:end]
            self.texts.append(raw.decode("utf-8", errors="replace"))
            off += self.RECORD_STRIDE

    def build(self, new_texts):
        if len(new_texts) != len(self.texts):
            raise ValueError(f"{self.path} needs {len(self.texts)} texts, got {len(new_texts)}")
        out = bytearray(self.data)
        off = self.TEXT_OFFSET
        for text in new_texts:
            raw = text.encode("utf-8")
            if len(raw) >= self.TEXT_SIZE:
                raise ValueError(
                    f"{self.path}: OHD text is {len(raw)} bytes, max {self.TEXT_SIZE - 1} + NUL")
            block = raw + b"\0" * (self.TEXT_SIZE - len(raw))
            out[off:min(off + self.TEXT_SIZE, len(out))] = block[:max(0, min(self.TEXT_SIZE, len(out) - off))]
            off += self.RECORD_STRIDE
        return bytes(out)


# ── extension dispatch ────────────────────────────────────────────────────────

def kind_of(path):
    ext = Path(path).suffix.lower()
    return {'.ypk': 'ypk', '.ohd': 'ohd'}.get(ext)


def read_texts(path):
    k = kind_of(path)
    if k == 'ypk':
        return YpkFile.read(path).texts
    if k == 'ohd':
        return SpiritOhdFile.read(path).texts
    raise ValueError(f"{path}: not a .ypk/.ohd file")


def build(path, new_texts, pad_to_stock=False):
    k = kind_of(path)
    if k == 'ypk':
        return YpkFile.read(path).build(new_texts, pad_to_stock=pad_to_stock)
    if k == 'ohd':
        return SpiritOhdFile.read(path).build(new_texts)   # ohd is fixed-stride; positions never shift
    raise ValueError(f"{path}: not a .ypk/.ohd file")


def max_utf8_bytes(path):
    """Per-string byte cap, or None if unbounded."""
    return (SpiritOhdFile.TEXT_SIZE - 1) if kind_of(path) == 'ohd' else None
