import base64
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

SERVICE_DIR = Path(__file__).resolve().parent
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

import app as mineru_app  # noqa: E402

DUMMY_PDF_B64 = base64.b64encode(b"%PDF-1.4\n%%EOF\n").decode("ascii")


def _headers():
    return {"Authorization": f"Bearer {mineru_app.CLOUD_SECRET}"} if mineru_app.CLOUD_SECRET else {}


def _fake_run_mineru_factory(calls, stop_fails=False, server_running=True):
    def _fake_run(args, timeout=60):
        calls.append((list(args), timeout))
        cmd = args[1] if len(args) > 1 else ""
        if cmd == "server" and len(args) > 2 and args[2] == "status":
            if server_running:
                return subprocess.CompletedProcess(args, 0, stdout="MinerU Server running", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="Server is not running.", stderr="")
        if cmd == "server" and len(args) > 2 and args[2] == "stop":
            if stop_fails:
                raise RuntimeError("stop failed")
            return subprocess.CompletedProcess(args, 0, stdout="stopped", stderr="")
        if cmd == "parse":
            out_idx = args.index("--output") + 1
            Path(args[out_idx]).write_text("1. Sample question?\n1) A\n2) B\n3) C\n4) D\n", encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    return _fake_run


def test_busy_lock_returns_503_after_wait(monkeypatch):
    monkeypatch.setattr(mineru_app, "MINERU_LOCK_TIMEOUT_SEC", 0.05)
    calls = []
    monkeypatch.setattr(mineru_app, "_run_mineru", _fake_run_mineru_factory(calls))

    assert mineru_app._mineru_lock.acquire(timeout=1.0)
    try:
        client = TestClient(mineru_app.app)
        resp = client.post("/structure", json={"pdf_base64": DUMMY_PDF_B64}, headers=_headers())
        assert resp.status_code == 503
        assert "busy" in resp.json()["error"].lower()
        assert "Retry-After" in resp.headers
        assert calls == []
    finally:
        mineru_app._mineru_lock.release()


def test_low_mem_available_returns_503_without_calling_mineru(monkeypatch):
    calls = []
    monkeypatch.setattr(mineru_app, "_run_mineru", _fake_run_mineru_factory(calls, server_running=False))
    monkeypatch.setattr(mineru_app, "_read_mem_available_bytes", lambda: 2 * 1024 * 1024 * 1024)

    client = TestClient(mineru_app.app)
    resp = client.post("/structure", json={"pdf_base64": DUMMY_PDF_B64}, headers=_headers())
    assert resp.status_code == 503
    assert "busy" in resp.json()["error"].lower()
    assert "Retry-After" in resp.headers
    assert not any(len(a) >= 2 and a[1] == "parse" for a, _ in calls)
    assert not any(len(a) >= 3 and a[1:3] == ["server", "stop"] for a, _ in calls)


def test_normal_job_calls_stop_once(monkeypatch):
    calls = []
    monkeypatch.setattr(mineru_app, "_run_mineru", _fake_run_mineru_factory(calls))
    monkeypatch.setattr(mineru_app, "_read_mem_available_bytes", lambda: 6 * 1024 * 1024 * 1024)
    monkeypatch.setattr(
        mineru_app.normalizer,
        "normalize_mineru_markdown_to_serverworld",
        lambda md, resolved_images=None, unresolved_images=None: [{"num": 1, "q": "Sample?", "opts": ["A", "B", "C", "D"], "ans": 0}],
    )

    client = TestClient(mineru_app.app)
    resp = client.post("/structure", json={"pdf_base64": DUMMY_PDF_B64}, headers=_headers())
    assert resp.status_code == 200
    assert resp.json()["success"] is True

    stop_calls = [(args, to) for args, to in calls if len(args) >= 3 and args[1:3] == ["server", "stop"]]
    assert len(stop_calls) == 1
    assert stop_calls[0][1] == mineru_app.MINERU_STOP_TIMEOUT_SEC


def test_failed_stop_does_not_change_response(monkeypatch):
    calls = []
    monkeypatch.setattr(mineru_app, "_run_mineru", _fake_run_mineru_factory(calls, stop_fails=True))
    monkeypatch.setattr(mineru_app, "_read_mem_available_bytes", lambda: 6 * 1024 * 1024 * 1024)
    monkeypatch.setattr(
        mineru_app.normalizer,
        "normalize_mineru_markdown_to_serverworld",
        lambda md, resolved_images=None, unresolved_images=None: [{"num": 1, "q": "Sample?", "opts": ["A", "B", "C", "D"], "ans": 0}],
    )

    client = TestClient(mineru_app.app)
    resp = client.post("/structure", json={"pdf_base64": DUMMY_PDF_B64}, headers=_headers())
    assert resp.status_code == 200
    assert resp.json()["success"] is True
    stop_calls = [args for args, _ in calls if len(args) >= 3 and args[1:3] == ["server", "stop"]]
    assert len(stop_calls) == 1


def test_stop_task_cannot_run_while_job_holds_lock(monkeypatch):
    calls = []
    monkeypatch.setattr(mineru_app, "_run_mineru", _fake_run_mineru_factory(calls))
    assert mineru_app._mineru_lock.acquire(timeout=1.0)
    try:
        mineru_app._stop_mineru_if_idle()
        assert calls == []
    finally:
        mineru_app._mineru_lock.release()


def test_job_waiting_for_lock_starts_only_after_running_stop_finishes(monkeypatch):
    import threading

    events = []
    stop_started = threading.Event()
    allow_stop_finish = threading.Event()

    def _run(args, timeout=60):
        cmd = args[1] if len(args) > 1 else ""
        if cmd == "server" and len(args) > 2 and args[2] == "stop":
            events.append("stop_start")
            stop_started.set()
            allow_stop_finish.wait(timeout=2.0)
            events.append("stop_end")
            return subprocess.CompletedProcess(args, 0, stdout="stopped", stderr="")
        if cmd == "server" and len(args) > 2 and args[2] == "status":
            events.append("job_status")
            return subprocess.CompletedProcess(args, 0, stdout="MinerU Server running", stderr="")
        if cmd == "parse":
            events.append("job_parse")
            out_idx = args.index("--output") + 1
            Path(args[out_idx]).write_text("1. Q?\n1) A\n2) B\n3) C\n4) D\n", encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(mineru_app, "_run_mineru", _run)
    monkeypatch.setattr(mineru_app, "_read_mem_available_bytes", lambda: 6 * 1024 * 1024 * 1024)
    monkeypatch.setattr(
        mineru_app.normalizer,
        "normalize_mineru_markdown_to_serverworld",
        lambda md, resolved_images=None, unresolved_images=None: [{"num": 1, "q": "Q?", "opts": ["A", "B", "C", "D"], "ans": 0}],
    )

    t_stop = threading.Thread(target=mineru_app._stop_mineru_if_idle)
    t_stop.start()
    assert stop_started.wait(timeout=2.0)

    job_result = {}

    def _run_job():
        client = TestClient(mineru_app.app)
        job_result["resp"] = client.post("/structure", json={"pdf_base64": DUMMY_PDF_B64}, headers=_headers())

    t_job = threading.Thread(target=_run_job)
    t_job.start()

    # Wait briefly to verify job does not start while stop holds the lock
    import time
    time.sleep(0.1)
    assert "job_status" not in events
    assert "job_parse" not in events

    allow_stop_finish.set()
    t_stop.join(timeout=2.0)
    t_job.join(timeout=5.0)

    assert job_result["resp"].status_code == 200
    assert events.index("stop_end") < events.index("job_status") < events.index("job_parse")


def test_low_memory_with_server_running_stops_and_recovers(monkeypatch):
    calls = []
    mem_reads = [2 * 1024 * 1024 * 1024, 5 * 1024 * 1024 * 1024]

    def _mem():
        return mem_reads.pop(0) if mem_reads else 5 * 1024 * 1024 * 1024

    monkeypatch.setattr(mineru_app, "_run_mineru", _fake_run_mineru_factory(calls, server_running=True))
    monkeypatch.setattr(mineru_app, "_read_mem_available_bytes", _mem)
    monkeypatch.setattr(
        mineru_app.normalizer,
        "normalize_mineru_markdown_to_serverworld",
        lambda md, resolved_images=None, unresolved_images=None: [{"num": 1, "q": "Q?", "opts": ["A", "B", "C", "D"], "ans": 0}],
    )

    client = TestClient(mineru_app.app)
    resp = client.post("/structure", json={"pdf_base64": DUMMY_PDF_B64}, headers=_headers())
    assert resp.status_code == 200
    assert resp.json()["success"] is True

    # 1 stop from memory guard + 1 stop from idle background task after job finishes
    stop_calls = [args for args, _ in calls if len(args) >= 3 and args[1:3] == ["server", "stop"]]
    assert len(stop_calls) == 2
    assert any(len(a) >= 2 and a[1] == "parse" for a, _ in calls)


def test_gemini_transcribe_crops_converts_pua_and_preserves_diagrams(monkeypatch):
    calls = []

    def _fake_vision(prompt, uris, api_key, model, timeout=45.0):
        calls.append(len(uris))
        return {
            "results": {
                "i0_q1_stem": {"has_diagram": False, "text": r"1. Let $\alpha + \beta = 5$."},
                "i0_q1_opt0": {"has_diagram": False, "text": r"$\frac{1}{2}$"},
                "i0_q1_opt1": {"has_diagram": False, "text": "1"},
                "i0_q1_opt2": {"has_diagram": False, "text": "2"},
                "i0_q1_opt3": {"has_diagram": False, "text": "3"},
                "i2_q60_opt0": {"has_diagram": True, "text": ""},
                "i2_q60_opt1": {"has_diagram": True, "text": ""},
                "i2_q60_opt2": {"has_diagram": True, "text": ""},
                "i2_q60_opt3": {"has_diagram": True, "text": ""},
            }
        }

    monkeypatch.setattr(mineru_app, "_gemini_call_vision", _fake_vision)

    q_pua = {
        "num": 1, "q": "", "rawStemText": "1. Let \uf061 + \uf062 = 5",
        "stem_image": "data:image/png;base64,STEM1", "image": "data:image/png;base64,STEM1",
        "visualFallbackStem": "data:image/png;base64,STEM1",
        "opts": ["Option 1", "Option 2", "Option 3", "Option 4"],
        "optionImages": ["data:image/png;base64,O1", "data:image/png;base64,O2", "data:image/png;base64,O3", "data:image/png;base64,O4"],
        "flags": {"info": [], "review": []},
        "content_blocks": [{"type": "IMAGE", "value": "data:image/png;base64,STEM1"}],
        "mathStatus": "katex",
        "uncertainty": {"level": "CRITICAL", "needsVisualFallback": True, "signals": [{"code": "unmapped_pua_glyph", "severity": "CRITICAL"}]},
    }
    q_diag = {
        "num": 28, "q": "", "rawStemText": "28. See figure below",
        "stem_image": "data:image/png;base64,DIAG28", "image": "data:image/png;base64,DIAG28",
        "opts": ["1", "2", "3", "4"],
        "flags": {"info": [], "review": ["figure_boundary_review"]},
        "content_blocks": [{"type": "IMAGE", "value": "data:image/png;base64,DIAG28"}],
        "mathStatus": "plain",
        "uncertainty": {"level": "CRITICAL", "needsVisualFallback": True, "signals": [{"code": "verify_figure", "severity": "CRITICAL"}]},
    }
    q_chem = {
        "num": 60, "q": "60. Base in cytidine is",
        "stem_image": None,
        "opts": ["Option 1", "Option 2", "Option 3", "Option 4"],
        "optionImages": ["data:image/png;base64,CHEM", "data:image/png;base64,C2", "data:image/png;base64,C3", "data:image/png;base64,C4"],
        "flags": {"info": [], "review": []},
        "content_blocks": [{"type": "TEXT", "value": "60. Base in cytidine is"}],
        "mathStatus": "plain",
        "uncertainty": {"level": "OK", "needsVisualFallback": False, "signals": []},
    }

    mineru_app._gemini_transcribe_crops([q_pua, q_diag, q_chem], "fake-key", "gemini-2.5-flash")

    assert q_pua["q"] == r"1. Let $\alpha + \beta = 5$."
    assert q_pua["stem_image"] is None
    assert q_pua["originalStemCrop"] == "data:image/png;base64,STEM1"
    assert q_pua["rawStemText"] == "1. Let \uf061 + \uf062 = 5"
    assert "image" not in q_pua
    assert q_pua["opts"] == [r"$\frac{1}{2}$", "1", "2", "3"]
    assert "optionImages" not in q_pua
    assert q_pua["originalOptionCrops"] == ["data:image/png;base64,O1", "data:image/png;base64,O2", "data:image/png;base64,O3", "data:image/png;base64,O4"]
    assert q_pua["review_status"] == "needs_review"
    assert q_pua["uncertainty"]["level"] == "CRITICAL"
    assert any(s["code"] == "unmapped_pua_glyph" for s in q_pua["uncertainty"]["signals"])
    assert any(s["code"] == "ai_transcribed_stem" for s in q_pua["uncertainty"]["signals"])
    assert any(s["code"] == "ai_transcribed_options" for s in q_pua["uncertainty"]["signals"])

    # Diagram question is untouched
    assert q_diag["stem_image"] == "data:image/png;base64,DIAG28"
    assert q_diag["uncertainty"]["level"] == "CRITICAL"

    # Chemical structures stay as optionImages
    assert len(q_chem["optionImages"]) == 4
    assert q_chem["opts"] == ["Option 1", "Option 2", "Option 3", "Option 4"]


def test_parse_gemini_json_valid_and_malformed_latex_escapes():
    # 1. Correctly escaped JSON with valid JSON escapes (\n, \", \\frac, \u03b1)
    valid_raw = (
        '{"results": {"i0_q1_stem": {"has_diagram": false, '
        '"text": "Line 1\\nFind $\\\\frac{\\\\theta}{2} + \\\\beta + \\\\right) + \\\\nu$ for \\"x\\" and \\u03b1"}}}'
    )
    parsed = mineru_app._parse_gemini_json(valid_raw)
    assert parsed is not None
    txt = parsed["results"]["i0_q1_stem"]["text"]
    assert "Line 1\nFind" in txt
    assert r"$\frac{\theta}{2} + \beta + \right) + \nu$" in txt
    assert '"x"' in txt and "α" in txt

    # 2. Mixed valid JSON control escapes (\r\n, \t) AND malformed non-JSON LaTeX (\alpha, \sqrt)
    mixed_raw = (
        '```json\n'
        '{"results": {"i0_q8_stem": {"has_diagram": false, '
        '"text": "Line 1\\r\\nCol1\\tCol2 $\\alpha + \\sqrt{2} + \\\\frac{1}{2}$"}}}\n'
        '```'
    )
    parsed2 = mineru_app._parse_gemini_json(mixed_raw)
    assert parsed2 is not None
    txt2 = parsed2["results"]["i0_q8_stem"]["text"]
    assert "Line 1\r\nCol1\tCol2" in txt2
    assert r"$\alpha + \sqrt{2} + \frac{1}{2}$" in txt2

    # 3. Ambiguous unescaped \frac/\beta/\right/\theta/\nu inside JSON fails safely & flags CRITICAL
    assert mineru_app._has_ambiguous_control_escape("$\x0crac{1}{2}$") is True
    assert mineru_app._has_ambiguous_control_escape("$\x08eta$") is True
    assert mineru_app._has_ambiguous_control_escape("$\x0dight)$") is True
    assert mineru_app._has_ambiguous_control_escape("$\x09heta$") is True
    assert mineru_app._has_ambiguous_control_escape("$$\nu$$") is True
    assert mineru_app._has_ambiguous_control_escape("$$a + \nu = 0$$") is True
    assert mineru_app._has_ambiguous_control_escape("speed \nu is constant") is True
    assert mineru_app._has_ambiguous_control_escape("Frequency \nu_0") is True
    assert mineru_app._has_ambiguous_control_escape("Line 1\nFind $\\frac{1}{2}$") is False
    assert mineru_app._has_ambiguous_control_escape("Line 1\nunder the curve") is False
    assert mineru_app._has_ambiguous_control_escape("Line 1\nequal to 5") is False
    assert mineru_app._has_ambiguous_control_escape("Line 1\r\nCol1\tCol2 $\\frac{1}{2}$") is False
    assert mineru_app._is_clean_katex_text("$$\n\\frac{1}{2}\n$$") is False
    assert mineru_app._is_clean_katex_text("$$\\frac{1}{2}$$") is True

    # 3b. End-to-end ambiguous \nu in display math and outside math retains original crop + CRITICAL
    amb_qs = [
        {
            "num": 11, "q": "", "rawStemText": "11. \uf06e",
            "stem_image": "data:image/png;base64,S11", "image": "data:image/png;base64,S11",
            "opts": ["1", "2", "3", "4"], "flags": {"info": [], "review": []},
            "content_blocks": [{"type": "IMAGE", "value": "data:image/png;base64,S11"}],
            "mathStatus": "katex",
            "uncertainty": {"level": "CRITICAL", "needsVisualFallback": True,
                            "signals": [{"code": "unmapped_pua_glyph", "severity": "CRITICAL"}]},
        },
        {
            "num": 12, "q": "", "rawStemText": "12. \uf06e",
            "stem_image": "data:image/png;base64,S12", "image": "data:image/png;base64,S12",
            "opts": ["1", "2", "3", "4"], "flags": {"info": [], "review": []},
            "content_blocks": [{"type": "IMAGE", "value": "data:image/png;base64,S12"}],
            "mathStatus": "katex",
            "uncertainty": {"level": "CRITICAL", "needsVisualFallback": True,
                            "signals": [{"code": "unmapped_pua_glyph", "severity": "CRITICAL"}]},
        },
    ]
    parsed_amb = mineru_app._parse_gemini_json(
        '{"results": {"i0_q11_stem": {"has_diagram": false, "text": "$$\\nu + 1$$"}, '
        '"i1_q12_stem": {"has_diagram": false, "text": "Frequency \\nu_0"}}}'
    )
    assert parsed_amb is not None
    # Simulate _gemini_transcribe_crops rejecting ambiguous entries while keeping crops
    orig_call = mineru_app._gemini_call_vision
    try:
        mineru_app._gemini_call_vision = lambda *a, **kw: parsed_amb
        mineru_app._gemini_transcribe_crops(amb_qs, "k", "gemini-flash-latest")
    finally:
        mineru_app._gemini_call_vision = orig_call
    for aq, sig_b64 in zip(amb_qs, ("S11", "S12")):
        assert aq["q"] == ""
        assert aq["stem_image"] == f"data:image/png;base64,{sig_b64}"
        assert aq["uncertainty"]["level"] == "CRITICAL"
        assert any(s["code"] == "ambiguous_json_escape" for s in aq["uncertainty"]["signals"])

    # 4. Unrecoverable JSON returns None safely
    assert mineru_app._parse_gemini_json("{not valid json") is None


def test_gemini_batch_split_partial_success_duplicate_nums_and_unsafe_rejection(monkeypatch):
    # 25 stem items (including duplicate num=1) -> 20-batch fails, splits into 5-chunks;
    # first 5-chunk partially succeeds (2 clean, 1 unsafe raw LaTeX, 1 unbalanced $),
    # second 5-chunk fails -> retained as faithful stem_image crops.
    questions = []
    for i in range(25):
        questions.append({
            "num": 1 if i < 2 else i + 1,
            "q": "",
            "rawStemText": f"Q{i} \uf024",
            "stem_image": f"data:image/png;base64,S{i}",
            "image": f"data:image/png;base64,S{i}",
            "visualFallbackStem": f"data:image/png;base64,S{i}",
            "opts": ["1", "2", "3", "4"],
            "flags": {"info": [], "review": []},
            "content_blocks": [{"type": "IMAGE", "value": f"data:image/png;base64,S{i}"}],
            "mathStatus": "katex",
            "uncertainty": {"level": "CRITICAL", "needsVisualFallback": True,
                            "signals": [{"code": "unmapped_pua_glyph", "severity": "CRITICAL"}]},
        })

    seen_batches = []

    def _fake_vision(prompt, uris, api_key, model, timeout=45.0):
        seen_batches.append(len(uris))
        if len(uris) == 20:
            return None  # force 20-batch split into 5-chunks
        if len(uris) == 5 and "i0_q1_stem" in prompt:
            return {
                "results": {
                    "i0_q1_stem": {"has_diagram": False, "text": "1A. Clean $x^2$"},
                    "i1_q1_stem": {"has_diagram": False, "text": "1B. Clean $y^2$"},
                    "i2_q3_stem": {"has_diagram": False, "text": r"3. Raw \frac{1}{2} outside"},
                    "i3_q4_stem": {"has_diagram": False, "text": "4. Unbalanced $x"},
                }
            }
        return None

    monkeypatch.setattr(mineru_app, "_gemini_call_vision", _fake_vision)
    mineru_app._gemini_transcribe_crops(questions, "k", "gemini-flash-latest")

    assert seen_batches[0] == 20
    assert 5 in seen_batches
    # Duplicate num=1 items mapped independently to i0 and i1
    assert questions[0]["q"] == "1A. Clean $x^2$" and questions[0]["stem_image"] is None
    assert questions[0]["originalStemCrop"] == "data:image/png;base64,S0"
    assert questions[1]["q"] == "1B. Clean $y^2$" and questions[1]["stem_image"] is None
    assert questions[0]["uncertainty"]["level"] == "CRITICAL"
    assert any(s["code"] == "ai_transcribed_stem" for s in questions[0]["uncertainty"]["signals"])
    # Unsafe & failed items retain faithful stem_image + CRITICAL
    for idx in (2, 3, 5, 19, 20):
        assert questions[idx]["q"] == ""
        assert questions[idx]["stem_image"] == f"data:image/png;base64,S{idx}"
        assert questions[idx]["uncertainty"]["level"] == "CRITICAL"


def test_normalizer_handles_math_markers_tables_unresolved_images_and_flags():
    import normalizer
    md_path = Path(__file__).parent / "mineru-latest-debug.md"
    md = md_path.read_text(encoding="utf-8")
    qs = normalizer.normalize_mineru_markdown_to_serverworld(md)
    assert len(qs) == 75
    by_num = {q["num"]: q for q in qs}

    # Q23: g(1) must not split option 1 into the stem; all 4 options recovered cleanly
    q23 = by_num[23]
    assert "g(1) = 0" in q23["q"]
    assert len(q23["opts"]) == 4
    assert not any(s["code"] == "UNBALANCED_MATH_DELIMITER" for s in q23["uncertainty"]["signals"])

    # Q42: damaged math / missing option 2 is flagged CRITICAL instead of inventing answers
    q42 = by_num[42]
    assert q42["uncertainty"]["level"] == "CRITICAL"
    assert any(s["code"] == "MISSING_OPTIONS" for s in q42["uncertainty"]["signals"])

    # Q48 & Q50: MinerU omitted options; normalizer flags CRITICAL MISSING_OPTIONS + UNRESOLVED_IMAGE
    for qn in (48, 50):
        assert by_num[qn]["opts"] == []
        codes = {s["code"] for s in by_num[qn]["uncertainty"]["signals"]}
        assert "MISSING_OPTIONS" in codes
        assert "UNRESOLVED_IMAGE" in codes
        assert by_num[qn]["unresolvedImages"][0]["page"] == 6

    # Q51: pipe table extracted into structured TABLE block and flagged BROKEN_TABLE / MISSING_OPTIONS
    q51 = by_num[51]
    assert isinstance(q51["tableBlock"], dict) and q51["tableBlock"]["type"] == "TABLE"
    assert any(b.get("type") == "TABLE" for b in q51["content_blocks"])
    q51_codes = {s["code"] for s in q51["uncertainty"]["signals"]}
    assert "BROKEN_TABLE" in q51_codes
    assert "MISSING_OPTIONS" in q51_codes

    # Q54: garbled OCR flagged SUSPICIOUS_OCR
    assert any(s["code"] == "SUSPICIOUS_OCR" for s in by_num[54]["uncertainty"]["signals"])

    # Q60: 4 unresolved option images preserved with page & optionIndex metadata
    q60 = by_num[60]
    assert len(q60["unresolvedImages"]) == 4
    assert [u["optionIndex"] for u in q60["unresolvedImages"]] == [0, 1, 2, 3]
    assert all(u["role"] == "option" and u["page"] == 7 for u in q60["unresolvedImages"])
    assert all(q["ans"] is not None for q in qs)

    # Full PDF-backed recovery when source PDF is available
    sample_pdf = Path(__file__).resolve().parent.parent / "uploads" / "1797098097_SR_MPC_MAINS_13.12.2026-combined.pdf"
    if sample_pdf.is_file():
        enriched = normalizer.normalize_mineru_markdown_to_serverworld(md, pdf_path=str(sample_pdf))
        assert len(enriched) == 75
        eb = {q["num"]: q for q in enriched}
        for q in enriched:
            codes = {s["code"] for s in q["uncertainty"]["signals"]}
            assert not ({"MISSING_OPTIONS", "INCOMPLETE_OPTIONS", "BROKEN_TABLE", "UNRESOLVED_IMAGE", "UNBALANCED_MATH_DELIMITER", "SUSPICIOUS_OCR"} & codes), f"Q{q['num']}: {codes}"
            assert len(q["opts"]) == 4 and q["ans"] is not None and q["review_status"] == "needs_review"
        for qn in (28, 33, 34, 37, 43, 45, 48, 50):
            assert eb[qn]["image"].startswith("data:image/png;base64,"), qn
        for qn in (24, 34, 60):
            assert sum(1 for x in eb[qn].get("optionImages", []) if x.startswith("data:image/png;base64,")) == 4, qn
        assert eb[51]["tableBlock"]["type"] == "TABLE" and len(eb[51]["tableBlock"]["value"]) == 5
        assert eb[51]["tableBlock"]["value"][1][0].startswith("A) Sucrose")


def test_normalizer_never_creates_option_placeholders():
    import normalizer
    q = normalizer.build_serverworld_question(
        num=60,
        q_text="Which of the following is cytidine?",
        opts=["", "", "", ""],
        ans=1,
        option_images=["img1.png", "img2.png", "img3.png", "img4.png"],
    )
    assert q["questionType"] == "MCQ"
    assert len(q["options_structured"]) == 4
    for slot in q["options_structured"]:
        assert all(not (b.get("type") == "TEXT" and str(b.get("value", "")).startswith("Option ")) for b in slot)


def test_hybrid_enrich_matches_by_page_not_number_alone(monkeypatch, tmp_path):
    import json
    import normalizer
    import geometry_parser as gp

    fake_pdf = tmp_path / "sample.pdf"
    fake_pdf.write_bytes(b"%PDF-1.4\n")
    fake_out = tmp_path / "geom.json"
    fake_out.write_text(json.dumps([
        {
            "number": 1,
            "pages": [1],
            "stem_text": "Unrelated physics question on page 1",
            "options": [{"text": "10 N"}, {"text": "20 N"}, {"text": "30 N"}, {"text": "40 N"}],
        }
    ]), encoding="utf-8")

    monkeypatch.setattr(gp, "parse_pdf", lambda *_a, **_kw: {"out_json": str(fake_out)})
    q_page2 = normalizer.build_serverworld_question(
        num=1,
        q_text="Chemistry question on page 2",
        opts=[],
        ans=None,
        source_pages=[2],
    )
    normalizer.enrich_questions_from_source_pdf([q_page2], str(fake_pdf))
    assert q_page2["opts"] == []

