# ServerWorld General PDF Exam Extraction — Architecture, API Contract & Evaluation

## 1. End-to-End Architecture
1. **Admin Upload (`admin.html`)**: Admin selects a PDF in Create Assessment, Import Questions, or Question Manager modal (`requestAiStructurePdf` / `processPdfWithSelectedEngine`). Double-submit and duplicate `job_id` saves are blocked (`__swCreateExamInFlight`, `extractionMeta.job_id`). Failed extractions clear stale state (`clearSlot()`).
2. **Intake & Classification (`vps_mineru_service/pdf_intake.py`)**:
   - Validates non-empty payload, `%PDF-` header, size (`<= 25 MB`), page count (`<= 100`), encryption (`ENCRYPTED_PDF` 422), and structure (`CORRUPT_PDF` 422).
   - Computes `pdf_sha256` and classifies every page as `SELECTABLE_TEXT`, `SCANNED`, or `MIXED`, recording `width`, `height`, `rotation`, `char_count`, `image_count`, `columns` (`1` or `2`), and `gutter_x`.
3. **Job Tracking & Extraction (`vps_mineru_service/app.py`)**:
   - Assigns a unique `job_id` (`job_<12hex>`) tracked via `GET /jobs/{job_id}`.
   - `POST /extract`: Automatically routes clean digital single-column papers through `geometry_parser.py` (with source-backed crops and separated diagrams) and falls back to `general_extractor.py` for 2-column layouts, multi-section resets, tables, and scanned/mixed pages.
   - `POST /structure`: Runs MinerU + `normalizer.py` + `normalizer.enrich_questions_from_source_pdf()` so missing options, garbled tables, and unresolved images are recovered from the source PDF without inventing answers.
4. **Confidence, Validation & Side-by-Side Review (`admin.html`)**:
   - Every question includes `confidence` (`overall`, `level`: `HIGH`/`MEDIUM`/`LOW`, per-field scores `stem`, `options`, `answer`, `diagram`, `table`) and `review_status: 'needs_review'`.
   - `validateExamForPublication` blocks `LIVE` publishing whenever any question has `CRITICAL` signals, `confidence.overall < 0.6`, or `review_status === 'needs_review'`.
   - `renderQmQuestionsList` displays the original source crop/page side-by-side beside the extracted question for flagged items (`originalStemCrop` / `sourcePageImage`).
   - Only after admin verification and explicit publish (`status = 'LIVE'`) does the exam become visible in `candidate_portal.html`.

---

## 2. API Contract & JSON Schema (`schema_version: "2.0"`)
### `POST /extract` | `POST /structure` | `POST /parse-geometry`
- **Request**: `{ "pdf_base64": "<base64 or data URI>", "parser": "auto|geometry|mineru|general", "pages": "all|1-5", "use_gemini": false }`
- **Response**:
  ```json
  {
    "success": true,
    "schema_version": "2.0",
    "job_id": "job_...",
    "pdf_sha256": "...",
    "parser": "geometry | general | mineru",
    "elapsed_ms": 1234,
    "intake": {
      "page_count": 9,
      "byte_size": 1398513,
      "classifications": { "SELECTABLE_TEXT": 7, "SCANNED": 0, "MIXED": 2 },
      "pages": [{ "page": 1, "width": 595.32, "height": 841.92, "rotation": 0, "columns": 1, "classification": "SELECTABLE_TEXT" }]
    },
    "page_telemetry": [...],
    "questions": [
      {
        "num": 1,
        "sourceNumber": 1,
        "q": "...",
        "opts": ["...", "...", "...", "..."],
        "ans": 0,
        "questionType": "MCQ | MATCHING | ASSERTION_REASON | TRUE_FALSE | FILL_IN_THE_BLANK | DESCRIPTIVE",
        "section": "...",
        "topic": "...",
        "sourcePages": [1],
        "coordinates": { "page": 1, "bbox": [x0, top, x1, bottom] },
        "extractionMethod": "geometry | general_single_column | general_two_column | scanned_page_fallback | mineru",
        "confidence": { "overall": 0.93, "level": "HIGH", "fields": { "stem": 0.92, "options": 0.9, "answer": 0.9, "diagram": 1.0, "table": 1.0 } },
        "review_status": "needs_review",
        "uncertainty": { "level": "WARNING | CRITICAL", "needsVisualFallback": false, "signals": [...] }
      }
    ]
  }
  ```
- **Job Lookup (`GET /jobs/{job_id}`)**: Returns `{ "success": true, "job": { "job_id", "status", "pdf_sha256", "parser_used", "question_count", "page_telemetry", "error_code", "error" } }`.

