"""Render drawing lists to PDF: digital (selectable text), scanned (image only), encrypted.

Optional libraries (reportlab, Pillow) are imported lazily so the ground-truth side of this
package keeps working without them.
"""

from __future__ import annotations

import io
import random
from typing import TYPE_CHECKING, Final

from .layouts import PAGE_HEIGHT, PAGE_WIDTH, Line, Page, Rect, Text, paginate
from .model import MARKER, Statement

if TYPE_CHECKING:
    from PIL import ImageDraw, ImageFont
    from PIL.Image import Image

__all__ = ["raster_page", "render_digital_pdf", "render_scanned_pdf"]

_SCAN_DPI: Final = 100


def _canvas(buffer: io.BytesIO, statement: Statement, variant: str, password: str | None) -> object:
    from reportlab.lib import pdfencrypt
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    encrypt = (
        pdfencrypt.StandardEncryption(
            password, ownerPassword=f"{password}-owner", canPrint=1, strength=128
        )
        if password is not None
        else None
    )
    # invariant=1 removes timestamps and random ids, so repeated runs give identical bytes.
    pdf = canvas.Canvas(buffer, pagesize=A4, invariant=1, pageCompression=1, encrypt=encrypt)
    pdf.setTitle(f"{MARKER} ({statement.layout}, {variant})")
    pdf.setAuthor("synthetic-fixture-generator")
    pdf.setSubject(MARKER)
    pdf.setKeywords("SYNTHETIC")
    return pdf


def render_digital_pdf(statement: Statement, *, password: str | None = None) -> bytes:
    """A PDF with a real text layer. ``password`` (the documented synthetic one) encrypts it."""
    buffer = io.BytesIO()
    pdf = _canvas(buffer, statement, "digital-protected" if password else "digital", password)
    for page in paginate(statement):
        for item in page:
            y = PAGE_HEIGHT - item.y if isinstance(item, Text) else 0.0
            if isinstance(item, Text):
                pdf.setFont("Helvetica-Bold" if item.bold else "Helvetica", item.size)  # type: ignore[attr-defined]
                draw = {"l": pdf.drawString, "r": pdf.drawRightString, "c": pdf.drawCentredString}  # type: ignore[attr-defined]
                draw[item.align](item.x, y, item.text)
            elif isinstance(item, Line):
                pdf.setLineWidth(item.width)  # type: ignore[attr-defined]
                pdf.line(item.x1, PAGE_HEIGHT - item.y1, item.x2, PAGE_HEIGHT - item.y2)  # type: ignore[attr-defined]
            elif isinstance(item, Rect):
                pdf.setLineWidth(item.width)  # type: ignore[attr-defined]
                pdf.rect(item.x, PAGE_HEIGHT - item.y - item.h, item.w, item.h)  # type: ignore[attr-defined]
        pdf.showPage()  # type: ignore[attr-defined]
    pdf.save()  # type: ignore[attr-defined]
    return buffer.getvalue()


def raster_page(page: Page, *, dpi: int = _SCAN_DPI) -> Image:
    """Draw one page into a grayscale image (no text layer exists anywhere)."""
    from PIL import Image, ImageDraw, ImageFont

    scale = dpi / 72
    image = Image.new("L", (round(PAGE_WIDTH * scale), round(PAGE_HEIGHT * scale)), 255)
    draw = ImageDraw.Draw(image)
    for item in page:
        if isinstance(item, Text):
            font = ImageFont.load_default(size=max(6, round(item.size * scale)))
            _draw_text(draw, item, font, scale)
        elif isinstance(item, Line):
            draw.line(
                [item.x1 * scale, item.y1 * scale, item.x2 * scale, item.y2 * scale],
                fill=0,
                width=max(1, round(item.width * scale)),
            )
        elif isinstance(item, Rect):
            draw.rectangle(
                [
                    item.x * scale,
                    item.y * scale,
                    (item.x + item.w) * scale,
                    (item.y + item.h) * scale,
                ],
                outline=0,
                width=max(1, round(item.width * scale)),
            )
    return image


