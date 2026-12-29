"""Non-OCR ingestion/extraction failure-path leak audit.

Each fixture carries a synthetic document text and a synthetic PDF password. The tests assert
that typed errors, rejection records and audit entries never contain either value.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DictionaryObject, NameObject, TextStringObject

from core.ingest.errors import ActiveContentRejected, IngestError
from core.ingest.limits import IngestLimits
from core.ingest.secret import PdfPassword
from core.ingest.service import ingest_pdf
from core.job_store import InputUnavailable
from core.pdf.errors import PdfExtractionError
from core.pdf.limits import ExtractionLimits
from core.pdf.worker import run_extraction_worker
from tests.support.ingest_fixtures import (
    USER_PHRASE,
    make_config,
    make_store,
    new_job,
    rejections,
    workspace,
)

DOCUMENT_MARKER = "CANARY-DOC-TEXT-ABC"
PASSPHRASE = USER_PHRASE


def _reportlab_canvas():
    """Import reportlab only where a synthetic PDF needs it; other tests still run."""
    return pytest.importorskip("reportlab.pdfgen").canvas


def _secret_pdf() -> bytes:
    buffer = io.BytesIO()
    pdf = _reportlab_canvas().Canvas(buffer)
    pdf.drawString(72, 720, DOCUMENT_MARKER)
    pdf.drawString(72, 700, "synthetic-test-only")
    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def _encrypted_secret_pdf(phrase: str) -> bytes:
    reader = PdfReader(io.BytesIO(_secret_pdf()))
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    writer.encrypt(phrase, "synthetic-owner", algorithm="AES-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _secret_pdf_with_open_action() -> bytes:
    reader = PdfReader(io.BytesIO(_secret_pdf()))
    writer = PdfWriter()
    writer.add_page(reader.pages[0])
    writer._root_object[NameObject("/OpenAction")] = DictionaryObject(
        {
            NameObject("/S"): NameObject("/JavaScript"),
            NameObject("/JS"): TextStringObject("app.alert('synthetic')"),
        }
    )
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _audit_text(audit) -> str:
    snapshot = audit.iter_entries()
    return "\n".join(
        json.dumps(dataclasses.asdict(entry), default=str) for entry in snapshot.entries
    )


def test_wrong_password_rejection_does_not_leak_document_or_password(tmp_path: Path) -> None:
    store, audit, config = workspace(tmp_path)
    job = new_job(store)
    with pytest.raises(IngestError) as exc:
        ingest_pdf(
            store,
            job,
            io.BytesIO(_encrypted_secret_pdf(PASSPHRASE)),
            config=config,
            password=PdfPassword("wrong-password-canary"),
        )
    assert DOCUMENT_MARKER not in str(exc.value)
    assert PASSPHRASE not in str(exc.value)
    assert DOCUMENT_MARKER not in _audit_text(audit)
    assert PASSPHRASE not in _audit_text(audit)
    assert len(rejections(audit)) == 1


def test_oversized_secret_pdf_rejection_does_not_leak_document_text(tmp_path: Path) -> None:
    data = _secret_pdf()
    store, audit = make_store(tmp_path)
    config = make_config(tmp_path, limits=IngestLimits(max_bytes=len(data) - 1))
    job = new_job(store)
    with pytest.raises(IngestError) as exc:
        ingest_pdf(store, job, io.BytesIO(data), config=config)
    assert DOCUMENT_MARKER not in str(exc.value)
    assert DOCUMENT_MARKER not in _audit_text(audit)
    assert len(rejections(audit)) == 1


def test_corrupt_pdf_extraction_failure_does_not_leak_document_text(tmp_path: Path) -> None:
    corrupt = b"%PDF-1.4\n" + DOCUMENT_MARKER.encode() + b"\x00broken"
    work = tmp_path / "work"
    work.mkdir()
    (work / "input.pdf").write_bytes(corrupt)
    with pytest.raises(PdfExtractionError) as exc:
        run_extraction_worker(
            work / "input.pdf",
            input_sha256=hashlib.sha256(corrupt).hexdigest(),
            input_size=len(corrupt),
            expected_page_count=1,
            limits=ExtractionLimits(),
            work_root=work / "work",
        )
    assert DOCUMENT_MARKER not in str(exc.value)
    assert DOCUMENT_MARKER not in repr(exc.value)


def test_successful_encrypted_ingest_does_not_store_password_or_secret_text(tmp_path: Path) -> None:
    store, audit, config = workspace(tmp_path)
    job = new_job(store)
    view = ingest_pdf(
        store,
        job,
        io.BytesIO(_encrypted_secret_pdf(PASSPHRASE)),
        config=config,
        password=PdfPassword(PASSPHRASE),
    )
    assert view.encrypted is True
    assert view.page_count == 1
    assert PASSPHRASE not in _audit_text(audit)
    assert DOCUMENT_MARKER not in _audit_text(audit)
    assert PASSPHRASE not in str(store.get_input(job))


def test_tampered_staged_file_does_not_leak_document_text(tmp_path: Path) -> None:
    store, _audit, config = workspace(tmp_path)
    job = new_job(store)
    view = ingest_pdf(store, job, io.BytesIO(_secret_pdf()), config=config)
    staged = tmp_path / "jobs" / job / "input" / f"{view.input_sha256}.pdf"
    staged.write_bytes(staged.read_bytes()[:-1] + b"!")
    with pytest.raises(InputUnavailable) as exc:
        store.get_input(job)
    assert DOCUMENT_MARKER not in str(exc.value)
    assert DOCUMENT_MARKER not in repr(exc.value)


def test_active_content_rejection_does_not_leak_document_text(tmp_path: Path) -> None:
    store, audit, config = workspace(tmp_path)
    job = new_job(store)
    with pytest.raises(ActiveContentRejected) as exc:
        ingest_pdf(store, job, io.BytesIO(_secret_pdf_with_open_action()), config=config)
    assert DOCUMENT_MARKER not in str(exc.value)
    assert DOCUMENT_MARKER not in repr(exc.value)
    assert DOCUMENT_MARKER not in _audit_text(audit)
    assert len(rejections(audit)) == 1
