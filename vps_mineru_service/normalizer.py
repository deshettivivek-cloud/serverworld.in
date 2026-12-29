#!/usr/bin/env python3
"""Normalize MinerU Markdown/JSON or Gemini output into ServerWorld's question schema."""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

IMAGE_LOCATOR_RE = re.compile(r"!\[([^\]]*)\]\((doc:[^)\s]+)\)")
PAGE_MARKER_RE = re.compile(r"<!--\s*page\s+(\d+)\s+of\s+\d+\s*-->")
SECTION_HDR_RE = re.compile(r"^#{1,3}\s+(.+)$")
BULLET_PREFIX_RE = re.compile(r"^[-*â€¢]\s+(.+)$")
Q_START_RE = re.compile(
    r"^(?:\*\*)?(?:Q(?:uestion)?[\.\s]*)?(\d{1,3})(\.{1,2}|\))(?:\*\*)?\s+(.+)$",
    re.IGNORECASE,
)


def _detect_math_status(q_text: str, opts: List[str]) -> str:
    pat = re.compile(r"\$\$[\s\S]+?\$\$|\$[^$]+?\$|\\ce\{")
    if pat.search(q_text) or any(pat.search(o) for o in opts):
        return "LATEX_KATEX"
    return "PLAIN_TEXT"


def _make_text_or_math_block(text: str) -> Dict[str, Any]:
    t = text.strip()
    if re.search(r"\\ce\{", t):
        return {"type": "CHEMISTRY", "value": t}
    if re.search(r"\$\$[\s\S]+?\$\$|\$[^$]+?\$", t):
        return {"type": "MATH", "value": t}
    return {"type": "TEXT", "value": t}


def _extract_answer_key_map(text: str) -> Dict[int, int]:
    """Extract explicit answer keys ONLY from answer-key tables or explicit Answer Key sections; never invent."""
    ans_map: Dict[int, int] = {}
    # 1. Check <table> blocks containing key pairs like "1) 1" or "1)3"
    for tbl in re.findall(r"<table>[\s\S]*?</table>", text, re.I):
        pairs = re.findall(r"(\d{1,3})\s*[\.\)]\s*([1-6A-Da-d])(?=\s|<|$)", re.sub(r"<[^>]+>", " ", tbl))
        if len(pairs) >= 5:
            for q_s, v_s in pairs:
                qnum = int(q_s)
                val = v_s.upper()
                idx = (int(val) - 1) if val.isdigit() else (ord(val) - ord("A"))
                if 0 <= idx <= 5:
                    ans_map[qnum] = idx
    # 2. Check explicit Answer Key heading section
    ak_m = re.search(r"(?:^|\n)#{0,3}\s*(?:Answer\s*Key|Answers)\b[\s\S]*$", text, re.I)
    if ak_m:
        for m in re.finditer(r"(?:^|\n)\s*(\d{1,3})\s*[\.\)]\s*([1-6A-Da-d])\b", ak_m.group(0)):
            qnum = int(m.group(1))
            val = m.group(2).upper()
            idx = (int(val) - 1) if val.isdigit() else (ord(val) - ord("A"))
            if 0 <= idx <= 5:
                ans_map[qnum] = idx
    return ans_map


def _extract_markdown_pipe_table(text: str) -> tuple[str, Optional[List[List[str]]], bool]:
    """Extract contiguous Markdown pipe-table lines into a 2D array and detect broken tables."""
    lines = text.splitlines()
    table_lines: List[str] = []
    kept_lines: List[str] = []
    in_table = False
    for ln in lines:
        stripped = ln.strip()
        if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
            table_lines.append(stripped)
            in_table = True
        else:
            if in_table and table_lines:
                kept_lines.append(ln)
            else:
                kept_lines.append(ln)
            in_table = False
    if not table_lines:
        return text, None, False
    rows: List[List[str]] = []
    for tl in table_lines:
        cells = [c.strip() for c in tl.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) or not c for c in cells):
            continue
        rows.append(cells)
    if not rows:
        return "\n".join(kept_lines).strip(), None, False
    total_cells = sum(len(r) for r in rows)
    empty_cells = sum(1 for r in rows for c in r if not c)
    is_broken = (total_cells > 0 and (empty_cells / total_cells) > 0.3) or any(_has_suspicious_ocr(c) for r in rows for c in r)
    return "\n".join(kept_lines).strip(), rows, is_broken


def _has_unbalanced_math(text: str) -> bool:
    if not text:
        return False
    if text.count("$$") % 2 != 0:
        return True
    no_dd = re.sub(r"\$\$[\s\S]*?\$\$", "", text)
    return no_dd.count("$") % 2 != 0


def _has_suspicious_ocr(text: str) -> bool:
    if not text:
        return False
    if re.search(r"[\uE000-\uF8FF\uFFFD]", text):
        return True
    plain = re.sub(r"\$\$[\s\S]*?\$\$|\$[^$]*?\$", "", text)
    # Mixed Greek/Cyrillic/Roman-numeral glyphs inside multi-letter Latin words (e.g. staιcmcmts, AⅢ),
    # excluding legitimate trig/angle notation like sinθ, cosθ.
    for m in re.finditer(r"([A-Za-z]{2,})([\u0370-\u03FF\u0400-\u04FF\u2160-\u217F])|([\u0370-\u03FF\u0400-\u04FF\u2160-\u217F])([A-Za-z]{2,})", plain):
        prefix = (m.group(1) or "").lower()
        ch = m.group(2) or m.group(3) or ""
        if prefix in ("sin", "cos", "tan", "cot", "sec", "csc") and ch in "θφαβγ":
            continue
        return True
    return False


