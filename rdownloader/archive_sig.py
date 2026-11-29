"""Content signatures for 7z and zip archives, so repacked archives count as current.

The site sometimes repacks an archive: the member files are byte-for-byte the
same, but the container differs (other compressor, header layout, timestamps),
so the size-first compare reports an ``Update`` although nothing changed.

:func:`signature_from_source` reads only what is needed to list the members
(name, uncompressed size and CRC32) of a 7z or zip archive. It is pure stdlib:
LZMA and LZMA2 headers are decoded with :mod:`lzma`; zip uses the central
directory (and the ZIP64 records when a file is large). Anything else returns
``None``.

Every entry point returns ``None`` instead of raising for unsupported, corrupt,
truncated or encrypted input, so a caller can keep the ``Update`` status.

Sources only need ``size`` and ``read_at(offset, length) -> bytes``:

* :class:`FileSource` reads a local file;
* :func:`signature_from_url` reads a remote archive with HTTP Range requests
  (at most :data:`MAX_RANGE_REQUESTS` per archive).
"""

from __future__ import annotations

import hashlib
import json
import lzma
import os
import re
import struct
import threading
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from .util import fs_path, write_atomic

SEVEN_ZIP_SIGNATURE = b"7z\xbc\xaf\x27\x1c"
ZIP_LOCAL_SIGNATURE = b"PK\x03\x04"
ZIP_CENTRAL_SIGNATURE = b"PK\x01\x02"
ZIP_EOCD_SIGNATURE = b"PK\x05\x06"
ZIP64_EOCD_SIGNATURE = b"PK\x06\x06"
ZIP64_LOCATOR_SIGNATURE = b"PK\x06\x07"
ZIP_EOCD_SIZE = 22
ZIP64_LOCATOR_SIZE = 20
ZIP64_EOCD_SIZE = 56
SIGNATURE_HEADER_SIZE = 32
#: Largest packed header we are willing to read (real headers are far smaller).
MAX_HEADER_BYTES = 16 * 1024 * 1024
#: Largest decoded header we are willing to produce.
MAX_DECODED_BYTES = 16 * 1024 * 1024
#: Largest zip central directory we are willing to read.
MAX_ZIP_DIRECTORY_BYTES = 64 * 1024 * 1024
#: Files this small are read whole when a server ignores the Range header.
SMALL_WHOLE_FILE = 256 * 1024
#: The tail of the archive, where the header normally lives, fetched in one go.
TAIL_BYTES = 64 * 1024
#: Hard cap on HTTP requests per remote archive.
MAX_RANGE_REQUESTS = 3
DIGEST_LENGTH = 16

# 7z property ids (see 7zFormat.txt).
_K_END = 0x00
_K_HEADER = 0x01
_K_ARCHIVE_PROPERTIES = 0x02
_K_ADDITIONAL_STREAMS = 0x03
_K_MAIN_STREAMS = 0x04
_K_FILES_INFO = 0x05
_K_PACK_INFO = 0x06
_K_UNPACK_INFO = 0x07
_K_SUBSTREAMS_INFO = 0x08
_K_SIZE = 0x09
_K_CRC = 0x0A
_K_FOLDER = 0x0B
_K_CODERS_UNPACK_SIZE = 0x0C
_K_NUM_UNPACK_STREAM = 0x0D
_K_EMPTY_STREAM = 0x0E
_K_EMPTY_FILE = 0x0F
_K_ANTI = 0x10
_K_NAME = 0x11
_K_ENCODED_HEADER = 0x17

_CODER_COPY = b"\x00"
_CODER_LZMA = b"\x03\x01\x01"
_CODER_LZMA2 = b"\x21"
_CODER_AES = b"\x06\xf1\x07\x01"


class _Unreadable(Exception):
    """The archive cannot be read for content comparison (never escapes)."""


@dataclass(frozen=True, slots=True)
class Signature:
    """Canonical member list of an archive: (name, size, crc32) per file."""

    members: tuple[tuple[str, int, int | None], ...]
    digest: str


def _digest_of(members: tuple[tuple[str, int, int | None], ...]) -> str:
    lines = []
    for name, size, crc in members:
        crc_text = "" if crc is None else f"{crc:08x}"
        lines.append(f"{name}\t{size}\t{crc_text}")
    blob = "\n".join(lines).encode("utf-8", "surrogatepass")
    return hashlib.sha1(blob).hexdigest()[:DIGEST_LENGTH]


def _make_signature(members: list[tuple[str, int, int | None]]) -> Signature:
    ordered = tuple(sorted(members, key=lambda m: (m[0], m[1],
                                                   -1 if m[2] is None else m[2])))
    return Signature(ordered, _digest_of(ordered))


