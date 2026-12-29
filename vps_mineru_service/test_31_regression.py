import base64
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parent
ROOT_DIR = SERVICE_DIR.parent
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import app as mineru_app  # noqa: E402


def _build_pdf_from_page_texts(pages_lines: list[list[tuple[float, float, str]]]) -> bytes:
    """Build a minimal valid multi-page PDF with selectable text at exact (x, y_from_bottom) coords."""
    objs: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id = 0  # placeholder
    page_ids: list[int] = []

    for items in pages_lines:
        stream_parts = [b"BT /F1 11 Tf "]
        for x, y, txt in items:
            safe = txt.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream_parts.append(f"1 0 0 1 {x:.1f} {y:.1f} Tm ({safe}) Tj ".encode("latin-1", errors="replace"))
        stream_parts.append(b"ET")
        stream_bytes = b"".join(stream_parts)
        c_id = add_obj(f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream")
        p_id = add_obj(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {c_id} 0 R >>".encode("ascii")
        )
        page_ids.append(p_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    pages_obj = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    objs.insert(pages_id, pages_obj)
    # Fix parent refs since pages_id was inserted at index 0 (obj #1), shifting font/page IDs by +1
    fixed_objs: list[bytes] = [pages_obj]
    for idx, b in enumerate(objs[1:], start=2):
        fixed_objs.append(b)
    # Rebuild cleanly with pages_id = 1
    objs = [b""]
    pages_id = 1
    font_id = 2
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids = []
    for items in pages_lines:
        stream_parts = [b"BT /F1 11 Tf "]
        for x, y, txt in items:
            safe = txt.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream_parts.append(f"1 0 0 1 {x:.1f} {y:.1f} Tm ({safe}) Tj ".encode("latin-1", errors="replace"))
        stream_parts.append(b"ET")
        stream_bytes = b"".join(stream_parts)
        c_id = len(objs) + 1
        objs.append(f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii") + stream_bytes + b"\nendstream")
        p_id = len(objs) + 1
        objs.append(
            f"<< /Type /Page /Parent {pages_id} 0 R /MediaBox [0 0 595 842] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> /Contents {c_id} 0 R >>".encode("ascii")
        )
        page_ids.append(p_id)
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objs[0] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    cat_id = len(objs) + 1
    objs.append(f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii"))

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out.extend(f"{i} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {len(objs) + 1} /Root {cat_id} 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def _build_31_style_pdf(path: Path) -> None:
    p1 = [
        (72, 780, "PHYSICS"),
        (72, 750, "1. In the relation P = a/b, find dimensional formula"),
        (90, 725, "1) M0L2T0   2) M1L2T1   3) ML0T-1   4) M0L2T-1"),
        (72, 685, "2. What is the area of the parallelogram?"),
        (90, 660, "1) 2 units   2) 4 units   3) 5 units   4) 10 units"),
    ]
    p2: list[tuple[float, float, str]] = [(72, 780, "CHEMISTRY")]
    y = 755
    for n in range(3, 10):
        p2.append((72, y, f"{n}. Chemistry question {n} text here"))
        y -= 20
        p2.append((90, y, "1) A   2) B   3) C   4) D"))
        y -= 26
    p2.append((72, y, "MATHEMATICS"))
    y -= 22
    p2.append((72, y, "PART - A"))
    y -= 22
    p2.append((72, y, "10 In a class of 140 students, find count"))
    y -= 20
    p2.append((90, y, "1) 42   2) 102   3) 38   4) 1"))
    y -= 26
    p2.append((72, y, "11 Let f(x) = x + 1, find f(2)"))
    y -= 20
    p2.append((90, y, "1) 1   2) 2   3) 3   4) 4"))
    y -= 26
    for n in range(12, 16):
        p2.append((72, y, f"{n}. Math question {n} after bare anchors"))
        y -= 20
        p2.append((90, y, "1) 1   2) 2   3) 3   4) 4"))
        y -= 26
    path.write_bytes(_build_pdf_from_page_texts([p1, p2]))


def test_31_style_pua_and_bare_anchor_recovery(tmp_path):
    pdf_path = tmp_path / "sim_31.pdf"
    _build_31_style_pdf(pdf_path)

    client = TestClient(mineru_app.app)
    b64 = base64.b64encode(pdf_path.read_bytes()).decode("ascii")
    res = client.post("/parse-geometry", json={"pdf_base64": b64, "parser": "mineru", "use_gemini": False})
    assert res.status_code == 200
    body = res.json()
    assert body["requestedEngine"] == "mineru"
    assert body["actualEngine"] == "geometry"
    assert body["fallbackReason"] == "none"
    assert body["extractionVersion"] == "2.1.0-hybrid-page-aware"

    qs = body["questions"]
    nums = [q["num"] for q in qs]
    # Must recover bare 10, 11 AND subsequent 12..15 without absorbing 12..15 into earlier stems!
    assert nums == list(range(1, 16)), f"Expected 1..15, got {nums}"

    q1 = qs[0]
    assert q1["q"] and "dimensional formula" in q1["q"]
    assert q1["column"] == "single"
    assert len(q1["optionImageSlots"]) == 4

    for q in qs:
        for nxt in range(q["num"] + 1, q["num"] + 4):
            assert f"{nxt}." not in q["q"], f"Q{q['num']} absorbed Q{nxt}"


def test_extract_diagnostics_for_two_column_and_scanned_pdfs():
    client = TestClient(mineru_app.app)
    two_col = ROOT_DIR / "uploads" / "1794241801_MCQS_Workbook.pdf"
    if two_col.is_file():
        b64 = base64.b64encode(two_col.read_bytes()).decode("ascii")
        r = client.post("/extract", json={"pdf_base64": b64, "parser": "mineru"})
        assert r.status_code == 200
        d = r.json()
        assert d["requestedEngine"] == "mineru"
        assert d["actualEngine"] == "general"
        assert "two_column" in d["fallbackReason"]
        assert d["extractionVersion"] == "2.1.0-hybrid-page-aware"
        assert any(q.get("column") in ("left", "right") for q in d["questions"])

    scanned = ROOT_DIR / "uploads" / "1793883745_PDFGallery_20261105_182651.pdf"
    if scanned.is_file():
        b64 = base64.b64encode(scanned.read_bytes()).decode("ascii")
        r2 = client.post("/extract", json={"pdf_base64": b64, "parser": "mineru"})
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["actualEngine"] == "general"
        assert d2["fallbackReason"] == "scanned_page_detected"
        assert all(q["review_status"] == "needs_review" for q in d2["questions"])


def test_optional_real_31_pdf():
    p = os.environ.get("PDF_31_PATH", "").strip()
    if not p or not Path(p).is_file():
        return
    client = TestClient(mineru_app.app)
    b64 = base64.b64encode(Path(p).read_bytes()).decode("ascii")
    res = client.post("/parse-geometry", json={"pdf_base64": b64, "parser": "mineru", "use_gemini": False})
    assert res.status_code == 200
    body = res.json()
    assert len(body["questions"]) >= 70
