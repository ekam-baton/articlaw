"""T-008 dependency gate: rerun the design's version-specific observations (Q2, F13 to F17).

Prints what the installed libraries actually do. It asserts nothing: compare the output of two
environments. All inputs are synthetic and built in memory or in a temporary directory.

Usage: python -I scripts/t008_dependency_gate.py
"""

from __future__ import annotations

import io
import logging
import platform
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "support"))

import hostile_pdf as hp  # noqa: E402
import pypdf  # noqa: E402
import pypdf.filters  # noqa: E402
from pypdf.generic import EncodedStreamObject  # noqa: E402

USER_PHRASE = "synthetic-gate-user"  # documented synthetic value
OWNER_PHRASE = "synthetic-gate-owner"

_READ_ENCRYPTED = """
import io, sys
if sys.argv[2] == "block":
    sys.modules["cryptography"] = None
import pypdf
data = open(sys.argv[1], "rb").read()
out = []
for label, password in (("right", "{right}"), ("wrong", "nope")):
    try:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=True)
        result = int(reader.decrypt(password))
        pages = len(reader.pages) if result else "-"
        title = reader.metadata.title if result else "-"
        out.append(f"{{label}}={{result}} pages={{pages}} title={{title}}")
    except Exception as exc:
        out.append(f"{{label}}={{type(exc).__name__}}")
try:
    out.append(f"nopassword_pages={{len(pypdf.PdfReader(io.BytesIO(data), strict=True).pages)}}")
except Exception as exc:
    out.append(f"nopassword={{type(exc).__name__}}")
print("; ".join(out))
"""


class Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage()[:60])


def attempt(function):
    handler = Capture()
    logger = logging.getLogger("pypdf")
    logger.addHandler(handler)
    try:
        result = f"ok {function()}"
    except BaseException as exc:  # noqa: BLE001 - the gate reports whatever happens
        result = f"{type(exc).__name__}: {str(exc)[:70]}"
    finally:
        logger.removeHandler(handler)
    return f"{result} | warnings={handler.messages[:3]}"


def open_and_count(data: bytes, strict: bool = True):
    reader = pypdf.PdfReader(io.BytesIO(data), strict=strict)
    return f"pages={len(reader.pages)}"


def decoded_types(data: bytes) -> str:
    seen: list[str] = []
    original = EncodedStreamObject.get_data

    def spy(self):
        seen.append(str(self.get("/Type")))
        return original(self)

    EncodedStreamObject.get_data = spy
    try:
        reader = pypdf.PdfReader(io.BytesIO(data), strict=True)
        action = reader.trailer["/Root"]["/OpenAction"].get_object()
        return f"pages={len(reader.pages)} action={action['/S']} decoded={seen}"
    finally:
        EncodedStreamObject.get_data = original


