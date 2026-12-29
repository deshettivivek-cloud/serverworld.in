"""
Geometry-based PDF question and option parser using pdfplumber.

Usage:
    python geometry_parser.py <pdf> <out_dir>
"""

from collections import Counter
import json
import math
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pdfplumber
from PIL import Image, ImageDraw

# ---------------------------------------------------------------------------
# Thresholds & Configuration Constants
# ---------------------------------------------------------------------------
RENDER_DPI = 150
POINTS_PER_INCH = 72.0

# Page-number filtering (lone centred integer in bottom 7% of page)
PAGE_NUM_BOTTOM_FRAC = 0.07
PAGE_NUM_CENTER_TOL_FRAC = 0.12
PAGE_NUM_LINE_Y_TOL_PT = 6.0

# Stop lines
SECTION_RE = re.compile(r"(?i)^(?:sr\s+)?(?:mathematics|maths(?:\s+ii\s*[ab])?|physics|chemistry|biology|part\s*[-–—]?\s*[ab12])$")
KEYS_RE = re.compile(r"(?i)^\s*(?:answer\s*keys?|answers?|keys?)\s*:?\s*$")

# Question anchors
ANCHOR_STYLES: List[Tuple[str, re.Pattern]] = [
    ("dot", re.compile(r"^\d{1,3}\.{1,2}$")),
    ("paren", re.compile(r"^\d{1,3}\)$")),
    ("q_prefix", re.compile(r"^Q\.?\d{1,3}[.)]?$", re.I)),
]
ANCHOR_CLUSTER_TOL_PT = 6.0
TWO_COL_MIN_SEQ = 3

# Question region boundaries
SCAN_UP_MAX_PT = 45.0
WHITE_BAND_MIN_PT = 1.0
SCAN_EXCLUDE_LEFT_PT = 72.0
SCAN_EXCLUDE_RIGHT_PT = 62.0
FALLBACK_TOP_OFFSET_PT = 8.0
STOP_LINE_MARGIN_PT = 2.0
PAGE_NUM_BOTTOM_MARGIN_PT = 2.0
MAX_BOTTOM_FRAC = 0.97

# Image row trimming
WHITE_PIXEL_THRESHOLD = 248
DARK_PIXEL_THRESHOLD = 120
BORDER_DARK_RATIO = 0.80

# Option marker detection & clustering
OPTION_FAMILIES = ["n)", "(n)", "n.", "a)", "(a)", "a.", "a:"]
PAREN_START_RE = re.compile(r"^([1-4])\)")
PAREN_FUSED_RE = re.compile(r"[^0-9.(]([1-4])\)$")
OPT_FAMILY_PATTERNS: Dict[str, re.Pattern] = {
    "(n)": re.compile(r"^\(([1-4])\)"),
    "n.": re.compile(r"^([1-4])\.$"),
    "a)": re.compile(r"^([a-dA-D])\)"),
    "(a)": re.compile(r"^\(([a-dA-D])\)"),
    "a.": re.compile(r"^([a-dA-D])\.$"),
    "a:": re.compile(r"^([a-dA-D]):$"),
}
ROW_CLUSTER_TOL_PT = 6.0

# Option crop box margins
OPT_X_PAD_PT = 2.0
OPT_RIGHT_MARGIN_PT = 56.0
OPT_FIRST_ROW_TOP_PAD_PT = 14.0
OPT_BAND_PAD_PT = 1.0
OPT_BAND_OVERLAP_MIN = 0.30
OPT_GRAPHICS_COL_PAD_PT = 4.0
OPT_GRAPHICS_LOOKBACK_PT = 40.0
OPT_TOP_MARGIN_PT = 1.0

# Math detection (Private Use Area U+E000..U+F8FF and U+FFFD)
PUA_START = 0xE000
PUA_END = 0xF8FF
REPLACEMENT_CHAR = 0xFFFD
LEADING_OPT_MARKER_RE = re.compile(r"^\s*(?:\([1-4a-dA-D]\)|[1-4a-dA-D][).:])\s*")
BRACKET_PUA_RANGES = ((0xF0E6, 0xF0E9), (0xF0EA, 0xF0EB), (0xF0F6, 0xF0FB))
CONFIRMED_SYMBOL_MAP: Dict[int, str] = {
    0x28: "(", 0x29: ")", 0x2B: "+", 0x2D: "−", 0x3D: "=",
    0x44: "Δ", 0x57: "Ω", 0x61: "α", 0x62: "β", 0x6C: "λ",
    0x6D: "μ", 0x70: "π", 0x71: "θ", 0x72: "ρ", 0x74: "τ",
    0x75: "υ", 0xB4: "×",
}

# Answer key parsing
ANSWER_KEY_HEADING_RE = re.compile(r"(?i)(?:answer\s*key|^answers?$|^keys?$)")
ANSWER_KEY_RE = re.compile(r"(?<!\d)(\d{1,3})\s*[).:\-]\s*([A-Da-d1-4])(?!\d)")

# Flag categories
INFO_FLAGS = {"continued", "option_style_differs", "no_answer_key", "text_from_pdf"}
REVIEW_FLAGS = {
    "options_not_found",
    "boundary_fallback",
    "option_top_uncertain",
    "number_gap",
}


class TwoColumnNotSupportedError(Exception):
    """Raised when a document has two columns of question anchors."""


# ---------------------------------------------------------------------------
# Image Helpers
# ---------------------------------------------------------------------------
def trim_image_rows(img: Image.Image) -> Image.Image:
    """Trim top and bottom rows that are all white or >= 80% dark."""
    gray = img.convert("L")
    w, h = gray.size
    if w == 0 or h == 0:
        return img

    raw = gray.tobytes()

    def is_trimmable_row(y: int) -> bool:
        start = y * w
        row = raw[start : start + w]
        dark_count = 0
        all_white = True
        for px in row:
            if px < WHITE_PIXEL_THRESHOLD:
                all_white = False
            if px <= DARK_PIXEL_THRESHOLD:
                dark_count += 1
        if all_white:
            return True
        return (dark_count / w) >= BORDER_DARK_RATIO

    top = 0
    while top < h and is_trimmable_row(top):
        top += 1

    bottom = h - 1
    while bottom >= top and is_trimmable_row(bottom):
        bottom -= 1

    if top > bottom:
        return img
    return img.crop((0, top, w, bottom + 1))


def trim_white_margins(img: Image.Image) -> Image.Image:
    """Trim outer white/border rows and outer all-white left/right columns."""
    trimmed = trim_image_rows(img)
    gray = trimmed.convert("L")
    w, h = gray.size
    if w == 0 or h == 0:
        return trimmed
    raw = gray.tobytes()

    def is_white_col(x: int) -> bool:
        for y in range(h):
            if raw[y * w + x] < WHITE_PIXEL_THRESHOLD:
                return False
        return True

    left = 0
    while left < w and is_white_col(left):
        left += 1
    right = w - 1
    while right >= left and is_white_col(right):
        right -= 1
    if left > right:
        return trimmed
    return trimmed.crop((left, 0, right + 1, h))


def render_cropped_image(page: pdfplumber.page.Page, bbox: Tuple[float, float, float, float]) -> Image.Image:
    """Crop a pdfplumber page at RENDER_DPI and trim white/border rows."""
    x0, y0, x1, y1 = bbox
    x0 = max(0.0, min(x0, float(page.width)))
    y0 = max(0.0, min(y0, float(page.height)))
    x1 = max(x0 + 1.0, min(x1, float(page.width)))
    y1 = max(y0 + 1.0, min(y1, float(page.height)))
    rendered = page.crop((x0, y0, x1, y1)).to_image(resolution=RENDER_DPI).original
    return trim_image_rows(rendered)


def render_option_image(page, bbox, marker) -> Image.Image:
    """Remove a standalone printed option number only across a clear gutter."""
    left, upper, right, lower = page.bbox
    # A double page frame below the last row can cross the entire marker
    # strip. Stop above the frame only when no glyph crosses that boundary.
    if bbox[3] > lower * 0.93:
        for curve in page.curves:
            if curve["x1"] - curve["x0"] < page.width * 0.8 or curve["top"] > upper + page.height * 0.1:
                continue
            pts = curve.get("pts", [])
            for (x, y), (u, v) in zip(pts, pts[1:]):
                if y != v or abs(u - x) < page.width * 0.8 or y < upper + page.height * 0.9:
                    continue
                if marker["word"]["bottom"] + 3 < y <= min(bbox[3], lower) and not any(
                    c.get("text", "ink").strip() and bbox[0] < c["x1"] and c["x0"] < bbox[2]
                    and y - 2 < c["bottom"] and c["top"] < bbox[3]
                    for objects in (page.chars, page.lines, page.rects, page.images, page.curves)
                    for c in objects if not (objects is page.curves and c["top"] < upper + page.height * 0.1
                                             and c["x1"] - c["x0"] > page.width * 0.8)
                ):
                    lower = y - 1
    bbox = (max(left, bbox[0]), max(upper, bbox[1]), min(right, bbox[2]), min(lower, bbox[3]))
    rendered = page.crop(bbox).to_image(resolution=RENDER_DPI)
    # Trim vertically only. Retain the renderer's original horizontal origin
    # and scale, including rounding at the page cropbox boundary.
    image = trim_image_rows(rendered.original)
    word = marker["word"]
    prefix = word.get("printed_prefix", marker["label"] + ")")
    if not word["text"].strip().startswith(prefix):
        return image
    x0, top, x1, bottom = bbox
    edge = float(marker["x1"])
    # A fused word such as "1)H" is safe only with exact marker glyph boxes.
    glyphs = sorted((c for c in page.chars if c["text"].strip()
                     and word["x0"] - 0.1 <= c["x0"] < edge
                     and word["top"] <= (c["top"] + c["bottom"]) / 2 <= word["bottom"]),
                    key=lambda c: c["x0"])
    if "".join(c["text"] for c in glyphs) != prefix or abs(glyphs[-1]["x1"] - edge) > 0.1:
        return image
    # Reject stacked content (including fraction bars) in the marker strip.
    for objects in (page.chars, page.lines, page.curves, page.rects, page.images):
        for obj in objects:
            if obj["x1"] <= x0 or obj["x0"] >= edge or obj["bottom"] <= top or obj["top"] >= bottom:
                continue
            if (objects is page.curves and obj["x0"] < x0 and obj["x1"] > edge
                    and obj["top"] < top and obj["bottom"] > bottom
                    and len(obj.get("pts", [])) >= 5
                    and all(max(x, u) < x0 or min(x, u) > edge or max(y, v) < top or min(y, v) > bottom
                            for (x, y), (u, v) in zip(obj["pts"], obj["pts"][1:]))):
                continue  # enclosing page border
            if objects is page.chars and (
                not obj["text"].strip()
                or (min(bottom, obj["bottom"]) - max(top, obj["top"])) * rendered.scale < 1
                or (
                    obj["text"] in prefix and obj["x0"] >= word["x0"] - 0.1
                    and obj["x1"] <= edge + 0.1 and obj["top"] >= word["top"] - 0.1
                    and obj["bottom"] <= word["bottom"] + 0.1
                )
            ):
                continue
            return image
    origin = page.cropbox[0]
    cut = math.ceil((edge - origin) * rendered.scale) + int((origin - x0) * rendered.scale)
    if 1 <= cut < image.width - 2:
        # Even a subpixel overlap may paint ink. Preserve the entire crop
        # if the strip contains pixels above or below the printed marker.
        strip = rendered.original.crop((0, 0, cut, rendered.original.height)).convert("L")
        y_origin = page.cropbox[1]
        offset = int((y_origin - top) * rendered.scale)
        y0 = max(0, math.floor((word["top"] - y_origin) * rendered.scale) + offset - 1)
        y1 = min(strip.height, math.ceil((word["bottom"] - y_origin) * rendered.scale) + offset + 1)
        if (y0 and strip.crop((0, 0, cut, y0)).getextrema()[0] < WHITE_PIXEL_THRESHOLD
                or y1 < strip.height and strip.crop((0, y1, cut, strip.height)).getextrema()[0] < WHITE_PIXEL_THRESHOLD):
            return image
        gray = image.convert("L")
        if (gray.crop((cut - 1, 0, cut + 1, image.height)).getextrema()[0] >= WHITE_PIXEL_THRESHOLD
                and gray.crop((cut, 0, image.width, image.height)).getextrema()[0] < DARK_PIXEL_THRESHOLD):
            return image.crop((cut, 0, image.width, image.height))
    return image


