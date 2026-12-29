# Staging Import Check & Deployment Plan

## 1. Environment Note
- `mineru` CLI and `uvicorn` are installed on the Linux VPS (`/opt/serverworld-mineru/.venv/bin/`), not locally on Windows.
- The local staging check exercised the real FastAPI `/structure` ASGI endpoint (`vps_mineru_service/app.py`) via `fastapi.testclient.TestClient`, supplying the real 75-question PDF bytes (`uploads/1797098097_SR_MPC_MAINS_13.12.2026-combined.pdf`) and stubbing only `_run_mineru` with the saved `vps_mineru_service/mineru-latest-debug.md` output so `normalizer.normalize_mineru_markdown_to_serverworld` and `normalizer.enrich_questions_from_source_pdf` ran end-to-end inside `/structure`.

## 2. Final Passing Commands & Outputs (after last edit)
1. **Staging `/structure` upload check**:
   ```powershell
   python "C:\Users\VIVEK-D\.gemini\antigravity\brain\34bae21d-e105-434f-aade-b25219cffdec\scratch\staging_structure_check.py"
   ```
   Output:
   ```text
   Q24: opts=4, img=True, optImgs=4, tableBlock=False, review_status=needs_review
   Q34: opts=4, img=True, optImgs=4, tableBlock=False, review_status=needs_review
   Q51: opts=4, img=False, optImgs=0, tableBlock=True, review_status=needs_review
   Q60: opts=4, img=False, optImgs=4, tableBlock=False, review_status=needs_review
   ```

2. **Headless Chrome admin preview render & visual check**:
   ```powershell
   node "C:\Users\VIVEK-D\.gemini\antigravity\brain\34bae21d-e105-434f-aade-b25219cffdec\scratch\staging_preview_check.cjs"
   ```
   - Rendered screenshot verified: `staging_preview_q24_q34_q51_q60.png`.
   - Q24 shows source stem crop + 4 option images (without swallowed `$$` text); Q34 shows stem + circuit diagram + 4 fraction option images; Q51 shows `"Match the following"` + 2-column HTML `<table>` + 4 options; Q60 shows stem + 4 chemical structure option images. All 4 remain `[Needs Review]`.

3. **Python regression suite**:
   ```powershell
   $env:GEOMETRY_TEST_PDF="D:\serverworld\htdocs\exam\uploads\1797098097_SR_MPC_MAINS_13.12.2026-combined.pdf"; $env:GEOMETRY_FIXTURES_DIR="D:\serverworld\htdocs\exam\nonexistent"; pytest vps_mineru_service/test_geometry_parser.py vps_mineru_service/test_app_memory.py -v
   ```
   Output: `28 passed, 8 skipped, 1 warning in 23.11s`.

4. **ZIP & admin validation Node suite**:
   ```powershell
   node vps_mineru_service/test_zip_bundle.cjs
   ```
   Output: `ZIP & JSON bundle tests passed: 75 questions, 1 CSV image, verified: 75`.

## 3. Deployment Plan (Pending User Approval)
1. **Frontend (`admin.html`)**: Commit and push `admin.html` (and tests) to `origin/main` for Vercel static hosting deployment.
2. **VPS MinerU Service (`/opt/serverworld-mineru/`)**:
   - Back up existing `/opt/serverworld-mineru/app.py` and `/opt/serverworld-mineru/normalizer.py` on the VPS (`cp ... .bak`).
   - Copy updated `vps_mineru_service/app.py` and `vps_mineru_service/normalizer.py` to `/opt/serverworld-mineru/`.
   - Restart service: `sudo systemctl restart serverworld-mineru` and verify `curl -sS http://127.0.0.1:8787/health`.
3. **Post-deploy smoke check**: Upload `1797098097_SR_MPC_MAINS_13.12.2026-combined.pdf` as a **DRAFT** exam with MinerU engine in `admin.html`, inspect Q24/Q34/Q51/Q60 in Question Manager, and confirm `Needs Review` is preserved (do not publish LIVE).
4. **Rollback**: Restore `.bak` files on VPS and `systemctl restart serverworld-mineru`; `git revert` on `origin/main` if needed.
