"""Six-column bank statement workbook, written with the standard library (MS 10 step 10).

Document text is stored as inline strings, which spreadsheet programs never evaluate, so a
narration starting with ``=``, ``+``, ``-`` or ``@`` stays text (D-022). The file is written to a
temporary name, re-read, and only then linked into place; an existing file is never replaced.
"""

from __future__ import annotations

import io
import os
import re
import tempfile
import zipfile
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape

from core.bank.models import BankRow

COLUMNS = ("Date", "Narration", "Reference", "Debit", "Credit", "Balance")
_EPOCH = date(1899, 12, 30)
_MAX_DIGITS = 15  # what a spreadsheet number keeps exactly
_MAX_TEXT = 32767
_ILLEGAL_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006"
_CT = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'

_PARTS = {
    "[Content_Types].xml": f'{_HEAD}<Types xmlns="{_PKG}/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    f'<Override PartName="/xl/workbook.xml" ContentType="{_CT}.sheet.main+xml"/>'
    f'<Override PartName="/xl/worksheets/sheet1.xml" ContentType="{_CT}.worksheet+xml"/>'
    f'<Override PartName="/xl/styles.xml" ContentType="{_CT}.styles+xml"/></Types>',
    "_rels/.rels": f'{_HEAD}<Relationships xmlns="{_PKG}/relationships">'
    f'<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/>'
    "</Relationships>",
    "xl/workbook.xml": f'{_HEAD}<workbook xmlns="{_NS}" xmlns:r="{_REL}"><sheets>'
    '<sheet name="Statement" sheetId="1" r:id="rId1"/></sheets></workbook>',
    "xl/_rels/workbook.xml.rels": f'{_HEAD}<Relationships xmlns="{_PKG}/relationships">'
    f'<Relationship Id="rId1" Type="{_REL}/worksheet" Target="worksheets/sheet1.xml"/>'
    f'<Relationship Id="rId2" Type="{_REL}/styles" Target="styles.xml"/></Relationships>',
    # cellXfs: 0 plain, 1 header, 2 date, 3 amount, 4 text (quotePrefix keeps it text on edit)
    "xl/styles.xml": f'{_HEAD}<styleSheet xmlns="{_NS}">'
    '<numFmts count="1"><numFmt numFmtId="164" formatCode="dd-mm-yyyy"/></numFmts>'
    '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill>'
    '<fill><patternFill patternType="gray125"/></fill></fills>'
    '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="5"><xf/>'
    '<xf fontId="1" applyFont="1"/><xf numFmtId="164" applyNumberFormat="1"/>'
    '<xf numFmtId="4" applyNumberFormat="1"/><xf numFmtId="49" quotePrefix="1" '
    'applyNumberFormat="1"/></cellXfs><cellStyles count="1">'
    '<cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>',
}


class ExportError(Exception):
    """The workbook could not be written; no partial file is left."""


def _text(ref: str, value: str, style: int = 4) -> str:
    if len(value) > _MAX_TEXT or _ILLEGAL_XML.search(value):
        raise ExportError(f"cell {ref}: text cannot be stored exactly in a spreadsheet")
    body = escape(value, {"\r": "&#13;"})
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{body}</t></is></c>'


def _amount(ref: str, value: Decimal | None) -> str:
    if value is None:
        return ""
    if len(value.as_tuple().digits) > _MAX_DIGITS:
        raise ExportError(f"cell {ref}: amount has too many digits for a spreadsheet")
    return f'<c r="{ref}" s="3"><v>{value:f}</v></c>'


def _sheet(rows: Sequence[BankRow]) -> str:
    header = "".join(_text(f"{chr(65 + i)}1", name, 1) for i, name in enumerate(COLUMNS))
    lines = [f'<row r="1">{header}</row>']
    for n, row in enumerate(rows, start=2):
        cells = (
            f'<c r="A{n}" s="2"><v>{(row.date - _EPOCH).days}</v></c>'
            + _text(f"B{n}", row.description)
            + _text(f"C{n}", row.reference)
            + _amount(f"D{n}", row.debit)
            + _amount(f"E{n}", row.credit)
            + _amount(f"F{n}", row.balance)
        )
        lines.append(f'<row r="{n}">{cells}</row>')
    widths = (12, 60, 24, 16, 16, 18)
    cols = "".join(
        f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(widths, start=1)
    )
    return (
        f'{_HEAD}<worksheet xmlns="{_NS}"><sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" state="frozen"/></sheetView></sheetViews>'
        f"<cols>{cols}</cols><sheetData>{''.join(lines)}</sheetData></worksheet>"
    )


def workbook_bytes(rows: Sequence[BankRow]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in {**_PARTS, "xl/worksheets/sheet1.xml": _sheet(rows)}.items():
            archive.writestr(name, body)
    return buffer.getvalue()


def write_new_file(path: Path, data: bytes) -> None:
    """Create ``path`` with exactly ``data``, or raise and leave nothing at ``path``."""
    handle, name = tempfile.mkstemp(prefix=".partial-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if temporary.read_bytes() != data:
            raise ExportError("the written file does not match what was generated")
        os.link(temporary, path)  # fails, rather than replaces, if the name is taken
    except FileExistsError:
        raise ExportError("the output file already exists") from None
    except OSError:
        raise ExportError("the output file could not be written") from None
    finally:
        temporary.unlink(missing_ok=True)


def write_statement(rows: Sequence[BankRow], path: Path) -> bytes:
    data = workbook_bytes(rows)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))  # noqa: S314 (our output)
    write_new_file(path, data)
    return data