---

## 3. Measured Evaluation Results (8 Varied PDF Categories via `POST /extract`)
*(Measured directly on `uploads/*.pdf` via `evaluate_varied_pdfs.py`; denominators reflect source PDF question/page counts.)*

| Category | File | Pages (Classifications) | Parser | Questions Extracted | 4-Opt Complete | Answers Mapped | Images / Crops | Critical Flagged | Avg Confidence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Digital simple | `1793957842_Questions_30.pdf` | 4 (`4 SELECTABLE`) | `geometry` | **30 / 30** | **30 / 30** | 0 / 30 *(no key in PDF)* | 0 | 0 | 0.93 |
| Digital + Answer Key | `1794038883_police_exam_15_questions_with_answers.pdf` | 3 (`3 SELECTABLE`) | `geometry` | **15 / 15** | **15 / 15** | **15 / 15** | 0 | 0 | 0.93 |
| Multi-section (MCQ+Blanks+TF) | `1794074224_COMPUTER_QUESTION_PAPER.pdf` | 2 (`2 SELECTABLE`) | `general` | **20 / 20** | 6 / 10 MCQ | 1 *(inline)* | 0 | 4 | 0.85 |
| Mixed text + diagrams | `1794161941_TSPSC_Practice_Question_Paper.pdf` | 5 (`1 SELECTABLE, 4 MIXED`) | `geometry` | **30 / 30** | **30 / 30** | 0 / 30 *(no key in PDF)* | 5 | 0 | 0.93 |
| Two-column workbook | `1794241801_MCQS_Workbook.pdf` | 8 (`7 SELECTABLE, 1 MIXED`) | `general` | **78** | 77 / 78 | 0 *(no key in PDF)* | 1 | 0 | 0.93 |
| Equations + Diagrams + Table | `1797098097_SR_MPC_MAINS_13.12.2026-combined.pdf` | 9 (`7 SELECTABLE, 2 MIXED`) | `geometry` | **75 / 75** | **75 / 75** | **75 / 75** | 44 | 39 *(PUA math fallback crops)* | 0.82 |
| Scanned image-only | `1793883745_PDFGallery_20261105_182651.pdf` | 3 (`3 SCANNED`) | `general` | **3 / 3** pages | 0 *(scanned)* | 0 | 3 *(page crops)* | **3 / 3** | 0.74 |
| Mixed digital + scanned + watermark | `1794235894_NEET-2026-WITH-WATER-MARK-COMP04.05.2026.pdf` | 30 (`1 MIXED, 29 SCANNED`) | `general` | **29** scanned pages | 0 *(scanned)* | 0 | 29 *(page crops)* | **29 / 29** | 0.74 |

---

## 4. Unresolved Limitations & Review Cases
- **Scanned-only pages without local Tesseract/MinerU**: Emits 120 DPI full-page PNG fallbacks (`SCANNED_PAGE_FALLBACK`, `CRITICAL`) so content is preserved for admin review rather than guessed or dropped; automatic text splitting on scanned pages requires running MinerU/OCR on the VPS.
- **Multi-section inline colon options (`a: ... b: ... c: ... d: ...`)**: In `COMPUTER_QUESTION_PAPER.pdf`, 4 of 10 MCQs had line-wrapped option `c:`/`d:` markers flagged `CRITICAL` (`MISSING_OPTIONS`) for manual admin review rather than guessed.
- **Accuracy caveat**: Do **not** assume 99% accuracy on arbitrary unseen PDFs; all extracted questions enter as `DRAFT` / `needs_review` and require admin verification before publishing `LIVE`.

---

## 5. Local Setup & Deployment Instructions
1. **Run local tests** (no deploy/live DB changes):
   ```powershell
   $env:GEOMETRY_TEST_PDF="D:\serverworld\htdocs\exam\uploads\1797098097_SR_MPC_MAINS_13.12.2026-combined.pdf"
   $env:GEOMETRY_FIXTURES_DIR="D:\serverworld\htdocs\exam\nonexistent"
   pytest vps_mineru_service/test_geometry_parser.py vps_mineru_service/test_app_memory.py vps_mineru_service/test_general_pipeline.py -v
   node vps_mineru_service/test_e2e_pdf_flow.cjs
   node vps_mineru_service/test_zip_bundle.cjs
   ```
2. **Deploy (when approved)**:
   - Push branch / merge to `main` for `admin.html`.
   - Copy `vps_mineru_service/{app.py,normalizer.py,geometry_parser.py,pdf_intake.py,general_extractor.py}` to `/opt/serverworld-mineru/` on the VPS and restart `serverworld-mineru`.
