"""Structural PDF probe, run as a separate process: ``python -I -m core.ingest._probe``.

This is PROCESS SEPARATION ONLY. It is not a sandbox: it gives no network isolation, no filesystem
isolation and no privilege reduction (design record, Q2a). It contains hangs, crashes and, on
Linux, runaway memory.

Protocol: stdin carries one JSON line (path, limits, whether a password follows), then the raw
password bytes. stdout carries one small JSON object with fixed keys. Nothing else is written.

Only cross-reference and object streams are decoded (by the PDF library, which needs them to
resolve objects), and only when Flate is their sole filter. Page content, images, fonts and
attachments are never decoded.
"""

from __future__ import annotations

import json
import logging
import math
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

# Keys or /S, /Subtype, /Type values that mean active or embedded content (OD-10).
FORBIDDEN: Final = frozenset(
    {
        "/JavaScript",
        "/JS",
        "/Launch",
        "/SubmitForm",
        "/ImportData",
        "/GoToR",
        "/GoToE",
        "/Rendition",
        "/Movie",
        "/Sound",
        "/Screen",
        "/RichMedia",
        "/RichMediaContent",
        "/3D",
        "/EmbeddedFile",
        "/EmbeddedFiles",
        "/EF",
        "/FileAttachment",
        "/XFA",
        "/OpenAction",
        "/AA",
    }
)
RECURSION_LIMIT: Final = 200  # a backstop for the library; our own depth checks are iterative