def stack_images_vertically(images: List[Image.Image]) -> Image.Image:
    """Vertically concatenate multiple PIL images (e.g., continued questions)."""
    if len(images) == 1:
        return images[0]
    max_w = max(im.width for im in images)
    total_h = sum(im.height for im in images)
    canvas = Image.new("RGB", (max_w, total_h), (255, 255, 255))
    y_off = 0
    for im in images:
        rgb = im.convert("RGB")
        canvas.paste(rgb, (0, y_off))
        y_off += rgb.height
    return canvas


def find_nearest_white_band_top(
    gray_page: Image.Image,
    page_width: float,
    page_height: float,
    anchor_top: float,
) -> Optional[float]:
    """
    Scan up to SCAN_UP_MAX_PT above anchor_top for the nearest horizontal
    white band (>= WHITE_BAND_MIN_PT), excluding left/right border margins.
    """
    w_px, h_px = gray_page.size
    scale_x = w_px / page_width
    scale_y = h_px / page_height

    x_left = max(0, int(round(SCAN_EXCLUDE_LEFT_PT * scale_x)))
    x_right = min(w_px, int(round((page_width - SCAN_EXCLUDE_RIGHT_PT) * scale_x)))
    if x_right <= x_left:
        return None

    y_start_px = min(h_px - 1, max(0, int(math.floor(anchor_top * scale_y))))
    y_min_px = max(0, int(math.floor((anchor_top - SCAN_UP_MAX_PT) * scale_y)))
    min_band_px = max(1, int(math.ceil(WHITE_BAND_MIN_PT * scale_y)))

    raw = gray_page.tobytes()
    slice_w = x_right - x_left

    run = 0
    for py in range(y_start_px, y_min_px - 1, -1):
        row_start = py * w_px + x_left
        row = raw[row_start : row_start + slice_w]
        if all(px >= WHITE_PIXEL_THRESHOLD for px in row):
            run += 1
            if run >= min_band_px:
                return max(0.0, py / scale_y)
        else:
            run = 0
    return None


def compute_first_row_option_top(
    page_info: Dict[str, Any],
    marker: Dict[str, Any],
    col_x0: float,
    col_x1: float,
    region_top: float,
    row_bottom: float,
) -> Tuple[float, bool]:
    """
    Object-based top boundary for a first-row option in column C=[col_x0, col_x1].
    Returns (crop_top, is_uncertain).
    """
    m_top = float(marker["top"])
    m_bot = float(marker["bottom"])
    col_width = max(0.0, col_x1 - col_x0)

    # 1. Text band: words in C with >= 30% vertical overlap with [m_top - 1, m_bot + 1]
    band_y0 = m_top - OPT_BAND_PAD_PT
    band_y1 = m_bot + OPT_BAND_PAD_PT
    band_tops: List[float] = []
    for w in page_info["words"]:
        if float(w["x1"]) <= col_x0 or float(w["x0"]) >= col_x1:
            continue
        wh = max(1e-6, float(w["bottom"]) - float(w["top"]))
        ov = max(0.0, min(float(w["bottom"]), band_y1) - max(float(w["top"]), band_y0))
        if (ov / wh) >= OPT_BAND_OVERLAP_MIN:
            band_tops.append(float(w["top"]))
    top_text = min(band_tops) if band_tops else m_top

    # Identify stem text lines above the marker row that span beyond C
    spanning_stem_lines = [
        ln
        for ln in page_info["text_lines"]
        if not is_stop_line_word(ln, page_info["stop_lines"])
        and float(ln["top"]) >= region_top - 2.0
        and float(ln["top"]) < m_top - 2.0
        and float(ln["bottom"]) <= m_top + 2.0
        and (float(ln["x0"]) < col_x0 - 1.0 or float(ln["x1"]) > col_x1 + 1.0)
    ]
    stem_bottom = max((float(ln["bottom"]) for ln in spanning_stem_lines), default=region_top)

    # 2. Graphics G inside C (+/- 4 pt), not wider than C, intersecting [m_top - 4, m_bot + 4]
    page = page_info["page"]
    g_boxes: List[Tuple[float, float, float, float]] = []
    for obj_list in (page.lines, page.curves, page.rects, page.images):
        for obj in obj_list:
            ox0 = float(obj["x0"])
            otop = float(obj["top"])
            ox1 = float(obj["x1"])
            obot = float(obj["bottom"])
            if (ox1 - ox0) > col_width:
                continue
            if ox0 < col_x0 - OPT_GRAPHICS_COL_PAD_PT or ox1 > col_x1 + OPT_GRAPHICS_COL_PAD_PT:
                continue
            if obot < m_top - OPT_GRAPHICS_COL_PAD_PT or otop > m_bot + OPT_GRAPHICS_COL_PAD_PT:
                continue
            if otop < region_top or otop < stem_bottom:
                continue
            g_boxes.append((ox0, otop, ox1, obot))

    # 3. If G is not empty, expand by 4 pt and absorb overlapping words in C twice
    if g_boxes:
        gx0 = min(b[0] for b in g_boxes)
        gtop = min(b[1] for b in g_boxes)
        gx1 = max(b[2] for b in g_boxes)
        gbot = max(b[3] for b in g_boxes)

        for _ in range(2):
            ex0 = gx0 - OPT_GRAPHICS_COL_PAD_PT
            etop = gtop - OPT_GRAPHICS_COL_PAD_PT
            ex1 = gx1 + OPT_GRAPHICS_COL_PAD_PT
            ebot = gbot + OPT_GRAPHICS_COL_PAD_PT
            for w in page_info["words"]:
                wx0, wtop, wx1, wbot = float(w["x0"]), float(w["top"]), float(w["x1"]), float(w["bottom"])
                if wx1 <= col_x0 or wx0 >= col_x1:
                    continue
                if wtop < region_top or wtop < stem_bottom or wbot > row_bottom:
                    continue
                if wx1 >= ex0 and wx0 <= ex1 and wbot >= etop and wtop <= ebot:
                    gx0 = min(gx0, wx0)
                    gtop = min(gtop, wtop)
                    gx1 = max(gx1, wx1)
                    gbot = max(gbot, wbot)

        crop_top = min(top_text, gtop) - OPT_TOP_MARGIN_PT
    else:
        crop_top = m_top - OPT_TOP_MARGIN_PT

    # 5. Never go above region_top
    crop_top = max(region_top, crop_top)

    # 6. Flag if crop still contains a word on a spanning stem line entirely above m_top
    is_uncertain = False
    for w in page_info["words"]:
        wcx = (float(w["x0"]) + float(w["x1"])) / 2.0
        wcy = (float(w["top"]) + float(w["bottom"])) / 2.0
        if col_x0 <= wcx <= col_x1 and crop_top <= wcy <= row_bottom and float(w["bottom"]) < m_top:
            for ln in spanning_stem_lines:
                if float(ln["top"]) - 1.0 <= wcy <= float(ln["bottom"]) + 1.0:
                    is_uncertain = True
                    break
        if is_uncertain:
            break

    return crop_top, is_uncertain


# ---------------------------------------------------------------------------
# Page Preprocessing & Stop-Line Tracking
# ---------------------------------------------------------------------------
def filter_page_words(
    words: List[Dict[str, Any]],
    page_width: float,
    page_height: float,
) -> Tuple[List[Dict[str, Any]], Optional[float]]:
    """
    Drop a lone integer word centred horizontally in the bottom 7% of the page.
    Returns (kept_words, detected_page_num_top).
    """
    bottom_cutoff = page_height * (1.0 - PAGE_NUM_BOTTOM_FRAC)
    center_x = page_width / 2.0
    center_tol = page_width * PAGE_NUM_CENTER_TOL_FRAC

    kept: List[Dict[str, Any]] = []
    page_num_top: Optional[float] = None
    for idx, w in enumerate(words):
        txt = w["text"].strip()
        if txt.isdigit() and w["top"] >= bottom_cutoff:
            w_cx = (w["x0"] + w["x1"]) / 2.0
            if abs(w_cx - center_x) <= center_tol:
                has_neighbor = any(
                    # Lowered subscripts can overlap text despite a large top offset.
                    j != idx and (abs(other["top"] - w["top"]) <= PAGE_NUM_LINE_Y_TOL_PT
                        or min(w["bottom"], other["bottom"]) - max(w["top"], other["top"])
                        >= 0.5 * (w["bottom"] - w["top"]))
                    for j, other in enumerate(words)
                )
                if not has_neighbor:
                    w_top = float(w["top"])
                    page_num_top = w_top if page_num_top is None else min(page_num_top, w_top)
                    continue
        kept.append(w)
    return kept, page_num_top


def parse_pages(pdf: pdfplumber.PDF) -> List[Dict[str, Any]]:
    """Extract words, text lines, stop lines, active intervals, and grayscale renders."""
    pages_data: List[Dict[str, Any]] = []
    current_section = ""
    in_keys = False

    for page_idx, page in enumerate(pdf.pages):
        raw_words = page.extract_words() or []
        words, page_num_top = filter_page_words(raw_words, float(page.width), float(page.height))
        content_bottom = (
            page_num_top - PAGE_NUM_BOTTOM_MARGIN_PT
            if page_num_top is not None
            else float(page.height) * MAX_BOTTOM_FRAC
        )
        text_lines = page.extract_text_lines() or []
        text_lines_sorted = sorted(text_lines, key=lambda ln: ln["top"])

        stop_lines: List[Dict[str, Any]] = []
        active_intervals: List[Tuple[float, float, str]] = []
        active_start: Optional[float] = 0.0 if not in_keys else None
        active_sec = current_section

        for ln in text_lines_sorted:
            txt = ln.get("text", "").strip()
            if SECTION_RE.match(txt):
                if active_start is not None:
                    active_intervals.append((active_start, ln["top"], active_sec))
                current_section = txt
                in_keys = False
                active_start = ln["bottom"]
                active_sec = current_section
                stop_lines.append({"top": ln["top"], "bottom": ln["bottom"], "text": txt, "kind": "section"})
            elif KEYS_RE.match(txt):
                if active_start is not None:
                    active_intervals.append((active_start, ln["top"], active_sec))
                    active_start = None
                in_keys = True
                stop_lines.append({"top": ln["top"], "bottom": ln["bottom"], "text": txt, "kind": "keys"})

        if active_start is not None:
            active_intervals.append((active_start, float(page.height), active_sec))

        gray_render = page.to_image(resolution=RENDER_DPI).original.convert("L")

        pages_data.append(
            {
                "page_idx": page_idx,
                "page_num": page_idx + 1,
                "page": page,
                "width": float(page.width),
                "height": float(page.height),
                "content_bottom": content_bottom,
                "words": words,
                "text_lines": text_lines_sorted,
                "stop_lines": stop_lines,
                "active_intervals": active_intervals,
                "gray_render": gray_render,
            }
        )

    return pages_data