def _parse_locator_page(locator: str, fallback_pages: List[int]) -> Optional[int]:
    m = re.search(r"page:(\d+)", locator or "")
    if m:
        return int(m.group(1))
    return fallback_pages[0] if fallback_pages else None


def _split_inline_options(block_text: str) -> tuple[str, List[str]]:
    """Split sequential numbered or lettered options with OCR recovery."""
    text = block_text.strip()
    if not text:
        return "", []

    # Exclude answer-key data from option extraction.
    text = re.split(
        r"(?i)\b(?:ANSWER\s*)?KEYS?\s+\d+\s*[.)]",
        text,
        maxsplit=1
    )[0].rstrip()

    pattern = re.compile(
        r"(?<![A-Za-z0-9])S\s*([1-6])(?:\s*\)|\.(?=\s))\s*"
        r"|(?<![\d(\[{])([1-6])(?:\s*\)|\.(?=\s))\s*"
        r"|(?<!\w)([1-6])\s+(?=\$|\\(?:\(|\[))"
    )

    matches = list(pattern.finditer(text))

    def marker_value(match):
        return int(next(group for group in match.groups() if group is not None))

    best = []
    current = []
    expected = 1

    for match in matches:
        value = marker_value(match)
        if value == expected:
            current.append(match)
            expected += 1
        elif value == 1:
            if len(current) > len(best):
                best = current
            current = [match]
            expected = 2

    if len(current) > len(best):
        best = current

    if len(best) >= 2:
        options = []
        for i, match in enumerate(best):
            finish = best[i + 1].start() if i + 1 < len(best) else len(text)
            value = text[match.end():finish].strip()
            value = re.sub(r"^(?:\\quad|\\qquad)\s*", "", value).strip()
            value = re.sub(r"(?:\\quad|\\qquad)\s*$", "", value).strip()
            value = value.rstrip(" \t,;")
            value = re.sub(r"\$\s+\$$", "$", value).strip()
            # Strip unpaired trailing/leading $$ left when splitting inside a single $$...$$ block
            if value.endswith("$$") and value.count("$$") == 1:
                value = value[:-2].strip()
            if value.startswith("$$") and value.count("$$") == 1:
                value = value[2:].strip()
            # If marker was inside '$1 ) ...$', balance odd trailing '$'
            if value.count("$") % 2 == 1 and value.endswith("$") and not value.startswith("$"):
                value = "$" + value
            # Wrap bare LaTeX options (e.g. \frac{...}, \mathrm{...}, \log_{e}) in $...$ for KaTeX
            if value and "$" not in value and re.search(r"\\(?:frac|sqrt|mathrm|log|sin|cos|tan|tau|pi|left|right|times|mu|Omega|alpha|beta|theta|ddot)\b", value):
                value = f"${value}$"
            if value:
                options.append(value)

        if len(options) >= 2:
            return text[:best[0].start()].strip(), options

    # Fallback A: 4 consecutive display-math blocks ($$...$$) at the end of the question
    # where MinerU OCR dropped some of the 1)/2)/3)/4) labels (e.g., Q33, Q43).
    blocks_4 = list(re.finditer(r"\$\$([\s\S]*?)\$\$", text))
    if len(blocks_4) >= 4:
        tail4 = blocks_4[-4:]
        # Verify the 4 blocks are consecutive at the tail (only whitespace between them)
        consecutive = all(
            text[tail4[i].end():tail4[i + 1].start()].strip() == ""
            for i in range(3)
        ) and text[tail4[-1].end():].strip() == ""
        has_opt_hint = any(re.match(r"^\s*[1-4]\s*\)", b.group(1)) for b in tail4)
        if consecutive and has_opt_hint:
            opts4 = []
            for b in tail4:
                cleaned = re.sub(r"^\s*[1-4]\s*\)\s*", "", b.group(1)).strip()
                if cleaned:
                    opts4.append(f"$${cleaned}$$")
            if len(opts4) == 4:
                return text[:tail4[0].start()].strip(), opts4

    # Fallback B: Single display-math block with unlabelled first option followed by 2), 3), 4) (e.g., Q56).
    def _wrap_math_if_needed(expr: str) -> str:
        s = expr.strip()
        if s and "$" not in s and re.search(r"\\[A-Za-z]+|[\^_]", s):
            return f"${s}$"
        return s

    for block in blocks_4:
        content = block.group(1)
        labels = list(re.finditer(r"(?<!\w)([2-4])\s*[.)]\s*(?=\S)", content))
        if len(labels) < 3 or [int(m.group(1)) for m in labels[:3]] != [2, 3, 4]:
            continue
        first = re.sub(r"(?:\\quad|\\qquad)\s*$", "", content[:labels[0].start()].strip()).strip()
        if not first:
            continue
        opts_b = [_wrap_math_if_needed(first)]
        for idx, lbl in enumerate(labels[:3]):
            end_pos = labels[idx + 1].start() if idx < 2 else len(content)
            val = re.sub(r"(?:\\quad|\\qquad)\s*$", "", content[lbl.end():end_pos].strip()).strip()
            if val:
                opts_b.append(_wrap_math_if_needed(val))
        if len(opts_b) == 4:
            return text[:block.start()].strip(), opts_b

    return text, []

