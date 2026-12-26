"""Stdlib-only builder of small synthetic PDFs, including hostile ones (T-008).

Every byte is generated here; nothing comes from a real document. Objects are given as a mapping
of object number to body bytes; object 1 is the catalog unless stated otherwise.
"""

from __future__ import annotations

import zlib
from collections.abc import Mapping

CATALOG = b"<< /Type /Catalog /Pages 2 0 R >>"


def base_objects(pages: int = 1) -> dict[int, bytes]:
    """Catalog (1), page tree (2) and ``pages`` blank pages (3 onwards)."""
    kids = b" ".join(b"%d 0 R" % (3 + i) for i in range(pages))
    objects = {1: CATALOG, 2: b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, pages)}
    for i in range(pages):
        objects[3 + i] = b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>"
    return objects


def stream(dictionary: bytes, data: bytes) -> bytes:
    """A stream object body. ``dictionary`` is the dictionary content without /Length."""
    return b"<< %s /Length %d >>\nstream\n%s\nendstream" % (dictionary, len(data), data)


def classic(
    objects: Mapping[int, bytes], *, size: int | None = None, startxref_shift: int = 0
) -> bytes:
    """A PDF with a classic cross-reference table."""
    out = bytearray(b"%PDF-1.7\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        offsets[number] = len(out)
        out += b"%d 0 obj\n%s\nendobj\n" % (number, objects[number])
    top = max(objects) + 1
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % top
    for number in range(1, top):
        if number in offsets:
            out += b"%010d 00000 n \n" % offsets[number]
        else:
            out += b"0000000000 00000 f \n"
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (top if size is None else size)
    out += b"startxref\n%d\n%%%%EOF\n" % (xref_at + startxref_shift)
    return bytes(out)


def compressed(
    objects: Mapping[int, bytes],
    *,
    packed: tuple[int, ...] | None = None,
    objstm_filter: bytes = b"/FlateDecode",
    objstm_data: bytes | None = None,
    objstm_extra: bytes = b"",
) -> bytes:
    """A PDF with one object stream and a cross-reference stream.

    ``packed`` names the objects stored inside the object stream (default: every non-stream
    object). ``objstm_data`` replaces the encoded object stream bytes (bombs, bad filters).
    """
    if packed is None:
        packed = tuple(n for n in sorted(objects) if b"stream\n" not in objects[n])
    top = max(objects)
    objstm_no, xref_no = top + 1, top + 2
    header, body = bytearray(), bytearray()
    for number in packed:
        header += b"%d %d " % (number, len(body))
        body += objects[number] + b"\n"
    encoded = zlib.compress(bytes(header + body)) if objstm_data is None else objstm_data

    out = bytearray(b"%PDF-1.7\n")
    offsets: dict[int, int] = {}
    for number in sorted(objects):
        if number not in packed:
            offsets[number] = len(out)
            out += b"%d 0 obj\n%s\nendobj\n" % (number, objects[number])
    offsets[objstm_no] = len(out)
    dictionary = b"/Type /ObjStm /N %d /First %d /Filter %s %s" % (
        len(packed),
        len(header),
        objstm_filter,
        objstm_extra,
    )
    out += b"%d 0 obj\n%s\nendobj\n" % (objstm_no, stream(dictionary, encoded))
    offsets[xref_no] = len(out)

    rows = bytearray()
    for number in range(xref_no + 1):
        if number in offsets:
            kind, second, third = 1, offsets[number], 0
        elif number in packed:
            kind, second, third = 2, objstm_no, packed.index(number)
        else:
            kind, second, third = 0, 0, 0
        rows += bytes([kind]) + second.to_bytes(4, "big") + third.to_bytes(2, "big")
    dictionary = b"/Type /XRef /Size %d /W [1 4 2] /Root 1 0 R /Filter /FlateDecode" % (xref_no + 1)
    out += b"%d 0 obj\n%s\nendobj\n" % (xref_no, stream(dictionary, zlib.compress(bytes(rows))))
    out += b"startxref\n%d\n%%%%EOF\n" % offsets[xref_no]
    return bytes(out)


def with_open_action(name: bytes = b"/JavaScript") -> dict[int, bytes]:
    """A one-page document whose catalog runs an action on open. ``name`` may be #xx-escaped."""
    objects = base_objects()
    objects[1] = b"<< /Type /Catalog /Pages 2 0 R /OpenAction 4 0 R >>"
    objects[4] = b"<< /Type /Action /S %s /JS (app.alert\\(1\\)) >>" % name
    return objects


def flate_bomb(decoded_bytes: int) -> bytes:
    """A small zlib stream that expands to ``decoded_bytes`` zero bytes."""
    compressor = zlib.compressobj(9)
    chunk = bytes(1024 * 1024)
    out = bytearray()
    remaining = decoded_bytes
    while remaining > 0:
        out += compressor.compress(chunk[: min(remaining, len(chunk))])
        remaining -= len(chunk)
    out += compressor.flush()
    return bytes(out)


def nested_array(depth: int) -> bytes:
    return b"[" * depth + b"]" * depth
