"""Typed ingestion errors (T-008). Messages are fixed text: no name, content, path or password."""

from __future__ import annotations

from typing import ClassVar

__all__ = [
    "ActiveContentRejected",
    "AlreadyIngested",
    "EmptyFile",
    "FileTooLarge",
    "InboxFull",
    "InboxNotFound",
    "IngestError",
    "IngestStorageError",
    "InspectionIncomplete",
    "InvalidInboxId",
    "InvalidIngestConfig",
    "InvalidUploadName",
    "JobNotIngestable",
    "NotAPdf",
    "PageLimitExceeded",
    "PasswordRequired",
    "PdfReaderUnavailable",
    "ProbeFailed",
    "ProbeTimeout",
    "UnsupportedEncryption",
    "WrongPassword",
]


class IngestError(Exception):
    """Base class. ``code`` is what a rejection event records (hashed)."""

    code: ClassVar[str] = "ingest_error"
    rejects_input: ClassVar[bool] = False  # True: audit as a rejected input (OD-14)
    message: ClassVar[str] = "ingestion failed"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.message)


class _Rejection(IngestError):
    rejects_input = True


class FileTooLarge(_Rejection):
    code = "file_too_large"
    message = "the file is larger than the configured limit"


class EmptyFile(_Rejection):
    code = "empty_file"
    message = "the file is empty"


class NotAPdf(_Rejection):
    code = "not_a_pdf"
    message = "the file is not a PDF"


class PageLimitExceeded(_Rejection):
    code = "page_limit"
    message = "the document has more pages than the configured limit"


class PasswordRequired(_Rejection):
    code = "password_required"
    message = "a password is required"


class WrongPassword(_Rejection):
    code = "wrong_password"
    message = "the password was not accepted"


class UnsupportedEncryption(_Rejection):
    code = "unsupported_encryption"
    message = "this kind of encryption is not supported"


class ActiveContentRejected(_Rejection):
    code = "active_content"
    message = "the document contains active or embedded content"


class InspectionIncomplete(_Rejection):
    code = "inspection_incomplete"
    message = "the document could not be inspected completely"


class ProbeFailed(_Rejection):
    code = "probe_failed"
    message = "the document inspection process failed"


class ProbeTimeout(_Rejection):
    code = "probe_timeout"
    message = "the document inspection took too long"


class InvalidUploadName(_Rejection):
    code = "invalid_upload_name"
    message = "the upload name is not acceptable"


class PdfReaderUnavailable(IngestError):
    code = "reader_unavailable"
    message = "the PDF reader is not installed correctly"


class InvalidIngestConfig(IngestError, ValueError):
    code = "invalid_config"
    message = "invalid ingestion configuration"


class InvalidInboxId(IngestError, ValueError):
    code = "invalid_inbox_id"
    message = "invalid inbox identifier"


class InboxNotFound(IngestError):
    code = "inbox_not_found"
    message = "no completed upload has this identifier"


class InboxFull(IngestError):
    code = "inbox_full"
    message = "the inbox is full"


class IngestStorageError(IngestError):
    code = "storage"
    message = "a workspace storage operation failed"


class AlreadyIngested(IngestError):
    code = "already_ingested"
    message = "the job already has a different input"


class JobNotIngestable(IngestError):
    code = "job_not_ingestable"
    message = "the job is not in a state that accepts an input"
