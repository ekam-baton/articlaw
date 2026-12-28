"""Optional OCRia-nano-1.5 / LiteParse adapter (T-011 step 2, contract only).

The adapter is optional and lazy: importing this module does not import ``liteparse``
and does not download models. The real LiteParse JSON schema was not captured during
T-011 step 1, so the JSON mapping here is a strict contract and fails closed if the
pinned upstream output differs. The adapter is driven through the T-010 subprocess
runner; this module also exposes a worker entry point.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import json
import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from core.ocr.models import (
    EngineAvailability,
    OcrFailure,
    OcrLine,
    OcrOptions,
    OcrPageRef,
    OcrPageResult,
    PageOrigin,
    Units,
)
from core.pdf.models import BBox

ENGINE_ID = "liteparse-ocria"
ENGINE_VERSION_CANDIDATE = "2.26.0"
DEFAULT_BATCH_SIZE = 5
DEFAULT_BATCH_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True, slots=True)
class BatchLimits:
    """All-or-nothing output/input caps for one batch.

    These caps bound page counts and generated output. They are not resource
    containment; the worker subprocess timeout and, on POSIX, the worker's
    RLIMIT_AS provide the isolation. See BatchResult.containment.
    """

    max_pages: int = 50
    max_input_bytes: int = 512 * 1024 * 1024
    max_lines_per_page: int = 5000
    max_text_chars_per_page: int = 2_000_000
    max_total_lines: int = 50_000
    max_total_text_chars: int = 50_000_000

    def __post_init__(self) -> None:
        for name in (
            "max_pages",
            "max_input_bytes",
            "max_lines_per_page",
            "max_text_chars_per_page",
            "max_total_lines",
            "max_total_text_chars",
        ):
            if int(getattr(self, name)) <= 0:
                raise ValueError(f"{name} must be positive")


@dataclass(frozen=True, slots=True)
class BatchResult:
    """A complete batch result; never a partial batch."""

    pages: tuple[OcrPageResult, ...]
    batch_size: int
    timeout_seconds: float
    memory_ceiling_mb: int | None
    containment: str


class LiteParseClient(Protocol):
    """The narrow LiteParse surface this adapter needs."""

    def parse_page(self, page: OcrPageRef, options: OcrOptions) -> dict[str, object]:
        """Return one page's LiteParse JSON object."""


class LiteParseJsonClient:
    """Real LiteParse client: explicit OCRia backend, JSON only, no download."""

    def parse_page(self, page: OcrPageRef, options: OcrOptions) -> dict[str, object]:
        try:
            liteparse = _import_liteparse()
        except ImportError as exc:
            raise OcrFailure(
                "NOT_INSTALLED",
                page_number=page.page_number,
                engine_id=ENGINE_ID,
                install_hint=(
                    "Install the optional OCRia/LiteParse extra "
                    "(pip install 'articlaw[ocria]') before using this adapter."
                ),
            ) from exc
        if not _model_installed(liteparse):
            raise OcrFailure(
                "MODEL_MISSING",
                page_number=page.page_number,
                engine_id=ENGINE_ID,
                install_hint=(
                    "Run the explicit T-011 install command and pull the ocria-nano "
                    "model once; this adapter never downloads at import/startup/first use."
                ),
            )
        LiteParse = liteparse.LiteParse
        parser = LiteParse(
            ocr_enabled=True,
            ocr_backend="ocria-nano",
            output_format="json",
            target_pages=str(page.page_number),
        )
        result = parser.parse(str(page.input_path))
        data = getattr(result, "json", None)
        if data is None:
            to_dict = getattr(result, "to_dict", None)
            data = to_dict() if callable(to_dict) else None
        if isinstance(data, str):
            data = json.loads(data)
        if not isinstance(data, dict):
            raise OcrFailure(
                "MALFORMED",
                page_number=page.page_number,
                engine_id=ENGINE_ID,
                detail="LiteParse did not return a JSON object.",
            )
        return data


def _installed_engine_version() -> str:
    try:
        return importlib.metadata.version("liteparse")
    except importlib.metadata.PackageNotFoundError:
        return "uninstalled"