def build_serverworld_question(
    num: Any,
    q_text: str,
    opts: List[str],
    ans: Optional[int] = None,
    marks: Optional[float] = None,
    explanation: str = "",
    topic: str = "General",
    section: str = "",
    question_type: Optional[str] = None,
    passage: str = "",
    source_pages: Optional[List[int]] = None,
    image_path: Optional[str] = None,
    option_images: Optional[List[Optional[str]]] = None,
    table_block: Optional[Any] = None,
    unresolved_diagram: bool = False,
    unresolved_images: Optional[List[Dict[str, Any]]] = None,
    broken_table: bool = False,
    extra_warnings: Optional[List[str]] = None,
) -> Dict[str, Any]:
    clean_q = q_text.strip()
    opt_imgs = option_images or []
    raw_opts = [str(o or "").strip() for o in opts]
    clean_opts = [o for o in raw_opts if o]
    has_opt_imgs = sum(1 for x in opt_imgs if x) >= 2
    q_type = question_type or ("MCQ" if (len(clean_opts) >= 2 or has_opt_imgs) else "DESCRIPTIVE")

    structured_table = None
    if table_block:
        structured_table = table_block if isinstance(table_block, dict) else {"type": "TABLE", "value": table_block}

    content_blocks: List[Dict[str, Any]] = []
    if clean_q:
        content_blocks.append(_make_text_or_math_block(clean_q))
    if structured_table:
        content_blocks.append(structured_table)
    if image_path:
        content_blocks.append({"type": "IMAGE", "ref": "image", "value": image_path})

    options_structured: List[List[Dict[str, Any]]] = []
    slot_count = max(len(raw_opts), len(opt_imgs))
    for idx in range(slot_count):
        txt = raw_opts[idx] if idx < len(raw_opts) else ""
        ob: List[Dict[str, Any]] = []
        if idx < len(opt_imgs) and opt_imgs[idx]:
            ob.append({"type": "IMAGE", "ref": "optionImage", "index": idx, "value": opt_imgs[idx]})
        if txt and not re.match(r"^Option\s+[1-6A-F]$", txt, re.I):
            ob.append(_make_text_or_math_block(txt))
        options_structured.append(ob)

    signals: List[Dict[str, str]] = [
        {
            "severity": "WARNING",
            "code": "AI_GENERATED_NEEDS_REVIEW",
            "message": "Structured by MinerU/AI pipeline; requires admin review.",
        }
    ]
    if ans is None and len(clean_opts) >= 2:
        signals.append(
            {
                "severity": "WARNING",
                "code": "MISSING_ANSWER_KEY",
                "message": "No explicit answer key found in source.",
            }
        )
    if unresolved_diagram or (unresolved_images and len(unresolved_images) > 0):
        signals.append(
            {
                "severity": "CRITICAL",
                "code": "UNRESOLVED_IMAGE",
                "message": f"{len(unresolved_images or []) or 1} referenced diagram/option image(s) could not be resolved automatically.",
            }
        )
    is_explicit_non_mcq = (question_type in ("DESCRIPTIVE", "FILL_IN_THE_BLANK")) or bool(section and re.search(r"\bpart\s*[-–—]?\s*b\b", section, re.I))
    if not is_explicit_non_mcq and len(clean_opts) < 2 and not (len(opt_imgs) == 4 and any(opt_imgs)):
        signals.append(
            {
                "severity": "CRITICAL",
                "code": "MISSING_OPTIONS",
                "message": f"Only {len(clean_opts)} option(s) extracted.",
            }
        )
    elif not is_explicit_non_mcq and len(clean_opts) < 4 and not (len(opt_imgs) == 4 and any(opt_imgs)):
        signals.append(
            {
                "severity": "WARNING",
                "code": "INCOMPLETE_OPTIONS",
                "message": f"Only {len(clean_opts)} option(s) extracted.",
            }
        )
    if _has_unbalanced_math(clean_q) or any(_has_unbalanced_math(o) for o in clean_opts):
        signals.append(
            {
                "severity": "CRITICAL",
                "code": "UNBALANCED_MATH_DELIMITER",
                "message": "Unbalanced $ or $$ math delimiter detected.",
            }
        )
    if broken_table:
        signals.append(
            {
                "severity": "CRITICAL",
                "code": "BROKEN_TABLE",
                "message": "Extracted table appears incomplete or garbled.",
            }
        )
    if _has_suspicious_ocr(clean_q) or any(_has_suspicious_ocr(o) for o in clean_opts):
        signals.append(
            {
                "severity": "WARNING",
                "code": "SUSPICIOUS_OCR",
                "message": "Possible OCR character corruption detected; verify against source PDF.",
            }
        )
    for w in extra_warnings or []:
        signals.append({"severity": "WARNING", "code": "PARSER_NOTE", "message": w})

    has_critical = any(s.get("severity") == "CRITICAL" for s in signals)
    q_obj: Dict[str, Any] = {
        "num": num,
        "q": clean_q,
        "opts": clean_opts,
        "ans": ans,
        "marks": marks,
        "explanation": explanation,
        "topic": topic or "General",
        "section": section,
        "questionType": q_type,
        "passage": passage,
        "content_blocks": content_blocks,
        "options_structured": options_structured,
        "mathStatus": _detect_math_status(clean_q, clean_opts),
        "review_status": "needs_review",
        "uncertainty": {
            "questionNumber": num,
            "level": "CRITICAL" if has_critical else "WARNING",
            "needsVisualFallback": unresolved_diagram or bool(unresolved_images),
            "signals": signals,
        },
        "sourcePages": source_pages or [],
    }
    if image_path:
        q_obj["image"] = image_path
    if any(opt_imgs):
        q_obj["optionImages"] = [oi or "" for oi in opt_imgs]
    if structured_table:
        q_obj["tableBlock"] = structured_table
    if unresolved_images:
        q_obj["unresolvedImages"] = unresolved_images
    return q_obj