def get_active_section_at_y(page_info: Dict[str, Any], y: float) -> Optional[str]:
    """Return the active section name at y, or None if y is in a KEYS-excluded zone."""
    for y0, y1, sec in page_info["active_intervals"]:
        if y0 <= y <= y1:
            return sec
    return None


def is_stop_line_word(word: Dict[str, Any], stop_lines: List[Dict[str, Any]]) -> bool:
    """Check whether a word falls vertically on a stop line."""
    w_cy = (word["top"] + word["bottom"]) / 2.0
    for sl in stop_lines:
        if sl["top"] - 1.0 <= w_cy <= sl["bottom"] + 1.0:
            return True
    return False


# ---------------------------------------------------------------------------
# Option Marker Extraction & Clustering
# ---------------------------------------------------------------------------
def _norm_opt_label(raw: str) -> str:
    ch = raw.upper()
    if ch in ("A", "B", "C", "D"):
        return str(ord(ch) - ord("A") + 1)
    return ch


def _marker_end_x1(page_info: Dict[str, Any], w: Dict[str, Any], marker_len: int) -> float:
    """Return the x1 coordinate of the end of the marker characters (not the whole glued word)."""
    txt = w["text"].strip()
    wx0, wx1 = float(w["x0"]), float(w["x1"])
    if not txt or marker_len >= len(txt):
        return wx1
    wtop, wbot = float(w["top"]), float(w["bottom"])
    wchars = [
        ch
        for ch in page_info["page"].chars
        if (ch.get("text") or "").strip()
        and wx0 - 1.0 <= (float(ch["x0"]) + float(ch["x1"])) / 2.0 <= wx1 + 1.0
        and wtop - 1.0 <= (float(ch["top"]) + float(ch["bottom"])) / 2.0 <= wbot + 1.0
    ]
    wchars.sort(key=lambda c: float(c["x0"]))
    if len(wchars) >= marker_len:
        return float(wchars[marker_len - 1]["x1"])
    return wx0 + (wx1 - wx0) * (marker_len / len(txt))


def extract_markers_from_words(
    words: List[Dict[str, Any]],
    page_info: Dict[str, Any],
    family: str = "n)",
    anchor_word_ids: Optional[set] = None,
) -> List[Dict[str, Any]]:
    """
    Find candidate option markers from words for the given option family,
    ignoring accepted anchor words.
    """
    markers: List[Dict[str, Any]] = []
    for w in words:
        if anchor_word_ids and id(w) in anchor_word_ids:
            continue
        txt = w["text"].strip()
        if family == "n)":
            m_start = PAREN_START_RE.match(txt)
            if m_start:
                markers.append(
                    {
                        "label": m_start.group(1),
                        "x0": float(w["x0"]),
                        "x1": _marker_end_x1(page_info, w, len(m_start.group(0))),
                        "top": float(w["top"]),
                        "bottom": float(w["bottom"]),
                        "page_info": page_info,
                        "word": w,
                    }
                )
                continue
            m_fused = PAREN_FUSED_RE.search(txt)
            if m_fused and len(txt) > 0:
                word_width = float(w["x1"]) - float(w["x0"])
                est_x0 = float(w["x1"]) - 2.0 * word_width / len(txt)
                # Resolve a trailing marker using the actual glyph boxes.
                # In "+C2)" the C belongs to the preceding integral. The
                # isolated printed "S3)" is one label with no intervening gap.
                parts = sorted((c for c in page_info["page"].chars if c["text"].strip()
                                and w["x0"] <= (c["x0"] + c["x1"]) / 2 <= w["x1"]
                                and w["top"] <= (c["top"] + c["bottom"]) / 2 <= w["bottom"]),
                               key=lambda c: c["x0"])
                marker_word = w
                if len(parts) >= 3 and "".join(c["text"] for c in parts) == txt:
                    prev, digit, close = parts[-3:]
                    gap = digit["x0"] - prev["x1"]
                    if gap >= 1.0:
                        est_x0 = digit["x0"]
                        marker_word = dict(w, text=txt[-2:], x0=digit["x0"],
                                           split_x=(digit["x0"] + prev["x1"]) / 2,
                                           top=digit["top"], bottom=close["bottom"])
                    elif (txt == "S3)" and abs(gap) < 0.1 and prev["fontname"] == digit["fontname"]
                          and not any(c["text"].strip() and 0 < prev["x0"] - c["x1"] < digit["size"]
                                      and w["top"] < (c["top"] + c["bottom"]) / 2 < w["bottom"]
                                      for c in page_info["page"].chars)):
                        est_x0 = w["x0"]
                        marker_word = dict(w, printed_prefix=txt)
                markers.append(
                    {
                        "label": m_fused.group(1),
                        "x0": est_x0,
                        "x1": float(w["x1"]),
                        "top": float(w["top"]),
                        "bottom": float(w["bottom"]),
                        "page_info": page_info,
                        "word": marker_word,
                    }
                )
        else:
            pat = OPT_FAMILY_PATTERNS.get(family)
            if not pat:
                continue
            m = pat.match(txt)
            if m:
                markers.append(
                    {
                        "label": _norm_opt_label(m.group(1)),
                        "x0": float(w["x0"]),
                        "x1": _marker_end_x1(page_info, w, len(m.group(0))),
                        "top": float(w["top"]),
                        "bottom": float(w["bottom"]),
                        "page_info": page_info,
                        "word": w,
                    }
                )
    return markers


def _count_1d_clusters(vals: List[float], tol: float) -> int:
    if not vals:
        return 0
    sorted_v = sorted(vals)
    clusters = 1
    anchor = sorted_v[0]
    for v in sorted_v[1:]:
        if v - anchor > tol:
            clusters += 1
            anchor = v
    return clusters


