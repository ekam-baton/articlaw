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
import sys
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
    """OcrEngine implementation that delegates to LiteParse through a client."""

    engine_id = ENGINE_ID

    def __init__(self, client: LiteParseClient | None = None) -> None:
        self._client = client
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
    languages = request.get("languages", [])
    if not isinstance(languages, list):
        raise ValueError("languages must be a list")
    password_value = request.get("password")
    password = None if password_value is None else str(password_value)
    return OcrOptions(
        dpi=_as_int(request.get("dpi", 200), "dpi"),
        languages=tuple(str(language) for language in languages),
        password=password,
    )


def _worker_main() -> int:
    request = json.load(sys.stdin)
    if not isinstance(request, dict):
        print(json.dumps({"error": "request must be an object"}))
        return 2
    page = _page_from_request(request)
    options = _options_from_request(request)
    engine = LiteParseOcrEngine()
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


if __name__ == "__main__":
    raise SystemExit(_worker_main())
