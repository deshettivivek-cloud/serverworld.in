#!/usr/bin/env python3
"""
Cloud MinerU HTTP Service for ServerWorld VPS.
Runs MinerU in basic ONNX CPU mode behind FastAPI and returns ServerWorld-normalized questions.
"""

from __future__ import annotations

import base64
import hmac
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

import normalizer

app = FastAPI(title="ServerWorld Cloud MinerU Service", version="1.0.0")

MINERU_BIN = os.environ.get("MINERU_BIN", "mineru")
CLOUD_SECRET = os.environ.get("MINERU_CLOUD_SECRET", "").strip()
MAX_PDF_BYTES = int(os.environ.get("MAX_PDF_BYTES", str(25 * 1024 * 1024)))
PARSE_TIMEOUT_SEC = int(os.environ.get("MINERU_TIMEOUT_SEC", "120"))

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
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _ensure_mineru_server() -> Optional[str]:
    st = _run_mineru([MINERU_BIN, "server", "status"], timeout=20)
    already_running = st.returncode == 0 and "MinerU Server" in (st.stdout or "")
    if not already_running:
        start_res = _run_mineru([MINERU_BIN, "server", "start"], timeout=60)
        if start_res.returncode != 0:
            return f"Failed to start MinerU server: {(start_res.stderr or start_res.stdout).strip()}"
    _run_mineru([MINERU_BIN, "config", "set", "parse_server.local.managed_tier", "basic"], timeout=20)
    _run_mineru([MINERU_BIN, "config", "set", "parse_server.local.mode", "managed"], timeout=20)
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


@app.post("/structure")
def structure_pdf(req: StructureRequest, authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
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
                [MINERU_BIN, "parse", str(pdf_path), "--pages", pages, "--tier", "basic", "--wait", str(PARSE_TIMEOUT_SEC), "--output", str(md_path)],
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
                    [MINERU_BIN, "parse", str(pdf_path), "--pages", "1-3", "--tier", "basic", "--wait", "90", "--output", str(md_path)],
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

        return {
            "success": True,
            "parser": "mineru",
            "elapsed_ms": int((time.time() - t0) * 1000),
            "parser_meta": {
                "pages_parsed": used_pages,
                "timed_out_full": timed_out_full,
                "picture_count": img_info["total"],
                "resolved_images_count": len(img_info["resolved"]),
                "unresolved_images": img_info["unresolved"],
            },
            "questions": questions,
        }
