#!/usr/bin/env python3
"""
General Multi-Format PDF Question Extractor for ServerWorld.
Handles single-column, two-column, multi-section/multi-sequence, table-heavy,
scanned, and mixed PDFs without hardcoding question numbers or inventing answers.
"""

from __future__ import annotations

import base64
import io
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pdfplumber

import normalizer
import pdf_intake

SECTION_RE = re.compile(
    r"^(?:PART|SECTION|MODULE|UNIT|SUBJECT|GROUP)\s*[-–:]?\s*[A-Z0-9]+\b.*$"
    r"|^(?:I+|IV|V|IX|X)[.)]\s+[A-Za-z0-9\s/&,-:=()]{3,}$"
    r"|^(?:SR\s+)?(?:MATHS?(?:EMATICS)?(?:\s+II\s*[AB])?|PHYSICS|CHEMISTRY|BIOLOGY|ENGLISH|COMPUTER\s+SCIENCE|GENERAL\s+KNOWLEDGE|REASONING|APTITUDE)\b.*$"
    r"|^(?:Multiple\s+Choice\s+Questions?|Fill\s+in\s+the\s+Blanks?|True\s*(?:/|or)\s*False|Short\s+Answer|Descriptive)\b.*$",
    re.I,
)
Q_LINE_RE = re.compile(
    r"^(?:Q(?:uestion)?\.?\s*|\()?(?P<num>\d{1,3})(?:\)|\.)\s+(?P<rest>.+)$",
    re.I,
)
ALPHA_OPT_LINE_RE = re.compile(r"^(?:\(([A-Da-d])\)|([A-Da-d])[.):])\s+(.*)$")
NUM_OPT_LINE_RE = re.compile(r"^(?:\(([1-4])\)|([1-4])[.)])\s+(.*)$")
INLINE_ANS_RE = re.compile(r"(?:Ans(?:wer)?\s*[:\-]\s*|Correct\s+Option\s*[:\-]\s*)\(?([A-Da-d1-4])\)?\b", re.I)
ANSWER_KEY_HDR_RE = re.compile(r"^(?:ANSWER\s*KEY|ANSWERS|KEYS)\b", re.I)


def _group_words_into_lines(words: List[Dict[str, Any]], y_tol: float = 3.2) -> List[Dict[str, Any]]:
    if not words:
        return []
    ordered = sorted(words, key=lambda w: (round(float(w["top"]), 1), float(w["x0"])))
    lines: List[List[Dict[str, Any]]] = []
    for w in ordered:
        if not lines or abs(float(w["top"]) - float(lines[-1][0]["top"])) > y_tol:
            lines.append([w])
        else:
            lines[-1].append(w)
    out: List[Dict[str, Any]] = []
    for ln in lines:
        ln_sorted = sorted(ln, key=lambda w: float(w["x0"]))
        text = " ".join(w["text"] for w in ln_sorted).strip()
        if not text:
            continue
        out.append({
            "text": text,
            "x0": round(min(float(w["x0"]) for w in ln_sorted), 2),
            "top": round(min(float(w["top"]) for w in ln_sorted), 2),
            "x1": round(max(float(w["x1"]) for w in ln_sorted), 2),
            "bottom": round(max(float(w["bottom"]) for w in ln_sorted), 2),
        })
    return out


def _extract_page_lines_reading_order(
    page: pdfplumber.page.Page,
    gutter_x: Optional[float],
) -> List[Dict[str, Any]]:
    words = page.extract_words(keep_blank_chars=False, use_text_flow=False) or []
    if not words:
        return []
    if gutter_x is None:
        lines = _group_words_into_lines(words)
        for ln in lines:
            ln["column"] = "single"
        return lines

    spanning_top_words: List[Dict[str, Any]] = []
    left_words: List[Dict[str, Any]] = []
    right_words: List[Dict[str, Any]] = []
    for w in words:
        x0, x1 = float(w["x0"]), float(w["x1"])
        if x0 < gutter_x - 10 and x1 > gutter_x + 10:
            spanning_top_words.append(w)
        elif x1 <= gutter_x + 8:
            left_words.append(w)
        else:
            right_words.append(w)

    top_lines = _group_words_into_lines(spanning_top_words)
    for ln in top_lines:
        ln["column"] = "top"
    left_lines = _group_words_into_lines(left_words)
    for ln in left_lines:
        ln["column"] = "left"
    right_lines = _group_words_into_lines(right_words)
    for ln in right_lines:
        ln["column"] = "right"
    return top_lines + left_lines + right_lines


