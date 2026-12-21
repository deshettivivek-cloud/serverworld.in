#!/usr/bin/env python3
"""
Inspect a MinerU output ZIP containing markdown.md, middle_json.json, and structured_content.json.

Usage:
    python inspect_output.py <path-to-mineru-output.zip>
"""

from __future__ import annotations

import json
import re
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import normalizer

QUESTION_HINT_RE = re.compile(
    r"(?:^|\n)\s*(?:\*\*)?(?:Q(?:uestion)?[\.\s]*)?\d{1,3}(?:\.{1,2}|\))(?:\*\*)?\s+\S",
    re.IGNORECASE,
)


def _find_zip_member(zf: zipfile.ZipFile, target_name: str) -> Optional[str]:
    names = zf.namelist()
    for n in names:
        if n == target_name:
            return n
    for n in names:
        if Path(n).name == target_name and not n.endswith("/"):
            return n
    return None


def _read_json_from_zip(zf: zipfile.ZipFile, target_name: str) -> Tuple[Optional[Any], Optional[str]]:
    member = _find_zip_member(zf, target_name)
    if not member:
        return None, f"{target_name}: absent from ZIP"
    try:
        raw = zf.read(member).decode("utf-8", errors="replace")
        return json.loads(raw), None
    except Exception as exc:
        return None, f"{target_name}: failed to parse JSON ({exc})"


def _read_text_from_zip(zf: zipfile.ZipFile, target_name: str) -> Tuple[Optional[str], Optional[str]]:
    member = _find_zip_member(zf, target_name)
    if not member:
        return None, f"{target_name}: absent from ZIP"
    try:
        return zf.read(member).decode("utf-8", errors="replace"), None
    except Exception as exc:
        return None, f"{target_name}: failed to read ({exc})"


def _truncate_value(val: Any, max_str: int = 120, max_list: int = 6, depth: int = 0) -> Any:
    if isinstance(val, str):
        s = val.replace("\r", "\\r").replace("\n", "\\n")
        if len(s) > max_str:
            return s[:max_str] + f"... <len={len(val)}>"
        return s
    if isinstance(val, (int, float, bool)) or val is None:
        return val
    if isinstance(val, list):
        if depth >= 3:
            return f"<list len={len(val)}>"
        items = [_truncate_value(x, max_str, max_list, depth + 1) for x in val[:max_list]]
        if len(val) > max_list:
            items.append(f"... <+{len(val) - max_list} more>")
        return items
    if isinstance(val, dict):
        if depth >= 3:
            return f"<dict keys={list(val.keys())}>"
        return {k: _truncate_value(v, max_str, max_list, depth + 1) for k, v in val.items()}
    return repr(val)[:max_str]


def _extract_text_fragments(obj: Any) -> List[str]:
    out: List[str] = []
    if isinstance(obj, str):
        if obj.strip():
            out.append(obj)
    elif isinstance(obj, list):
        for item in obj:
            out.extend(_extract_text_fragments(item))
    elif isinstance(obj, dict):
        for v in obj.values():
            out.extend(_extract_text_fragments(v))
    return out