def same_content(local: Signature | None, remote: Signature | None) -> bool:
    """True when both archives list identical members with known CRCs.

    A member without a CRC cannot prove identical content, so it never counts.
    """
    if local is None or remote is None:
        return False
    if local.members != remote.members:
        return False
    return all(crc is not None for _name, _size, crc in local.members)


# --------------------------------------------------------------------------- #
# Byte-level reader for 7z header structures.
# --------------------------------------------------------------------------- #
class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def byte(self) -> int:
        if self.pos >= len(self.data):
            raise _Unreadable("header truncated")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def take(self, count: int) -> bytes:
        if count < 0 or self.pos + count > len(self.data):
            raise _Unreadable("header truncated")
        chunk = self.data[self.pos:self.pos + count]
        self.pos += count
        return chunk

    def rest(self) -> bytes:
        chunk = self.data[self.pos:]
        self.pos = len(self.data)
        return chunk

    def number(self) -> int:
        """7z variable-length UINT64."""
        first = self.byte()
        mask = 0x80
        value = 0
        for index in range(8):
            if first & mask == 0:
                high = first & (mask - 1)
                return value | (high << (8 * index))
            value |= self.byte() << (8 * index)
            mask >>= 1
        return value  # first byte 0xFF: eight little-endian bytes follow

    def bits(self, count: int) -> list[bool]:
        out: list[bool] = []
        current = 0
        for index in range(count):
            if index % 8 == 0:
                current = self.byte()
            out.append(bool(current & (0x80 >> (index % 8))))
        return out

    def defined(self, count: int) -> list[bool]:
        if self.byte() != 0:
            return [True] * count
        return self.bits(count)

    def digests(self, count: int) -> list[int | None]:
        flags = self.defined(count)
        return [struct.unpack("<I", self.take(4))[0] if flag else None
                for flag in flags]


@dataclass(slots=True)
class _Coder:
    method: bytes
    num_in: int
    num_out: int
    props: bytes


@dataclass(slots=True)
class _Folder:
    coders: list[_Coder]
    bind_pairs: list[tuple[int, int]]          # (in index, out index)
    packed: list[int]                          # in indices fed by pack streams
    unpack_sizes: list[int]                    # one per coder output
    crc: int | None = None

    @property
    def total_out(self) -> int:
        return sum(coder.num_out for coder in self.coders)

    @property
    def main_out(self) -> int:
        bound = {out for _in, out in self.bind_pairs}
        for index in range(self.total_out):
            if index not in bound:
                return index
        raise _Unreadable("folder has no main output")

    @property
    def unpack_size(self) -> int:
        return self.unpack_sizes[self.main_out]


@dataclass(slots=True)
class _Streams:
    pack_pos: int = 0
    pack_sizes: list[int] | None = None
    folders: list[_Folder] | None = None
    #: One (size, crc) per file stream, in archive order.
    substreams: list[tuple[int, int | None]] | None = None


def _folder(reader: _Reader) -> _Folder:
    coders: list[_Coder] = []
    for _ in range(reader.number()):
        flags = reader.byte()
        if flags & 0x80:
            raise _Unreadable("alternative coder methods are not supported")
        method = reader.take(flags & 0x0F)
        num_in, num_out = 1, 1
        if flags & 0x10:
            num_in = reader.number()
            num_out = reader.number()
        props = b""
        if flags & 0x20:
            props = reader.take(reader.number())
        coders.append(_Coder(method, num_in, num_out, props))
    if not coders:
        raise _Unreadable("folder without coders")
    total_in = sum(coder.num_in for coder in coders)
    total_out = sum(coder.num_out for coder in coders)
    if total_out < 1:
        raise _Unreadable("folder without outputs")
    bind_pairs = [(reader.number(), reader.number()) for _ in range(total_out - 1)]
    count_packed = total_in - len(bind_pairs)
    if count_packed < 1:
        raise _Unreadable("folder without packed streams")
    if count_packed == 1:
        bound = {in_index for in_index, _out in bind_pairs}
        packed = [next(index for index in range(total_in) if index not in bound)]
    else:
        packed = [reader.number() for _ in range(count_packed)]
    return _Folder(coders, bind_pairs, packed, [])