class Rejected(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Warnings(logging.Handler):
    """Any library warning means the reader had to guess: the inspection is not conclusive."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.seen = False

    def emit(self, record: logging.LogRecord) -> None:
        self.seen = True


def _limit_resources(request: dict[str, Any]) -> None:
    deadline = math.ceil(request["timeout"]) + 2  # in case the parent dies without killing us
    try:
        import resource
        import signal
    except ImportError:  # Windows: no rlimits; a timer thread is the self-deadline
        import os
        import threading

        timer = threading.Timer(deadline, os._exit, (3,))
        timer.daemon = True
        timer.start()
        return
    signal.alarm(deadline)
    wanted = [(resource.RLIMIT_CPU, math.ceil(request["timeout"]) + 1)]
    if sys.platform.startswith("linux"):
        wanted.append((resource.RLIMIT_AS, request["memory"]))
    for kind, value in wanted:
        _, hard = resource.getrlimit(kind)
        if hard != resource.RLIM_INFINITY:
            value = min(value, hard)
        resource.setrlimit(kind, (value, value))  # a failure here fails the probe


def _encryption_label(encrypt: Any) -> str:
    """One of the supported labels, or ``unsupported`` is raised."""
    version = encrypt.get("/V", 0)
    if encrypt.get("/Filter") == "/Standard":
        if version == 1:
            return "rc4-40"
        if version == 2:
            return "rc4-128" if int(encrypt.get("/Length", 40)) > 40 else "rc4-40"
        if version in (4, 5):
            name = encrypt.get("/StmF", "/Identity")
            if name == encrypt.get("/StrF", "/Identity"):
                method = encrypt.get("/CF", {}).get(name, {}).get("/CFM")
                labels = (
                    {"/V2": "rc4-128", "/AESV2": "aes-128"}
                    if version == 4
                    else {"/AESV3": "aes-256"}
                )
                if method in labels:
                    return labels[method]
    raise Rejected("unsupported_encryption")


def _scan(value: Any, max_depth: int) -> None:
    """Examine one object and its direct children. References are checked as their own objects,
    except for the values that name a type or action, which are resolved here."""
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

    stack: list[tuple[Any, int]] = [(value, 1)]  # depth counts nested containers
    while stack:
        item, depth = stack.pop()
        if depth > max_depth and isinstance(item, DictionaryObject | ArrayObject):
            raise Rejected("incomplete")
        if isinstance(item, DictionaryObject):
            for key, child in dict.items(item):
                if key in FORBIDDEN:
                    raise Rejected("active_content")
                if key in ("/S", "/Subtype", "/Type"):
                    named = child.get_object() if isinstance(child, IndirectObject) else child
                    if isinstance(named, str) and named in FORBIDDEN:
                        raise Rejected("active_content")
                stack.append((child, depth + 1))
        elif isinstance(item, ArrayObject):
            stack.extend((child, depth + 1) for child in list.__iter__(item))


def _is_flate_only(stream: Any) -> bool:
    filters = stream.get("/Filter")
    if filters is None:
        return True
    if isinstance(filters, list):
        return all(name == "/FlateDecode" for name in filters)
    return bool(filters == "/FlateDecode")


@contextmanager
def _structural_decoding_only() -> Iterator[list[bool]]:
    """Refuse, before it happens, any decode that is not a Flate-only /XRef or /ObjStm stream.

    The library decodes cross-reference streams while opening the file, so checking afterwards is
    too late. It may swallow the exception, so the yielded list records that one was raised.
    """
    from pypdf.generic import EncodedStreamObject

    original = EncodedStreamObject.get_data
    refused: list[bool] = []

    def guarded(stream: Any) -> Any:
        if stream.get("/Type") not in ("/XRef", "/ObjStm") or not _is_flate_only(stream):
            refused.append(True)
            raise Rejected("incomplete")
        return original(stream)

    EncodedStreamObject.get_data = guarded  # type: ignore[assignment, method-assign]
    try:
        yield refused
    finally:
        EncodedStreamObject.get_data = original  # type: ignore[method-assign]


def _in_use(reader: Any) -> list[tuple[int, int]]:
    """Every object the file declares, rejecting entries that readers would resolve differently.

    An offset that is also marked free (a hybrid file whose table hides an /XRefStm entry) is
    ``null`` to this library and a real object to a PDF 1.5 viewer, so it cannot be inspected.
    """
    found: list[tuple[int, int]] = []
    for generation, table in reader.xref.items():
        free = reader.xref_free_entry.get(generation, {})
        if any(free.get(number, False) for number in table):
            raise Rejected("incomplete")
        found += [(number, generation) for number in table]
    return found + [(number, 0) for number in reader.xref_objStm]


def _check_object_streams(reader: Any, max_depth: int) -> None:
    """Filters and /Extends chains of object streams, before anything inside them is resolved."""
    from pypdf.generic import IndirectObject

    for number in {entry[0] for entry in reader.xref_objStm.values()}:
        stream = reader.get_object(IndirectObject(number, 0, reader))
        seen = {number}
        while True:
            if stream is None or not _is_flate_only(stream):
                raise Rejected("incomplete")
            parent = dict.get(stream, "/Extends")
            if parent is None:
                break
            if not isinstance(parent, IndirectObject) or parent.idnum in seen:
                raise Rejected("incomplete")
            seen.add(parent.idnum)
            if len(seen) > max_depth:
                raise Rejected("incomplete")
            stream = parent.get_object()


def _count_pages(reader: Any, max_pages: int, max_depth: int) -> int:
    from pypdf.generic import IndirectObject

    root_reference = reader.trailer["/Root"].raw_get("/Pages")
    root = root_reference.get_object()
    stack: list[tuple[Any, int]] = [(root_reference, 0)]
    visited: set[tuple[int, int]] = set()
    pages = 0
    while stack:
        reference, depth = stack.pop()
        if depth > max_depth or not isinstance(reference, IndirectObject):
            raise Rejected("incomplete")
        identity = (reference.idnum, reference.generation)
        if identity in visited:
            raise Rejected("incomplete")
        visited.add(identity)
        node: Any = reference.get_object()
        kind = node.get("/Type")
        if kind == "/Page":
            pages += 1
            if pages > max_pages:
                raise Rejected("page_limit")
        elif kind == "/Pages":
            stack.extend((child, depth + 1) for child in list.__iter__(node["/Kids"]))
        else:
            raise Rejected("incomplete")
    if pages == 0 or root.get("/Count") != pages:
        raise Rejected("incomplete")
    return pages


def inspect(request: dict[str, Any], password: bytes | None) -> dict[str, Any]:
    try:
        import pypdf
        from pypdf.generic import IndirectObject
    except ImportError:
        raise Rejected("reader_unavailable") from None

    max_objects, max_depth = request["max_objects"], request["max_depth"]
    warnings = _Warnings()
    logger = logging.getLogger("pypdf")
    logger.addHandler(warnings)
    logger.propagate = False
    sys.setrecursionlimit(RECURSION_LIMIT)

    with open(request["path"], "rb") as handle:
        handle.seek(0, 2)
        handle.seek(max(0, handle.tell() - 65536))
        # Best effort only: the declared size can lie. The real count follows below.
        if any(int(n) > max_objects for n in re.findall(rb"/Size\s+(\d{1,12})", handle.read())):
            raise Rejected("incomplete")
        handle.seek(0)

        with _structural_decoding_only() as refused:
            reader = pypdf.PdfReader(handle, strict=True)
            encryption = "none"
            if reader.is_encrypted:
                encryption = _encryption_label(reader.trailer["/Encrypt"].get_object())
                if encryption.startswith("aes"):
                    try:
                        import cryptography  # noqa: F401
                    except ImportError:
                        raise Rejected("unsupported_encryption") from None
                if password is None:
                    raise Rejected("password_required")
                if not reader.decrypt(password.decode("utf-8")):
                    raise Rejected("wrong_password")

            in_use = _in_use(reader)
            if len(in_use) > max_objects:
                raise Rejected("incomplete")
            _check_object_streams(reader, max_depth)
            pages = _count_pages(reader, request["max_pages"], max_depth)

            _scan(reader.trailer, max_depth)
            for number, generation in in_use:
                if number == 0:
                    continue
                value = reader.get_object(IndirectObject(number, generation, reader))
                if value is None:
                    raise Rejected("incomplete")
                _scan(value, max_depth)

    if warnings.seen or refused:
        raise Rejected("incomplete")
    return {"status": "ok", "pages": pages, "encryption": encryption}


def main() -> None:
    try:
        request = json.loads(sys.stdin.buffer.readline())
        secret = sys.stdin.buffer.read(2048)
        _limit_resources(request)
        password = secret if request["has_password"] else None
        try:
            answer = inspect(request, password)
        except Rejected as exc:
            answer = {"status": "rejected", "code": exc.code}
        except Exception as exc:  # anything unexplained is never "clean"
            unsupported = type(exc).__name__ in ("DependencyError", "NotImplementedError")
            code = "unsupported_encryption" if unsupported else "incomplete"
            answer = {"status": "rejected", "code": code}
        sys.stdout.write(json.dumps(answer))
        sys.stdout.flush()
    except BaseException:
        sys.exit(2)  # no traceback: it could name a path or carry document text


if __name__ == "__main__":
    main()