def _extract_pages_and_blocks(data: Any) -> Tuple[str, List[Tuple[Any, List[Dict[str, Any]]]]]:
    """
    Inspect JSON structure without assuming field names.
    Returns (layout_description, [(page_label, [block_dicts...]), ...]).
    """
    if isinstance(data, dict):
        # Look for common page-list containers or any list of page dicts containing block lists
        for key in ("pages", "pdf_info", "document", "content", "blocks", "items"):
            val = data.get(key)
            if isinstance(val, list) and val:
                first = val[0]
                if isinstance(first, dict):
                    # Check if elements are pages (holding block lists) or direct blocks
                    block_list_keys = [
                        bk for bk, bv in first.items()
                        if isinstance(bv, list) and (not bv or isinstance(bv[0], dict))
                        and any(h in bk.lower() for h in ("block", "item", "element", "content"))
                    ]
                    if block_list_keys:
                        pages_out = []
                        for idx, page_obj in enumerate(val):
                            if not isinstance(page_obj, dict):
                                continue
                            p_blocks: List[Dict[str, Any]] = []
                            for bk in block_list_keys:
                                bv = page_obj.get(bk)
                                if isinstance(bv, list):
                                    p_blocks.extend([b for b in bv if isinstance(b, dict)])
                            p_label = page_obj.get("page_idx", page_obj.get("page_num", page_obj.get("page", idx)))
                            pages_out.append((p_label, p_blocks))
                        return f"dict['{key}'] -> page[{', '.join(block_list_keys)}]", pages_out
                    # Direct list of blocks
                    if "type" in first or "bbox" in first or "content" in first or "text" in first:
                        by_page: Dict[Any, List[Dict[str, Any]]] = defaultdict(list)
                        for b in val:
                            if isinstance(b, dict):
                                p_label = b.get("page_idx", b.get("page_num", b.get("page", 0)))
                                by_page[p_label].append(b)
                        return f"dict['{key}'] (flat block list)", list(by_page.items())
    elif isinstance(data, list) and data and isinstance(data[0], dict):
        first = data[0]
        block_list_keys = [
            bk for bk, bv in first.items()
            if isinstance(bv, list) and (not bv or isinstance(bv[0], dict))
            and any(h in bk.lower() for h in ("block", "item", "element", "content"))
        ]
        if block_list_keys:
            pages_out = []
            for idx, page_obj in enumerate(data):
                if not isinstance(page_obj, dict):
                    continue
                p_blocks = []
                for bk in block_list_keys:
                    bv = page_obj.get(bk)
                    if isinstance(bv, list):
                        p_blocks.extend([b for b in bv if isinstance(b, dict)])
                p_label = page_obj.get("page_idx", page_obj.get("page_num", page_obj.get("page", idx)))
                pages_out.append((p_label, p_blocks))
            return f"list -> page[{', '.join(block_list_keys)}]", pages_out
        by_page = defaultdict(list)
        for b in data:
            if isinstance(b, dict):
                p_label = b.get("page_idx", b.get("page_num", b.get("page", 0)))
                by_page[p_label].append(b)
        return "list (flat block list)", list(by_page.items())

    return "unknown/absent block layout", []


def _print_mineru_extensions(sc_data: Any, mid_data: Any) -> None:
    print("=== 1. extensions.mineru (tier & parse_mode) ===")
    found = False
    for label, obj in (("structured_content.json", sc_data), ("middle_json.json", mid_data)):
        if not isinstance(obj, dict):
            continue
        ext = obj.get("extensions")
        if ext is None:
            print(f"  {label}: extensions is absent")
            continue
        if not isinstance(ext, dict):
            print(f"  {label}: extensions is not a dict ({type(ext).__name__})")
            continue
        mineru_ext = ext.get("mineru")
        if mineru_ext is None:
            print(f"  {label}: extensions.mineru is absent (extensions keys: {list(ext.keys())})")
            continue
        found = True
        if isinstance(mineru_ext, dict):
            tier = mineru_ext["tier"] if "tier" in mineru_ext else "<absent>"
            parse_mode = mineru_ext["parse_mode"] if "parse_mode" in mineru_ext else "<absent>"
            print(f"  {label}:")
            print(f"    tier       : {tier}")
            print(f"    parse_mode : {parse_mode}")
            other_keys = [k for k in mineru_ext.keys() if k not in ("tier", "parse_mode")]
            if other_keys:
                print(f"    other keys : {other_keys}")
        else:
            print(f"  {label}: extensions.mineru = {mineru_ext!r}")
    if not found and sc_data is None and mid_data is None:
        print("  Neither structured_content.json nor middle_json.json could be read.")


def _print_blocks_summary(label: str, data: Any) -> Optional[Tuple[Any, List[Dict[str, Any]]]]:
    if data is None:
        print(f"  {label}: absent")
        return None
    layout, pages = _extract_pages_and_blocks(data)
    if not pages:
        top_keys = list(data.keys()) if isinstance(data, dict) else f"list(len={len(data)})" if isinstance(data, list) else type(data).__name__
        print(f"  {label}: no blocks found (top-level structure: {top_keys})")
        return None

    type_counts: Counter = Counter()
    first_q_page: Optional[Tuple[Any, List[Dict[str, Any]]]] = None
    for p_label, blocks in pages:
        for b in blocks:
            btype = b["type"] if "type" in b else "<no 'type' field>"
            type_counts[str(btype)] += 1
        if first_q_page is None:
            page_text = "\n".join(_extract_text_fragments(blocks))
            if QUESTION_HINT_RE.search(page_text):
                first_q_page = (p_label, blocks)

    print(f"  {label} ({layout}, pages={len(pages)}, total_blocks={sum(type_counts.values())}):")
    for btype, cnt in type_counts.most_common():
        print(f"    {btype}: {cnt}")
    return first_q_page


