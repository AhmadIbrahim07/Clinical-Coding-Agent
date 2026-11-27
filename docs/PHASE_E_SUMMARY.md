# Phase E summary: OCR, evaluation, monitoring and security

Status: approved by the product owner on 2026-11-25.

Status: complete as far as engineering allows; awaiting approval. Tests: 352 passed on the store
backend; 314 passed and 38 skipped on the stub backend; all legacy `python -m tests.x` modules pass.

## E1: OCR (FR-201 to FR-204)
- The original image or PDF is now the stored document (write-once, idempotent by SHA-256).
  Text is extracted inside the job, so sync and async modes both work.
- Pages:
  - PDF pages with a text layer use pdfplumber (confidence 1.0, no OCR);
  - scanned PDF pages are rendered at 300 dpi;
  - PNG, JPEG and multi-page TIFF are OCR'd locally with RapidOCR (PP-OCR models via ONNX Runtime,
    Apache-2.0, bundled in the wheel; nothing leaves the host);
  - Tesseract is supported as an optional second engine.
- Word-level gating:
  - below 0.80 a word is flagged;
  - below 0.90 drug names and numerals are flagged;
  - below 0.50 the word becomes `[illegible]`.

  Nothing is auto-corrected. Fuzzy RxNorm matches are attached as candidates with
  `requires_confirmation`. Common sig words ("after" ~ the brand Aftera, "water") are excluded from
  the drug-name rule.
- Ensemble (FR-203): with two or more engines, any word on which they disagree is flagged with
  every reading.
- Reviewers get PNG crops of flagged words. `GET /v1/documents/{id}/ocr` and `/ocr/crops/{id}`
  only serve crops of that document, in that tenant.
- Any flagged word routes the document to hold. Medications and diagnoses whose evidence
  touches a flagged word carry `ocr_uncertain_token`; hold reasons name the drug.
- Evidence spans now carry page and bounding box.
- The UI shows an "OCR review" card with crops.
- A new nullable `documents.ocr_json` column is added to existing databases automatically
  (an additive migration; adopt Alembic before production).
- **Not done:** handwriting recognition. TrOCR or a vision model needs the torch install and a
  data agreement (open questions). Handwriting currently reads with low confidence and is held.

## E2: Gold set tooling and evaluation harness
- `src/evaluation/schema.py`: the record format. Spans are given as text and resolved to unique
  offsets; ambiguity is an error. Strata are age band, sex, language, handwriting quality,
  specialty and site.
- `agreement.py`: Cohen's kappa on aligned items (assertion, 3-character code, full code) and
  span F1; target 0.8.
- `splits.py`: 70/15/15 splits grouped by patient **and** prescriber (graph components), so there
  is no leakage. The test set is locked by per-record SHA-256. Evaluating it verifies the lock;
  re-locking is refused.
- `metrics.py`: every section-3 metric with Wilson 95% intervals:
  - ICD top-1 (3-character and full) and abstention rate;
  - NER F1 for diagnoses and drugs; assertion accuracy; drug normalisation accuracy;
  - medication attribute F1 (per attribute);
  - severe-alert recall and alert precision (all alerts, and moderate or worse);
  - ECE; printed and handwritten OCR CER; P95 latency per input type;
  - per-stratum results with the fairness gap (only for groups with 30 or more records).
- `harness.py`: CLI to run, lock and export calibration rows. Calibration rows come from train and
  dev only; the test split is excluded (tested).
- `docs/ANNOTATION_GUIDELINE.md`: guideline for coders and pharmacists, with the process and
  open questions.
- `data/eval/synthetic_fixture.jsonl`: 14 fictional, engineer-annotated records. They only
  exercise the harness, and every report on them states "NOT a gold set".
- **Cannot be done by engineering:** the gold set itself (1,000 or more expert records, double
  annotated, kappa 0.8 or more). Calibration therefore remains unfitted.

## E3: Monitoring, load, security and pilot
- Monitoring:
  - weekly hold-rate (abstention) spike and override-rate spike;
  - OCR mean-confidence drop;
  - routing drift (PSI and KL).

  A spike needs both more than 3 SD and a change of at least 5 points.
  `GET /v1/monitoring/alerts` serves admin and auditor.
- Load test (`python -m src.evaluation.loadtest`), in-process on this machine, concurrency 4:
  - text: P95 1.1 s against a 15 s target (n=30);
  - scanned PNG: P95 5.9 s against a 45 s target (n=8).

  These are not production figures. Rerun on target hardware with `--base-url`.
- Security tests (`tests/test_phase_e_security.py`, mapped in `docs/SECURITY_TESTING.md`):
  - every route requires authentication (routes are enumerated automatically);
  - tampered, `alg=none`, foreign-key and expired tokens are rejected;
  - a role matrix and tenant isolation on all document endpoints;
  - injection-like input is treated as data;
  - security headers are present and unknown CORS origins are rejected.

  Two gaps were fixed:
  - unhandled errors returned plain-text 500s; they now return a generic JSON body with a
    request id, and log only the exception class;
  - there was no request size limit; JSON bodies now get 413 above 5 MB.
- `docs/PILOT_PLAN.md` (silent shadow-mode pilot, go/no-go criteria, stopping rules) and
  `docs/REGULATORY_NOTES.md` (SaMD considerations for the US, EU and India; IEC 62304 class;
  ISO 14971 hazard list). Both are drafts for the client's leads, not determinations.

