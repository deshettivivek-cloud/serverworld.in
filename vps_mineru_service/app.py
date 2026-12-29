#!/usr/bin/env python3
"""
Cloud MinerU HTTP Service for ServerWorld VPS.
Runs MinerU in standard ONNX CPU mode behind FastAPI and returns ServerWorld-normalized questions.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

import pdfplumber
from fastapi import BackgroundTasks, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import general_extractor
import geometry_parser
import normalizer
import pdf_intake

logger = logging.getLogger(__name__)

app = FastAPI(title="ServerWorld Cloud MinerU Service", version="1.0.0")

MINERU_BIN = os.environ.get("MINERU_BIN", "mineru")
CLOUD_SECRET = os.environ.get("MINERU_CLOUD_SECRET", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest").strip()
MAX_PDF_BYTES = int(os.environ.get("MAX_PDF_BYTES", str(25 * 1024 * 1024)))
PARSE_TIMEOUT_SEC = int(os.environ.get("MINERU_TIMEOUT_SEC", "120"))
MINERU_LOCK_TIMEOUT_SEC = float(os.environ.get("MINERU_LOCK_TIMEOUT_SEC", "30"))
MINERU_MIN_MEM_AVAILABLE_BYTES = int(3.5 * 1024 * 1024 * 1024)
MINERU_MEM_RECOVERY_WAIT_SEC = 10.0
MINERU_STOP_TIMEOUT_SEC = 60

_mineru_lock = threading.Lock()
_mineru_waiters_lock = threading.Lock()
_mineru_waiters = 0
_jobs_lock = threading.Lock()
_jobs: "OrderedDict[str, Dict[str, Any]]" = OrderedDict()
MAX_STORED_JOBS = 200


def _record_job(job_id: str, **fields: Any) -> Dict[str, Any]:
    with _jobs_lock:
        entry = _jobs.get(job_id, {"job_id": job_id, "created_at": int(time.time() * 1000)})
        entry.update(fields)
        entry["updated_at"] = int(time.time() * 1000)
        _jobs[job_id] = entry
        _jobs.move_to_end(job_id)
        while len(_jobs) > MAX_STORED_JOBS:
            _jobs.popitem(last=False)
        return dict(entry)


def _ensure_question_metadata(questions: List[Dict[str, Any]], default_engine: str) -> None:
    for q in questions:
        if not q.get("extractionMethod"):
            q["extractionMethod"] = default_engine
        if not q.get("confidence"):
            q["confidence"] = general_extractor._compute_confidence(q, q["extractionMethod"])
        if not q.get("review_status"):
            q["review_status"] = "needs_review"

IMAGE_LOCATOR_RE = re.compile(r"!\[([^\]]*)\]\((doc:[^)\s]+)\)")


class StructureRequest(BaseModel):
    pdf_base64: str
    parser: str = "mineru"
    pages: str = "all"
    use_gemini: bool = False
    model: Optional[str] = None


def _verify_auth(authorization: Optional[str]) -> None:
    if not CLOUD_SECRET:
        return
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    token = authorization[len("Bearer "):].strip()
    if not hmac.compare_digest(token, CLOUD_SECRET):
        raise HTTPException(status_code=403, detail="Invalid Bearer token")


def _run_mineru(args: List[str], timeout: int = 60) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    default_home = Path("/opt/serverworld-mineru/mineru_home")
    if (not env.get("HOME") or env.get("HOME") == "/var/www") and default_home.parent.is_dir():
        default_home.mkdir(parents=True, exist_ok=True)
        env["HOME"] = str(default_home)
        env.setdefault("XDG_CACHE_HOME", str(default_home / ".cache"))
        env.setdefault("MINERU_HOME", str(default_home / ".mineru"))
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
    )


_REAL_RUN_MINERU = _run_mineru


def _read_mem_available_bytes(meminfo_path: Path = Path("/proc/meminfo")) -> Optional[int]:
    try:
        text = meminfo_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = re.search(r"^MemAvailable:\s*(\d+)\s*kB\b", text, re.MULTILINE)
    if not m:
        return None
    return int(m.group(1)) * 1024


def _is_mineru_server_running() -> bool:
    try:
        st = _run_mineru([MINERU_BIN, "server", "status"], timeout=15)
    except Exception:
        return False
    out = st.stdout or ""
    return st.returncode == 0 and "not running" not in out.lower() and "MinerU Server" in out


def _stop_mineru_if_idle() -> None:
    with _mineru_waiters_lock:
        if _mineru_waiters > 0:
            return
    if not _mineru_lock.acquire(blocking=False):
        return
    try:
        with _mineru_waiters_lock:
            if _mineru_waiters > 0:
                return
        res = _run_mineru([MINERU_BIN, "server", "stop"], timeout=MINERU_STOP_TIMEOUT_SEC)
        if res.returncode != 0:
            logger.warning("mineru server stop exited with code %s", res.returncode)
    except Exception as exc:
        logger.warning("mineru server stop failed: %s", exc)
    finally:
        _mineru_lock.release()


MINERU_TIER = os.environ.get("MINERU_TIER", "standard").strip() or "standard"


def _ensure_mineru_server() -> Optional[str]:
    st = _run_mineru([MINERU_BIN, "server", "status"], timeout=20)
    already_running = st.returncode == 0 and "MinerU Server" in (st.stdout or "")
    if not already_running:
        start_res = _run_mineru([MINERU_BIN, "server", "start"], timeout=60)
        if start_res.returncode != 0:
            return f"Failed to start MinerU server: {(start_res.stderr or start_res.stdout).strip()}"
    tier_res = _run_mineru([MINERU_BIN, "config", "set", "parse_server.local.managed_tier", MINERU_TIER], timeout=20)
    if tier_res.returncode != 0:
        return f"Failed to configure MinerU tier '{MINERU_TIER}': {(tier_res.stderr or tier_res.stdout).strip()}"
    mode_res = _run_mineru([MINERU_BIN, "config", "set", "parse_server.local.mode", "managed"], timeout=20)
    if mode_res.returncode != 0:
        return f"Failed to enable MinerU local managed mode: {(mode_res.stderr or mode_res.stdout).strip()}"
    # Wait for managed parse-server (port 16580) on the VPS to finish preloading ONNX models
    if Path("/opt/serverworld-mineru").is_dir() and _run_mineru is _REAL_RUN_MINERU:
        deadline = time.time() + 45.0
        while time.time() < deadline:
            try:
                with urllib.request.urlopen("http://127.0.0.1:16580/health", timeout=2) as resp:
                    if resp.status == 200:
                        return None
            except Exception:
                pass
            time.sleep(1.5)
    return None


def _resolve_images(markdown_text: str, image_dir: Path, max_images: int = 80) -> Dict[str, Any]:
    image_dir.mkdir(parents=True, exist_ok=True)
    locators: List[str] = []
    for m in IMAGE_LOCATOR_RE.finditer(markdown_text):
        loc = m.group(2)
        if loc not in locators:
            locators.append(loc)

    resolved: Dict[str, str] = {}
    unresolved: List[Dict[str, str]] = []
    for loc in locators[:max_images]:
        safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "_", loc) + ".png"
        out_file = image_dir / safe_name
        try:
            r = _run_mineru([MINERU_BIN, "read", loc, "--format", "image", "--output", str(out_file)], timeout=30)
            if r.returncode == 0 and out_file.is_file() and out_file.stat().st_size > 0:
                resolved[loc] = str(out_file)
            else:
                unresolved.append({"locator": loc, "error": (r.stderr or r.stdout or f"exit={r.returncode}").strip()[:200]})
        except Exception as exc:
            unresolved.append({"locator": loc, "error": str(exc)})
    return {"resolved": resolved, "unresolved": unresolved, "total": len(locators)}


@app.get("/health")
def health() -> Dict[str, Any]:
    return {"ok": True, "mineru_bin": MINERU_BIN, "secret_configured": bool(CLOUD_SECRET)}


@app.get("/jobs/{job_id}")
def get_job_status(job_id: str, authorization: Optional[str] = Header(default=None)) -> Any:
    _verify_auth(authorization)
    with _jobs_lock:
        job = _jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"success": True, "job": job}


@app.post("/extract")
def extract_pdf_auto(
    req: StructureRequest,
    authorization: Optional[str] = Header(default=None),
) -> Any:
    """Unified PDF intake, classification, geometry/general extraction, and validation."""
    _verify_auth(authorization)
    t0 = time.time()
    job_id = "job_" + uuid.uuid4().hex[:12]

    raw_b64 = (req.pdf_base64 or "").strip()
    if raw_b64.startswith("data:"):
        comma = raw_b64.find(",")
        if comma == -1:
            return JSONResponse(status_code=400, content={"success": False, "job_id": job_id, "error_code": "INVALID_DATA_URI", "error": "Invalid PDF data URI."})
        raw_b64 = raw_b64[comma + 1:]

    try:
        pdf_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception:
        return JSONResponse(status_code=400, content={"success": False, "job_id": job_id, "error_code": "INVALID_BASE64", "error": "Invalid Base64 PDF payload."})

    try:
        intake = pdf_intake.validate_and_classify_pdf(pdf_bytes, max_bytes=MAX_PDF_BYTES)
    except pdf_intake.PdfIntakeError as exc:
        _record_job(job_id, status="FAILED", error_code=exc.code, error=exc.message)
        return JSONResponse(status_code=exc.status_code, content={"success": False, "job_id": job_id, "error_code": exc.code, "error": exc.message})

    _record_job(job_id, status="PROCESSING", pdf_sha256=intake["pdf_sha256"], page_count=intake["page_count"], intake=intake)

    with tempfile.TemporaryDirectory(prefix="sw_vps_extract_") as tmp:
        tmp_dir = Path(tmp)
        pdf_path = tmp_dir / "input.pdf"
        out_dir = tmp_dir / "out"
        pdf_path.write_bytes(pdf_bytes)

        no_scanned = intake["classifications"]["SCANNED"] == 0
        used_parser = "general"
        fallback_reason = "scanned_page_detected" if not no_scanned else "none"
        questions: List[Dict[str, Any]] = []
        page_telemetry: List[Dict[str, Any]] = []

        if no_scanned and req.parser not in ("general",):
            try:
                summary = geometry_parser.parse_pdf(pdf_path, out_dir)
                if summary["question_count"] >= 2 and not (summary["answer_key"] == "present" and summary["answers_parsed"] == 0):
                    raw_questions = json.loads(Path(summary["out_json"]).read_text(encoding="utf-8"))
                    questions = [_geometry_question_to_serverworld(gq, out_dir) for gq in raw_questions]
                    used_parser = "geometry"
                    fallback_reason = "none"
                    page_telemetry = [{**p, "engine": "geometry_parser"} for p in intake["pages"]]
                else:
                    fallback_reason = f"geometry_rejected:q={summary['question_count']},ans={summary['answers_parsed']}"
            except Exception as exc:
                fallback_reason = f"geometry_fallback:{type(exc).__name__}:{str(exc)[:120]}"
                logger.info("Geometry parser fallback to general_extractor for %s: %s", job_id, exc)

        if not questions:
            gen = general_extractor.extract_pdf_general(pdf_path, intake)
            questions = gen["questions"]
            page_telemetry = gen["page_telemetry"]
            used_parser = "general"

        _ensure_question_metadata(questions, used_parser)
        _record_job(
            job_id,
            status="COMPLETED",
            parser_used=used_parser,
            question_count=len(questions),
            page_telemetry=page_telemetry,
        )
        return {
            "success": True,
            "schema_version": "2.0",
            "extractionVersion": "2.1.0-hybrid-page-aware",
            "requestedEngine": req.parser or "auto",
            "actualEngine": used_parser,
            "fallbackReason": fallback_reason,
            "job_id": job_id,
            "pdf_sha256": intake["pdf_sha256"],
            "parser": used_parser,
            "elapsed_ms": int((time.time() - t0) * 1000),
            "intake": intake,
            "page_telemetry": page_telemetry,
            "questions": questions,
        }


@app.post("/structure")
def structure_pdf(
    req: StructureRequest,
    background_tasks: BackgroundTasks,
    authorization: Optional[str] = Header(default=None),
) -> Any:
    global _mineru_waiters
    _verify_auth(authorization)
    t0 = time.time()

    raw_b64 = (req.pdf_base64 or "").strip()
    if raw_b64.startswith("data:"):
        comma = raw_b64.find(",")
        if comma == -1:
            return {"success": False, "error": "Invalid PDF data URI."}
        raw_b64 = raw_b64[comma + 1:]

    try:
        pdf_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception:
        return {"success": False, "error": "Invalid Base64 PDF payload."}

    if len(pdf_bytes) == 0 or len(pdf_bytes) > MAX_PDF_BYTES:
        return {"success": False, "error": f"PDF size must be between 1 byte and {MAX_PDF_BYTES // (1024 * 1024)} MB."}

    if not pdf_bytes.startswith(b"%PDF-"):
        return {"success": False, "error": "Uploaded payload is not a valid PDF."}

    job_id = "job_" + uuid.uuid4().hex[:12]
    try:
        intake = pdf_intake.validate_and_classify_pdf(pdf_bytes, max_bytes=MAX_PDF_BYTES)
    except pdf_intake.PdfIntakeError as exc:
        if exc.code in ("ENCRYPTED_PDF", "PAGE_LIMIT_EXCEEDED", "EMPTY_PDF"):
            _record_job(job_id, status="FAILED", error_code=exc.code, error=exc.message)
            return JSONResponse(status_code=exc.status_code, content={"success": False, "job_id": job_id, "error_code": exc.code, "error": exc.message})
        intake = {"ok": False, "pdf_sha256": "", "byte_size": len(pdf_bytes), "page_count": 0, "classifications": {}, "pages": [], "warning": exc.message}
    _record_job(job_id, status="PROCESSING", pdf_sha256=intake.get("pdf_sha256", ""), page_count=intake.get("page_count", 0), parser_used=req.parser)

    with _mineru_waiters_lock:
        _mineru_waiters += 1
    try:
        acquired = _mineru_lock.acquire(timeout=MINERU_LOCK_TIMEOUT_SEC)
    finally:
        with _mineru_waiters_lock:
            _mineru_waiters -= 1

    if not acquired:
        return JSONResponse(
            status_code=503,
            content={"success": False, "error": "MinerU is busy, try again"},
            headers={"Retry-After": str(int(MINERU_LOCK_TIMEOUT_SEC))},
        )

    mineru_started = False
    try:
        mem_avail = _read_mem_available_bytes()
        if mem_avail is not None and mem_avail < MINERU_MIN_MEM_AVAILABLE_BYTES:
            if _is_mineru_server_running():
                try:
                    res = _run_mineru([MINERU_BIN, "server", "stop"], timeout=MINERU_STOP_TIMEOUT_SEC)
                    if res.returncode != 0:
                        logger.warning("mineru server stop during memory guard exited with code %s", res.returncode)
                except Exception as exc:
                    logger.warning("mineru server stop during memory guard failed: %s", exc)
                deadline = time.monotonic() + MINERU_MEM_RECOVERY_WAIT_SEC
                while True:
                    mem_avail = _read_mem_available_bytes()
                    if mem_avail is None or mem_avail >= MINERU_MIN_MEM_AVAILABLE_BYTES:
                        break
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(min(0.5, max(0.01, deadline - time.monotonic())))
            if mem_avail is not None and mem_avail < MINERU_MIN_MEM_AVAILABLE_BYTES:
                return JSONResponse(
                    status_code=503,
                    content={"success": False, "error": "MinerU is busy (low available memory), try again"},
                    headers={"Retry-After": str(int(MINERU_LOCK_TIMEOUT_SEC))},
                )

        mineru_started = True
        srv_err = _ensure_mineru_server()
        if srv_err:
            return {"success": False, "worker_available": False, "error": srv_err}

        pages = (req.pages or "all").strip() or "all"
        with tempfile.TemporaryDirectory(prefix="sw_vps_mineru_") as tmp:
            tmp_dir = Path(tmp)
            pdf_path = tmp_dir / "input.pdf"
            md_path = tmp_dir / "parsed.md"
            img_dir = tmp_dir / "images"
            pdf_path.write_bytes(pdf_bytes)

            used_pages = pages
            timed_out_full = False
            try:
                res = _run_mineru(
                    [MINERU_BIN, "parse", str(pdf_path), "--pages", pages, "--tier", MINERU_TIER, "--wait", str(PARSE_TIMEOUT_SEC), "--output", str(md_path)],
                    timeout=PARSE_TIMEOUT_SEC + 30,
                )
            except subprocess.TimeoutExpired:
                res = None
                timed_out_full = True

            if (res is None or res.returncode != 0 or not md_path.is_file()) and pages != "1-3":
                timed_out_full = True
                used_pages = "1-3"
                try:
                    res = _run_mineru(
                        [MINERU_BIN, "parse", str(pdf_path), "--pages", "1-3", "--tier", MINERU_TIER, "--wait", "90", "--output", str(md_path)],
                        timeout=110,
                    )
                except subprocess.TimeoutExpired:
                    res = None

            if res is None or res.returncode != 0 or not md_path.is_file():
                err_msg = "MinerU parse timed out" if res is None else (res.stderr or res.stdout or f"exit={res.returncode}").strip()
                return {"success": False, "error_code": "MINERU_PARSE_ERROR", "error": err_msg[:500]}

            md_text = md_path.read_text(encoding="utf-8", errors="replace").strip()
            if not md_text:
                return {"success": False, "error_code": "EMPTY_DOCUMENT", "error": "MinerU extracted no readable text."}

            if os.environ.get("SW_SAVE_DEBUG_MARKDOWN") == "1":
                debug_dir = Path("/tmp/serverworld-mineru-debug")
                debug_dir.mkdir(parents=True, exist_ok=True)
                (debug_dir / "latest.md").write_text(md_text, encoding="utf-8")

            img_info = _resolve_images(md_text, img_dir)
            data_uri_map: Dict[str, str] = {}
            for loc, fpath in img_info["resolved"].items():
                try:
                    raw_img = Path(fpath).read_bytes()
                    data_uri_map[loc] = "data:image/png;base64," + base64.b64encode(raw_img).decode("ascii")
                except OSError:
                    pass
            questions = normalizer.normalize_mineru_markdown_to_serverworld(
                md_text,
                resolved_images=data_uri_map,
                unresolved_images=img_info["unresolved"],
            )
            normalizer.enrich_questions_from_source_pdf(questions, str(pdf_path))
            _ensure_question_metadata(questions, "mineru")
            _record_job(job_id, status="COMPLETED", parser_used="mineru", question_count=len(questions))

            return {
                "success": True,
                "schema_version": "2.0",
                "extractionVersion": "2.1.0-hybrid-page-aware",
                "requestedEngine": req.parser or "mineru",
                "actualEngine": "mineru",
                "fallbackReason": "none",
                "job_id": job_id,
                "pdf_sha256": intake["pdf_sha256"],
                "parser": "mineru",
                "elapsed_ms": int((time.time() - t0) * 1000),
                "intake": intake,
                "page_telemetry": [{**p, "engine": "mineru"} for p in intake["pages"]],
                "parser_meta": {
                    "pages_parsed": used_pages,
                    "timed_out_full": timed_out_full,
                    "picture_count": img_info["total"],
                    "resolved_images_count": len(img_info["resolved"]),
                    "unresolved_images": img_info["unresolved"],
                },
                "questions": questions,
            }
    finally:
        _mineru_lock.release()
        if mineru_started:
            with _mineru_waiters_lock:
                no_waiters = _mineru_waiters == 0
            if no_waiters:
                background_tasks.add_task(_stop_mineru_if_idle)


def _read_png_data_uri(path: Path) -> str:
    if not path.is_file():
        return ""
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii")


def _pdf_has_text_layer(pdf_path: Path) -> bool:
    with pdfplumber.open(str(pdf_path)) as pdf:
        for page in pdf.pages:
            if page.extract_words():
                return True
    return False


def _geometry_question_to_serverworld(gq: Dict[str, Any], out_dir: Path) -> Dict[str, Any]:
    num = gq["number"]
    stem = gq.get("stem_text", "")
    section = gq.get("section", "")
    raw_flags = gq.get("flags", {})
    if isinstance(raw_flags, dict):
        info_flags = list(raw_flags.get("info", []))
        review_flags = list(raw_flags.get("review", []))
    else:
        info_flags = [f for f in raw_flags if f in geometry_parser.INFO_FLAGS]
        review_flags = [f for f in raw_flags if f not in geometry_parser.INFO_FLAGS]
    flags = {"info": info_flags, "review": review_flags}
    answer = gq.get("answer")
    ans_idx = (answer - 1) if answer in (1, 2, 3, 4) else None

    opts_text: List[str] = []
    opt_imgs: List[str] = []
    has_any_math = False

    for opt in gq.get("options", []):
        opt_text = opt.get("text", "")
        opt_uri = _read_png_data_uri(out_dir / opt["image"]) if opt.get("image") else ""
        if opt_uri and re.match(r"^Option\s+[1-4A-D]$", str(opt_text or "").strip(), re.I):
            opt_text = ""
        opt_math = bool(opt.get("has_math"))
        if opt_math:
            has_any_math = True
        opts_text.append(opt_text)
        opt_imgs.append(opt_uri)

    stem_img_uri = _read_png_data_uri(out_dir / gq["stem_image"]) if gq.get("stem_image") else ""
    stem_has_pua = geometry_parser.has_pua_or_replacement(stem)
    figure = _read_png_data_uri(out_dir / gq["figure_image"]) if gq.get("figure_image") else ""
    figure_review = "figure_boundary_review" in review_flags
    raw_stem = stem if stem_img_uri and (stem_has_pua or figure_review) else ""
    if raw_stem:
        stem = ""  # The PDF crop carries the formula. Keep raw glyphs for audit only.
    content_blocks: List[Dict[str, Any]] = []
    if stem_img_uri:
        content_blocks.append({"type": "IMAGE", "ref": "image", "value": stem_img_uri})
    elif stem:
        content_blocks.append({"type": "TEXT", "value": stem})
        if figure:
            content_blocks.append({"type": "IMAGE", "ref": "image", "value": figure})

    is_part_b_desc = len(opts_text) == 0 and bool(re.search(r"\bpart\s*[-–—]?\s*b\b", section, re.I))
    if is_part_b_desc:
        review_flags = [f for f in review_flags if f != "options_not_found"]
        flags["review"] = review_flags

    signals: List[Dict[str, str]] = [
        {"severity": "WARNING", "code": f.upper(), "message": f}
        for f in review_flags
    ]
    if figure_review or (gq.get("figure_image") and not figure):
        signals.append({"severity": "CRITICAL", "code": "verify_figure",
                        "message": "Verify diagram and surrounding text against PDF", "target": "stem"})
    if stem_has_pua:
        signals.append({"severity": "CRITICAL", "code": "unmapped_pua_glyph",
                        "message": "Unmapped PDF glyphs in source stem", "target": "stem"})
    if any(opt.get("overprinted_charge") for opt in gq.get("options", [])):
        signals.append({"severity": "CRITICAL", "code": "verify_charge_position",
                        "message": "Verify raised charges against the option crops", "target": "options"})
    critical = any(signal["severity"] == "CRITICAL" for signal in signals)

    q_obj: Dict[str, Any] = {
        "num": num,
        "q": stem,
        "opts": opts_text,
        "ans": ans_idx,
        "answer": answer,
        "flags": flags,
        "marks": 1,
        "explanation": "",
        "topic": section or "General",
        "section": section,
        "questionType": "DESCRIPTIVE" if is_part_b_desc else "MCQ",
        "passage": "",
        "stem_image": stem_img_uri or None,
        "content_blocks": content_blocks,
        "mathStatus": "katex" if (has_any_math or stem_has_pua or "$" in stem or any("$" in o for o in opts_text)) else "plain",
        "review_status": "needs_review",
        "uncertainty": {
            "questionNumber": num,
            "level": "CRITICAL" if critical else ("WARNING" if review_flags else "OK"),
            "needsVisualFallback": bool(critical or review_flags or stem_img_uri),
            "signals": signals,
        },
        "sourcePages": gq.get("pages", []),
        "column": gq.get("column", "single"),
        "optionImageSlots": [("ABCD"[i] if i < 4 and i < len(opt_imgs) and opt_imgs[i] else None) for i in range(4)],
    }
    if stem_img_uri:
        q_obj["image"] = stem_img_uri
        q_obj["visualFallbackStem"] = stem_img_uri
        if raw_stem:
            q_obj["rawStemText"] = raw_stem
    elif figure:
        q_obj["image"] = figure
    if any(opt_imgs):
        q_obj["optionImages"] = opt_imgs
    return q_obj


def _repair_latex_json_escapes(raw: str) -> str:
    """Escape non-JSON LaTeX backslashes inside JSON strings while preserving all valid JSON escapes."""
    out: List[str] = []
    in_str = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if not in_str:
            out.append(ch)
            if ch == '"':
                in_str = True
            i += 1
            continue
        if ch == '"':
            out.append(ch)
            in_str = False
            i += 1
            continue
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            out.append("\\\\")
            i += 1
            continue
        nxt = raw[i + 1]
        if nxt in ('\\', '"', '/', 'b', 'f', 'n', 'r', 't'):
            out.append(ch + nxt)
            i += 2
        elif nxt == 'u':
            hex_part = raw[i + 2:i + 6]
            if len(hex_part) == 4 and all(c in "0123456789abcdefABCDEF" for c in hex_part):
                out.append(raw[i:i + 6])
                i += 6
            else:
                out.append("\\\\u")
                i += 2
        else:
            out.append("\\\\" + nxt)
            i += 2
    return "".join(out)


def _has_ambiguous_control_escape(text: str) -> bool:
    """Detect control characters likely produced by unescaped LaTeX (\\b, \\f, \\r, \\t, or \\n in math/commands)."""
    if re.search(r"[\x08\x0c]|\r(?!\n)", text):
        return True
    if re.search(r"\$\$?[^$]*[\t\n][a-zA-Z][^$]*\$\$?", text):
        return True
    if re.search(r"(?<![a-zA-Z])\n(?:u(?![a-zA-Z])|eq(?![a-zA-Z])|abla(?![a-zA-Z])|ot(?![a-zA-Z])|eg(?![a-zA-Z]))", text):
        return True
    return False


def _parse_gemini_json(text_out: str) -> Optional[Dict[str, Any]]:
    cleaned = (text_out or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.I).strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        try:
            repaired_parsed = json.loads(_repair_latex_json_escapes(cleaned))
            return repaired_parsed if isinstance(repaired_parsed, dict) else None
        except json.JSONDecodeError:
            return None


def _is_clean_katex_text(text: str) -> bool:
    if not text or not text.strip():
        return False
    if geometry_parser.has_pua_or_replacement(text):
        return False
    # Remove valid single-line $$...$$ and $...$ blocks, then ensure no stray $ or raw \cmd remains outside.
    stripped = re.sub(r"\$\$[^$\n]+?\$\$", " ", text)
    stripped = re.sub(r"(?<!\\)\$[^$\n]+?(?<!\\)\$", " ", stripped)
    if "$" in stripped.replace(r"\$", ""):
        return False
    if re.search(r"\\[a-zA-Z]{2,}", stripped):
        return False
    for m in re.finditer(r"\$\$?([\s\S]+?)\$\$?", text):
        expr = m.group(1)
        bal = 0
        i = 0
        while i < len(expr):
            if expr[i] == "\\":
                i += 2
                continue
            if expr[i] == "{":
                bal += 1
            elif expr[i] == "}":
                bal -= 1
                if bal < 0:
                    return False
            i += 1
        if bal != 0:
            return False
    return True


def _gemini_call_vision(
    prompt: str,
    image_data_uris: List[str],
    api_key: str,
    model: str,
    timeout: float = 25.0,
) -> Optional[Dict[str, Any]]:
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    for uri in image_data_uris:
        if not uri or "," not in uri:
            continue
        header, b64 = uri.split(",", 1)
        mime = "image/png"
        if "image/jpeg" in header:
            mime = "image/jpeg"
        parts.append({"inline_data": {"mime_type": mime, "data": b64}})
    if len(parts) <= 1:
        return None
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        },
    }
    models_to_try = [model]
    if model not in ("gemini-flash-lite-latest", "gemini-3.1-flash-lite-preview"):
        models_to_try.append("gemini-flash-lite-latest")
    for try_model in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{try_model}:generateContent?key={api_key}"
        for attempt in range(2):
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                text_out = body["candidates"][0]["content"]["parts"][0]["text"]
                return _parse_gemini_json(text_out)
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 503) and attempt == 0:
                    time.sleep(2.0)
                    continue
                logger.warning("Gemini vision transcription failed (%s): %s", try_model, exc)
                break
            except Exception as exc:
                logger.warning("Gemini vision transcription failed (%s): %s", try_model, exc)
                return None
    return None


def _gemini_transcribe_crops(
    sw_questions: List[Dict[str, Any]],
    api_key: str,
    model: str,
) -> None:
    items: List[Dict[str, Any]] = []
    for q_idx, q in enumerate(sw_questions):
        num = q.get("num")
        stem_uri = q.get("stem_image")
        raw_stem = q.get("rawStemText") or q.get("q") or ""
        has_fig_ref = bool(re.search(r"\b(?:figure|graph|diagram|circuit)\b", raw_stem, re.I))
        has_fig_flag = "figure_boundary_review" in (q.get("flags", {}).get("review") or [])
        if stem_uri and not has_fig_ref and not has_fig_flag:
            items.append({"id": f"i{q_idx}_q{num}_stem", "kind": "stem", "q": q, "uri": stem_uri})
        opt_imgs = q.get("optionImages") or []
        for idx, uri in enumerate(opt_imgs):
            if uri:
                items.append({"id": f"i{q_idx}_q{num}_opt{idx}", "kind": "opt", "q": q, "opt_idx": idx, "uri": uri})

    if not items:
        return

    def _run_batch(batch: List[Dict[str, Any]]) -> None:
        manifest = ", ".join(f"Image {i + 1} = {it['id']} ({it['kind']})" for i, it in enumerate(batch))
        prompt = (
            f"You are given {len(batch)} cropped exam images in order: {manifest}. "
            "For each 'stem' image: transcribe into clean text with inline KaTeX ($...$), or set has_diagram=true if it contains any diagram/circuit/graph/drawing. "
            "For each 'opt' image: transcribe into clean text with inline KaTeX ($...$), or set has_diagram=true if it is a chemical structure/graph/drawing. "
            "Return JSON: {\"results\": {\"<id>\": {\"has_diagram\": false, \"text\": \"...\"}, ...}}."
        )
        res = _gemini_call_vision(prompt, [it["uri"] for it in batch], api_key, model, timeout=45.0)
        results = res.get("results") if isinstance(res, dict) else None
        if not isinstance(results, dict):
            if len(batch) > 5:
                for sub_start in range(0, len(batch), 5):
                    _run_batch(batch[sub_start:sub_start + 5])
            return
        for it in batch:
            entry = results.get(it["id"])
            if not isinstance(entry, dict) or entry.get("has_diagram"):
                continue
            q = it["q"]
            txt = str(entry.get("text") or "").strip()
            if _has_ambiguous_control_escape(txt):
                sigs = list(q["uncertainty"]["signals"])
                if not any(s.get("code") == "ambiguous_json_escape" for s in sigs):
                    sigs.append({
                        "severity": "CRITICAL",
                        "code": "ambiguous_json_escape",
                        "message": "Ambiguous LaTeX/JSON escape in AI transcription; kept original crop",
                        "target": "stem" if it["kind"] == "stem" else "options",
                    })
                q["uncertainty"]["signals"] = sigs
                q["uncertainty"]["level"] = "CRITICAL"
                q["uncertainty"]["needsVisualFallback"] = True
                continue
            if not _is_clean_katex_text(txt) or txt == "IMAGE_ONLY":
                continue
            if it["kind"] == "stem":
                q["originalStemCrop"] = q.get("stem_image")
                q["q"] = txt
                q["stem_image"] = None
                q.pop("image", None)
                q.pop("visualFallbackStem", None)
                q["content_blocks"] = [{"type": "MATH" if "$" in txt else "TEXT", "value": txt}]
                if "$" in txt:
                    q["mathStatus"] = "katex"
                q["review_status"] = "needs_review"
                sigs = list(q["uncertainty"]["signals"])
                if not any(s.get("code") == "ai_transcribed_stem" for s in sigs):
                    sigs.append({
                        "severity": "WARNING",
                        "code": "ai_transcribed_stem",
                        "message": "AI-transcribed from PDF crop; verify math against original crop",
                        "target": "stem",
                    })
                q["uncertainty"]["signals"] = sigs
                crit = any(s.get("severity") == "CRITICAL" for s in sigs)
                q["uncertainty"]["level"] = "CRITICAL" if crit else "WARNING"
                q["uncertainty"]["needsVisualFallback"] = bool(crit or any(q.get("optionImages") or []))
            else:
                opt_idx = it["opt_idx"]
                opt_imgs = q.get("optionImages") or []
                if "originalOptionCrops" not in q and any(opt_imgs):
                    q["originalOptionCrops"] = list(opt_imgs)
                if 0 <= opt_idx < len(q.get("opts") or []):
                    q["opts"][opt_idx] = txt
                if opt_idx < len(opt_imgs):
                    opt_imgs[opt_idx] = ""
                if "$" in txt:
                    q["mathStatus"] = "katex"
                q["review_status"] = "needs_review"
                sigs = list(q["uncertainty"]["signals"])
                if not any(s.get("code") == "ai_transcribed_options" for s in sigs):
                    sigs.append({
                        "severity": "WARNING",
                        "code": "ai_transcribed_options",
                        "message": "AI-transcribed option(s) from PDF crop; verify against original crops",
                        "target": "options",
                    })
                if not any(opt_imgs):
                    q.pop("optionImages", None)
                q["uncertainty"]["signals"] = sigs
                crit = any(s.get("severity") == "CRITICAL" for s in sigs)
                q["uncertainty"]["level"] = "CRITICAL" if crit else "WARNING"
                q["uncertainty"]["needsVisualFallback"] = bool(crit or q.get("stem_image"))

    batch_size = 20
    for start in range(0, len(items), batch_size):
        _run_batch(items[start:start + batch_size])


@app.post("/parse-geometry")
def parse_geometry_pdf(req: StructureRequest, authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    _verify_auth(authorization)
    t0 = time.time()

    raw_b64 = (req.pdf_base64 or "").strip()
    if raw_b64.startswith("data:"):
        comma = raw_b64.find(",")
        if comma == -1:
            return {"success": False, "error": "Invalid PDF data URI."}
        raw_b64 = raw_b64[comma + 1:]

    try:
        pdf_bytes = base64.b64decode(raw_b64, validate=True)
    except Exception:
        return {"success": False, "error": "Invalid Base64 PDF payload."}

    if len(pdf_bytes) == 0 or len(pdf_bytes) > MAX_PDF_BYTES:
        return {"success": False, "error": f"PDF size must be between 1 byte and {MAX_PDF_BYTES // (1024 * 1024)} MB."}

    if not pdf_bytes.startswith(b"%PDF-"):
        return {"success": False, "error": "Uploaded payload is not a valid PDF."}

    job_id = "job_" + uuid.uuid4().hex[:12]
    try:
        intake = pdf_intake.validate_and_classify_pdf(pdf_bytes, max_bytes=MAX_PDF_BYTES)
    except pdf_intake.PdfIntakeError as exc:
        if exc.code in ("ENCRYPTED_PDF", "PAGE_LIMIT_EXCEEDED", "EMPTY_PDF"):
            _record_job(job_id, status="FAILED", error_code=exc.code, error=exc.message)
            return JSONResponse(status_code=exc.status_code, content={"success": False, "job_id": job_id, "error_code": exc.code, "error": exc.message})
        intake = {"ok": False, "pdf_sha256": "", "byte_size": len(pdf_bytes), "page_count": 0, "classifications": {}, "pages": [], "warning": exc.message}
    _record_job(job_id, status="PROCESSING", pdf_sha256=intake.get("pdf_sha256", ""), page_count=intake.get("page_count", 0), parser_used=req.parser)

    with tempfile.TemporaryDirectory(prefix="sw_vps_geom_") as tmp:
        tmp_dir = Path(tmp)
        pdf_path = tmp_dir / "input.pdf"
        out_dir = tmp_dir / "out"
        pdf_path.write_bytes(pdf_bytes)

        if not _pdf_has_text_layer(pdf_path):
            raise HTTPException(
                status_code=422,
                detail="PDF has no readable text layer; fall back to MinerU extraction.",
            )

        try:
            summary = geometry_parser.parse_pdf(pdf_path, out_dir)
        except geometry_parser.TwoColumnNotSupportedError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        if summary["question_count"] < 2:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Only {summary['question_count']} sequential question anchor(s) found "
                    "(minimum 2 required); fall back to MinerU extraction."
                ),
            )
        if summary["answer_key"] == "present" and summary["answers_parsed"] == 0:
            raise HTTPException(
                status_code=422,
                detail="Answer key detected but 0 answers parsed; fall back to MinerU extraction.",
            )

        raw_questions = json.loads(Path(summary["out_json"]).read_text(encoding="utf-8"))
        sw_questions = [_geometry_question_to_serverworld(gq, out_dir) for gq in raw_questions]

        api_key = os.environ.get("GEMINI_API_KEY", "").strip() or GEMINI_API_KEY
        model_name = (req.model or "").strip() or os.environ.get("GEMINI_MODEL", "").strip() or GEMINI_MODEL
        if req.use_gemini and api_key:
            _gemini_transcribe_crops(sw_questions, api_key, model_name)

        _ensure_question_metadata(sw_questions, "geometry")
        job_id = "job_" + uuid.uuid4().hex[:12]
        _record_job(job_id, status="COMPLETED", parser_used="geometry", question_count=len(sw_questions))

        return {
            "success": True,
            "schema_version": "2.0",
            "extractionVersion": "2.1.0-hybrid-page-aware",
            "requestedEngine": req.parser or "mineru",
            "actualEngine": "geometry",
            "fallbackReason": "none",
            "job_id": job_id,
            "parser": "geometry",
            "elapsed_ms": int((time.time() - t0) * 1000),
            "summary": {
                "question_count": summary["question_count"],
                "answers_parsed": summary["answers_parsed"],
                "answer_key": summary["answer_key"],
                "layout": summary["layout"],
                "rejected_anchor_candidates": summary["rejected_anchor_candidates"],
                "missing_numbers": summary["missing_numbers"],
                "flagged_question_numbers": summary["flagged_question_numbers"],
                "continued_question_numbers": summary["continued_question_numbers"],
            },
            "questions": sw_questions,
        }