def _print_first_question_page_blocks(sources: List[Tuple[str, Optional[Tuple[Any, List[Dict[str, Any]]]]]]) -> None:
    print("\n=== 3. Blocks on First Page With a Question ===")
    any_printed = False
    for label, first_q in sources:
        if not first_q:
            print(f"  {label}: no page with a detectable question found (or blocks absent).")
            continue
        any_printed = True
        p_label, blocks = first_q
        print(f"  Source: {label} | Page: {p_label} | Block count: {len(blocks)}")
        for idx, b in enumerate(blocks):
            print(f"    --- Block {idx} (keys={list(b.keys())}) ---")
            for k, v in b.items():
                print(f"      {k}: {json.dumps(_truncate_value(v), ensure_ascii=False)}")
    if not any_printed:
        print("  No question-bearing page blocks available to inspect.")


def _run_normalizer_report(md_text: Optional[str], md_err: Optional[str]) -> None:
    print("\n=== 4. Normalizer Report on markdown.md ===")
    if md_text is None:
        print(f"  {md_err or 'markdown.md is absent.'}")
        return

    questions = normalizer.normalize_mineru_markdown_to_serverworld(md_text)
    print(f"  Total extracted questions: {len(questions)}")

    by_section: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for q in questions:
        sec = (q.get("section") or "").strip() or "<No Section>"
        by_section[sec].append(q)

    print("\n  Per-section numbering check:")
    for sec, sec_qs in by_section.items():
        nums: List[int] = []
        non_int: List[Any] = []
        for q in sec_qs:
            n = q.get("num")
            if isinstance(n, int):
                nums.append(n)
            elif isinstance(n, str) and n.isdigit():
                nums.append(int(n))
            else:
                non_int.append(n)

        counts = Counter(nums)
        duplicates = sorted([(n, c) for n, c in counts.items() if c > 1])
        missing: List[int] = []
        range_label = "n/a"
        if nums:
            lo = 1 if min(nums) <= 3 else min(nums)
            hi = max(nums)
            range_label = f"{lo}..{hi}"
            num_set = set(nums)
            missing = [x for x in range(lo, hi + 1) if x not in num_set]

        print(f"    Section: {sec!r} (questions={len(sec_qs)}, range={range_label})")
        print(f"      Missing numbers   : {missing if missing else 'None'}")
        print(f"      Duplicate numbers : {duplicates if duplicates else 'None'}")
        if non_int:
            print(f"      Non-integer nums  : {non_int}")

    not_four = [
        (
            (q.get("section") or "").strip() or "<No Section>",
            q.get("num"),
            len(q.get("opts") or []),
            q.get("questionType"),
        )
        for q in questions
        if len(q.get("opts") or []) != 4
    ]
    print(f"\n  Questions without 4 options (count={len(not_four)}):")
    if not not_four:
        print("    None")
    else:
        for sec, num, opt_cnt, qtype in not_four:
            print(f"    Section={sec!r} | Q{num} | opts={opt_cnt} | type={qtype}")


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python inspect_output.py <path-to-mineru-output.zip>", file=sys.stderr)
        return 2

    zip_path = Path(sys.argv[1])
    if not zip_path.is_file():
        print(f"Error: ZIP file not found: {zip_path}", file=sys.stderr)
        return 1

    with zipfile.ZipFile(zip_path, "r") as zf:
        print(f"ZIP: {zip_path} | Entries: {len(zf.namelist())}")
        sc_data, sc_err = _read_json_from_zip(zf, "structured_content.json")
        mid_data, mid_err = _read_json_from_zip(zf, "middle_json.json")
        md_text, md_err = _read_text_from_zip(zf, "markdown.md")

        if sc_err:
            print(f"Notice: {sc_err}")
        if mid_err:
            print(f"Notice: {mid_err}")
        if md_err:
            print(f"Notice: {md_err}")
        print()

        _print_mineru_extensions(sc_data, mid_data)

        print("\n=== 2. Block Types and Counts ===")
        sc_first_q = _print_blocks_summary("structured_content.json", sc_data)
        mid_first_q = _print_blocks_summary("middle_json.json", mid_data)

        _print_first_question_page_blocks([
            ("structured_content.json", sc_first_q),
            ("middle_json.json", mid_first_q),
        ])

        _run_normalizer_report(md_text, md_err)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