def _split_inline_alpha_or_num_options(text: str, prefer_alpha: bool = True) -> Tuple[str, List[str]]:
    """Split inline A)/B)/C)/D) or 1)/2)/3)/4) options from a text block."""
    # Try numeric via normalizer first
    stem_num, opts_num = normalizer._split_inline_options(text)
    if len(opts_num) >= 2 and not prefer_alpha:
        return stem_num, opts_num

    pat = re.compile(r"(?<![A-Za-z0-9(\[{])(?:\(([A-Da-d])\)|([A-Da-d])[.):])\s+")
    matches = list(pat.finditer(text))
    best: List[re.Match[str]] = []
    cur: List[re.Match[str]] = []
    exp = 0
    for m in matches:
        ltr = (m.group(1) or m.group(2) or "").upper()
        idx = "ABCD".find(ltr)
        if idx == exp:
            cur.append(m)
            exp += 1
        elif idx == 0:
            if len(cur) > len(best):
                best = cur
            cur = [m]
            exp = 1
    if len(cur) > len(best):
        best = cur
    if len(best) >= 2:
        opts_alpha: List[str] = []
        for i, m in enumerate(best):
            end = best[i + 1].start() if i + 1 < len(best) else len(text)
            val = text[m.end():end].strip().rstrip(",;")
            if val:
                opts_alpha.append(val)
        if len(opts_alpha) >= 2:
            return text[:best[0].start()].strip(), opts_alpha

    if len(opts_num) >= 2:
        return stem_num, opts_num
    return text, []


def _extract_non_watermark_images(page: pdfplumber.page.Page, page_num: int) -> List[Dict[str, Any]]:
    pw = float(page.width or 1)
    ph = float(page.height or 1)
    page_area = pw * ph
    out: List[Dict[str, Any]] = []
    for im in (page.images or []):
        x0 = max(0.0, float(im.get("x0", 0)))
        top = max(0.0, float(im.get("top", 0)))
        x1 = min(pw, float(im.get("x1", 0)))
        bottom = min(ph, float(im.get("bottom", 0)))
        w, h = x1 - x0, bottom - top
        if w < 28 or h < 28:
            continue
        # Skip full-page background/watermark images (> 65% of page area)
        if (w * h) / page_area > 0.65:
            continue
        try:
            cropped = page.crop((x0, top, x1, bottom)).to_image(resolution=150).original
            buf = io.BytesIO()
            cropped.save(buf, format="PNG")
            out.append({
                "page": page_num,
                "bbox": [round(x0, 2), round(top, 2), round(x1, 2), round(bottom, 2)],
                "data_uri": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii"),
            })
        except Exception:
            continue
    return out


def _compute_confidence(q_obj: Dict[str, Any], engine: str) -> Dict[str, Any]:
    stem_ok = bool((q_obj.get("q") or "").strip()) and not normalizer._has_suspicious_ocr(q_obj.get("q", ""))
    if q_obj.get("visualFallbackStem") and not stem_ok:
        stem_conf = 0.45
    elif stem_ok and not normalizer._has_unbalanced_math(q_obj.get("q", "")):
        stem_conf = 0.92 if engine != "scanned_page_fallback" else 0.55
    else:
        stem_conf = 0.4

    qt = q_obj.get("questionType", "MCQ")
    opts = q_obj.get("opts") or []
    if qt in ("FILL_IN_THE_BLANK", "DESCRIPTIVE"):
        opts_conf = 0.85
    elif qt == "TRUE_FALSE" and len(opts) == 2:
        opts_conf = 0.92
    elif len(opts) == 4 and not any(normalizer._has_unbalanced_math(o) for o in opts):
        opts_conf = 0.90
    elif len(opts) >= 2:
        opts_conf = 0.65
    else:
        opts_conf = 0.20

    ans_conf = 0.90 if q_obj.get("ans") is not None else 0.0
    diag_conf = 0.40 if q_obj.get("unresolvedImages") else (0.85 if q_obj.get("image") else 1.0)
    tbl_conf = 0.40 if any(s.get("code") == "BROKEN_TABLE" for s in q_obj.get("uncertainty", {}).get("signals", [])) else 1.0

    overall = round(min(1.0, (stem_conf * 0.4 + opts_conf * 0.4 + diag_conf * 0.1 + tbl_conf * 0.1)), 2)
    level = "HIGH" if overall >= 0.85 else ("MEDIUM" if overall >= 0.6 else "LOW")
    return {
        "overall": overall,
        "level": level,
        "fields": {
            "stem": round(stem_conf, 2),
            "options": round(opts_conf, 2),
            "answer": round(ans_conf, 2),
            "diagram": round(diag_conf, 2),
            "table": round(tbl_conf, 2),
        },
    }