def _streams_info(reader: _Reader) -> _Streams:
    streams = _Streams()
    prop = reader.byte()

    if prop == _K_PACK_INFO:
        streams.pack_pos = reader.number()
        count = reader.number()
        sizes = [0] * count
        while True:
            key = reader.byte()
            if key == _K_END:
                break
            if key == _K_SIZE:
                sizes = [reader.number() for _ in range(count)]
            elif key == _K_CRC:
                reader.digests(count)
            else:
                raise _Unreadable("unexpected pack info property")
        streams.pack_sizes = sizes
        prop = reader.byte()

    if prop == _K_UNPACK_INFO:
        if reader.byte() != _K_FOLDER:
            raise _Unreadable("missing folder list")
        folder_count = reader.number()
        if reader.byte() != 0:
            raise _Unreadable("external folder data is not supported")
        folders = [_folder(reader) for _ in range(folder_count)]
        if reader.byte() != _K_CODERS_UNPACK_SIZE:
            raise _Unreadable("missing unpack sizes")
        for folder in folders:
            folder.unpack_sizes = [reader.number() for _ in range(folder.total_out)]
        while True:
            key = reader.byte()
            if key == _K_END:
                break
            if key == _K_CRC:
                for folder, crc in zip(folders, reader.digests(folder_count)):
                    folder.crc = crc
            else:
                raise _Unreadable("unexpected unpack info property")
        streams.folders = folders
        prop = reader.byte()

    if streams.folders is None:
        streams.folders = []
    folders = streams.folders

    if prop == _K_SUBSTREAMS_INFO:
        counts = [1] * len(folders)
        prop = reader.byte()
        if prop == _K_NUM_UNPACK_STREAM:
            counts = [reader.number() for _ in folders]
            prop = reader.byte()
        sizes_per_folder: list[list[int]] = []
        if prop == _K_SIZE:
            for folder, count in zip(folders, counts):
                if count == 0:
                    sizes_per_folder.append([])
                    continue
                listed = [reader.number() for _ in range(count - 1)]
                remainder = folder.unpack_size - sum(listed)
                if remainder < 0:
                    raise _Unreadable("substream sizes exceed folder size")
                sizes_per_folder.append(listed + [remainder])
            prop = reader.byte()
        else:
            for folder, count in zip(folders, counts):
                if count > 1:
                    raise _Unreadable("substream sizes missing")
                sizes_per_folder.append([folder.unpack_size] if count == 1 else [])

        digests: list[int | None] | None = None
        while prop != _K_END:
            if prop != _K_CRC:
                raise _Unreadable("unexpected substream property")
            needed = sum(
                count for folder, count in zip(folders, counts)
                if not (count == 1 and folder.crc is not None))
            digests = reader.digests(needed)
            prop = reader.byte()

        flat: list[tuple[int, int | None]] = []
        cursor = 0
        for folder, count, sizes in zip(folders, counts, sizes_per_folder):
            for size in sizes:
                if count == 1 and folder.crc is not None:
                    flat.append((size, folder.crc))
                else:
                    crc = None
                    if digests is not None:
                        crc = digests[cursor]
                        cursor += 1
                    flat.append((size, crc))
        streams.substreams = flat
        prop = reader.byte()
    elif folders:
        streams.substreams = [(folder.unpack_size, folder.crc) for folder in folders]

    if prop != _K_END:
        raise _Unreadable("unexpected streams info property")
    return streams


