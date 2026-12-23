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
                "q1_stem": {"has_diagram": False, "text": r"1. Let $\alpha + \beta = 5$."},
                "q1_opt0": {"has_diagram": False, "text": r"$\frac{1}{2}$"},
                "q1_opt1": {"has_diagram": False, "text": "1"},
                "q1_opt2": {"has_diagram": False, "text": "2"},
                "q1_opt3": {"has_diagram": False, "text": "3"},
                "q60_opt0": {"has_diagram": True, "text": ""},
                "q60_opt1": {"has_diagram": True, "text": ""},
                "q60_opt2": {"has_diagram": True, "text": ""},
                "q60_opt3": {"has_diagram": True, "text": ""},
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
    assert "image" not in q_pua and "rawStemText" not in q_pua
    assert q_pua["opts"] == [r"$\frac{1}{2}$", "1", "2", "3"]
    assert "optionImages" not in q_pua
    assert q_pua["uncertainty"]["level"] == "OK"

    # Diagram question is untouched
    assert q_diag["stem_image"] == "data:image/png;base64,DIAG28"
    assert q_diag["uncertainty"]["level"] == "CRITICAL"

    # Chemical structures stay as optionImages
    assert len(q_chem["optionImages"]) == 4
    assert q_chem["opts"] == ["Option 1", "Option 2", "Option 3", "Option 4"]