class LiteParseOcrEngine:
    """OcrEngine implementation that delegates to LiteParse through a client.

    By default recognition runs in a worker subprocess with page batches, a wall-clock
    timeout and an optional POSIX address-space ceiling. A ``client`` is a test double;
    ``use_worker=False`` is the explicit in-process contract/test mode.
    """

    engine_id = ENGINE_ID

    def __init__(
        self,
        client: LiteParseClient | None = None,
        *,
        use_worker: bool = True,
        timeout: float = DEFAULT_BATCH_TIMEOUT_SECONDS,
        limits: BatchLimits | None = None,
        memory_ceiling_mb: int | None = None,
    ) -> None:
        self._client = client
        self._use_worker = use_worker
        self._timeout = float(timeout)
        self._limits = limits or BatchLimits()
        self._memory_ceiling_mb = memory_ceiling_mb
        self.engine_version = _installed_engine_version()

    def availability(self) -> EngineAvailability:
        if self._client is not None:
            return "INSTALLED"
        try:
            liteparse = _import_liteparse()
        except ImportError:
            return "NOT_INSTALLED"
        if not _model_installed(liteparse):
            return "MODEL_MISSING"
        return "INSTALLED"

    def recognise(self, page: OcrPageRef, options: OcrOptions) -> OcrPageResult:
        if self._use_worker:
            result = self.parse_batch(
                [page],
                options,
                batch_size=1,
                timeout=self._timeout,
                limits=self._limits,
                memory_ceiling_mb=self._memory_ceiling_mb,
            )
            return result.pages[0]
        if self._client is None:
            if self.availability() != "INSTALLED":
                raise OcrFailure(
                    self.availability(),
                    page_number=page.page_number,
                    engine_id=ENGINE_ID,
                    install_hint=(
                        "Install the optional OCRia/LiteParse extra and pull the "
                        "ocria-nano model explicitly; this adapter never downloads at "
                        "import/startup/first use."
                    ),
                )
            self._client = LiteParseJsonClient()
        data = self._client.parse_page(page, options)
        return _parse_page_json(
            data,
            page,
            engine_id=ENGINE_ID,
            engine_version=self.engine_version,
        )

    def parse_batch(
        self,
        pages: Sequence[OcrPageRef],
        options: OcrOptions,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
        timeout: float = DEFAULT_BATCH_TIMEOUT_SECONDS,
        limits: BatchLimits | None = None,
        memory_ceiling_mb: int | None = None,
    ) -> BatchResult:
        """Run all pages in a worker subprocess; return the complete batch or raise.

        The batch is all-or-nothing: a timeout, crash, malformed response, backend
        mismatch, empty page or cap failure raises and returns no partial results.
        """
        effective_limits = limits or BatchLimits()
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        if timeout <= 0:
            raise ValueError("timeout must be positive")
        if memory_ceiling_mb is not None and memory_ceiling_mb <= 0:
            raise ValueError("memory_ceiling_mb must be positive")
        if sys.platform == "win32" and memory_ceiling_mb is not None:
            raise OcrFailure(
                "UNSUPPORTED",
                page_number=pages[0].page_number if pages else None,
                engine_id=ENGINE_ID,
                detail=(
                    "Windows memory ceiling requires an OS job object; this build does "
                    "not enforce one. Use POSIX or omit the ceiling."
                ),
            )
        _preflight_batch(pages, effective_limits)
        results: list[OcrPageResult] = []
        total_lines = 0
        total_chars = 0
        for start in range(0, len(pages), batch_size):
            batch = list(pages[start : start + batch_size])
            raw_results = self._run_batch(batch, options, timeout, memory_ceiling_mb)
            for offset, raw in enumerate(raw_results):
                if not isinstance(raw, dict):
                    raise OcrFailure(
                        "MALFORMED",
                        page_number=batch[offset].page_number,
                        engine_id=ENGINE_ID,
                        detail="Batch result is not a JSON object.",
                    )
                try:
                    result = OcrPageResult.from_dict(raw)
                except (KeyError, TypeError, ValueError) as exc:
                    raise OcrFailure(
                        "MALFORMED",
                        page_number=batch[offset].page_number,
                        engine_id=ENGINE_ID,
                        detail="Batch result is malformed.",
                    ) from exc
                if result.page_number != batch[offset].page_number:
                    raise OcrFailure(
                        "MALFORMED",
                        page_number=batch[offset].page_number,
                        engine_id=ENGINE_ID,
                        detail="Batch result page order/number does not match the request.",
                    )
                if len(result.lines) > effective_limits.max_lines_per_page:
                    raise OcrFailure(
                        "CAP_EXCEEDED",
                        page_number=result.page_number,
                        engine_id=ENGINE_ID,
                        detail="Page exceeds the configured per-line output cap.",
                    )
                if len(result.text) > effective_limits.max_text_chars_per_page:
                    raise OcrFailure(
                        "CAP_EXCEEDED",
                        page_number=result.page_number,
                        engine_id=ENGINE_ID,
                        detail="Page exceeds the configured per-page text cap.",
                    )
                total_lines += len(result.lines)
                total_chars += len(result.text)
                if total_lines > effective_limits.max_total_lines:
                    raise OcrFailure(
                        "CAP_EXCEEDED",
                        page_number=result.page_number,
                        engine_id=ENGINE_ID,
                        detail="Batch exceeds the configured cumulative line cap.",
                    )
                if total_chars > effective_limits.max_total_text_chars:
                    raise OcrFailure(
                        "CAP_EXCEEDED",
                        page_number=result.page_number,
                        engine_id=ENGINE_ID,
                        detail="Batch exceeds the configured cumulative text cap.",
                    )
                results.append(result)
        containment = (
            "subprocess timeout only (no memory ceiling)"
            if memory_ceiling_mb is None
            else "subprocess timeout + POSIX RLIMIT_AS in worker"
        )
        return BatchResult(
            pages=tuple(results),
            batch_size=batch_size,
            timeout_seconds=timeout,
            memory_ceiling_mb=memory_ceiling_mb,
            containment=containment,
        )

    def _run_batch(
        self,
        batch: list[OcrPageRef],
        options: OcrOptions,
        timeout: float,
        memory_ceiling_mb: int | None,
    ) -> list[dict[str, object]]:
        request = {
            "pages": [_page_request(page) for page in batch],
            "options": {
                "dpi": options.dpi,
                "languages": list(options.languages),
                "password": options.password,
            },
            "memory_ceiling_mb": memory_ceiling_mb,
        }
        proc = subprocess.Popen(  # noqa: S603 - fixed argv, no shell
            [
                sys.executable,
                "-m",
                "core.ocr.adapters.liteparse_ocria",
                "--batch",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            start_new_session=os.name == "posix",
            creationflags=(
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
            ),
        )
        if proc.stdin is None or proc.stdout is None:
            self._kill(proc)
            raise OcrFailure(
                "MALFORMED",
                page_number=batch[0].page_number,
                engine_id=ENGINE_ID,
                detail="The OCR worker could not be started with pipes.",
            )
        try:
            stdout, _stderr = proc.communicate(
                input=json.dumps(request, separators=(",", ":")) + "\n",
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            self._kill(proc)
            raise OcrFailure(
                "TIMEOUT",
                page_number=batch[0].page_number,
                engine_id=ENGINE_ID,
                detail="The OCR worker exceeded the batch time limit.",
            ) from None
        if proc.returncode != 0:
            error = _parse_worker_error(stdout)
            if error is None:
                raise OcrFailure(
                    "CRASH",
                    page_number=batch[0].page_number,
                    engine_id=ENGINE_ID,
                    detail="The OCR worker exited without a valid batch result.",
                )
            page_number = error.get("page_number")
            engine_id = error.get("engine_id")
            install_hint = error.get("install_hint")
            detail = error.get("detail")
            raise OcrFailure(
                str(error.get("reason_code", "CRASH")),
                page_number=(
                    page_number
                    if isinstance(page_number, int) and not isinstance(page_number, bool)
                    else None
                ),
                engine_id=engine_id if isinstance(engine_id, str) else ENGINE_ID,
                install_hint=install_hint if isinstance(install_hint, str) else None,
                detail=detail if isinstance(detail, str) else None,
            )
        try:
            payload = json.loads(stdout)
            raw_results = payload["results"]
            if not isinstance(raw_results, list):
                raise ValueError("results is not a list")
            return raw_results
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise OcrFailure(
                "MALFORMED",
                page_number=batch[0].page_number,
                engine_id=ENGINE_ID,
                detail="The OCR worker returned malformed batch output.",
            ) from exc

    @staticmethod
    def _kill(proc: subprocess.Popen[Any]) -> None:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(  # noqa: S603,S607
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],  # noqa: S607
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return
        killpg = getattr(os, "killpg", None)
        getpgid = getattr(os, "getpgid", None)
        sigkill = getattr(signal, "SIGKILL", None)
        if callable(killpg) and callable(getpgid) and sigkill is not None:
            with suppress(ProcessLookupError, PermissionError):
                killpg(getpgid(proc.pid), sigkill)
        else:
            proc.kill()


def _import_liteparse() -> Any:
    try:
        return importlib.import_module("liteparse")
    except ImportError as exc:
        raise ImportError("liteparse is not installed") from exc


def _model_installed(liteparse: Any) -> bool:
    models = getattr(liteparse, "models", None)
    list_models = getattr(models, "list", None)
    if not callable(list_models):
        return False
    try:
        entries = list_models()
    except Exception:
        return False
    return any("ocria-nano" in str(entry) for entry in entries)


def _parse_page_json(
    data: dict[str, object],
    page: OcrPageRef,
    *,
    engine_id: str,
    engine_version: str,
) -> OcrPageResult:
    backend = data.get("backend")
    if backend is not None and backend != "ocria-nano":
        raise OcrFailure(
            "UNSUPPORTED",
            page_number=page.page_number,
            engine_id=engine_id,
            install_hint=(
                "The effective LiteParse backend is not OCRia; refusing to return OCR text."
            ),
        )

    data_engine_id = data.get("engine_id")
    data_engine_version = data.get("engine_version")
    if data_engine_id is not None and data_engine_id != engine_id:
        raise OcrFailure(
            "MALFORMED",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse result engine id does not match the adapter.",
        )
    if data_engine_version is not None and data_engine_version != engine_version:
        raise OcrFailure(
            "MALFORMED",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse result engine version does not match the adapter.",
        )

    page_number = data.get("page_number")
    page_width = data.get("page_width")
    page_height = data.get("page_height")
    page_units = data.get("page_units")
    page_origin = data.get("page_origin")
    text = data.get("text")
    raw_lines = data.get("lines")
    if not isinstance(page_number, int):
        raise OcrFailure(
            "MALFORMED",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse JSON page_number is missing or invalid.",
        )
    if not isinstance(page_width, (int, float)) or not isinstance(page_height, (int, float)):
        raise OcrFailure(
            "MALFORMED",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse JSON page dimensions are missing or invalid.",
        )
    width = float(page_width)
    height = float(page_height)
    if page_units not in ("points", "pixels") or page_origin not in ("pdf", "image"):
        raise OcrFailure(
            "MALFORMED",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse JSON page units/origin are invalid.",
        )
    page_units_value = page_units
    page_origin_value = page_origin
    text = data.get("text")
    raw_lines = data.get("lines")
    if not isinstance(text, str) or not text.strip():
        raise OcrFailure(
            "EMPTY",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse returned an empty page result.",
        )
    if not isinstance(raw_lines, list) or not raw_lines:
        raise OcrFailure(
            "EMPTY",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse returned no line/box values.",
        )
    if (
        width != page.page_width
        or height != page.page_height
        or page_units_value != page.page_units
        or page_origin_value != page.page_origin
    ):
        raise OcrFailure(
            "BOX_INVALID",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse page geometry/units/origin does not match the input page.",
        )

    lines: list[OcrLine] = []
    for raw in raw_lines:
        if not isinstance(raw, dict):
            raise OcrFailure(
                "MALFORMED",
                page_number=page.page_number,
                engine_id=engine_id,
                detail="LiteParse JSON line is not an object.",
            )
        text_value = raw.get("text")
        bbox_value = raw.get("bbox")
        confidence = raw.get("confidence")
        if not isinstance(text_value, str) or not text_value.strip():
            raise OcrFailure(
                "MALFORMED",
                page_number=page.page_number,
                engine_id=engine_id,
                detail="LiteParse JSON line text is missing or empty.",
            )
        if not isinstance(bbox_value, dict):
            raise OcrFailure(
                "MALFORMED",
                page_number=page.page_number,
                engine_id=engine_id,
                detail="LiteParse JSON line bbox is missing or invalid.",
            )
        if confidence is not None and not isinstance(confidence, (int, float)):
            raise OcrFailure(
                "MALFORMED",
                page_number=page.page_number,
                engine_id=engine_id,
                detail="LiteParse JSON line confidence is invalid.",
            )
        lines.append(
            OcrLine(
                text=text_value,
                bbox=BBox.from_dict(bbox_value),
                confidence=None if confidence is None else float(confidence),
                origin="OCR",
                engine_id=engine_id,
                engine_version=engine_version,
            )
        )

    warnings = data.get("warnings", [])
    if not isinstance(warnings, list):
        raise OcrFailure(
            "MALFORMED",
            page_number=page.page_number,
            engine_id=engine_id,
            detail="LiteParse JSON warnings is invalid.",
        )
    return OcrPageResult(
        page_number=page_number,
        page_width=width,
        page_height=height,
        page_units=page_units_value,
        page_origin=page_origin_value,
        lines=tuple(lines),
        text=text,
        engine_id=engine_id,
        engine_version=engine_version,
        warnings=tuple(str(warning) for warning in warnings),
    )


def _as_int(value: object, name: str) -> int:
    if not isinstance(value, int):
        raise ValueError(f"{name} must be an integer")
    return value


def _as_float(value: object, name: str) -> float:
    if not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number")
    return float(value)


def _units(value: object, name: str) -> Units:
    if value not in ("points", "pixels"):
        raise ValueError(f"{name} must be 'points' or 'pixels'")
    return value


def _origin(value: object, name: str) -> PageOrigin:
    if value not in ("pdf", "image"):
        raise ValueError(f"{name} must be 'pdf' or 'image'")
    return value


def _page_from_request(request: dict[str, object]) -> OcrPageRef:
    input_path = Path(str(request["input_path"]))
    return OcrPageRef(
        input_path=input_path,
        input_sha256=str(request["input_sha256"]),
        page_number=_as_int(request["page_number"], "page_number"),
        page_count=_as_int(request["page_count"], "page_count"),
        page_width=_as_float(request["page_width"], "page_width"),
        page_height=_as_float(request["page_height"], "page_height"),
        page_units=_units(request["page_units"], "page_units"),
        page_origin=_origin(request["page_origin"], "page_origin"),
    )


def _options_from_request(request: dict[str, object]) -> OcrOptions:
    payload = request.get("options", request)
    if not isinstance(payload, dict):
        raise ValueError("options must be an object")
    languages = payload.get("languages", [])
    if not isinstance(languages, list):
        raise ValueError("languages must be a list")
    password_value = payload.get("password")
    password = None if password_value is None else str(password_value)
    return OcrOptions(
        dpi=_as_int(payload.get("dpi", 200), "dpi"),
        languages=tuple(str(language) for language in languages),
        password=password,
    )


def _page_request(page: OcrPageRef) -> dict[str, object]:
    return {
        "input_path": str(page.input_path),
        "input_sha256": page.input_sha256,
        "page_number": page.page_number,
        "page_count": page.page_count,
        "page_width": page.page_width,
        "page_height": page.page_height,
        "page_units": page.page_units,
        "page_origin": page.page_origin,
    }


def _preflight_batch(pages: Sequence[OcrPageRef], limits: BatchLimits) -> None:
    if not pages:
        raise OcrFailure("INVALID_REQUEST", detail="Batch is empty.")
    if len(pages) > limits.max_pages:
        raise OcrFailure(
            "CAP_EXCEEDED",
            page_number=pages[0].page_number,
            engine_id=ENGINE_ID,
            detail=f"Batch has {len(pages)} pages; the maximum is {limits.max_pages}.",
        )
    total_bytes = 0
    for page in pages:
        try:
            size = page.input_path.stat().st_size
        except OSError:
            raise OcrFailure(
                "INPUT_MISSING",
                page_number=page.page_number,
                engine_id=ENGINE_ID,
                detail="Input file is missing or unreadable.",
            ) from None
        total_bytes += size
        if total_bytes > limits.max_input_bytes:
            raise OcrFailure(
                "CAP_EXCEEDED",
                page_number=page.page_number,
                engine_id=ENGINE_ID,
                detail="Batch input bytes exceed the configured cap.",
            )


def _parse_worker_error(stdout: str) -> dict[str, object] | None:
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error = payload["error"]
            reason_code = error.get("reason_code")
            if not isinstance(reason_code, str):
                return None
            page_number = error.get("page_number")
            engine_id = error.get("engine_id")
            install_hint = error.get("install_hint")
            detail = error.get("detail")
            return {
                "reason_code": reason_code,
                "page_number": (
                    page_number
                    if isinstance(page_number, int) and not isinstance(page_number, bool)
                    else None
                ),
                "engine_id": engine_id if isinstance(engine_id, str) else ENGINE_ID,
                "install_hint": install_hint if isinstance(install_hint, str) else None,
                "detail": detail if isinstance(detail, str) else None,
            }
        return None
    return None


def _pages_from_request(request: dict[str, object]) -> list[OcrPageRef]:
    raw_pages = request.get("pages")
    if not isinstance(raw_pages, list):
        raise ValueError("pages must be a list")
    pages: list[OcrPageRef] = []
    for raw in raw_pages:
        if not isinstance(raw, dict):
            raise ValueError("each page must be an object")
        pages.append(_page_from_request(raw))
    return pages


def _apply_memory_limit(ceiling_mb: int) -> None:
    if ceiling_mb <= 0:
        raise ValueError("memory ceiling must be positive")
    if sys.platform == "win32":
        raise RuntimeError(
            "Windows memory ceiling requires an OS job object; this build does not enforce one."
        )
    try:
        import resource
    except ImportError as exc:
        raise RuntimeError("resource module is unavailable") from exc
    limit = ceiling_mb * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (limit, limit))


def _worker_main() -> int:
    request = json.load(sys.stdin)
    if not isinstance(request, dict):
        print(json.dumps({"error": "request must be an object"}))
        return 2
    page = _page_from_request(request)
    options = _options_from_request(request)
    engine = LiteParseOcrEngine(use_worker=False)
    try:
        result = engine.recognise(page, options)
    except OcrFailure as exc:
        print(
            json.dumps(
                {
                    "error": {
                        "reason_code": exc.reason_code,
                        "page_number": exc.page_number,
                        "engine_id": exc.engine_id,
                        "install_hint": exc.install_hint,
                        "detail": exc.detail,
                    }
                }
            )
        )
        return 1
    print(json.dumps({"result": result.to_dict()}, separators=(",", ":")))
    return 0


def _batch_worker_main() -> int:
    request = json.load(sys.stdin)
    if not isinstance(request, dict):
        print(
            json.dumps(
                {"error": {"reason_code": "MALFORMED", "detail": "request must be an object"}}
            )
        )
        return 2
    ceiling = request.get("memory_ceiling_mb")
    if ceiling is not None:
        try:
            _apply_memory_limit(int(ceiling))
        except (TypeError, ValueError, RuntimeError) as exc:
            print(json.dumps({"error": {"reason_code": "UNSUPPORTED", "detail": str(exc)}}))
            return 3
    try:
        pages = _pages_from_request(request)
        options = _options_from_request(request)
        engine = LiteParseOcrEngine(use_worker=False)
        results = [engine.recognise(page, options).to_dict() for page in pages]
    except OcrFailure as exc:
        print(
            json.dumps(
                {
                    "error": {
                        "reason_code": exc.reason_code,
                        "page_number": exc.page_number,
                        "engine_id": exc.engine_id,
                        "install_hint": exc.install_hint,
                        "detail": exc.detail,
                    }
                }
            )
        )
        return 1
    except Exception:
        print(json.dumps({"error": {"reason_code": "CRASH", "detail": "OCR worker failed."}}))
        return 1
    print(json.dumps({"results": results}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    if "--batch" in sys.argv[1:]:
        raise SystemExit(_batch_worker_main())
    raise SystemExit(_worker_main())