def _decode_folder(folder: _Folder, packed: bytes) -> bytes:
    """Decode a single-coder folder; anything more elaborate is unsupported."""
    if len(folder.coders) != 1:
        raise _Unreadable("multi-coder header is not supported")
    coder = folder.coders[0]
    if coder.num_in != 1 or coder.num_out != 1:
        raise _Unreadable("unusual coder layout")
    size = folder.unpack_sizes[0]
    if size > MAX_DECODED_BYTES:
        raise _Unreadable("header too large")

    if coder.method == _CODER_COPY:
        output = packed[:size]
    elif coder.method == _CODER_LZMA:
        props = coder.props
        if len(props) != 5 or props[0] >= 9 * 5 * 5:
            raise _Unreadable("bad LZMA properties")
        value = props[0]
        lc = value % 9
        value //= 9
        lp = value % 5
        pb = value // 5
        dict_size = struct.unpack("<I", props[1:5])[0]
        filters = [{"id": lzma.FILTER_LZMA1,
                    "dict_size": max(4096, min(dict_size, size)),
                    "lc": lc, "lp": lp, "pb": pb}]
        output = _run_lzma(packed, filters, size)
    elif coder.method == _CODER_LZMA2:
        props = coder.props
        if len(props) != 1 or props[0] > 40:
            raise _Unreadable("bad LZMA2 properties")
        code = props[0]
        dict_size = 0xFFFFFFFF if code == 40 else (2 | (code & 1)) << (code // 2 + 11)
        filters = [{"id": lzma.FILTER_LZMA2,
                    "dict_size": max(4096, min(dict_size, size))}]
        output = _run_lzma(packed, filters, size)
    else:
        raise _Unreadable("header coder is not supported")

    if len(output) != size:
        raise _Unreadable("decoded header has the wrong size")
    if folder.crc is not None and zlib.crc32(output) & 0xFFFFFFFF != folder.crc:
        raise _Unreadable("decoded header failed its CRC")
    return output


def _run_lzma(packed: bytes, filters: list[dict], size: int) -> bytes:
    decoder = lzma.LZMADecompressor(lzma.FORMAT_RAW, None, filters)
    return decoder.decompress(packed, max_length=size)


def _decode_streams(source, streams: _Streams) -> bytes:
    """Decode every folder of an encoded header and join the results."""
    folders = streams.folders or []
    sizes = streams.pack_sizes or []
    if not folders:
        raise _Unreadable("encoded header without folders")
    base = SIGNATURE_HEADER_SIZE + streams.pack_pos
    parts: list[bytes] = []
    for pack_index, folder in enumerate(folders):
        if len(folder.packed) != 1 or pack_index >= len(sizes):
            raise _Unreadable("unexpected pack stream layout")
        offset = base + sum(sizes[:pack_index])
        packed = source.read_at(offset, sizes[pack_index])
        if len(packed) != sizes[pack_index]:
            raise _Unreadable("packed header truncated")
        parts.append(_decode_folder(folder, packed))
    return b"".join(parts)


def _files_info(reader: _Reader, substreams: list[tuple[int, int | None]]
                ) -> list[tuple[str, int, int | None]]:
    count = reader.number()
    empty_stream = [False] * count
    empty_file: list[bool] = []
    anti: list[bool] = []
    names: list[str] | None = None
    while True:
        key = reader.byte()
        if key == _K_END:
            break
        size = reader.number()
        body = _Reader(reader.take(size))
        if key == _K_EMPTY_STREAM:
            empty_stream = body.bits(count)
        elif key == _K_EMPTY_FILE:
            empty_file = body.bits(sum(empty_stream))
        elif key == _K_ANTI:
            anti = body.bits(sum(empty_stream))
        elif key == _K_NAME:
            if body.byte() != 0:
                raise _Unreadable("external names are not supported")
            raw = body.rest()
            text = raw.decode("utf-16-le")
            if not text.endswith("\x00") and text:
                raise _Unreadable("unterminated file name")
            names = text.split("\x00")[:-1] if text else []
        # Other properties (times, attributes, ...) are skipped by size.

    if names is None or len(names) != count:
        raise _Unreadable("file names missing")

    members: list[tuple[str, int, int | None]] = []
    empty_index = 0
    stream_index = 0
    for index in range(count):
        name = names[index]
        if empty_stream[index]:
            position = empty_index
            empty_index += 1
            if position < len(anti) and anti[position]:
                continue
            if position < len(empty_file) and empty_file[position]:
                members.append((name, 0, 0))
            # Otherwise an empty stream marks a directory: not a member.
            continue
        if stream_index >= len(substreams):
            raise _Unreadable("more files than data streams")
        size, crc = substreams[stream_index]
        stream_index += 1
        members.append((name, size, crc))
    if stream_index != len(substreams):
        raise _Unreadable("data streams without files")
    return members


def _header(reader: _Reader) -> list[tuple[str, int, int | None]]:
    streams: _Streams | None = None
    files: list[tuple[str, int, int | None]] | None = None
    prop = reader.byte()
    if prop == _K_ARCHIVE_PROPERTIES:
        while reader.byte() != _K_END:
            reader.take(reader.number())
        prop = reader.byte()
    if prop == _K_ADDITIONAL_STREAMS:
        _streams_info(reader)
        prop = reader.byte()
    if prop == _K_MAIN_STREAMS:
        streams = _streams_info(reader)
        prop = reader.byte()
    if prop == _K_FILES_INFO:
        substreams = (streams.substreams or []) if streams is not None else []
        files = _files_info(reader, substreams)
        prop = reader.byte()
    if prop != _K_END:
        raise _Unreadable("unexpected header property")
    for folder in (streams.folders or []) if streams is not None else []:
        if any(coder.method == _CODER_AES for coder in folder.coders):
            raise _Unreadable("encrypted archives are not compared")
    return files or []


def _read_7z_signature(source) -> Signature:  # noqa: ANN001
    if source.size < SIGNATURE_HEADER_SIZE:
        raise _Unreadable("too small to be a 7z archive")
    start = source.read_at(0, SIGNATURE_HEADER_SIZE)
    if len(start) != SIGNATURE_HEADER_SIZE or start[:6] != SEVEN_ZIP_SIGNATURE:
        raise _Unreadable("not a 7z archive")
    start_crc = struct.unpack("<I", start[8:12])[0]
    if zlib.crc32(start[12:32]) & 0xFFFFFFFF != start_crc:
        raise _Unreadable("start header CRC mismatch")
    next_offset, next_size, next_crc = struct.unpack("<QQI", start[12:32])
    if next_size == 0:
        return _make_signature([])
    if next_size > MAX_HEADER_BYTES:
        raise _Unreadable("header too large")
    position = SIGNATURE_HEADER_SIZE + next_offset
    if position + next_size > source.size:
        raise _Unreadable("header lies outside the file")
    raw = source.read_at(position, next_size)
    if len(raw) != next_size or zlib.crc32(raw) & 0xFFFFFFFF != next_crc:
        raise _Unreadable("header truncated or CRC mismatch")

    reader = _Reader(raw)
    for _depth in range(3):
        if reader.data[:1] != bytes([_K_ENCODED_HEADER]):
            break
        reader.byte()
        streams = _streams_info(reader)
        reader = _Reader(_decode_streams(source, streams))
    if reader.byte() != _K_HEADER:
        raise _Unreadable("plain header expected")
    return _make_signature(_header(reader))


# --------------------------------------------------------------------------- #
# Zip central-directory reader (stdlib only, works on local files and ranges).
# --------------------------------------------------------------------------- #
def _zip64_sizes(extra: bytes, size: int, comp_size: int, offset: int,
                 disk: int) -> tuple[int, int, int, int]:
    """Apply the ZIP64 extra field to the sentinel values of one entry."""
    position = 0
    while position + 4 <= len(extra):
        field_id, field_size = struct.unpack_from("<HH", extra, position)
        body = extra[position + 4:position + 4 + field_size]
        position += 4 + field_size
        if field_id != 0x0001:
            continue
        cursor = 0

        def take8() -> int:
            nonlocal cursor
            if cursor + 8 > len(body):
                raise _Unreadable("truncated ZIP64 extra field")
            value = struct.unpack_from("<Q", body, cursor)[0]
            cursor += 8
            return value

        if size == 0xFFFFFFFF:
            size = take8()
        if comp_size == 0xFFFFFFFF:
            comp_size = take8()
        if offset == 0xFFFFFFFF:
            offset = take8()
        if disk == 0xFFFF:
            if cursor + 4 > len(body):
                raise _Unreadable("truncated ZIP64 extra field")
            disk = struct.unpack_from("<I", body, cursor)[0]
    if (size == 0xFFFFFFFF or comp_size == 0xFFFFFFFF
            or offset == 0xFFFFFFFF or disk == 0xFFFF):
        raise _Unreadable("missing ZIP64 extra field")
    return size, comp_size, offset, disk


def _zip_members(directory: bytes, count: int
                 ) -> list[tuple[str, int, int | None]]:
    members: list[tuple[str, int, int | None]] = []
    position = 0
    for _ in range(count):
        if position + 46 > len(directory):
            raise _Unreadable("central directory truncated")
        if directory[position:position + 4] != ZIP_CENTRAL_SIGNATURE:
            raise _Unreadable("central directory entry expected")
        (_made, _needed, flags, _compression, _time, _date,
         crc, comp_size, size, name_len, extra_len, comment_len,
         disk, _internal, external, offset) = struct.unpack_from(
            "<6H3I5H2I", directory, position + 4)
        name_start = position + 46
        extra_start = name_start + name_len
        end = extra_start + extra_len + comment_len
        if end > len(directory):
            raise _Unreadable("central directory entry truncated")
        raw_name = directory[name_start:extra_start]
        extra = directory[extra_start:extra_start + extra_len]
        try:
            name = raw_name.decode("utf-8" if flags & 0x800 else "cp437")
        except UnicodeDecodeError as error:
            raise _Unreadable("bad file name encoding") from error
        if size == 0xFFFFFFFF or comp_size == 0xFFFFFFFF or offset == 0xFFFFFFFF \
                or disk == 0xFFFF:
            size, comp_size, offset, disk = _zip64_sizes(
                extra, size, comp_size, offset, disk)
        position = end
        if name.endswith(("/", "\\")) or external & 0x10:
            continue  # directory entry: not a member
        members.append((name, int(size), int(crc) & 0xFFFFFFFF))
    return members


def _zip64_directory(source, eocd: int) -> tuple[int, int, int]:  # noqa: ANN001
    """Read the ZIP64 EOCD record via its locator; (count, cd_size, cd_offset)."""
    if eocd < ZIP64_LOCATOR_SIZE:
        raise _Unreadable("ZIP64 locator missing")
    locator = source.read_at(eocd - ZIP64_LOCATOR_SIZE, ZIP64_LOCATOR_SIZE)
    if len(locator) != ZIP64_LOCATOR_SIZE \
            or locator[:4] != ZIP64_LOCATOR_SIGNATURE:
        raise _Unreadable("ZIP64 locator missing")
    record_offset = struct.unpack_from("<Q", locator, 8)[0]
    record = source.read_at(record_offset, ZIP64_EOCD_SIZE)
    if len(record) < ZIP64_EOCD_SIZE or record[:4] != ZIP64_EOCD_SIGNATURE:
        raise _Unreadable("ZIP64 end of central directory missing")
    record_size = struct.unpack_from("<Q", record, 4)[0]
    if record_size < ZIP64_EOCD_SIZE - 12:
        raise _Unreadable("ZIP64 end of central directory truncated")
    count = struct.unpack_from("<Q", record, 32)[0]
    cd_size = struct.unpack_from("<Q", record, 40)[0]
    cd_offset = struct.unpack_from("<Q", record, 48)[0]
    return int(count), int(cd_size), int(cd_offset)


def _read_zip_signature(source) -> Signature:  # noqa: ANN001
    if source.size < ZIP_EOCD_SIZE:
        raise _Unreadable("too small to be a zip archive")
    tail_length = min(source.size, TAIL_BYTES)
    tail_start = source.size - tail_length
    tail = source.read_at(tail_start, tail_length)
    if len(tail) != tail_length:
        raise _Unreadable("zip tail truncated")

    index = tail.rfind(ZIP_EOCD_SIGNATURE)
    absolute = -1
    while index >= 0:
        if index + ZIP_EOCD_SIZE <= len(tail):
            comment_len = struct.unpack_from("<H", tail, index + 20)[0]
            if tail_start + index + ZIP_EOCD_SIZE + comment_len == source.size:
                absolute = tail_start + index
                break
        index = tail.rfind(ZIP_EOCD_SIGNATURE, 0, index)
    if absolute < 0:
        raise _Unreadable("end of central directory not found")

    (disk, cd_disk, _entries_disk, count,
     cd_size, cd_offset, _comment_len) = struct.unpack_from(
        "<4H2IH", tail, absolute - tail_start + 4)
    zip64_needed = (disk != 0 or cd_disk != 0 or count == 0xFFFF
                    or cd_size == 0xFFFFFFFF or cd_offset == 0xFFFFFFFF)
    if zip64_needed or absolute >= ZIP64_LOCATOR_SIZE:
        locator = source.read_at(absolute - ZIP64_LOCATOR_SIZE,
                                 ZIP64_LOCATOR_SIZE)
        if locator[:4] == ZIP64_LOCATOR_SIGNATURE:
            count, cd_size, cd_offset = _zip64_directory(source, absolute)
        elif zip64_needed:
            raise _Unreadable("ZIP64 locator missing")
    if cd_size > MAX_ZIP_DIRECTORY_BYTES:
        raise _Unreadable("central directory too large")
    if cd_offset > source.size or cd_offset + cd_size > source.size:
        raise _Unreadable("central directory lies outside the file")
    if count == 0:
        return _make_signature([])
    directory = source.read_at(cd_offset, cd_size)
    if len(directory) != cd_size:
        raise _Unreadable("central directory truncated")
    return _make_signature(_zip_members(directory, count))


def _archive_kind_from_magic(source) -> str:  # noqa: ANN001
    if source.size < 4:
        raise _Unreadable("too small to be an archive")
    start = source.read_at(0, min(source.size, len(SEVEN_ZIP_SIGNATURE)))
    if start[:len(SEVEN_ZIP_SIGNATURE)] == SEVEN_ZIP_SIGNATURE:
        return "7z"
    if start[:4] in (ZIP_LOCAL_SIGNATURE, ZIP_EOCD_SIGNATURE):
        return "zip"
    raise _Unreadable("not a supported archive")


def _read_signature(source) -> Signature:  # noqa: ANN001
    kind = _archive_kind_from_magic(source)
    if kind == "7z":
        return _read_7z_signature(source)
    return _read_zip_signature(source)


def signature_from_source(source) -> Signature | None:  # noqa: ANN001
    """Member signature of the 7z or zip archive behind *source*, or ``None``.

    *source* needs ``size`` and ``read_at(offset, length) -> bytes``.
    Never raises.
    """
    try:
        return _read_signature(source)
    except Exception:  # noqa: BLE001 - unreadable input is an answer, not an error
        return None


class BytesSource:
    """An archive held in memory (used by tests and small remote files)."""

    def __init__(self, data: bytes) -> None:
        self._data = bytes(data)
        self.size = len(self._data)

    def read_at(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset + length > self.size:
            raise _Unreadable("read outside the archive")
        return self._data[offset:offset + length]


class FileSource:
    """A local archive read with seeks; use as a context manager."""

    def __init__(self, path: Path) -> None:
        self._handle = open(fs_path(Path(path)), "rb")
        self.size = os.fstat(self._handle.fileno()).st_size

    def read_at(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset + length > self.size:
            raise _Unreadable("read outside the archive")
        self._handle.seek(offset)
        return self._handle.read(length)

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> FileSource:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def signature_from_file(path: Path) -> Signature | None:
    """Member signature of a local 7z or zip file, or ``None``. Never raises."""
    try:
        with FileSource(path) as source:
            return signature_from_source(source)
    except OSError:
        return None


_CONTENT_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+|\*)$")


class _RangeSource:
    """Reads a remote archive with HTTP Range requests, at most three per file."""

    def __init__(self, client, url: str, total_size: int) -> None:  # noqa: ANN001
        self.client = client
        self.url = url
        self.size = total_size
        self.requests = 0
        self._chunks: list[tuple[int, bytes]] = []
        self._whole: bytes | None = None

    def _fetch(self, start: int, end: int) -> bytes:
        if self.requests >= MAX_RANGE_REQUESTS:
            raise _Unreadable("range request budget used up")
        self.requests += 1
        response = self.client._get(  # noqa: SLF001 - shares the client session and rate limit
            self.url, attempts=2, stream=True,
            headers={"Range": f"bytes={start}-{end}",
                     "Accept-Encoding": "identity"})
        try:
            if response.status_code == 200:
                # The server ignored Range. Only a small file may be taken whole.
                if self.size > SMALL_WHOLE_FILE:
                    raise _Unreadable("server ignores Range requests")
                whole = response.content
                if len(whole) != self.size:
                    raise _Unreadable("whole-file length mismatch")
                self._whole = whole
                return whole[start:end + 1]
            if response.status_code != 206:
                raise _Unreadable(f"HTTP {response.status_code} for a range request")
            match = _CONTENT_RANGE.match(
                str(response.headers.get("Content-Range") or "").strip())
            if not match:
                raise _Unreadable("missing Content-Range")
            if int(match.group(1)) != start:
                raise _Unreadable("server answered a different range")
            total = match.group(3)
            if total != "*" and int(total) != self.size:
                raise _Unreadable("remote file changed size")
            data = response.content
        finally:
            response.close()
        if len(data) != end - start + 1:
            raise _Unreadable("range answer has the wrong length")
        return data

    def prefetch_tail(self) -> None:
        start = max(0, self.size - TAIL_BYTES)
        if self.size > start:
            self._chunks.append((start, self._fetch(start, self.size - 1)))

    def read_at(self, offset: int, length: int) -> bytes:
        if offset < 0 or length < 0 or offset + length > self.size:
            raise _Unreadable("read outside the archive")
        if length == 0:
            return b""
        if self._whole is not None:
            return self._whole[offset:offset + length]
        for start, data in self._chunks:
            if start <= offset and offset + length <= start + len(data):
                return data[offset - start:offset - start + length]
        data = self._fetch(offset, offset + length - 1)
        self._chunks.append((offset, data))
        return data


def signature_from_url(client, url: str,  # noqa: ANN001
                       total_size: int | None) -> Signature | None:
    """Member signature of a remote 7z or zip archive, or ``None``. Never raises.

    Uses ``client._get`` (rate limited, retried, shared session). The tail is
    fetched first: for a zip that contains the EOCD record (and normally the
    central directory); for a 7z it normally covers the header. A ``.zip`` URL
    reads the central directory with one more range request.
    """
    if total_size is None or total_size < 0:
        return None
    try:
        source = _RangeSource(client, url, total_size)
        if source.size > 0:
            source.prefetch_tail()
        kind = _archive_kind_from_name(urlparse(url).path)
        if kind == "zip":
            return _read_zip_signature(source)
        if kind == "7z" and total_size >= SIGNATURE_HEADER_SIZE:
            source.read_at(0, SIGNATURE_HEADER_SIZE)
        return signature_from_source(source)
    except Exception:  # noqa: BLE001 - a failed transfer leaves the row at Update
        return None


def _archive_kind_from_name(name: str) -> str | None:
    lower = os.path.basename(str(name)).lower()
    if lower.endswith(".7z"):
        return "7z"
    if lower.endswith(".zip"):
        return "zip"
    return None


def archive_kind(path: Path | str) -> str | None:
    """``"7z"``, ``"zip"`` or ``None`` for a local path or URL path."""
    if "://" in str(path):
        return _archive_kind_from_name(urlparse(str(path)).path)
    return _archive_kind_from_name(str(path))


def is_archive_pair(local_path: Path | str, remote_url: str) -> bool:
    """True when local and remote are the same supported archive type.

    A ``.7z`` is never compared with a ``.zip`` of the same name.
    """
    local_kind = _archive_kind_from_name(str(local_path))
    remote_kind = _archive_kind_from_name(urlparse(remote_url).path)
    return local_kind is not None and local_kind == remote_kind


def is_7z_pair(local_path: Path | str, remote_url: str) -> bool:
    """True when both the local file and the remote URL are ``.7z`` archives."""
    local_name = os.path.basename(str(local_path)).lower()
    remote_name = os.path.basename(urlparse(remote_url).path).lower()
    return local_name.endswith(".7z") and remote_name.endswith(".7z")


# --------------------------------------------------------------------------- #
# Persistent cache.
# --------------------------------------------------------------------------- #
CACHE_VERSION = 1
CACHE_BATCH = 500


def content_cache_path(cache_root: Path, start_url: str) -> Path:
    """``<cache_root>/content/<sha1 of the start URL>.json``."""
    digest = hashlib.sha1(start_url.encode("utf-8", "surrogatepass")).hexdigest()
    return Path(cache_root) / "content" / f"{digest}.json"


def remote_cache_key(url: str, size: int | None, listing_date: str | None) -> str:
    return f"remote|{url}|{'' if size is None else size}|{listing_date or ''}"


def local_cache_key(path: Path | str, size: int, mtime_ns: int) -> str:
    return f"local|{os.path.abspath(str(path))}|{size}|{mtime_ns}"


def _entry_of(signature: Signature | None) -> dict:
    if signature is None:
        return {"unreadable": True}
    return {"digest": signature.digest,
            "members": [[name, size, crc] for name, size, crc in signature.members]}


def _signature_of(entry: dict) -> tuple[bool, Signature | None]:
    """(usable, signature). A malformed entry is not usable and is recomputed."""
    if entry.get("unreadable") is True:
        return True, None
    members = entry.get("members")
    if not isinstance(members, list):
        return False, None
    parsed: list[tuple[str, int, int | None]] = []
    for item in members:
        if (not isinstance(item, list) or len(item) != 3
                or not isinstance(item[0], str) or not isinstance(item[1], int)
                or not (item[2] is None or isinstance(item[2], int))):
            return False, None
        parsed.append((item[0], item[1], item[2]))
    return True, Signature(tuple(parsed), str(entry.get("digest") or ""))


class SignatureCache:
    """JSON file of signatures for one start URL.

    A corrupt or unreadable file is ignored (the cache starts empty). Writes
    are atomic and happen every :data:`CACHE_BATCH` new entries plus on
    :meth:`flush`.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._entries: dict[str, dict] = {}
        self._pending = 0
        self._dirty = False
        self._load()

    def _load(self) -> None:
        try:
            data = json.loads(fs_path(self.path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
            return
        entries = data.get("entries")
        if isinstance(entries, dict):
            self._entries = {key: value for key, value in entries.items()
                             if isinstance(key, str) and isinstance(value, dict)}

    def get(self, key: str) -> tuple[bool, Signature | None]:
        """(hit, signature). A hit may hold ``None`` for an unreadable archive."""
        with self._lock:
            entry = self._entries.get(key)
        if entry is None:
            return False, None
        usable, signature = _signature_of(entry)
        return usable, signature

    def put(self, key: str, signature: Signature | None) -> None:
        with self._lock:
            self._entries[key] = _entry_of(signature)
            self._dirty = True
            self._pending += 1
            if self._pending >= CACHE_BATCH:
                self._save_locked()

    def flush(self) -> None:
        with self._lock:
            self._save_locked()

    def _save_locked(self) -> None:
        if not self._dirty:
            return
        text = json.dumps({"version": CACHE_VERSION, "entries": self._entries},
                          separators=(",", ":"))
        try:
            fs_path(self.path).parent.mkdir(parents=True, exist_ok=True)
            write_atomic(self.path, text)
        except OSError:
            return  # a failed cache write only costs a recomputation later
        self._dirty = False
        self._pending = 0

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


# --------------------------------------------------------------------------- #
# One archive pair.
# --------------------------------------------------------------------------- #
IDENTICAL = "identical"
DIFFERENT = "different"
UNREADABLE = "unreadable"


def compare_pair(client, cache: SignatureCache, *,  # noqa: ANN001
                 remote_url: str, remote_size: int | None,
                 remote_date: str | None, local_path: Path) -> str:
    """Compare one remote archive with one local archive by member signature.

    Returns :data:`IDENTICAL`, :data:`DIFFERENT` or :data:`UNREADABLE`.
    Each signature is computed once and then served from *cache*. A local and
    remote archive of different types are never compared.
    """
    if not is_archive_pair(local_path, remote_url):
        local_kind = _archive_kind_from_name(str(local_path))
        remote_kind = _archive_kind_from_name(urlparse(remote_url).path)
        if local_kind is not None and remote_kind is not None:
            return UNREADABLE
    try:
        info = fs_path(Path(local_path)).stat()
    except OSError:
        return UNREADABLE

    remote_key = remote_cache_key(remote_url, remote_size, remote_date)
    hit, remote_sig = cache.get(remote_key)
    if not hit:
        remote_sig = signature_from_url(client, remote_url, remote_size)
        cache.put(remote_key, remote_sig)

    local_key = local_cache_key(local_path, info.st_size, info.st_mtime_ns)
    hit, local_sig = cache.get(local_key)
    if not hit:
        local_sig = signature_from_file(Path(local_path))
        cache.put(local_key, local_sig)

    if remote_sig is None or local_sig is None:
        return UNREADABLE
    return IDENTICAL if same_content(local_sig, remote_sig) else DIFFERENT
