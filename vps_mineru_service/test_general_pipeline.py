#!/usr/bin/env python3
"""Tests for PDF intake, classification, job tracking, and general multi-format extraction."""

from __future__ import annotations

import base64
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
import app as mineru_app
import pdf_intake

UPLOADS = Path(__file__).resolve().parent.parent / "uploads"
client = TestClient(mineru_app.app)


def _b64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def test_pdf_intake_rejects_invalid_empty_and_corrupt_files():
    # Empty
    r_empty = client.post("/extract", json={"pdf_base64": ""})
    assert r_empty.status_code == 400
    assert r_empty.json()["error_code"] == "EMPTY_FILE"

    # Bad header
    r_bad = client.post("/extract", json={"pdf_base64": base64.b64encode(b"not a pdf").decode("ascii")})
    assert r_bad.status_code == 400
    assert r_bad.json()["error_code"] == "INVALID_PDF_HEADER"

    # Corrupt PDF
    r_corrupt = client.post("/extract", json={"pdf_base64": base64.b64encode(b"%PDF-1.4\ncorrupt_body").decode("ascii")})
    assert r_corrupt.status_code == 422
    assert r_corrupt.json()["error_code"] == "CORRUPT_PDF"


def test_extract_varied_pdf_categories_and_job_tracking():
    cases = [
        ("1793957842_Questions_30.pdf", ("geometry", "general"), 30, "SELECTABLE_TEXT"),
        ("1794038883_police_exam_15_questions_with_answers.pdf", ("geometry", "general"), 15, "SELECTABLE_TEXT"),
        ("1794074224_COMPUTER_QUESTION_PAPER.pdf", ("general",), 20, "SELECTABLE_TEXT"),
        ("1794241801_MCQS_Workbook.pdf", ("general",), 50, "MIXED"),
        ("1797098097_SR_MPC_MAINS_13.12.2026-combined.pdf", ("geometry",), 75, "SELECTABLE_TEXT"),
        ("1793883745_PDFGallery_20261105_182651.pdf", ("general",), 3, "SCANNED"),
    ]
    for fname, expected_parsers, min_qs, expected_cls in cases:
        pdf_path = UPLOADS / fname
        if not pdf_path.is_file():
            pytest.skip(f"Missing fixture {fname}")
        resp = client.post("/extract", json={"pdf_base64": _b64(pdf_path)})
        assert resp.status_code == 200, (fname, resp.text)
        data = resp.json()
        assert data["success"] is True
        assert data["schema_version"] == "2.0"
        assert data["job_id"].startswith("job_")
        assert len(data["pdf_sha256"]) == 64
        assert data["parser"] in expected_parsers, (fname, data["parser"])
        assert data["intake"]["classifications"][expected_cls] >= 1, (fname, data["intake"]["classifications"])
        assert len(data["questions"]) >= min_qs, (fname, len(data["questions"]))

        for q in data["questions"]:
            assert q["review_status"] == "needs_review"
            assert "overall" in q["confidence"] and "fields" in q["confidence"]
            assert q["sourcePages"]

        # Job lookup endpoint
        jresp = client.get(f"/jobs/{data['job_id']}")
        assert jresp.status_code == 200
        assert jresp.json()["job"]["status"] == "COMPLETED"
        assert jresp.json()["job"]["question_count"] == len(data["questions"])


def test_scanned_pdf_never_drops_content_and_flags_critical():
    scanned = UPLOADS / "1793883745_PDFGallery_20261105_182651.pdf"
    if not scanned.is_file():
        pytest.skip("Missing scanned fixture")
    resp = client.post("/extract", json={"pdf_base64": _b64(scanned)})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["questions"]) == 3
    for q in data["questions"]:
        assert q["image"].startswith("data:image/png;base64,")
        assert q["uncertainty"]["level"] == "CRITICAL"
        assert any(s["code"] == "SCANNED_PAGE_FALLBACK" for s in q["uncertainty"]["signals"])