def extract_pdf_general(pdf_path: Path, intake: Dict[str, Any]) -> Dict[str, Any]:
    """General fallback extractor supporting 1/2-column, multi-section, table, and scanned PDFs."""
    pages_meta = {p["page"]: p for p in intake.get("pages", [])}
    questions: List[Dict[str, Any]] = []
    answer_key_lines: List[str] = []
    in_answer_key = False
    cur_section = "General"
    cur_q: Optional[Dict[str, Any]] = None
    page_telemetry: List[Dict[str, Any]] = []
    pending_images: List[Dict[str, Any]] = []

    def infer_type(stem: str, opts: List[str], section: str) -> str:
        low_sec = section.lower()
        low_stem = stem.lower()
        if "fill in the blank" in low_sec or "____" in stem:
            return "FILL_IN_THE_BLANK"
        if "true" in low_sec and "false" in low_sec:
            return "TRUE_FALSE"
        if len(opts) == 2 and {o.strip().lower() for o in opts} == {"true", "false"}:
            return "TRUE_FALSE"
        if "assertion" in low_stem and "reason" in low_stem:
            return "ASSERTION_REASON"
        if "match the following" in low_stem or "list - i" in low_stem:
            return "MATCHING"
        if len(opts) >= 2:
            return "MCQ"
        return "DESCRIPTIVE"

    def flush_current() -> None:
        nonlocal cur_q
        if not cur_q:
            return
        raw_lines = [ln["text"] for ln in cur_q["lines"]]
        joined = "\n".join(raw_lines).strip()
        if not joined:
            cur_q = None
            return

        # Extract inline answer if present
        ans = cur_q.get("ans")
        ans_m = INLINE_ANS_RE.search(joined)
        if ans_m and ans is None:
            v = ans_m.group(1).upper()
            ans = (int(v) - 1) if v.isdigit() else (ord(v) - ord("A"))
            joined = (joined[:ans_m.start()] + joined[ans_m.end():]).strip()

        # Split options: try line-level options first, then inline
        stem_parts: List[str] = []
        opts: List[str] = []
        for ln_txt in joined.splitlines():
            ma = ALPHA_OPT_LINE_RE.match(ln_txt)
            mn = NUM_OPT_LINE_RE.match(ln_txt) if not ma else None
            if ma and len(opts) < 4:
                ltr = (ma.group(1) or ma.group(2) or "").upper()
                if "ABCD".find(ltr) == len(opts):
                    _, split_rest = _split_inline_alpha_or_num_options(ln_txt, prefer_alpha=True)
                    if len(split_rest) >= 2 and len(opts) == 0:
                        opts.extend(split_rest[:4])
                    else:
                        opts.append(ma.group(3).strip())
                    continue
            if mn and len(opts) < 4:
                dig = int(mn.group(1) or mn.group(2))
                if dig == len(opts) + 1:
                    _, split_rest = _split_inline_alpha_or_num_options(ln_txt, prefer_alpha=False)
                    if len(split_rest) >= 2 and len(opts) == 0:
                        opts.extend(split_rest[:4])
                    else:
                        opts.append(mn.group(3).strip())
                    continue
            if opts:
                opts[-1] = (opts[-1] + " " + ln_txt).strip()
            else:
                stem_parts.append(ln_txt)

        stem = "\n".join(stem_parts).strip()
        if not opts or len(opts) < 4:
            s2, o2 = _split_inline_alpha_or_num_options(joined)
            if len(o2) > len(opts):
                stem, opts = s2, o2

        q_type = infer_type(stem, opts, cur_q["section"])
        q_num = len(questions) + 1
        img_uri = cur_q.get("image")
        tbl_rows = cur_q.get("table_rows")
        q_obj = normalizer.build_serverworld_question(
            num=q_num,
            q_text=stem,
            opts=opts,
            ans=ans,
            topic=cur_q["section"],
            section=cur_q["section"],
            question_type=q_type,
            source_pages=sorted(set(cur_q["pages"])),
            image_path=img_uri,
            table_block={"type": "TABLE", "value": tbl_rows} if tbl_rows else None,
        )
        q_obj["sourceNumber"] = cur_q["source_num"]
        q_obj["extractionMethod"] = cur_q["engine"]
        q_obj["column"] = cur_q.get("column", "single")
        q_obj["coordinates"] = cur_q["bbox"]
        # Flag if stem unexpectedly contains a neighboring question number
        neigh_m = re.search(rf"(?:^|\n)\s*({cur_q['source_num'] + 1}|{cur_q['source_num'] + 2})[.)]\s+\S", stem)
        if neigh_m:
            q_obj["uncertainty"]["signals"].append({
                "severity": "CRITICAL",
                "code": "UNEXPECTED_NEIGHBORING_QUESTION",
                "message": f"Stem contains unexpected neighboring question number Q{neigh_m.group(1)}.",
            })
            q_obj["uncertainty"]["level"] = "CRITICAL"
        # Suppress MISSING_OPTIONS critical flag on valid FILL_IN_THE_BLANK / DESCRIPTIVE / TRUE_FALSE
        if q_type in ("FILL_IN_THE_BLANK", "DESCRIPTIVE") or (q_type == "TRUE_FALSE" and len(opts) == 2):
            sigs = [s for s in q_obj["uncertainty"]["signals"] if s.get("code") not in ("MISSING_OPTIONS", "INCOMPLETE_OPTIONS")]
            q_obj["uncertainty"]["signals"] = sigs
            q_obj["uncertainty"]["level"] = "CRITICAL" if any(s.get("severity") == "CRITICAL" for s in sigs) else "WARNING"
        q_obj["confidence"] = _compute_confidence(q_obj, cur_q["engine"])
        questions.append(q_obj)
        cur_q = None

    with pdfplumber.open(str(pdf_path)) as pdf:
        for idx, page in enumerate(pdf.pages):
            pnum = idx + 1
            pmeta = pages_meta.get(pnum, {})
            classification = pmeta.get("classification", "SELECTABLE_TEXT")
            gutter_x = pmeta.get("gutter_x")

            if classification == "SCANNED":
                flush_current()
                page_uri = pdf_intake.render_page_png_uri(pdf_path, pnum, dpi=120)
                q_num = len(questions) + 1
                q_obj = normalizer.build_serverworld_question(
                    num=q_num,
                    q_text=f"Scanned page {pnum} requires manual verification.",
                    opts=[],
                    topic=cur_section,
                    section=cur_section,
                    question_type="DESCRIPTIVE",
                    source_pages=[pnum],
                    image_path=page_uri or None,
                    unresolved_diagram=not bool(page_uri),
                )
                if page_uri:
                    q_obj["visualFallbackStem"] = page_uri
                q_obj["extractionMethod"] = "scanned_page_fallback"
                q_obj["coordinates"] = {"page": pnum, "bbox": [0, 0, pmeta.get("width", 0), pmeta.get("height", 0)]}
                q_obj["uncertainty"]["signals"].append({
                    "severity": "CRITICAL",
                    "code": "SCANNED_PAGE_FALLBACK",
                    "message": f"Page {pnum} is image-only/scanned; attached source page image for admin review.",
                })
                q_obj["uncertainty"]["level"] = "CRITICAL"
                q_obj["confidence"] = _compute_confidence(q_obj, "scanned_page_fallback")
                questions.append(q_obj)
                page_telemetry.append({**pmeta, "engine": "scanned_page_fallback", "questions_extracted": 1})
                continue

            engine_name = "general_two_column" if gutter_x is not None else "general_single_column"
            lines = _extract_page_lines_reading_order(page, gutter_x)
            page_imgs = _extract_non_watermark_images(page, pnum)
            page_tables = [t for t in (page.extract_tables() or []) if t and len(t) >= 2]
            q_before = len(questions)

            for ln in lines:
                txt = ln["text"]
                if ANSWER_KEY_HDR_RE.match(txt):
                    flush_current()
                    in_answer_key = True
                    answer_key_lines.append(txt)
                    continue
                if in_answer_key:
                    answer_key_lines.append(txt)
                    continue

                qm = Q_LINE_RE.match(txt)
                if qm:
                    q_digit = int(qm.group("num"))
                    cur_joined_so_far = "\n".join(x["text"] for x in cur_q["lines"]) if cur_q else ""
                    has_alpha_opts = bool(cur_q and re.search(r"(?:^|\s)[aA][.):]\s+.*?(?:^|\s)[bB][.):]\s+", cur_joined_so_far, re.S))
                    is_seq_next_q = bool(cur_q and q_digit == cur_q["source_num"] + 1 and (has_alpha_opts or ")" not in txt[:6] or "fill in the blank" in cur_section.lower() or "true" in cur_section.lower()))
                    # Distinguish "1) option" inside an active question from next question
                    is_opt_continuation = (
                        cur_q is not None
                        and not has_alpha_opts
                        and not is_seq_next_q
                        and ")" in txt[:6]
                        and 1 <= q_digit <= 4
                        and len(cur_q["lines"]) >= 1
                        and (q_digit > 1 or re.search(r"[?.\]:]$", cur_q["lines"][0]["text"]))
                    )
                    if not is_opt_continuation:
                        flush_current()
                        cur_q = {
                            "source_num": q_digit,
                            "section": cur_section,
                            "column": ln.get("column", "single"),
                            "lines": [{"text": qm.group("rest").strip(), **{k: ln[k] for k in ("x0", "top", "x1", "bottom")}}],
                            "pages": [pnum],
                            "bbox": {"page": pnum, "bbox": [ln["x0"], ln["top"], ln["x1"], ln["bottom"]]},
                            "engine": engine_name,
                            "image": None,
                            "table_rows": None,
                        }
                        continue

                if SECTION_RE.match(txt):
                    flush_current()
                    cur_section = txt
                    continue

                if cur_q is not None:
                    cur_q["lines"].append(ln)
                    if pnum not in cur_q["pages"]:
                        cur_q["pages"].append(pnum)
                    cur_q["bbox"]["bbox"][2] = max(cur_q["bbox"]["bbox"][2], ln["x1"])
                    cur_q["bbox"]["bbox"][3] = max(cur_q["bbox"]["bbox"][3], ln["bottom"])

            # Attach single unambiguous page image / table to the active/last question on this page
            if page_imgs:
                target_q = cur_q
                if target_q is not None and not target_q.get("image"):
                    target_q["image"] = page_imgs[0]["data_uri"]
                elif len(questions) > q_before and not questions[-1].get("image"):
                    questions[-1]["image"] = page_imgs[0]["data_uri"]
                    questions[-1]["content_blocks"].append({"type": "IMAGE", "ref": "image", "value": page_imgs[0]["data_uri"]})
                else:
                    pending_images.extend(page_imgs)
            if page_tables and cur_q is not None and not cur_q.get("table_rows"):
                cur_q["table_rows"] = [[str(c or "").strip() for c in row] for row in page_tables[0]]

            page_telemetry.append({
                **pmeta,
                "engine": engine_name,
                "questions_extracted": len(questions) - q_before + (1 if cur_q and pnum in cur_q["pages"] else 0),
            })

    flush_current()

    # Apply extracted answer key lines if present
    if answer_key_lines:
        ak_map = normalizer._extract_answer_key_map("\n".join(answer_key_lines))
        for q in questions:
            src_num = q.get("sourceNumber", q.get("num"))
            if q.get("ans") is None and src_num in ak_map:
                q["ans"] = ak_map[src_num]
                q["uncertainty"]["signals"] = [s for s in q["uncertainty"]["signals"] if s.get("code") != "MISSING_ANSWER_KEY"]
                q["confidence"] = _compute_confidence(q, q.get("extractionMethod", "general"))

    return {
        "questions": questions,
        "page_telemetry": page_telemetry,
        "unattached_images_count": len(pending_images),
    }