def encryption_matrix(directory: Path) -> None:
    for algorithm in ("RC4-40", "RC4-128", "AES-128", "AES-256-R5", "AES-256"):
        writer = pypdf.PdfWriter()
        writer.add_blank_page(100, 100)
        writer.add_metadata({"/Title": "synthetic-title"})
        writer.encrypt(USER_PHRASE, OWNER_PHRASE, algorithm=algorithm)
        path = directory / f"{algorithm}.pdf"
        with path.open("wb") as handle:
            writer.write(handle)
        reader = pypdf.PdfReader(path, strict=True)
        enc = reader.trailer["/Encrypt"].get_object()
        crypt = enc.get("/CF", {}).get("/StdCF", {}).get("/CFM")
        shape = f"V={enc.get('/V')} R={enc.get('/R')} Length={enc.get('/Length')} CFM={crypt}"
        print(f"F13 {algorithm}: {shape}")
        for mode in ("with", "block"):
            script = _READ_ENCRYPTED.format(right=USER_PHRASE)
            done = subprocess.run(  # noqa: S603 - fixed interpreter and script
                [sys.executable, "-I", "-c", script, str(path), mode],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            tail = done.stdout.strip() or done.stderr.strip().splitlines()[-1]
            print(f"    cryptography={mode}: {tail}")


def main() -> None:
    names = ("pypdf", "cryptography", "cffi", "pycparser")
    print("ENV", platform.python_version(), platform.system(), platform.machine())
    print("ENV", " ".join(f"{n}={version(n)}" for n in names))
    for name in sorted(dir(pypdf.filters)):
        if "MAX" in name and name.isupper():
            print(f"F17 cap {name}={getattr(pypdf.filters, name)}")

    with tempfile.TemporaryDirectory() as directory:
        encryption_matrix(Path(directory))

    plain = hp.classic(hp.with_open_action())
    packed = hp.compressed(hp.with_open_action())
    escaped = hp.classic(hp.with_open_action(b"/Java#53cript"))
    for label, data in (("classic", plain), ("objstm", packed), ("escaped", escaped)):
        raw = (b"/OpenAction" in data, b"/JavaScript" in data, b"/ObjStm" in data)
        print(f"F15/F16 {label}: size={len(data)} raw(OpenAction,JavaScript,ObjStm)={raw}")
        print("   ", attempt(lambda d=data: decoded_types(d)))

    clean = hp.classic(hp.base_objects())
    broken = hp.classic(hp.base_objects(), startxref_shift=7)
    print("Q2 clean classic strict:", attempt(lambda: open_and_count(clean)))
    print(
        "Q2 clean compressed strict:",
        attempt(lambda: open_and_count(hp.compressed(hp.base_objects()))),
    )
    print("F17 broken startxref strict=False:", attempt(lambda: open_and_count(broken, False)))
    print("F17 broken startxref strict=True:", attempt(lambda: open_and_count(broken)))
    print("Q2 truncated:", attempt(lambda: open_and_count(clean[: len(clean) // 2])))

    for megabytes in (70, 200):
        bomb = hp.flate_bomb(megabytes * 1024 * 1024)
        data = hp.compressed(hp.base_objects(), objstm_data=bomb)
        print(
            f"F17 {megabytes} MiB ObjStm bomb ({len(bomb)} bytes compressed):",
            attempt(lambda d=data: open_and_count(d)),
        )
    looped = hp.compressed(hp.base_objects(), objstm_extra=b"/Extends 4 0 R")
    print("Q9 /Extends self-loop:", attempt(lambda: open_and_count(looped)))
    wrong = hp.compressed(hp.base_objects(), objstm_filter=b"/ASCIIHexDecode")
    print("Q9 bad ObjStm data/filter:", attempt(lambda: open_and_count(wrong)))

    for limit in (200, 1000):
        for depth in (16, 33, 100, 1000, 100_000):
            objects = hp.base_objects()
            objects[1] = b"<< /Type /Catalog /Pages 2 0 R /X %s >>" % hp.nested_array(depth)
            data = hp.classic(objects)
            previous = sys.getrecursionlimit()
            sys.setrecursionlimit(limit)
            try:
                outcome = attempt(
                    lambda d=data: (
                        type(
                            pypdf.PdfReader(io.BytesIO(d), strict=True).trailer["/Root"]["/X"]
                        ).__name__
                    )
                )
            finally:
                sys.setrecursionlimit(previous)
            print(f"F17 nesting depth={depth} recursionlimit={limit}: {outcome}")

    reader = pypdf.PdfReader(io.BytesIO(hp.compressed(hp.base_objects(3))), strict=True)
    in_table = sum(len(v) for v in reader.xref.values())
    print(f"Q2 object counting: xref={in_table} xref_objStm={len(reader.xref_objStm)}")
    lying = hp.classic(hp.base_objects(), size=3)
    print("Q2 lying /Size:", attempt(lambda: open_and_count(lying)))


if __name__ == "__main__":
    main()