## Changed tests (with justification)
- `test_phase_a_extra.py::test_upload_image_without_ocr_engine_is_explicit`: an OCR engine is now
  installed, so the test sets its precondition (no engine) explicitly. The expectation (422
  `ocr_unavailable`) is unchanged.

## Open questions raised in Phase E
- Q-E2-1: should BO-4 alert precision include minor informational flags? Both variants are
  reported.
- Q-E2-2 / Q-E2-3: sampling of sites, specialties and languages, and who annotates and
  adjudicates under what agreement.
- Handwriting: approve torch and a handwriting model (and the data agreement), or confirm
  "handwritten means hold for manual entry".
- Regulatory: target geography (Q1) decides the regime and whether to start an FDA
  pre-submission or EU MDR conformity work.

## Addendum: real handwritten emergency slip (user-supplied photo, processed locally only)

A WhatsApp photo of a two-column, handwritten emergency form produced almost nothing useful.
Causes and fixes (each with tests in `test_phase_e_ocr.py` / `test_phase_e_handwritten.py`):

| Problem | Fix |
|---|---|
| Small photo (873x1254): handwriting read poorly | The RapidOCR adapter OCRs photos with a long side < 1600 px at 2x and maps boxes back. Words < 0.5 confidence fell from 9% to 3% |
| Columns merged across the form ("Examination: Bowel ... Provisional Diagnosis: ...") | Reading order now uses the engine's text lines: printed label rows ("Examination:" / "Provisional Diagnosis:") define the columns, and each line goes to the column where it starts (handwriting crosses the divider); whitespace XY-cut otherwise. The layout code can never drop OCR text: if any token is lost, it falls back |
| "Presenting Complalnts:", "Examination:", "Treatment:", "Investigation:" not recognised as sections | OCR-tolerant header patterns; Treatment is a medication section; Examination findings are a separate section (not coded as diagnoses) |
| **Safety bug:** score marks "+ 7" / "+ 5" were coded as R29.707 / R29.705 (NIHSS) | A mention with no alphabetic word is never coded (`no_codable_words`) |
| OCR-garbled drug ("Ciprofloxeuin") was silently dropped | Kept as an unresolved medication with "Ciprofloxacin" as an unconfirmed candidate; this routes to hold. Instruction words and identifier lines (8+ digits) never qualify |

Model sizes: PP-OCRv6 medium reads handwriting somewhat better ("Nausea + Vomiting",
"Bowel + Bladder → Normal") but took 50 to 140 s per page on this laptop CPU, against the 45 s
target. It is available through `OCR_RAPIDOCR_DET_MODEL` / `OCR_RAPIDOCR_REC_MODEL = medium`
for GPU hosts. The default stays small (about 10 to 15 s per page here).

Honest limit: printed-text OCR models cannot reliably read cursive clinical handwriting.
Drug names, doses and the provisional diagnosis on such forms will mostly be flagged and held for
manual entry until a handwriting model is approved (torch plus TrOCR or similar, with a data
agreement), or a vision LLM is approved for PHI (open question 5).

## Addendum: vision-LLM transcription of handwriting (approved by the project owner; off by default)

The project owner approved an external vision LLM for handwriting (open question 5). It is
implemented in `src/ocr/vision_llm.py` (Claude `claude-opus-5-5` through the Anthropic Messages
API, structured JSON output, server-side refusal fallback) and is **off unless both
`CLINICAL_AGENT_VISION_LLM_ENABLED=true` and `CLINICAL_AGENT_VISION_LLM_PHI_APPROVED=true`** are set.
Production refuses to start with the first and not the second.

- **When it runs:** in `fallback` mode (the default), only for image pages where local OCR is
  poor (quality `poor_review`, or more than 10% of words flagged). `always` mode is available.
- **Before sending:** identifiers found by the local OCR and de-identifier (names, ID numbers,
  phones, MRNs, dates of birth, addresses) and any word with 8 or more digits are blacked out on
  the image. **Limit:** handwritten identifiers the local OCR could not read cannot be
  redacted, which is why a BAA / DPA with the provider is required.
- **What the model is asked to do:** transcribe verbatim. It may not correct, expand or interpret.
  Unsure words are listed, unreadable words become `[illegible]`, and redactions become
  `[redacted]`. Text in the image is data, not instructions.
- **Cross-checking:** every word is compared with the local OCR.
  - Agreement counts as two readers agreeing; the local box and score are used.
  - Drug names and numbers the local OCR did not confirm are flagged `llm_unverified_critical`,
    with unconfirmed RxNorm candidates.
  - Words the model was unsure of are flagged `llm_uncertain`.
  - Every vision transcript carries `vision_llm_transcription_verify`, so mandatory review is the
    minimum.
- **Failures:** a refusal, an API error or invalid output keeps the local OCR result
  (`vision.status = failed:...`).
- **Audit:** every request is recorded as `VISION_LLM_REQUEST` (model, request id, redacted-region
  count, image SHA-256; no text). Viewing the original image is recorded as `ORIGINAL_VIEWED`.
- **New endpoints:**
  - `GET /v1/documents/{id}/original`: the stored image, for side-by-side verification in the UI;
  - `POST /v1/admin/documents/{id}/requeue?force=true`: reprocess a completed document. It is
    refused once a human review exists.
- **Tests:** `tests/test_phase_e_vision.py` uses a fake client. **The live API path has not been
  exercised yet** (no API credentials on the development machine); run it first on a synthetic form.