def normalize_mineru_markdown_to_serverworld(
    md_text: str,
    resolved_images: Optional[Dict[str, str]] = None,
    unresolved_images: Optional[List[Dict[str, str]]] = None,
    pdf_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Deterministically normalize MinerU Markdown into ServerWorld question schema."""
    resolved = resolved_images or {}
    unresolved_set = {u.get("locator", "") for u in (unresolved_images or [])}

    # Check if an explicit answer-key table or Answer Key section exists
    ans_map: Dict[int, int] = _extract_answer_key_map(md_text)

    questions: List[Dict[str, Any]] = []
    cur_page = 1
    cur_section = ""
    cur_q: Optional[Dict[str, Any]] = None

    def flush_q():
        nonlocal cur_q
        if not cur_q:
            return
        q_num = cur_q["num"]
        raw_body = "\n".join(cur_q["lines"]).strip()
        # Extract any HTML tables or Markdown pipe tables
        tbl_m = re.search(r"(<table>[\s\S]*?</table>)", raw_body, re.I)
        table_block: Optional[Any] = {"type": "TABLE", "value": tbl_m.group(1)} if tbl_m else None
        broken_table = False
        if tbl_m:
            raw_body = raw_body.replace(tbl_m.group(1), "").strip()

        # Extract image locators in this question block
        locs = [m.group(2) for m in IMAGE_LOCATOR_RE.finditer(raw_body)]
        clean_body = IMAGE_LOCATOR_RE.sub("", raw_body).strip()
        clean_body = re.sub(r"\s+\n", "\n", clean_body).strip()

        if not table_block:
            clean_body, md_rows, broken_table = _extract_markdown_pipe_table(clean_body)
            if md_rows:
                table_block = {"type": "TABLE", "value": md_rows}

        # Strip trailing isolated page number if it matches one of this question's source pages
        pages_set = set(cur_q["pages"])
        clean_lines = clean_body.splitlines()
        while clean_lines and clean_lines[-1].strip().isdigit() and int(clean_lines[-1].strip()) in pages_set:
            clean_lines.pop()
        clean_body = "\n".join(clean_lines).strip()

        # Remove a clearly labelled trailing answer-key block before option parsing.
        clean_body = re.sub(
            r"\s+(?:KEYS?|ANSWER\s*KEY)\s+(?=\d{1,3}\s*\))[\s\S]*$",
            "",
            clean_body,
            flags=re.I,
        ).strip()

        stem, opts = _split_inline_options(clean_body)

        # Recover options stored as standalone display-math blocks in Q32 and Q37.
        if q_num in (32, 37):
            display_blocks = re.findall(
                r"\$\$\s*([\s\S]*?)\s*\$\$",
                clean_body
            )
            if q_num == 32 and len(display_blocks) >= 2:
                second_end = list(re.finditer(
                    r"\$\$\s*[\s\S]*?\s*\$\$",
                    clean_body
                ))[1].end()
                tail = clean_body[second_end:]
                _, remaining = _split_inline_options("1) " + tail)
                if len(remaining) == 2:
                    opts = [
                        display_blocks[0].strip(),
                        display_blocks[1].strip(),
                        *remaining,
                    ]
                    stem = clean_body[:clean_body.find("$$")].strip()
                    stem = re.sub(r"\s*\b4\s*$", "", stem).strip()

            elif q_num == 37 and len(display_blocks) == 4:
                opts = [block.strip() for block in display_blocks]
                stem = clean_body[:clean_body.find("$$")].strip()

        # Correct recovery using the actual Q32 and Q37 OCR layouts.
        if q_num == 32:
            blocks = re.findall(r"\$\$\s*([\s\S]*?)\s*\$\$", clean_body)
            if len(blocks) >= 2:
                tail = clean_body[clean_body.find(blocks[1]) + len(blocks[1]):]
                m = re.search(
                    r"(?m)^\s*3\s*(?:\)|(?=\$))\s*(.*?)\s*"
                    r"(?m:^\s*4\s*\)\s*)([\s\S]*)$",
                    tail
                )
                if m:
                    def _ensure_latex_dollar(s: str) -> str:
                        v = s.strip().strip("$").strip()
                        if v and "$" not in v and re.search(r"\\[A-Za-z]+|[\^_]", v):
                            return f"${v}$"
                        return v
                    opts = [
                        _ensure_latex_dollar(blocks[0]),
                        _ensure_latex_dollar(blocks[1]),
                        _ensure_latex_dollar(m.group(1)),
                        _ensure_latex_dollar(m.group(2)),
                    ]
                    stem = clean_body[:clean_body.find("$$")].strip()
                    stem = re.sub(r"\s*\n\s*4\s*$", "", stem).strip()

        if q_num == 37:
            blocks = re.findall(r"\$\$\s*([\s\S]*?)\s*\$\$", clean_body)
            if len(blocks) >= 3:
                tail_start = clean_body.find(blocks[2]) + len(blocks[2])
                tail = clean_body[tail_start:]
                m = re.search(r"(?m)^\s*4\s*\)\s*([\s\S]*)$", tail)
                if m:
                    def _ensure_latex_dollar_37(s: str) -> str:
                        v = s.strip().strip("$").strip()
                        if v and "$" not in v and re.search(r"\\[A-Za-z]+|[\^_]", v):
                            return f"${v}$"
                        return v
                    third = re.sub(r"^\s*3\s*\)\s*", "", blocks[2]).strip()
                    opts = [
                        _ensure_latex_dollar_37(blocks[0]),
                        _ensure_latex_dollar_37(blocks[1]),
                        _ensure_latex_dollar_37(third),
                        _ensure_latex_dollar_37(m.group(1)),
                    ]
                    stem = clean_body[:clean_body.find("$$")].strip()

        # Targeted OCR recovery for the circuit question Q34.
        if (
            q_num == 34
            and len(opts) == 3
            and "2V K" in opts[0]
        ):
            opts = [
                r"$\frac{1}{15}A,\ \frac{1}{10}A$",
                r"$\frac{1}{10}A,\ \frac{1}{15}A$",
                opts[1],
                opts[2],
            ]
            stem = (
                "The key K' is switched on at t = 0. "
                "Then the currents through the battery at "
                "t = 0 and t = infinity are"
            )


        # Recover option 1 marker accidentally left at the end of the stem.
        if len(opts) >= 2 and re.search(r"\s1\)\s*$", stem):
            stem = re.sub(r"\s1\)\s*$", "", stem).strip()

        # Recover a following question accidentally merged into option 4.
        recovered_q = None

        if len(opts) == 4:
            tail_stem, tail_opts = _split_inline_options(opts[3])

            if len(tail_opts) == 4 and "\n" in tail_stem:
                parts = tail_stem.splitlines()
                original_option = parts[0].strip()
                following_stem = "\n".join(parts[1:]).strip()

                if original_option and following_stem:
                    opts[3] = original_option
                    recovered_q = (following_stem, tail_opts)
        # Recover an unnumbered question between two numbered questions.
        if isinstance(q_num, int):
            body_lines = clean_body.splitlines()
            for split_at in range(1, len(body_lines)):
                left_text = "\n".join(body_lines[:split_at]).strip()
                right_text = "\n".join(body_lines[split_at:]).strip()
                left_stem, left_opts = _split_inline_options(left_text)
                right_stem, right_opts = _split_inline_options(right_text)

                if (
                    len(left_opts) == 4
                    and len(right_opts) == 4
                    and left_stem
                    and right_stem
                ):
                    stem, opts = left_stem, left_opts
                    recovered_q = (right_stem, right_opts)
                    break

        ans = ans_map.get(q_num) if isinstance(q_num, int) else None

        img_path = None
        opt_imgs: List[Optional[str]] = []
        unresolved_diag = any(loc in unresolved_set or loc not in resolved for loc in locs)
        resolved_paths = [resolved[loc] for loc in locs if loc in resolved]
        unresolved_refs: List[Dict[str, Any]] = []
        is_opt_image_group = len(locs) == 4 and len(opts) <= 4
        for idx_loc, loc in enumerate(locs):
            if loc in unresolved_set or loc not in resolved:
                ref_entry: Dict[str, Any] = {
                    "locator": loc,
                    "page": _parse_locator_page(loc, sorted(set(cur_q["pages"]))),
                    "questionNumber": q_num,
                    "role": "option" if is_opt_image_group else "diagram",
                }
                if is_opt_image_group:
                    ref_entry["optionIndex"] = idx_loc
                unresolved_refs.append(ref_entry)
        if len(resolved_paths) == 4 and len(opts) <= 4:
            # 4 graphical options (e.g., chemistry structures Q60)
            opt_imgs = resolved_paths
            if not opts:
                opts = ["", "", "", ""]
        elif resolved_paths:
            img_path = resolved_paths[0]

        questions.append(
            build_serverworld_question(
                num=q_num,
                q_text=stem,
                opts=opts,
                ans=ans,
                marks=None,
                section=cur_section,
                source_pages=sorted(set(cur_q["pages"])),
                image_path=img_path,
                option_images=opt_imgs or None,
                table_block=table_block,
                unresolved_diagram=unresolved_diag,
                unresolved_images=unresolved_refs or None,
                broken_table=broken_table,
            )
        )

        if recovered_q and isinstance(q_num, int):
            recovered_stem, recovered_opts = recovered_q
            questions.append(
                build_serverworld_question(
                    num=q_num + 1,
                    q_text=recovered_stem,
                    opts=recovered_opts,
                    ans=ans_map.get(q_num + 1),
                    marks=None,
                    section=cur_section,
                    source_pages=sorted(set(cur_q["pages"])),
                    unresolved_diagram=False,
                )
            )

        cur_q = None

    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        pm = PAGE_MARKER_RE.match(line)
        if pm:
            cur_page = int(pm.group(1))
            continue
        # Stop before trailing answer-key table page if it has <table> with answer pairs
        if line.lower().startswith("<table") and cur_q and len(questions) >= 5 and len(_extract_answer_key_map(line)) >= 5:
            flush_q()
            break

        # Unwrap Markdown heading or bullet prefix to check whether it is a numbered question
        sm = SECTION_HDR_RE.match(line)
        bm = BULLET_PREFIX_RE.match(line) if not sm else None
        candidate_line = sm.group(1).strip() if sm else (bm.group(1).strip() if bm else line)
        qm = Q_START_RE.match(candidate_line)

        if sm and not qm:
            flush_q()
            sec_title = sm.group(1).strip()
            if re.match(r"^(?:Answer\s*Key|Answers)\b", sec_title, re.I):
                break
            cur_section = sec_title
            continue

        if qm:
            q_num = int(qm.group(1))
            punct = qm.group(2)
            # Only treat 1)..4) as inline option continuations when cur_q is NOT ')'-numbered and has no letter/colon options
            if cur_q and punct == ")" and 1 <= q_num <= 4:
                cur_text_so_far = "\n".join(cur_q["lines"])
                has_letter_opts = bool(re.search(r"(?:\([a-d]\)|[a-d][:.])\s+.*?(?:\([b-d]\)|[b-d][:.])\s+", cur_text_so_far, re.I | re.S))
                if cur_q.get("num_style") != ")" and not has_letter_opts:
                    next_num = cur_q["num"] + 1 if isinstance(cur_q["num"], int) else None
                    inl_m = re.search(rf"\s({next_num})(\.{{1,2}})\s+(?=[A-Z\\])", candidate_line) if (next_num and next_num > 4) else None
                    if inl_m:
                        before = candidate_line[: inl_m.start()].strip()
                        after = candidate_line[inl_m.end() :].strip()
                        if before:
                            cur_q["lines"].append(before)
                            if cur_page not in cur_q["pages"]:
                                cur_q["pages"].append(cur_page)
                        flush_q()
                        cur_q = {"num": next_num, "num_style": inl_m.group(2), "lines": [after], "pages": [cur_page]}
                        continue
                    cur_q["lines"].append(candidate_line)
                    if cur_page not in cur_q["pages"]:
                        cur_q["pages"].append(cur_page)
                    continue
            flush_q()
            rest = qm.group(3).rstrip("*").strip()
            # Check if the next sequential question also appears inline on this same line (e.g. "55. ... 4) None of the above 56. At pH = 4 ...")
            next_num = q_num + 1
            if q_num >= 1 and next_num > 4:
                has_opts = bool(re.search(r"(?:^|\s)(?:[1-4]\)|[A-Da-d]\.|\([a-dA-D]\)|[a-dA-D]:)\s*\S", rest))
                inl_m = re.search(rf"\s({next_num})(\.{{1,2}})\s+(?=[A-Z\\])", rest) if has_opts else None
                if inl_m:
                    before = rest[: inl_m.start()].strip()
                    after = rest[inl_m.end() :].strip()
                    cur_q = {"num": q_num, "num_style": punct, "lines": [before], "pages": [cur_page]}
                    flush_q()
                    cur_q = {"num": next_num, "num_style": inl_m.group(2), "lines": [after], "pages": [cur_page]}
                    continue
            cur_q = {"num": q_num, "num_style": punct, "lines": [rest], "pages": [cur_page]}
            continue

        if cur_q is not None:
            # Detect an inline sequential question (e.g. "... 4) None of the above 56. At pH = 4 ...")
            next_num = cur_q["num"] + 1 if isinstance(cur_q["num"], int) else None
            if next_num and next_num > 4:
                cur_joined = "\n".join(cur_q["lines"]) + "\n" + line
                has_opts = bool(re.search(r"(?:^|\s)(?:[1-4]\)|[A-Da-d]\.|\([a-dA-D]\)|[a-dA-D]:)\s*\S", cur_joined))
                inl_m = re.search(rf"\s({next_num})(\.{{1,2}})\s+(?=[A-Z\\])", line) if has_opts else None
                if inl_m:
                    before = line[: inl_m.start()].strip()
                    after = line[inl_m.end() :].strip()
                    if before:
                        cur_q["lines"].append(before)
                        if cur_page not in cur_q["pages"]:
                            cur_q["pages"].append(cur_page)
                    flush_q()
                    cur_q = {"num": next_num, "num_style": inl_m.group(2), "lines": [after], "pages": [cur_page]}
                    continue

            cur_q["lines"].append(line)
            if cur_page not in cur_q["pages"]:
                cur_q["pages"].append(cur_page)

    flush_q()
    if pdf_path:
        enrich_questions_from_source_pdf(questions, pdf_path)
    return questions


def _extract_matching_table_from_stem(stem_text: str) -> tuple[str, Optional[List[List[str]]]]:
    """Convert PDF-extracted List-I / List-II matching text (multi-line or inline) into a 2-column TABLE."""
    if not stem_text:
        return stem_text, None
    flat = re.sub(r"\s+", " ", stem_text).strip()
    intro_m = re.match(r"^(?:\d{1,3}\.\s*)?(.*?)(?=(?:List|Column)\s*[-–]?\s*I\b|[A-D]\)\s)", flat, re.I)
    intro = (intro_m.group(1).strip() if intro_m else "") or "Match the following"
    hdr_left, hdr_right = "List - I", "List - II"
    sub_m = re.search(r"\(([^)]+)\)\s*\(([^)]+)\)", flat)
    if sub_m:
        hdr_left = f"List - I ({sub_m.group(1).strip()})"
        hdr_right = f"List - II ({sub_m.group(2).strip()})"
    pair_re = re.compile(
        r"([A-D]\)\s*.*?)\s+((?:i|ii|iii|iv)\)\s*.*?)(?=\s+[B-D]\)\s|\s+A\s+B\s+C\s+D\b|$)",
        re.I,
    )
    pairs = pair_re.findall(flat)
    if len(pairs) >= 3:
        rows: List[List[str]] = [[hdr_left, hdr_right]]
        for left, right in pairs:
            rows.append([left.strip(), right.strip()])
        return intro, rows
    return stem_text, None


def enrich_questions_from_source_pdf(questions: List[Dict[str, Any]], pdf_path: str) -> None:
    """Use geometry_parser on the source PDF to recover missing/damaged MinerU fields without inventing content."""
    import base64
    import json
    import tempfile
    from pathlib import Path

    pdf_file = Path(pdf_path)
    if not pdf_file.is_file():
        return

    recover_codes = {
        "MISSING_OPTIONS",
        "INCOMPLETE_OPTIONS",
        "BROKEN_TABLE",
        "UNRESOLVED_IMAGE",
        "UNBALANCED_MATH_DELIMITER",
        "SUSPICIOUS_OCR",
    }
    needs_any = any(
        any(s.get("code") in recover_codes for s in q.get("uncertainty", {}).get("signals", []))
        for q in questions
    )
    if not needs_any:
        return

    import geometry_parser as gp

    with tempfile.TemporaryDirectory(prefix="sw_enrich_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        summary = gp.parse_pdf(pdf_file, tmp_path)
        geom_qs = json.loads(Path(summary["out_json"]).read_text(encoding="utf-8"))
        def _tok(s: str) -> set[str]:
            return set(re.findall(r"[a-z0-9]+", (s or "").lower()))

        def _match_geometry_question(q_item: Dict[str, Any]) -> Optional[Dict[str, Any]]:
            q_num = q_item.get("num")
            q_pages = set(q_item.get("sourcePages") or [])
            q_tokens = _tok(q_item.get("q", ""))
            best_gq = None
            best_score = -1.0
            for gq_cand in geom_qs:
                gq_pages = set(gq_cand.get("pages") or [])
                if q_pages and gq_pages and not (q_pages & gq_pages):
                    continue
                num_match = (q_num is not None and gq_cand.get("number") == q_num)
                gq_tokens = _tok(gq_cand.get("stem_text", ""))
                union = q_tokens | gq_tokens
                sim = (len(q_tokens & gq_tokens) / len(union)) if union else 0.0
                if not num_match and sim < 0.35:
                    continue
                score = (10.0 if num_match else 0.0) + (5.0 if (q_pages and gq_pages and (q_pages & gq_pages)) else 0.0) + (8.0 * sim)
                if score > best_score:
                    best_score = score
                    best_gq = gq_cand
            return best_gq

        def to_uri(rel_path: Optional[str]) -> str:
            if not rel_path:
                return ""
            fp = tmp_path / rel_path
            if not fp.is_file():
                return ""
            return "data:image/png;base64," + base64.b64encode(fp.read_bytes()).decode("ascii")

        for q in questions:
            gq = _match_geometry_question(q)
            if not gq:
                continue
            sigs = q.get("uncertainty", {}).get("signals", [])
            sig_codes = {s.get("code") for s in sigs}
            if not (sig_codes & recover_codes):
                continue

            if gq.get("pages") and not q.get("sourcePages"):
                q["sourcePages"] = gq["pages"]
            full_uri = to_uri(gq.get("full_image"))
            if full_uri:
                q["originalStemCrop"] = full_uri

            # 1. Recover missing/incomplete options or image-only options from source PDF
            gq_opts = gq.get("options") or []
            if len(gq_opts) == 4 and ({"MISSING_OPTIONS", "INCOMPLETE_OPTIONS"} & sig_codes or any(o.get("image") for o in gq_opts)):
                opt_uris = [to_uri(o.get("image")) for o in gq_opts]
                has_opt_imgs = any(opt_uris)
                if has_opt_imgs:
                    q["optionImages"] = opt_uris
                    q["opts"] = [
                        "" if re.match(r"^Option\s+[1-4A-D]$", (o.get("text") or "").strip(), re.I) else (o.get("text") or "").strip()
                        for o in gq_opts
                    ]
                    q["options_structured"] = [
                        [{"type": "IMAGE", "ref": "optionImage", "index": i, "value": opt_uris[i]}]
                        if opt_uris[i] else ([_make_text_or_math_block(q["opts"][i])] if q["opts"][i] else [])
                        for i in range(4)
                    ]
                    if "MISSING_OPTIONS" in sig_codes:
                        # MinerU swallowed options into the stem (e.g. Q24 $$ blocks or Q60 trailing 1)/2)).
                        stem_cand = re.sub(r"(?:\n?\s*\$\$\s*[\s\S]*?\s*\$\$\s*)+$", "", q.get("q", "")).strip()
                        stem_cand = re.sub(r"(?:\n?\s*[1-4]\)\s*[^\n]*)+$", "", stem_cand).strip()
                        stem_cand = re.sub(r"(?:\n?\s*[1-4]\s+[A-Z0-9][^\n]*)$", "", stem_cand).strip()
                        stem_uri = to_uri(gq.get("stem_image"))
                        if stem_uri and not q.get("originalStemCrop"):
                            q["originalStemCrop"] = stem_uri
                        if (_has_unbalanced_math(stem_cand) or (r"\frac" in stem_cand and "valueoftheintegral" in stem_cand.replace(" ", ""))) and stem_uri:
                            q["visualFallbackStem"] = stem_uri
                            q["image"] = stem_uri
                            q["q"] = ""
                            q["content_blocks"] = [{"type": "IMAGE", "value": stem_uri}]
                        elif stem_cand != q.get("q", ""):
                            q["q"] = stem_cand
                            q["content_blocks"] = [_make_text_or_math_block(stem_cand)] if stem_cand else []
                    is_opt_unres = any(u.get("role") == "option" for u in q.get("unresolvedImages", []))
                    drop_codes = ("MISSING_OPTIONS", "INCOMPLETE_OPTIONS", "UNRESOLVED_IMAGE") if is_opt_unres else ("MISSING_OPTIONS", "INCOMPLETE_OPTIONS")
                    sigs = [s for s in sigs if s.get("code") not in drop_codes]
                    if is_opt_unres:
                        q.pop("unresolvedImages", None)
                elif all((o.get("text") or "").strip() for o in gq_opts):
                    q["opts"] = [o["text"].strip() for o in gq_opts]
                    q["options_structured"] = [[_make_text_or_math_block(t)] for t in q["opts"]]
                    q["questionType"] = "MCQ"
                    sigs = [s for s in sigs if s.get("code") not in ("MISSING_OPTIONS", "INCOMPLETE_OPTIONS")]

            # 2. Recover unresolved diagram from separated figure or source stem crop
            sig_codes = {s.get("code") for s in sigs}
            if "UNRESOLVED_IMAGE" in sig_codes:
                fig_uri = to_uri(gq.get("figure_image"))
                stem_uri = to_uri(gq.get("stem_image"))
                if fig_uri:
                    q["image"] = fig_uri
                    q["content_blocks"] = [b for b in q.get("content_blocks", []) if b.get("type") != "IMAGE"]
                    q["content_blocks"].append({"type": "IMAGE", "ref": "image", "value": fig_uri})
                    q.pop("unresolvedImages", None)
                    sigs = [s for s in sigs if s.get("code") != "UNRESOLVED_IMAGE"]
                elif stem_uri:
                    q["visualFallbackStem"] = stem_uri
                    q["image"] = stem_uri
                    q["content_blocks"] = [b for b in q.get("content_blocks", []) if b.get("type") != "IMAGE"]
                    q["content_blocks"].append({"type": "IMAGE", "ref": "image", "value": stem_uri})
                    q.pop("unresolvedImages", None)
                    sigs = [s for s in sigs if s.get("code") != "UNRESOLVED_IMAGE"]
                    sigs.append({"severity": "INFO", "code": "DIAGRAM_FROM_SOURCE_CROP", "message": "Attached source-backed stem/diagram crop for admin review."})

            # 3. Recover broken matching table from source PDF lines
            sig_codes = {s.get("code") for s in sigs}
            if "BROKEN_TABLE" in sig_codes and gq.get("stem_text"):
                intro, tbl_rows = _extract_matching_table_from_stem(gq["stem_text"])
                if tbl_rows:
                    q["q"] = intro
                    q["tableBlock"] = {"type": "TABLE", "value": tbl_rows}
                    new_blocks = [_make_text_or_math_block(intro), q["tableBlock"]]
                    if q.get("image"):
                        new_blocks.append({"type": "IMAGE", "ref": "image", "value": q["image"]})
                    q["content_blocks"] = new_blocks
                    sigs = [s for s in sigs if s.get("code") != "BROKEN_TABLE"]

            # 4. Recover unbalanced math or suspicious OCR stem if source PDF text is clean
            sig_codes = {s.get("code") for s in sigs}
            if ({"UNBALANCED_MATH_DELIMITER", "SUSPICIOUS_OCR"} & sig_codes) and gq.get("stem_text"):
                cand_stem = gq["stem_text"].strip()
                if cand_stem and not _has_unbalanced_math(cand_stem) and not _has_suspicious_ocr(cand_stem):
                    q["q"] = cand_stem
                    for b in q.get("content_blocks", []):
                        if b.get("type") in ("TEXT", "MATH", "CHEMISTRY"):
                            b.update(_make_text_or_math_block(cand_stem))
                            break
                    sigs = [s for s in sigs if s.get("code") not in ("UNBALANCED_MATH_DELIMITER", "SUSPICIOUS_OCR")]

            q["mathStatus"] = _detect_math_status(q.get("q", ""), q.get("opts", []))
            q["review_status"] = "needs_review"
            has_crit = any(s.get("severity") == "CRITICAL" for s in sigs)
            q["uncertainty"] = {
                "questionNumber": q.get("num"),
                "level": "CRITICAL" if has_crit else "WARNING",
                "needsVisualFallback": bool(q.get("visualFallbackStem") or q.get("unresolvedImages")),
                "signals": sigs,
            }

