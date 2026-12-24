# Word (.docx) Import Implementation & Issue Log

## Overview
Implemented and verified local browser-side Microsoft Word (`.docx`) question paper extraction in `admin.html` via `assets/word_bundle.js`, converting Open XML (`word/document.xml`, `word/_rels/document.xml.rels`, `word/media/*`) directly into the existing ServerWorld ZIP bundle format (`questions.json` + `images/*`) and feeding it through `parseBundleFile()` without OCR, MinerU, Gemini, or any external AI calls.

## Files Modified / Added
- `assets/word_bundle.js`: Client-side `.docx` Open XML parser, OMML-to-KaTeX converter, diagram/option image extractor, answer-key table parser, security validator, and uncompressed CRC-32 ZIP generator.
- `admin.html`:
  - Added dedicated `Import Word (.docx)` buttons and `.docx` file acceptance in Create New Assessment, Import Questions into Existing Assessment, and the Question Manager Add Questions modal.
  - Added `importWordPaper()` with live conversion progress, detailed extraction summary (total questions, options, equations, diagrams, option images, mapped/missing answers, critical errors, questions requiring review), and a **Download Converted ZIP** button.
  - Added `clearImportSlotState()` across all three import handlers so failed imports never leave stale questions from a previous upload.
- `vps_mineru_service/test_word_bundle.cjs`: Headless Chrome + offline `admin-save-exam` Edge Function regression suite verifying the real 75-question `SR-MPC-75.docx` against `SR-MPC-75-import.zip`, synthetic OMML constructs, multi-diagram/mixed-option layouts, security/negative fixtures, and stale-state clearing.
- `sample_questions_template.docx`: Minimal teacher-friendly `.docx` template with sections, OMML math, inline PNG diagram, A–D options, and Answer key table.

## Existing Functionality Reused
- `readZipEntries()` & `parseBundleFile()` in `admin.html`
- `mapAiQuestionToServerWorld()`, `evaluateQuestionUncertainty()`, `validateExamForPublication()`, `renderExtractedImagesPreview()`, `formatQuestionsAsPipeText()` in `admin.html`
- `SWRenderer.renderQuestion()`, `SWRenderer.renderOption()`, `SWRenderer.renderMath()` in `assets/sw_question_renderer.js`
- `assets/katex/katex.min.js` & `assets/katex/contrib/auto-render.min.js`
- `supabase/functions/admin-save-exam/index.ts` (tested offline)

## Real Document Extraction Counts (`SR-MPC-75.docx`)
- Questions: 75 (Q1–25 Mathematics, Q26–50 Physics, Q51–75 Chemistry)
- Options: 300
- Native Word (OMML) equations converted & KaTeX-rendered: 268
- Question diagrams extracted: 8
- Option images extracted: 12
- Total images: 20
- Answer mappings: 75 / 75 (0 missing answers)
- Review status: All 75 remain `needs_review` until manually verified (never auto-approved).

## Unsupported Word Features & Remaining Limitations
- Tracked changes (`w:del`, `w:ins`), text boxes (`w:txbxContent`), Word auto-numbered lists (`w:numPr`), floating/anchored images (`wp:anchor`), cropped images (`a:srcRect` with non-zero crop), OLE objects (`w:object`), VML (`w:pict`), and EMF/WMF vector images are intentionally rejected with clear teacher-facing guidance rather than guessed.
- Multi-column Word layouts, nested tables inside question stems, and non-standard answer-key headers outside `Key` / `Answer` / `Correct Option` are not supported.
- Matching counts and valid KaTeX syntax do not guarantee semantic correctness on arbitrary unseen documents; questions always require teacher review before publishing LIVE.
