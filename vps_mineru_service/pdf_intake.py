#!/usr/bin/env python3
"""
PDF Intake, Validation, and Page Classification for ServerWorld.
Validates magic bytes, size, encryption, corruption, rotation, dimensions,
and classifies each page as SELECTABLE_TEXT, SCANNED, or MIXED.
"""

from __future__ import annotations

import base64
import hashlib
import io
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pdfplumber


class PdfIntakeError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 422):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def _detect_two_column_gutter(words: List[Dict[str, Any]], page_width: float) -> Optional[float]:
    """Return x-coordinate of vertical column gutter if page has a clear 2-column split, else None."""
    if len(words) < 24 or page_width <= 0:
        return None
    mid_lo = page_width * 0.42
    mid_hi = page_width * 0.58
    left_words = [w for w in words if float(w["x1"]) <= mid_lo + 12]
    right_words = [w for w in words if float(w["x0"]) >= mid_hi - 12]
    spanning = [
        w for w in words
        if float(w["x0"]) < mid_lo and float(w["x1"]) > mid_hi
    ]
    if len(left_words) < 10 or len(right_words) < 10:
        return None
    if len(spanning) > max(3, int(0.08 * len(words))):
        return None
    # Check that both columns span substantial vertical overlap
    l_tops = [float(w["top"]) for w in left_words]
    r_tops = [float(w["top"]) for w in right_words]
    l_span = max(l_tops) - min(l_tops)
    r_span = max(r_tops) - min(r_tops)
    if l_span < 120 or r_span < 120:
        return None
    left_edge = max(float(w["x1"]) for w in left_words if float(w["x1"]) <= mid_hi)
    right_edge = min(float(w["x0"]) for w in right_words if float(w["x0"]) >= mid_lo)
    if right_edge - left_edge >= 8.0:
        return round((left_edge + right_edge) / 2.0, 2)
    return round(page_width * 0.5, 2)


def validate_and_classify_pdf(
    pdf_bytes: bytes,
    max_bytes: int = 25 * 1024 * 1024,
    max_pages: int = 100,
) -> Dict[str, Any]:
    """Validate PDF bytes and classify every page."""
    if not pdf_bytes:
        raise PdfIntakeError("EMPTY_FILE", "Uploaded PDF file is empty.", 400)
    if len(pdf_bytes) > max_bytes:
        raise PdfIntakeError(
            "FILE_TOO_LARGE",
            f"PDF exceeds maximum allowed size ({max_bytes // (1024 * 1024)} MB).",
            413,
        )
    if not pdf_bytes[:1024].lstrip().startswith(b"%PDF-"):
        raise PdfIntakeError("INVALID_PDF_HEADER", "File is not a valid PDF document (missing %PDF- header).", 400)

    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    pages_meta: List[Dict[str, Any]] = []
    summary = {"SELECTABLE_TEXT": 0, "SCANNED": 0, "MIXED": 0}

    try:
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            page_count = len(pdf.pages)
            if page_count == 0:
                raise PdfIntakeError("EMPTY_PDF", "PDF contains 0 pages.", 422)
            if page_count > max_pages:
                raise PdfIntakeError(
                    "PAGE_LIMIT_EXCEEDED",
                    f"PDF has {page_count} pages, exceeding the limit of {max_pages}.",
                    422,
                )

            for idx, page in enumerate(pdf.pages):
                text = (page.extract_text() or "").strip()
                char_count = len(text)
                words = page.extract_words(keep_blank_chars=False, use_text_flow=False) or []
                img_count = len(page.images or [])
                line_count = len(page.lines or [])
                rect_count = len(page.rects or [])
                width = round(float(page.width or 0), 2)
                height = round(float(page.height or 0), 2)
                rotation = int(getattr(page, "rotation", 0) or 0) % 360

                # Classify page
                if char_count < 40 and img_count >= 1:
                    classification = "SCANNED"
                elif char_count < 40 and img_count == 0 and (line_count > 5 or rect_count > 5):
                    classification = "SCANNED"
                elif char_count >= 40 and img_count >= 1:
                    # Check if an image covers most of the page alongside selectable text
                    page_area = max(1.0, width * height)
                    large_imgs = sum(
                        1 for im in (page.images or [])
                        if ((float(im.get("x1", 0)) - float(im.get("x0", 0))) * (float(im.get("bottom", 0)) - float(im.get("top", 0)))) / page_area > 0.35
                    )
                    classification = "MIXED" if large_imgs or img_count >= 1 else "SELECTABLE_TEXT"
                else:
                    classification = "SELECTABLE_TEXT"

                summary[classification] += 1
                gutter_x = _detect_two_column_gutter(words, width) if classification != "SCANNED" else None
                pages_meta.append({
                    "page": idx + 1,
                    "width": width,
                    "height": height,
                    "rotation": rotation,
                    "char_count": char_count,
                    "word_count": len(words),
                    "image_count": img_count,
                    "columns": 2 if gutter_x is not None else 1,
                    "gutter_x": gutter_x,
                    "classification": classification,
                })
    except PdfIntakeError:
        raise
    except Exception as exc:
        msg = str(exc)
        low = msg.lower()
        if "password" in low or "encrypt" in low:
            raise PdfIntakeError("ENCRYPTED_PDF", "PDF is password-protected or encrypted. Remove encryption and retry.", 422)
        raise PdfIntakeError("CORRUPT_PDF", f"Failed to read PDF structure: {msg[:180]}", 422)

    return {
        "ok": True,
        "pdf_sha256": pdf_sha256,
        "byte_size": len(pdf_bytes),
        "page_count": len(pages_meta),
        "classifications": summary,
        "pages": pages_meta,
    }


def render_page_png_uri(pdf_path: Path, page_num: int, dpi: int = 120) -> str:
    """Render a 1-indexed PDF page to a base64 PNG data URI for review/fallback."""
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            if page_num < 1 or page_num > len(pdf.pages):
                return ""
            img = pdf.pages[page_num - 1].to_image(resolution=dpi).original
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        return ""