def cluster_and_select_1234(markers: List[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """
    Cluster markers into rows (tops within ROW_CLUSTER_TOL_PT) per page,
    order pages -> rows top-to-bottom -> markers left-to-right, enumerate every
    in-order 4-label chain (1, 2, 3, 4), score by
    (distinct x0 clusters within 6 pt) * (distinct row tops within 4 pt),
    and choose the lowest score (ties broken by LAST chain in reading order).
    """
    if len(markers) < 4:
        return None

    # Group by page_num first so continuation pages stay after primary page
    by_page: Dict[int, List[Dict[str, Any]]] = {}
    for m in markers:
        pnum = m["page_info"]["page_num"]
        by_page.setdefault(pnum, []).append(m)

    ordered: List[Dict[str, Any]] = []
    for pnum in sorted(by_page.keys()):
        p_markers = sorted(by_page[pnum], key=lambda m: (m["top"], m["x0"]))
        rows: List[List[Dict[str, Any]]] = []
        for m in p_markers:
            if not rows or abs(m["top"] - rows[-1][0]["top"]) > ROW_CLUSTER_TOL_PT:
                rows.append([m])
            else:
                rows[-1].append(m)
        for row in rows:
            row.sort(key=lambda m: m["x0"])
            ordered.extend(row)

    pos_by_label: Dict[str, List[int]] = {"1": [], "2": [], "3": [], "4": []}
    for idx, m in enumerate(ordered):
        lbl = m["label"]
        if lbl in pos_by_label:
            pos_by_label[lbl].append(idx)

    if not all(pos_by_label[lbl] for lbl in ("1", "2", "3", "4")):
        return None

    best_score: Optional[int] = None
    best_seq: Optional[List[Dict[str, Any]]] = None

    for i1 in pos_by_label["1"]:
        for i2 in pos_by_label["2"]:
            if i2 <= i1:
                continue
            for i3 in pos_by_label["3"]:
                if i3 <= i2:
                    continue
                for i4 in pos_by_label["4"]:
                    if i4 <= i3:
                        continue
                    seq = [ordered[i1], ordered[i2], ordered[i3], ordered[i4]]
                    x_clusters = _count_1d_clusters([m["x0"] for m in seq], 6.0)
                    # Include page_num offset so cross-page rows never merge
                    y_vals = [m["page_info"]["page_num"] * 10000.0 + m["top"] for m in seq]
                    y_clusters = _count_1d_clusters(y_vals, 4.0)
                    score = x_clusters * y_clusters
                    if best_score is None or score <= best_score:
                        best_score = score
                        best_seq = seq

    return best_seq


def region_words_for_slice(
    page_info: Dict[str, Any],
    y0: float,
    y1: float,
) -> List[Dict[str, Any]]:
    """Return non-stop-line active words inside [y0, y1] on page_info."""
    out: List[Dict[str, Any]] = []
    for w in page_info["words"]:
        w_cy = (w["top"] + w["bottom"]) / 2.0
        if y0 <= w_cy <= y1:
            if is_stop_line_word(w, page_info["stop_lines"]):
                continue
            if get_active_section_at_y(page_info, w_cy) is None:
                continue
            out.append(w)
    out.sort(key=lambda w: (w["top"], w["x0"]))
    return out


# ---------------------------------------------------------------------------
# Option Box Math & Text Helpers
# ---------------------------------------------------------------------------
def has_pua_or_replacement(text: str) -> bool:
    for c in text:
        code = ord(c)
        if (PUA_START <= code <= PUA_END) or code == REPLACEMENT_CHAR:
            return True
    return False


def _is_bracket_pua(cp: int) -> bool:
    return any(lo <= cp <= hi for lo, hi in BRACKET_PUA_RANGES)


def page_nonborder_vectors(page_info: Dict[str, Any]) -> List[Tuple[float, float, float, float]]:
    pg = page_info["page"]
    pw = float(page_info["width"])
    vecs: List[Tuple[float, float, float, float]] = []
    for obj in list(pg.lines) + list(pg.curves):
        ox0, oy0, ox1, oy1 = float(obj["x0"]), float(obj["top"]), float(obj["x1"]), float(obj["bottom"])
        if (ox1 - ox0) >= 0.5 * pw:
            continue
        if (ox1 < 72.0 or ox0 > pw - 62.0) and (oy1 - oy0) > 40.0:
            continue
        vecs.append((ox0, oy0, ox1, oy1))
    return vecs


def is_field_linear(chars: List[Dict[str, Any]], vectors: List[Tuple[float, float, float, float]]) -> bool:
    if vectors:
        return False
    for c in chars:
        for ch in c.get("text", ""):
            cp = ord(ch)
            if cp == REPLACEMENT_CHAR or cp in (0xF024, 0xF083) or _is_bracket_pua(cp):
                return False
            if PUA_START <= cp <= PUA_END:
                if not (0xF000 <= cp <= 0xF0FF and (cp & 0xFF) in CONFIRMED_SYMBOL_MAP):
                    return False
    return True


def reconstruct_linear_text(chars: List[Dict[str, Any]]) -> Optional[str]:
    if not chars:
        return ""
    sorted_chars = sorted(chars, key=lambda c: ((float(c["top"]) + float(c["bottom"])) / 2.0, float(c["x0"])))
    lines: List[List[Dict[str, Any]]] = []
    line_bounds: List[Tuple[float, float]] = []
    for ch in sorted_chars:
        ctop, cbot = float(ch["top"]), float(ch["bottom"])
        # A vector hat can sit just above its base with no vertical
        # overlap, so detect overprinting before grouping into lines.
        if ch.get("text") == "^" and any(
            (base.get("text") or "").isalpha()
            and float(base["x0"]) < float(ch["x1"])
            and float(base["x1"]) > float(ch["x0"])
            and abs(float(base["top"]) - cbot) <= 1.0
            for base in chars
        ):
            return None
        placed = False
        for idx, (ltop, lbot) in enumerate(line_bounds):
            overlap = min(cbot, lbot) - max(ctop, ltop)
            # Tall parentheses can graze the preceding baseline.
            if overlap >= 0.30 * min(cbot - ctop, lbot - ltop) or abs(ctop - ltop) <= 4.0:
                lines[idx].append(ch)
                if float(ch.get("size", 0.0)) >= 0.8 * max(float(x.get("size", 0.0)) for x in lines[idx]):
                    line_bounds[idx] = (min(ltop, ctop), max(lbot, cbot))
                placed = True
                break
        if not placed:
            lines.append([ch])
            line_bounds.append((ctop, cbot))
    # Order lines top-to-bottom
    lines = [ln for _, ln in sorted(zip([lb[0] for lb in line_bounds], lines), key=lambda p: p[0])]

    out_lines: List[str] = []
    for ln in lines:
        ln.sort(key=lambda c: float(c["x0"]))
        sizes = [round(float(c.get("size", 10.0)), 1) for c in ln if (c.get("text") or "").strip()]
        if not sizes:
            continue
        main_size = Counter(sizes).most_common(1)[0][0]
        main_bottoms = [
            float(c["bottom"])
            for c in ln
            if round(float(c.get("size", 10.0)), 1) == main_size and (c.get("text") or "").strip()
        ]
        main_bottom = sorted(main_bottoms)[len(main_bottoms) // 2] if main_bottoms else float(ln[0]["bottom"])

        tokens: List[Tuple[str, str]] = []
        prev_x1: Optional[float] = None
        prev_kind: Optional[str] = None
        prev_font = None
        prev_was_space = False
        # PDF text extraction often places adjacent glyphs a fraction of a
        # point apart even within words. Use a font-relative threshold that
        # is high enough to preserve those joins while still separating words.
        space_gap_thresh = 0.16 * main_size
        greek_syms = set("αβλθπρτυΔΩμ")
        for index, ch in enumerate(ln):
            raw = ch.get("text", "")
            if not raw:
                continue
            if not raw.strip():
                if tokens and not prev_was_space and prev_kind == "norm":
                    tokens.append(("norm", " "))
                    prev_was_space = True
                continue
            mapped_chars: List[str] = []
            for rch in raw:
                cp = ord(rch)
                if 0xF000 <= cp <= 0xF0FF and (cp & 0xFF) in CONFIRMED_SYMBOL_MAP:
                    mapped_chars.append(CONFIRMED_SYMBOL_MAP[cp & 0xFF])
                elif (PUA_START <= cp <= PUA_END) or cp == REPLACEMENT_CHAR:
                    return None
                else:
                    mapped_chars.append(rch)
            txt = "".join(mapped_chars)

            sz = float(ch.get("size", main_size))
            bot = float(ch["bottom"])
            kind = "norm"
            if sz < 0.8 * main_size and txt.strip():
                if bot < main_bottom - 1.0:
                    kind = "sup"
                elif bot > main_bottom + 1.0:
                    kind = "sub"

            # Raised carets are overprinted vector hats, sometimes sorted
            # before their base. Preserve the crop instead of emitting ^{^}.
            if kind == "sup" and "^" in txt:
                return None

            if prev_x1 is not None and not prev_was_space:
                gap = float(ch["x0"]) - prev_x1
                threshold = space_gap_thresh
                # At 12 pt the sample switches fonts across "is 3" (1.45 pt),
                # "0.02 μF" (1.15 pt) and exponent-to-unit (0.89 pt).
                # Font changes alone also occur inside cosec (up to 1.54 pt).
                if prev_font and ch.get("fontname") and prev_font != ch["fontname"]:
                    left = tokens[-1][1]
                    if prev_kind == "sup" and txt.isupper():
                        threshold = 0.07 * main_size
                    elif prev_kind == "sup" and txt.islower():
                        threshold = 0.15 * main_size  # 1.90 pt before "and" at 12 pt
                    elif prev_kind == "norm" and (
                        (txt.isdigit() and re.search(r"\b[a-z]{2,}$", left))
                        or (left[-1].isdigit() and txt == "μ")
                    ):
                        threshold = 0.09 * main_size
                # A prose word followed by a scripted variable can share
                # the same italic font ("then l²": 1.32 pt at 12 pt).
                if kind == prev_kind == "norm" and txt.isalpha():
                    left = tokens[-1][1]
                    if left.endswith(",") and txt.islower():
                        threshold = 0.09 * main_size
                    elif (index + 1 < len(ln)
                          and float(ln[index + 1].get("size", main_size)) < 0.8 * main_size
                          and re.search(r"\b[a-z]{3,}$", left)):
                        threshold = 0.10 * main_size
                if kind == "norm" and gap > threshold:
                    tokens.append(("norm", " "))
            if tokens and tokens[-1][0] == kind:
                tokens[-1] = (kind, tokens[-1][1] + txt)
            else:
                tokens.append((kind, txt))
            prev_x1 = float(ch["x1"])
            prev_kind = kind
            prev_font = ch.get("fontname")
            prev_was_space = False

        # Insert space between a >=2-letter word and an adjacent mapped Greek symbol when no gap existed
        spaced_tokens: List[Tuple[str, str]] = []
        for k, t in tokens:
            if k == "norm":
                # Keep compact products such as BVπR and πRBV intact.
                t = re.sub(r"([A-Za-z][a-z]+)([" + "".join(greek_syms) + r"])", r"\1 \2", t)
                t = re.sub(r"([" + "".join(greek_syms) + r"])([A-Za-z][a-z]+)", r"\1 \2", t)
            spaced_tokens.append((k, t))
        tokens = spaced_tokens

        rendered: List[str] = []
        i = 0
        while i < len(tokens):
            k, t = tokens[i]
            if k in ("sup", "sub"):
                base = ""
                if rendered and rendered[-1] != " ":
                    prev = rendered.pop()
                    # Keep a decimal mantissa together when the PDF uses a
                    # literal x. An actual × already separates the power.
                    scientific = re.search(r"(?<![\w.])(\d+\.\d+)x10$", prev) if k == "sup" else None
                    # Keep a complete parenthesized group inside the same
                    # math span as its subscript, e.g. Ca(OH)₂.
                    group = re.search(r"(\([A-Za-z0-9]+\))$", prev) if k == "sub" else None
                    m_base = scientific or group or re.search(r"([0-9A-Za-z]+|\S)$", prev)
                    if m_base:
                        base = scientific.group(1) + r"\times 10" if scientific else m_base.group(1)
                        prefix = prev[: m_base.start()]
                        if prefix:
                            rendered.append(prefix)
                if not base:
                    return None
                scripts = []
                while i < len(tokens) and tokens[i][0] in ("sup", "sub"):
                    sk, st = tokens[i]
                    if sk == "sup":
                        st = re.sub(r"^–(?=\d+$)", "-", st)
                    op = "^" if sk == "sup" else "_"
                    scripts.append(f"{op}{{{st.strip()}}}")
                    i += 1
                rendered.append(f"${base}{''.join(scripts)}$")
                continue
            rendered.append(t)
            i += 1
        out_lines.append("".join(rendered).strip())

    res = re.sub(r"\s+", " ", " ".join(out_lines)).strip()
    if has_pua_or_replacement(res):
        return None
    return res


def has_math_in_bbox(
    page: pdfplumber.page.Page,
    bbox: Tuple[float, float, float, float],
    marker_row_band: Optional[Tuple[float, float]] = None,
) -> bool:
    """
    True if option box contains PUA/replacement chars or page-level vector/image
    objects lying inside bbox (+/- 4 pt), intersecting marker_row_band if given,
    and covering < 50% of page width.
    """
    pw = float(page.width)
    x0 = max(0.0, min(bbox[0], pw))
    y0 = max(0.0, min(bbox[1], float(page.height)))
    x1 = max(x0 + 1.0, min(bbox[2], pw))
    y1 = max(y0 + 1.0, min(bbox[3], float(page.height)))
    max_obj_w = 0.50 * pw

    for obj_list in (page.lines, page.curves, page.rects, page.images):
        for obj in obj_list:
            ox0 = float(obj["x0"])
            otop = float(obj["top"])
            ox1 = float(obj["x1"])
            obot = float(obj["bottom"])
            if (ox1 - ox0) >= max_obj_w:
                continue
            if marker_row_band is not None:
                if obot < marker_row_band[0] or otop > marker_row_band[1]:
                    continue
            if (
                ox0 >= x0 - OPT_GRAPHICS_COL_PAD_PT
                and ox1 <= x1 + OPT_GRAPHICS_COL_PAD_PT
                and otop >= y0 - OPT_GRAPHICS_COL_PAD_PT
                and obot <= y1 + OPT_GRAPHICS_COL_PAD_PT
            ):
                return True

    for ch in page.chars:
        cx = (float(ch["x0"]) + float(ch["x1"])) / 2.0
        cy = (float(ch["top"]) + float(ch["bottom"])) / 2.0
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            if has_pua_or_replacement(ch.get("text", "")):
                return True
    return False


def compute_option_content_bottom(
    page_info: Dict[str, Any],
    marker: Dict[str, Any],
    col_x0: float,
    col_x1: float,
    next_anchor_top: Optional[float] = None,
) -> float:
    """
    Compute the bottom of an option's content by downward connected growth:
    1. Start from words in C overlapping [m.top - 1, m.bottom + 1] by >= 30%
       and vector/image objects inside C (+/- 4 pt, narrower than C) intersecting that band.
    2. Repeat up to 6 times: add words/objects inside C with top <= current_bottom + 4
       and bottom > current_bottom, excluding words on text lines spanning beyond C.
    3. Cap at next_anchor_top if provided.
    """
    m_top = float(marker["top"])
    m_bot = float(marker["bottom"])
    col_width = max(0.0, col_x1 - col_x0)
    pw = float(page_info["width"])
    max_obj_w = 0.50 * pw

    spanning_lines = [
        ln
        for ln in page_info["text_lines"]
        if (float(ln["x0"]) < col_x0 - 1.0 or float(ln["x1"]) > col_x1 + 1.0)
    ]

    def is_spanning_word(w: Dict[str, Any]) -> bool:
        wcy = (float(w["top"]) + float(w["bottom"])) / 2.0
        for ln in spanning_lines:
            if float(ln["top"]) - 1.0 <= wcy <= float(ln["bottom"]) + 1.0:
                return True
        return False

    cand_words: List[Tuple[float, float]] = []
    for w in page_info["words"]:
        wx0, wx1 = float(w["x0"]), float(w["x1"])
        if wx1 <= col_x0 or wx0 >= col_x1:
            continue
        if is_spanning_word(w):
            continue
        cand_words.append((float(w["top"]), float(w["bottom"])))

    page = page_info["page"]
    cand_objs: List[Tuple[float, float]] = []
    for obj_list in (page.lines, page.curves, page.rects, page.images):
        for obj in obj_list:
            ox0 = float(obj["x0"])
            otop = float(obj["top"])
            ox1 = float(obj["x1"])
            obot = float(obj["bottom"])
            ow = ox1 - ox0
            if ow >= col_width or ow >= max_obj_w:
                continue
            if ox1 <= SCAN_EXCLUDE_LEFT_PT + 2.0 or ox0 >= pw - SCAN_EXCLUDE_RIGHT_PT - 2.0:
                continue
            if ox0 >= col_x0 - OPT_GRAPHICS_COL_PAD_PT and ox1 <= col_x1 + OPT_GRAPHICS_COL_PAD_PT:
                cand_objs.append((otop, obot))

    band_y0 = m_top - OPT_BAND_PAD_PT
    band_y1 = m_bot + OPT_BAND_PAD_PT
    start_bots: List[float] = [m_bot]

    for wtop, wbot in cand_words:
        wh = max(1e-6, wbot - wtop)
        ov = max(0.0, min(wbot, band_y1) - max(wtop, band_y0))
        if (ov / wh) >= OPT_BAND_OVERLAP_MIN:
            start_bots.append(wbot)

    for otop, obot in cand_objs:
        if obot >= band_y0 and otop <= band_y1:
            start_bots.append(obot)

    current_bottom = max(start_bots)
    if next_anchor_top is not None:
        current_bottom = min(current_bottom, next_anchor_top)

    for _ in range(6):
        new_max = current_bottom
        for wtop, wbot in cand_words:
            if wtop <= current_bottom + OPT_GRAPHICS_COL_PAD_PT and wbot > current_bottom:
                if next_anchor_top is None or wtop < next_anchor_top:
                    new_max = max(new_max, wbot)
        for otop, obot in cand_objs:
            if otop <= current_bottom + OPT_GRAPHICS_COL_PAD_PT and obot > current_bottom:
                if next_anchor_top is None or otop < next_anchor_top:
                    new_max = max(new_max, obot)
        if next_anchor_top is not None:
            new_max = min(new_max, next_anchor_top)
        if new_max <= current_bottom:
            break
        current_bottom = new_max

    return current_bottom


def region_has_stem_graphics(
    page_slices: List[Tuple[Dict[str, Any], float, float]],
    option_boxes_by_page: Dict[int, List[Tuple[float, float, float, float]]],
) -> bool:
    """True if any region slice has non-border vector or image objects outside option boxes."""
    for p_info, y0, y1 in page_slices:
        page = p_info["page"]
        pnum = p_info["page_num"]
        pw = p_info["width"]
        ph = p_info["height"]
        content_w = max(1.0, pw - SCAN_EXCLUDE_LEFT_PT - SCAN_EXCLUDE_RIGHT_PT)
        opt_boxes = option_boxes_by_page.get(pnum, [])

        for obj_list in (page.lines, page.curves, page.rects, page.images):
            for obj in obj_list:
                ox0 = float(obj["x0"])
                otop = float(obj["top"])
                ox1 = float(obj["x1"])
                obot = float(obj["bottom"])
                if obot < y0 or otop > y1:
                    continue
                ow = ox1 - ox0
                oh = obot - otop
                # Ignore page borders
                if ox1 <= SCAN_EXCLUDE_LEFT_PT + 2.0 or ox0 >= pw - SCAN_EXCLUDE_RIGHT_PT - 2.0:
                    continue
                if ow >= content_w * 0.95 or oh >= ph * 0.45:
                    continue
                ocx = (ox0 + ox1) / 2.0
                ocy = (otop + obot) / 2.0
                in_opt = any(
                    (bx0 - 2.0) <= ocx <= (bx1 + 2.0) and (by0 - 2.0) <= ocy <= (by1 + 2.0)
                    for bx0, by0, bx1, by1 in opt_boxes
                )
                if not in_opt:
                    return True
    return False


def finish_image_strips(page, top, boundary, next_top):
    """Recover an axis crossing the whitespace estimate before the next stem."""
    pieces = sorted((im for im in page.images if top < im["top"] <= next_top),
                    key=lambda im: im["top"])
    if not pieces or not any(im["top"] <= boundary <= im["bottom"] for im in pieces):
        return boundary
    last = pieces[-1]
    if last["bottom"] > next_top + 1 or any(
            abs(im["x0"] - last["x0"]) > .1 or abs(im["x1"] - last["x1"]) > .1
            or im["top"] > prev["bottom"] + .1 for prev, im in zip(pieces, pieces[1:])):
        return boundary
    src = page.to_image(resolution=RENDER_DPI)
    scale = src.scale
    gray = src.original.convert("L")
    y0, y1 = int(boundary * scale), math.ceil(last["bottom"] * scale)
    if y0 <= 0 or y1 <= y0 or y1 > gray.height:
        return boundary
    # Only extend a constant vertical stroke. Reject new ink anywhere
    # inside the page frame, including the next question's number.
    def ink(y):
        return gray.crop((0, y, gray.width, y + 1)).point(lambda v: 255 if v < 200 else 0)
    line = ink(y0 - 1)
    if not line.crop((int(last["x0"] * scale), 0, int(last["x1"] * scale), 1)).getbbox():
        return boundary
    if any(ink(y) != line for y in range(y0, y1)):
        return boundary
    return (y1 + .01) / scale


def separate_figure(page, top, bottom, chars, option_boxes):
    """Only accept one continuous embedded panel below plain prose.
    Vector-only drawings need label and page-frame ownership we cannot prove.
    """
    if len(option_boxes) != 4 or not chars:
        return None
    panels = sorted((im for im in page.images if top <= im["top"] < bottom),
                    key=lambda im: im["top"])
    if not panels:
        return None
    first = panels[0]
    left, right, start = first["x0"], first["x1"], first["top"]
    end = start
    for im in panels:
        if (abs(im["x0"] - left) > .1 or abs(im["x1"] - right) > .1
                or im["top"] > end + .1):
            return None
        end = max(end, im["bottom"])
    if right - left < 36 or end - start < 24 or end > bottom:
        return None
    if any(x0 < right + 1 and x1 > left - 1 and y0 < end + 1 and y1 > start - 1
           for x0, y0, x1, y1 in option_boxes):
        return None
    # Reject partial vector drawings, nearby labels and inline math.
    for obj in page.lines + page.curves + page.rects:
        if obj["top"] < top and obj["bottom"] > end and obj["x1"] - obj["x0"] > .8 * page.width:
            continue
        if obj["bottom"] > top and obj["top"] < end:
            return None
    visible = [c for c in chars if c["text"].strip()]
    if not visible or any(c["bottom"] > start - 1 or has_pua_or_replacement(c["text"]) for c in visible):
        return None
    if not is_field_linear(chars, []):
        return None
    text = reconstruct_linear_text(chars)
    if not text or "$" in text or not re.search(r"\b(?:figure|graph|diagram)\b", text, re.I):
        return None
    src = page.to_image(resolution=RENDER_DPI)
    scale = src.scale
    box = (max(0, math.floor(left * scale)), max(0, math.floor(start * scale)),
           min(src.original.width, math.ceil(right * scale)), min(src.original.height, math.ceil(end * scale)))
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    # Even when an image extends slightly beyond the estimated region, never
    # take a pixel from the next question or an overlaid external label.
    if any(c["text"].strip() and c["x0"] * scale < box[2] and c["x1"] * scale > box[0]
           and c["top"] * scale < box[3] and c["bottom"] * scale > box[1]
           and (c["top"] < end - 1 or bottom - end > 1) for c in page.chars):
        return None
    return text, src.original.crop(box)


def render_stem_image(
    page_slices: List[Tuple[Dict[str, Any], float, float]],
    option_boxes_by_page: Dict[int, List[Tuple[float, float, float, float]]],
) -> Image.Image:
    """Render full-question crop with option boxes painted white, then trim white margins."""
    parts: List[Image.Image] = []
    for p_info, y0, y1 in page_slices:
        page = p_info["page"]
        pnum = p_info["page_num"]
        pw = p_info["width"]
        ry0 = max(0.0, min(y0, float(page.height)))
        ry1 = max(ry0 + 1.0, min(y1, float(page.height)))
        im = page.crop((0.0, ry0, pw, ry1)).to_image(resolution=RENDER_DPI).original.convert("RGB")
        scale_x = im.width / pw
        scale_y = im.height / (ry1 - ry0)
        draw = ImageDraw.Draw(im)
        for bx0, by0, bx1, by1 in option_boxes_by_page.get(pnum, []):
            px0 = max(0, int(math.floor(bx0 * scale_x)) - 1)
            py0 = max(0, int(math.floor((by0 - ry0) * scale_y)) - 1)
            px1 = min(im.width, int(math.ceil(bx1 * scale_x)) + 1)
            py1 = min(im.height, int(math.ceil((by1 - ry0) * scale_y)) + 1)
            if px1 > px0 and py1 > py0:
                draw.rectangle([px0, py0, px1, py1], fill=(255, 255, 255))
        parts.append(im)
    stacked = stack_images_vertically(parts)
    return trim_white_margins(stacked)


def extract_text_in_bbox(
    page_info: Dict[str, Any],
    bbox: Tuple[float, float, float, float],
) -> str:
    """Extract space-joined words whose centers fall inside bbox."""
    x0, y0, x1, y1 = bbox
    matched: List[Dict[str, Any]] = []
    for w in page_info["words"]:
        cx = (w["x0"] + w["x1"]) / 2.0
        cy = (w["top"] + w["bottom"]) / 2.0
        if x0 <= cx <= x1 and y0 <= cy <= y1:
            if not is_stop_line_word(w, page_info["stop_lines"]):
                matched.append(w)
    matched.sort(key=lambda w: (round(w["top"] / 4.0), w["x0"]))
    return " ".join(w["text"] for w in matched).strip()


# ---------------------------------------------------------------------------
# Answer Key Parsing
# ---------------------------------------------------------------------------
def parse_answer_key(
    pages_data: List[Dict[str, Any]],
    existing_nums: set,
) -> Tuple[str, Dict[int, int]]:
    """
    Look for a heading line matching ANSWER_KEY_HEADING_RE, then parse
    (qnum, ans) pairs restricted to existing_nums.
    Returns ("present" | "absent", answers_dict).
    """
    key_chunks: List[str] = []
    found_heading = False

    for p_info in pages_data:
        if found_heading:
            key_chunks.append(p_info["page"].extract_text() or "")
            continue
        for ln in p_info["text_lines"]:
            ltxt = (ln.get("text") or "").strip()
            if ANSWER_KEY_HEADING_RE.search(ltxt):
                found_heading = True
                page = p_info["page"]
                y0 = max(0.0, float(ln["top"]))
                cropped = page.crop((0.0, y0, float(page.width), float(page.height)))
                key_chunks.append(cropped.extract_text() or "")
                break

    if not found_heading:
        return "absent", {}

    answers: Dict[int, int] = {}
    full_key_text = "\n".join(key_chunks)
    for m in ANSWER_KEY_RE.finditer(full_key_text):
        qnum = int(m.group(1))
        if qnum not in existing_nums:
            continue
        raw_val = m.group(2).upper()
        ans = (ord(raw_val) - ord("A") + 1) if raw_val in ("A", "B", "C", "D") else int(raw_val)
        answers[qnum] = ans

    if not answers:
        return "absent", {}
    return "present", answers


def _parse_anchor_num(style: str, txt: str) -> int:
    if style == "dot":
        return int(txt.rstrip("."))
    if style == "paren":
        return int(txt[:-1])
    return int(re.sub(r"^Q\.?|[.)]$", "", txt, flags=re.I))


def detect_anchors_and_layout(
    pages_data: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], str, float, List[int]]:
    """
    Detect (anchor_style, anchor_x0) across candidate styles and x0 clusters (within 6 pt).
    Raises TwoColumnNotSupportedError if a second x0 cluster of the chosen style
    also has a consecutive sequence on overlapping pages.
    Returns (accepted_anchors, anchor_style, anchor_x0, rejected_numbers).
    """
    best_choice: Optional[Tuple[int, str, float, List[Dict[str, Any]], List[Dict[str, Any]]]] = None
    clusters_by_style: Dict[str, List[Tuple[float, List[Dict[str, Any]]]]] = {}

    for style_name, pat in ANCHOR_STYLES:
        cands: List[Dict[str, Any]] = []
        for p_info in pages_data:
            sorted_words = sorted(p_info["words"], key=lambda w: (w["top"], w["x0"]))
            for w in sorted_words:
                txt = w["text"].strip()
                if not pat.match(txt):
                    continue
                if is_stop_line_word(w, p_info["stop_lines"]):
                    continue
                w_cy = (float(w["top"]) + float(w["bottom"])) / 2.0
                sec = get_active_section_at_y(p_info, w_cy)
                if sec is None:
                    continue
                cands.append(
                    {
                        "number": _parse_anchor_num(style_name, txt),
                        "section": sec,
                        "page_idx": p_info["page_idx"],
                        "page_num": p_info["page_num"],
                        "top": float(w["top"]),
                        "bottom": float(w["bottom"]),
                        "x0": float(w["x0"]),
                        "word": w,
                    }
                )

        # Cluster cands by x0 within ANCHOR_CLUSTER_TOL_PT
        x_clusters: List[List[Dict[str, Any]]] = []
        for c in sorted(cands, key=lambda item: item["x0"]):
            placed = False
            for cl in x_clusters:
                mean_x = sum(item["x0"] for item in cl) / len(cl)
                if abs(c["x0"] - mean_x) <= ANCHOR_CLUSTER_TOL_PT:
                    cl.append(c)
                    placed = True
                    break
            if not placed:
                x_clusters.append([c])

        style_clusters_meta: List[Tuple[float, List[Dict[str, Any]]]] = []
        for cl in x_clusters:
            mean_x = sum(item["x0"] for item in cl) / len(cl)
            cl_ordered = sorted(cl, key=lambda item: (item["page_idx"], item["top"], item["x0"]))
            style_clusters_meta.append((mean_x, cl_ordered))

            expected = 1
            seq_len = 0
            for item in cl_ordered:
                if item["number"] == expected:
                    seq_len += 1
                    expected += 1

            if best_choice is None or seq_len > best_choice[0]:
                best_choice = (seq_len, style_name, mean_x, cl_ordered, style_clusters_meta)

        clusters_by_style[style_name] = style_clusters_meta

    if best_choice is None or best_choice[0] == 0:
        return [], "dot", 0.0, []

    _, chosen_style, chosen_x0, chosen_cl, _ = best_choice
    chosen_pages = {item["page_idx"] for item in chosen_cl}

    # Check if numbering restarts at 1 after the sequence has reached at least 5
    seq_expected = 1
    max_seq_reached = 0
    for item in chosen_cl:
        num = item["number"]
        if num == seq_expected:
            max_seq_reached = max(max_seq_reached, num)
            seq_expected += 1
        elif num == 1 and max_seq_reached >= 5:
            raise TwoColumnNotSupportedError("multiple_numbering_sequences_not_supported")

    # Two-column check: another x0 cluster of the same style with a consecutive run on overlapping pages
    for other_x0, other_cl in clusters_by_style.get(chosen_style, []):
        if abs(other_x0 - chosen_x0) <= ANCHOR_CLUSTER_TOL_PT:
            continue
        overlap_items = [item for item in other_cl if item["page_idx"] in chosen_pages]
        if len(overlap_items) < TWO_COL_MIN_SEQ:
            continue
        # Longest consecutive run starting at any k >= 1
        max_run = 0
        cur_run = 0
        prev_num: Optional[int] = None
        for item in overlap_items:
            if prev_num is not None and item["number"] == prev_num + 1:
                cur_run += 1
            else:
                cur_run = 1
            prev_num = item["number"]
            if cur_run > max_run:
                max_run = cur_run
        if max_run >= TWO_COL_MIN_SEQ:
            raise TwoColumnNotSupportedError("two_column_not_supported")

    # Recover bare-number anchors (e.g. "51 In a class...") at chosen_x0 when dot/paren was omitted
    existing_keys = {(it["page_idx"], round(it["top"], 1), it["number"]) for it in chosen_cl}
    bare_re = re.compile(r"^\d{1,3}$")
    for p_info in pages_data:
        for w in sorted(p_info["words"], key=lambda w: (w["top"], w["x0"])):
            txt = w["text"].strip()
            if not bare_re.match(txt):
                continue
            if abs(float(w["x0"]) - chosen_x0) > ANCHOR_CLUSTER_TOL_PT:
                continue
            if is_stop_line_word(w, p_info["stop_lines"]):
                continue
            w_cy = (float(w["top"]) + float(w["bottom"])) / 2.0
            sec = get_active_section_at_y(p_info, w_cy)
            if sec is None:
                continue
            num = int(txt)
            key = (p_info["page_idx"], round(float(w["top"]), 1), num)
            if key not in existing_keys and num > 0:
                chosen_cl.append(
                    {
                        "number": num,
                        "section": sec,
                        "page_idx": p_info["page_idx"],
                        "page_num": p_info["page_num"],
                        "top": float(w["top"]),
                        "bottom": float(w["bottom"]),
                        "x0": float(w["x0"]),
                        "word": w,
                    }
                )
    chosen_cl = sorted(chosen_cl, key=lambda item: (item["page_idx"], item["top"], item["x0"]))

    anchors: List[Dict[str, Any]] = []
    rejected: List[int] = []
    expected_num = 1
    for item in chosen_cl:
        num = item["number"]
        if num == expected_num:
            anchors.append(item)
            expected_num += 1
        elif expected_num < num <= expected_num + 5:
            # Allow small gap (e.g. missing/unprinted anchor) without dropping subsequent questions
            anchors.append(item)
            expected_num = num + 1
        else:
            rejected.append(num)

    return anchors, chosen_style, round(chosen_x0, 2), rejected


def detect_document_option_family(
    anchors: List[Dict[str, Any]],
    pages_data: List[Dict[str, Any]],
    anchor_word_ids: set,
) -> str:
    """
    Count valid 4-option chains per family across all questions and pick the
    dominant family (>= 50% of questions, or highest count).
    """
    if not anchors:
        return "n)"

    fam_counts: Dict[str, int] = {fam: 0 for fam in OPTION_FAMILIES}
    for idx, anc in enumerate(anchors):
        p_idx = anc["page_idx"]
        p_info = pages_data[p_idx]
        y0 = max(0.0, anc["top"] - FALLBACK_TOP_OFFSET_PT)
        bottom_cands = [p_info["content_bottom"]]
        if idx + 1 < len(anchors) and anchors[idx + 1]["page_idx"] == p_idx:
            bottom_cands.append(anchors[idx + 1]["top"])
        for sl in p_info["stop_lines"]:
            if sl["top"] > anc["top"]:
                bottom_cands.append(sl["top"] - STOP_LINE_MARGIN_PT)
                break
        y1 = max(y0 + 1.0, min(bottom_cands))
        slice_words = region_words_for_slice(p_info, y0, y1)

        for fam in OPTION_FAMILIES:
            m_list = extract_markers_from_words(slice_words, p_info, family=fam, anchor_word_ids=anchor_word_ids)
            if cluster_and_select_1234(m_list) is not None:
                fam_counts[fam] += 1

    best_fam = max(OPTION_FAMILIES, key=lambda f: fam_counts[f])
    if fam_counts[best_fam] == 0:
        return "n)"
    return best_fam


# ---------------------------------------------------------------------------
# Main Parser Pipeline
# ---------------------------------------------------------------------------
def parse_pdf(pdf_path: Path, out_dir: Path) -> Dict[str, Any]:
    crops_dir = out_dir / "crops"
    crops_dir.mkdir(parents=True, exist_ok=True)

    with pdfplumber.open(str(pdf_path)) as pdf:
        pages_data = parse_pages(pdf)

        # 1. Detect document anchor style, x0 cluster, and sequential anchors
        anchors, anchor_style, anchor_x0, rejected_anchors = detect_anchors_and_layout(pages_data)
        anchor_word_ids = {id(a["word"]) for a in anchors}
        existing_nums = {a["number"] for a in anchors}

        # 2. Detect document-level option family
        doc_option_family = detect_document_option_family(anchors, pages_data, anchor_word_ids)

        # 3. Parse answer key (if present anywhere in document)
        answer_key_status, answer_map = parse_answer_key(pages_data, existing_nums)

        questions_out: List[Dict[str, Any]] = []
        all_flags: Dict[int, List[str]] = {}
        continued_questions: List[int] = []

        def compute_candidate_top(page_info: Dict[str, Any], anc_top: float) -> Tuple[float, bool]:
            # Include overprinted hats above the first line with their vectors.
            anc_top = min([anc_top] + [c["top"] for c in page_info["page"].chars
                                      if c["text"] == "^" and c["top"] < anc_top < c["bottom"]])
            band_top = find_nearest_white_band_top(
                page_info["gray_render"],
                page_info["width"],
                page_info["height"],
                anc_top,
            )
            if band_top is None:
                return max(0.0, anc_top - FALLBACK_TOP_OFFSET_PT), True
            return band_top, False

        next_precomputed: Optional[Dict[str, Any]] = None
        prev_q_reg_bottom: Optional[float] = None

        for idx, anc in enumerate(anchors):
            q_num = anc["number"]
            p_idx = anc["page_idx"]
            p_info = pages_data[p_idx]
            flags: List[str] = []

            # 4. Question region top
            if next_precomputed is not None and next_precomputed["idx"] == idx:
                candidate_top = next_precomputed["candidate_top"]
                fallback_applied = next_precomputed["fallback_applied"]
                reg_top = next_precomputed["reg_top"]
                prev_row_bot_for_log = next_precomputed["prev_row_bottom"]
                next_precomputed = None
            else:
                candidate_top, fallback_applied = compute_candidate_top(p_info, anc["top"])
                reg_top = candidate_top
                prev_row_bot_for_log = None

            if fallback_applied:
                flags.append("boundary_fallback")

            if q_num in (7, 22, 23, 24, 59, 60):
                print(
                    f"[DEBUG Q{q_num}] prev_row_bottom={prev_row_bot_for_log if prev_row_bot_for_log is None else round(prev_row_bot_for_log, 2)}, "
                    f"candidate_top={candidate_top:.2f}, "
                    f"region_top={reg_top:.2f}, "
                    f"prev_region_bottom={prev_q_reg_bottom if prev_q_reg_bottom is None else round(prev_q_reg_bottom, 2)}"
                )

            # Question region bottom (initial upper bound for marker discovery)
            bottom_candidates = [p_info["content_bottom"]]
            if idx + 1 < len(anchors) and anchors[idx + 1]["page_idx"] == p_idx:
                bottom_candidates.append(anchors[idx + 1]["top"])
            for sl in p_info["stop_lines"]:
                if sl["top"] > anc["top"]:
                    bottom_candidates.append(sl["top"] - STOP_LINE_MARGIN_PT)
                    break
            reg_bottom = max(reg_top + 1.0, min(bottom_candidates))

            # 5. Option markers search order:
            #    (1) doc_option_family on primary page
            #    (2) any other family on primary page (+ option_style_differs)
            #    (3) extend onto next page only if no family matched on primary page
            primary_words = region_words_for_slice(p_info, reg_top, reg_bottom)
            selected_markers = cluster_and_select_1234(
                extract_markers_from_words(primary_words, p_info, family=doc_option_family, anchor_word_ids=anchor_word_ids)
            )

            if selected_markers is None:
                for fam in OPTION_FAMILIES:
                    if fam == doc_option_family:
                        continue
                    m_list = extract_markers_from_words(primary_words, p_info, family=fam, anchor_word_ids=anchor_word_ids)
                    selected_markers = cluster_and_select_1234(m_list)
                    if selected_markers is not None:
                        flags.append("option_style_differs")
                        break

            pages_used = [p_info["page_num"]]
            cont_info: Optional[Dict[str, Any]] = None
            cont_top = 0.0
            cont_bottom = 0.0
            cont_words: List[Dict[str, Any]] = []

            if selected_markers is None and p_idx + 1 < len(pages_data):
                next_info = pages_data[p_idx + 1]
                cont_candidates = [next_info["content_bottom"]]
                first_next_anc: Optional[Dict[str, Any]] = None
                for other_anc in anchors:
                    if other_anc["page_idx"] == p_idx + 1:
                        first_next_anc = other_anc
                        cont_candidates.append(other_anc["top"])
                        break
                for sl in next_info["stop_lines"]:
                    cont_candidates.append(sl["top"] - STOP_LINE_MARGIN_PT)
                    break
                cont_bottom = max(1.0, min(cont_candidates))
                cont_words = region_words_for_slice(next_info, cont_top, cont_bottom)

                def _continuation_valid(cand_seq: Optional[List[Dict[str, Any]]]) -> bool:
                    if cand_seq is None:
                        return False
                    next_markers = [m for m in cand_seq if m["page_info"]["page_idx"] == p_idx + 1]
                    if not next_markers:
                        return False
                    if first_next_anc is not None:
                        chain_start_top = min(m["top"] for m in next_markers)
                        anc_prefix = first_next_anc["word"]["text"].strip()
                        for ln in next_info["text_lines"]:
                            ltop = float(ln["top"])
                            if ltop >= cont_top - 1.0 and ltop < chain_start_top:
                                ltxt = (ln.get("text") or "").strip()
                                if ltxt.startswith(anc_prefix) and abs(float(ln["x0"]) - first_next_anc["x0"]) <= ANCHOR_CLUSTER_TOL_PT:
                                    return False
                    return True

                families_to_try = [doc_option_family] + [f for f in OPTION_FAMILIES if f != doc_option_family]
                for fam in families_to_try:
                    m_list = extract_markers_from_words(primary_words, p_info, family=fam, anchor_word_ids=anchor_word_ids)
                    m_list.extend(extract_markers_from_words(cont_words, next_info, family=fam, anchor_word_ids=anchor_word_ids))
                    cand_seq = cluster_and_select_1234(m_list)
                    if _continuation_valid(cand_seq):
                        selected_markers = cand_seq
                        if fam != doc_option_family:
                            flags.append("option_style_differs")
                        flags.append("continued")
                        continued_questions.append(q_num)
                        pages_used.append(next_info["page_num"])
                        cont_info = next_info
                        break

            if selected_markers is None:
                flags.append("options_not_found")

            # Compute option row geometry & prev_row_bottom(n) BEFORE rendering,
            # so region_bottom(n) = region_top(n+1) when n+1 starts on the same page.
            marker_rows: List[List[Dict[str, Any]]] = []
            row_specs: List[Dict[str, Any]] = []
            cur_last_row_bottom: Optional[float] = None
            cur_last_row_page_idx: Optional[int] = None

            if selected_markers is not None:
                for m in selected_markers:
                    if (
                        not marker_rows
                        or m["page_info"]["page_num"] != marker_rows[-1][0]["page_info"]["page_num"]
                        or abs(m["top"] - marker_rows[-1][0]["top"]) > ROW_CLUSTER_TOL_PT
                    ):
                        marker_rows.append([m])
                    else:
                        marker_rows[-1].append(m)

                for r_idx, row in enumerate(marker_rows):
                    row.sort(key=lambda m: m["x0"])
                    row_page_info = row[0]["page_info"]
                    row_page_num = row_page_info["page_num"]
                    page_reg_top = reg_top if row_page_num == p_info["page_num"] else cont_top
                    page_reg_bottom = reg_bottom if row_page_num == p_info["page_num"] else cont_bottom
                    is_first_row_on_page = (
                        r_idx == 0 or marker_rows[r_idx - 1][0]["page_info"]["page_num"] != row_page_num
                    )
                    is_last_row_on_page = (
                        r_idx == len(marker_rows) - 1 or marker_rows[r_idx + 1][0]["page_info"]["page_num"] != row_page_num
                    )

                    if is_last_row_on_page:
                        opt_y1 = page_reg_bottom
                    else:
                        next_row_top = marker_rows[r_idx + 1][0]["top"]
                        # In tight rows the midpoint of two tops cuts through
                        # the upper row. Split the gap between marker boxes.
                        upper = row[0]
                        gap = next_row_top - upper["bottom"]
                        split_from = upper["bottom"] if gap >= 0 else upper["top"]
                        opt_y1 = (split_from + next_row_top) / 2.0

                    cols: List[Dict[str, Any]] = []
                    for c_idx, m in enumerate(row):
                        opt_x0 = max(0.0, m["word"].get("split_x", m["x0"] - OPT_X_PAD_PT))
                        if c_idx + 1 < len(row):
                            nxt = row[c_idx + 1]
                            opt_x1 = max(opt_x0 + 1.0, nxt["word"].get("split_x", nxt["x0"] - OPT_X_PAD_PT))
                        else:
                            opt_x1 = max(opt_x0 + 1.0, row_page_info["width"] - OPT_RIGHT_MARGIN_PT)

                        if is_first_row_on_page:
                            opt_y0, is_uncertain = compute_first_row_option_top(
                                row_page_info,
                                m,
                                opt_x0,
                                opt_x1,
                                page_reg_top,
                                opt_y1,
                            )
                            if is_uncertain and "option_top_uncertain" not in flags:
                                flags.append("option_top_uncertain")
                            # Overprinted charges above atoms require the crop.
                            height = m["bottom"] - m["top"]
                            for ch in row_page_info["page"].chars:
                                if (ch["text"] in ("+", "−", "\uf02b", "\uf02d")
                                        and m["x1"] < ch["x0"] < opt_x1
                                        and m["top"] - 0.7 * height <= ch["top"] < m["top"] - 0.3 * height
                                        and abs(ch["bottom"] - m["top"]) < 0.2 * height
                                        and ch["size"] < 0.75 * height):
                                    opt_y0 = max(page_reg_top, min(opt_y0, ch["top"] - OPT_TOP_MARGIN_PT))
                                    m["overprinted_charge"] = True
                        else:
                            opt_y0 = row_specs[-1]["cols"][0]["opt_bbox"][3]

                        opt_bbox = (opt_x0, opt_y0, opt_x1, max(opt_y0 + 1.0, opt_y1))
                        cols.append({"m": m, "opt_x0": opt_x0, "opt_x1": opt_x1, "opt_y0": opt_y0, "opt_bbox": opt_bbox})

                    # Fraction numerators can be disconnected from their
                    # bars. If the first row cuts through ink, extend to the
                    # preceding blank band, bounded by the question region.
                    if is_first_row_on_page and len(cols) == 4 and any(
                        c["m"]["x1"] < line["x0"] < line["x1"] < c["opt_x1"]
                        and c["m"]["top"] <= line["top"] <= c["m"]["bottom"]
                        and abs(line["bottom"] - line["top"]) < 0.5
                        and line["x1"] - line["x0"] >= 6
                        for line in row_page_info["page"].lines for c in cols
                    ):
                        gray = row_page_info["gray_render"]
                        scale = gray.width / row_page_info["width"]
                        x_start = int(cols[0]["opt_x0"] * scale)
                        x_end = int(cols[-1]["opt_x1"] * scale)
                        top = min(c["opt_y0"] for c in cols)
                        y = int(top * scale)
                        def white(y_px):
                            return gray.crop((x_start, y_px, x_end, y_px + 1)).getextrema()[0] >= WHITE_PIXEL_THRESHOLD
                        if y > 0 and not white(y):
                            limit = max(page_reg_top, top - OPT_FIRST_ROW_TOP_PAD_PT)
                            while y > int(limit * scale) and not white(y):
                                y -= 1
                            if y > int(limit * scale) and white(y - 1):
                                for c in cols:
                                    x0, _, x1, y1 = c["opt_bbox"]
                                    c["opt_y0"] = y / scale
                                    c["opt_bbox"] = (x0, y / scale, x1, y1)

                    row_specs.append(
                        {
                            "row_page_info": row_page_info,
                            "row_page_num": row_page_num,
                            "is_last_row_on_page": is_last_row_on_page,
                            "opt_y1": opt_y1,
                            "cols": cols,
                        }
                    )

                last_spec = row_specs[-1]
                cur_last_row_page_idx = last_spec["row_page_info"]["page_idx"]
                next_anc_top_for_cap: Optional[float] = None
                if idx + 1 < len(anchors) and anchors[idx + 1]["page_idx"] == cur_last_row_page_idx:
                    next_anc_top_for_cap = anchors[idx + 1]["top"]
                last_row_bots = [
                    compute_option_content_bottom(
                        last_spec["row_page_info"],
                        c["m"],
                        c["opt_x0"],
                        c["opt_x1"],
                        next_anchor_top=next_anc_top_for_cap,
                    )
                    for c in last_spec["cols"]
                ]
                cur_last_row_bottom = max(last_row_bots) if last_row_bots else None

            # Determine region_top(n+1) and set region_bottom(n) = region_top(n+1) on shared page
            if idx + 1 < len(anchors):
                next_anc = anchors[idx + 1]
                next_p_idx = next_anc["page_idx"]
                next_p_info = pages_data[next_p_idx]
                next_cand_top, next_fb = compute_candidate_top(next_p_info, next_anc["top"])
                if cur_last_row_page_idx == next_p_idx and cur_last_row_bottom is not None:
                    next_reg_top = max(next_cand_top, cur_last_row_bottom + 0.5)
                    prev_row_bot_passed = cur_last_row_bottom
                else:
                    next_reg_top = next_cand_top
                    prev_row_bot_passed = None

                if (cont_info is None and p_idx == next_p_idx and next_fb
                        and reg_bottom >= next_reg_top and p_info["page"].images):
                    extended = finish_image_strips(p_info["page"], reg_top, next_reg_top, next_anc["top"])
                    if extended > next_reg_top:
                        reg_bottom = next_reg_top = extended
                next_precomputed = {
                    "idx": idx + 1,
                    "candidate_top": next_cand_top,
                    "fallback_applied": next_fb,
                    "reg_top": next_reg_top,
                    "prev_row_bottom": prev_row_bot_passed,
                }

                # Clamp region_bottom(n) on the page where n+1 starts to min(region_bottom(n), region_top(n+1))
                # so stop lines (KEYS, answer key headings, section headers) are never crossed.
                if cont_info is not None and cont_info["page_idx"] == next_p_idx:
                    cont_bottom = max(cont_top + 1.0, min(cont_bottom, next_reg_top))
                elif cont_info is None and p_idx == next_p_idx:
                    reg_bottom = max(reg_top + 1.0, min(reg_bottom, next_reg_top))

                # Update opt_y1 for last row on the clamped page
                for spec in row_specs:
                    if spec["is_last_row_on_page"] and spec["row_page_info"]["page_idx"] == next_p_idx:
                        new_y1 = cont_bottom if (cont_info is not None and cont_info["page_idx"] == next_p_idx) else reg_bottom
                        spec["opt_y1"] = new_y1
                        for c in spec["cols"]:
                            ox0, oy0, ox1, _ = c["opt_bbox"]
                            c["opt_bbox"] = (ox0, oy0, ox1, max(oy0 + 1.0, new_y1))

            # Render full question image
            full_img_name = f"q{q_num}_full.png"
            full_img_path = crops_dir / full_img_name
            full_crops = [
                render_cropped_image(
                    p_info["page"],
                    (0.0, reg_top, p_info["width"], reg_bottom),
                )
            ]
            if cont_info is not None:
                full_crops.append(
                    render_cropped_image(
                        cont_info["page"],
                        (0.0, cont_top, cont_info["width"], cont_bottom),
                    )
                )
            stack_images_vertically(full_crops).save(str(full_img_path))

            # 6. Option crops & 7. stem_text + option objects (one style per question)
            options_out: List[Dict[str, Any]] = []
            option_boxes_by_page: Dict[int, List[Tuple[float, float, float, float]]] = {}
            if selected_markers is not None:
                opt_candidates: List[Dict[str, Any]] = []
                for spec in row_specs:
                    row_page_info = spec["row_page_info"]
                    row_page_num = spec["row_page_num"]
                    page_vecs = page_nonborder_vectors(row_page_info)
                    page_imgs = [
                        (float(im["x0"]), float(im["top"]), float(im["x1"]), float(im["bottom"]))
                        for im in row_page_info["page"].images
                    ]
                    for c in spec["cols"]:
                        m = c["m"]
                        opt_bbox = c["opt_bbox"]
                        option_boxes_by_page.setdefault(row_page_num, []).append(opt_bbox)

                        # Extract chars after marker (x > m["x1"] + 0.5) inside opt_bbox
                        ox0, oy0, ox1, oy1 = opt_bbox
                        after_x0 = min(ox1, float(m["x1"]) + 0.5)
                        opt_chars = [
                            ch
                            for ch in row_page_info["page"].chars
                            if after_x0 <= (float(ch["x0"]) + float(ch["x1"])) / 2.0 <= ox1
                            and oy0 <= (float(ch["top"]) + float(ch["bottom"])) / 2.0 <= oy1
                        ]
                        opt_vecs = [
                            vb
                            for vb in page_vecs
                            if not (vb[2] <= ox0 or vb[0] >= ox1 or vb[3] <= oy0 or vb[1] >= oy1)
                        ]
                        has_raster = any(
                            not (ib[2] <= ox0 or ib[0] >= ox1 or ib[3] <= oy0 or ib[1] >= oy1)
                            for ib in page_imgs
                        )
                        rec_opt: Optional[str] = None
                        if not has_raster and not m.get("overprinted_charge") and is_field_linear(opt_chars, opt_vecs):
                            rec_opt = reconstruct_linear_text(opt_chars)
                            if rec_opt is not None and not rec_opt.strip():
                                rec_opt = None

                        opt_candidates.append(
                            {
                                "label": m["label"],
                                "row_page_info": row_page_info,
                                "opt_bbox": opt_bbox,
                                "marker": m,
                                "rec_opt": rec_opt,
                            }
                        )

                all_opts_linear = len(opt_candidates) == 4 and all(oc["rec_opt"] is not None for oc in opt_candidates)
                if all_opts_linear:
                    if "text_from_pdf" not in flags:
                        flags.append("text_from_pdf")
                    for oc in opt_candidates:
                        rec_txt = str(oc["rec_opt"])
                        options_out.append(
                            {
                                "label": oc["label"],
                                "text": rec_txt,
                                "image": None,
                                "has_math": "$" in rec_txt,
                            }
                        )
                else:
                    for oc in opt_candidates:
                        lbl = oc["label"]
                        opt_img_name = f"q{q_num}_opt{lbl}.png"
                        opt_img_path = crops_dir / opt_img_name
                        render_option_image(oc["row_page_info"]["page"], oc["opt_bbox"], oc["marker"]).save(str(opt_img_path))
                        options_out.append(
                            {
                                "label": lbl,
                                "text": f"Option {lbl}",
                                "image": f"crops/{opt_img_name}",
                                "overprinted_charge": bool(oc["marker"].get("overprinted_charge")),
                                "has_math": True,
                            }
                        )

                # Sort options 1..4 just in case
                options_out.sort(key=lambda o: int(o["label"]))

                # stem_text: words before the first marker
                first_marker = selected_markers[0]
                fm_page = first_marker["page_info"]["page_num"]
                stem_words: List[Dict[str, Any]] = []
                if fm_page == p_info["page_num"]:
                    for w in primary_words:
                        if w["top"] < first_marker["top"] - ROW_CLUSTER_TOL_PT or (
                            abs(w["top"] - first_marker["top"]) <= ROW_CLUSTER_TOL_PT
                            and w["x0"] < first_marker["x0"] - 1.0
                        ):
                            stem_words.append(w)
                else:
                    stem_words.extend(primary_words)
                    for w in cont_words:
                        if w["top"] < first_marker["top"] - ROW_CLUSTER_TOL_PT or (
                            abs(w["top"] - first_marker["top"]) <= ROW_CLUSTER_TOL_PT
                            and w["x0"] < first_marker["x0"] - 1.0
                        ):
                            stem_words.append(w)
                stem_text = " ".join(w["text"] for w in stem_words).strip()
            else:
                stem_words = primary_words + cont_words
                stem_text = " ".join(w["text"] for w in stem_words).strip()

            # Stem image or LINEAR text reconstruction
            page_slices: List[Tuple[Dict[str, Any], float, float]] = [(p_info, reg_top, reg_bottom)]
            if cont_info is not None:
                page_slices.append((cont_info, cont_top, cont_bottom))
            has_stem_gfx = region_has_stem_graphics(page_slices, option_boxes_by_page)
            stem_chars: List[Dict[str, Any]] = []
            for s_info, s_top, s_bot in page_slices:
                s_pnum = s_info["page_num"]
                masks = option_boxes_by_page.get(s_pnum, [])
                for ch in s_info["page"].chars:
                    cx = (float(ch["x0"]) + float(ch["x1"])) / 2.0
                    cy = (float(ch["top"]) + float(ch["bottom"])) / 2.0
                    if s_top <= cy <= s_bot and not any(
                        mb[0] <= cx <= mb[2] and mb[1] <= cy <= mb[3] for mb in masks
                    ):
                        stem_chars.append(ch)

            stem_image_ref: Optional[str] = None
            stem_used_linear = False
            if not has_stem_gfx and is_field_linear(stem_chars, []):
                rec_stem = reconstruct_linear_text(stem_chars)
                if rec_stem is not None and not has_pua_or_replacement(rec_stem):
                    if has_pua_or_replacement(stem_text) or "$" in rec_stem:
                        stem_text = rec_stem
                    stem_used_linear = True
                    if "text_from_pdf" not in flags:
                        flags.append("text_from_pdf")

            figure_ref = None
            if not stem_used_linear and len(page_slices) == 1 and not has_pua_or_replacement(stem_text) and re.search(
                    r"\b(?:figure|graph|diagram)\b", stem_text, re.I):
                panel = separate_figure(p_info["page"], reg_top, reg_bottom, stem_chars,
                                        option_boxes_by_page.get(p_info["page_num"], []))
                if panel:
                    stem_text, figure = panel
                    figure_ref = f"crops/q{q_num}_figure.png"
                    figure.save(str(crops_dir / f"q{q_num}_figure.png"))
                    stem_used_linear = True
                else:
                    flags.append("figure_boundary_review")
            if not stem_used_linear:
                stem_img_name = f"q{q_num}_stem.png"
                stem_img_path = crops_dir / stem_img_name
                render_stem_image(page_slices, option_boxes_by_page).save(str(stem_img_path))
                stem_image_ref = f"crops/{stem_img_name}"

            # Check for unexpected neighboring question numbers leaking into stem_text
            if stem_text:
                neigh_m = re.search(rf"(?:^|\n)\s*({q_num + 1}|{q_num + 2})[.)]\s+\S", stem_text)
                if neigh_m and "unexpected_neighboring_question" not in flags:
                    flags.append("unexpected_neighboring_question")

            # 8. Answer key mapping
            answer = answer_map.get(q_num)
            if answer is None and answer_key_status == "present":
                flags.append("no_answer_key")

            info_flags = [f for f in flags if f in INFO_FLAGS]
            review_flags = [f for f in flags if f in REVIEW_FLAGS or f not in INFO_FLAGS]
            structured_flags = {"info": info_flags, "review": review_flags}

            if info_flags or review_flags:
                all_flags[q_num] = structured_flags

            questions_out.append(
                {
                    "number": q_num,
                    "section": anc["section"],
                    "pages": pages_used,
                    "column": "single",
                    "stem_text": stem_text,
                    "stem_image": stem_image_ref,
                    **({"figure_image": figure_ref} if figure_ref else {}),
                    "options": options_out,
                    "full_image": f"crops/{full_img_name}",
                    "answer": answer,
                    "flags": structured_flags,
                }
            )

            prev_q_reg_bottom = cont_bottom if cont_info is not None else reg_bottom

    highest_anchor = max((q["number"] for q in questions_out), default=0)
    present_nums = {q["number"] for q in questions_out}
    missing_numbers = [n for n in range(1, highest_anchor + 1) if n not in present_nums]
    flagged_question_numbers = sorted(
        q["number"] for q in questions_out if q["flags"]["review"]
    )
    continued_question_numbers = sorted(
        q["number"] for q in questions_out if "continued" in q["flags"]["info"]
    )

    out_json_path = out_dir / "questions.json"
    with open(out_json_path, "w", encoding="utf-8") as f:
        json.dump(questions_out, f, ensure_ascii=False, indent=2)

    return {
        "question_count": len(questions_out),
        "highest_anchor": highest_anchor,
        "missing_numbers": missing_numbers,
        "answers_parsed": len(answer_map),
        "answer_key": answer_key_status,
        "layout": {
            "anchor_style": anchor_style,
            "anchor_x0": anchor_x0,
            "option_family": doc_option_family,
            "columns": 1,
        },
        "rejected_anchor_candidates": rejected_anchors,
        "all_flags": all_flags,
        "flagged_question_numbers": flagged_question_numbers,
        "continued_question_numbers": continued_question_numbers,
        "continued_questions": continued_questions,
        "out_json": str(out_json_path),
    }


def main() -> None:
    if len(sys.argv) != 3:
        print("Usage: python geometry_parser.py <pdf> <out_dir>", file=sys.stderr)
        sys.exit(1)

    pdf_path = Path(sys.argv[1])
    out_dir = Path(sys.argv[2])
    if not pdf_path.is_file():
        print(f"Error: PDF not found: {pdf_path}", file=sys.stderr)
        sys.exit(1)

    summary = parse_pdf(pdf_path, out_dir)
    print(f"Question count: {summary['question_count']}")
    print(f"Answers parsed: {summary['answers_parsed']}")
    print(f"Missing numbers (1..{summary['highest_anchor']}): {summary['missing_numbers']}")
    print(f"Continued questions: {summary['continued_questions']}")
    print(f"All flags ({len(summary['all_flags'])} questions):")
    for qnum, qflags in sorted(summary["all_flags"].items()):
        print(f"  Q{qnum}: {qflags}")


if __name__ == "__main__":
    main()