def _draw_text(
    draw: ImageDraw.ImageDraw, item: Text, font: ImageFont.FreeTypeFont, scale: float
) -> None:
    """Draw one text item. The bundled font has no em dash, so a dash is drawn as a rule."""
    parts = item.text.split("—")
    dash = font.size  # an em is one font size wide
    widths = [draw.textlength(part, font=font) for part in parts]
    total = sum(widths) + dash * (len(parts) - 1)
    x = item.x * scale - {"l": 0.0, "c": total / 2, "r": total}[item.align]
    baseline = item.y * scale
    for index, part in enumerate(parts):
        for offset in (0, 1) if item.bold else (0,):  # one weight only: overstrike for bold
            draw.text((x + offset, baseline), part, fill=0, font=font, anchor="ls")
        x += widths[index]
        if index < len(parts) - 1:
            mid = baseline - font.size * 0.3
            draw.line([x, mid, x + dash, mid], fill=0, width=max(1, round(font.size / 9)))
            x += dash


def _degrade(image: Image, rng: random.Random, *, skew: bool, noise: bool) -> Image:
    from PIL import Image, ImageChops

    if skew:
        angle = round(rng.uniform(-1.2, 1.2), 2)
        image = image.rotate(angle, resample=Image.Resampling.BICUBIC, fillcolor=255)
    if noise:  # seeded speckle: about 0.4% of pixels turn dark
        raw = Image.frombytes("L", image.size, rng.randbytes(image.width * image.height))
        speckle = raw.point(lambda v: 0 if v < 1 else 255)
        image = ImageChops.darker(image, speckle)
    return image


def _image_only_pdf(jpegs: list[tuple[bytes, int, int]], statement: Statement) -> bytes:
    """Assemble a minimal PDF whose pages are nothing but one JPEG each.

    Written by hand (no PDF library) so there is genuinely no font, no text operator, no
    annotation and no timestamp anywhere in the file; the output is also deterministic.
    """
    title = f"{MARKER} ({statement.layout}, scanned)"
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    info = add(
        b"<< /Title <"
        + (b"\xfe\xff" + title.encode("utf-16-be")).hex().encode()
        + b"> /Subject (SYNTHETIC) /Keywords (SYNTHETIC) /Author (synthetic-fixture-generator) >>"
    )
    catalog = add(b"")  # filled in once the page tree id is known
    tree = add(b"")
    kids: list[int] = []
    for data, width, height in jpegs:
        image = add(
            f"<< /Type /XObject /Subtype /Image /Width {width} /Height {height} "
            f"/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /DCTDecode "
            f"/Length {len(data)} >>\nstream\n".encode()
            + data
            + b"\nendstream"
        )
        draw = f"q {PAGE_WIDTH} 0 0 {PAGE_HEIGHT} 0 0 cm /Im0 Do Q".encode()
        content = add(f"<< /Length {len(draw)} >>\nstream\n".encode() + draw + b"\nendstream")
        kids.append(
            add(
                f"<< /Type /Page /Parent {tree} 0 R /MediaBox [0 0 {PAGE_WIDTH} {PAGE_HEIGHT}] "
                f"/Resources << /XObject << /Im0 {image} 0 R >> >> "
                f"/Contents {content} 0 R >>".encode()
            )
        )
    objects[catalog - 1] = f"<< /Type /Catalog /Pages {tree} 0 R >>".encode()
    refs = " ".join(f"{k} 0 R" for k in kids)
    objects[tree - 1] = f"<< /Type /Pages /Count {len(kids)} /Kids [{refs}] >>".encode()
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


def render_scanned_pdf(
    statement: Statement, *, seed: int, skew: bool = True, noise: bool = True
) -> bytes:
    """An image-only PDF: each page is one JPEG, with no text, fonts or annotations."""
    rng = random.Random(f"scan-{seed}")  # noqa: S311 - reproducible degradation
    pages: list[tuple[bytes, int, int]] = []
    for page in paginate(statement):
        image = _degrade(raster_page(page), rng, skew=skew, noise=noise)
        jpeg = io.BytesIO()
        image.save(jpeg, format="JPEG", quality=45)
        pages.append((jpeg.getvalue(), image.width, image.height))
    return _image_only_pdf(pages, statement)
