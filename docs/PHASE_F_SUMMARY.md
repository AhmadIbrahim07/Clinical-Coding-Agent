# Phase F summary: integration, exports and reviewer workflow

Status: approved by the product owner on 2026-11-25.

Phase F closes the engineering gaps found when the codebase was checked against the BRD and FSD
after Phase E. It does not include work that needs client decisions, licensed content or real
data (see "Not done" below).

Tests: 467 pass with the terminology stores built. On the stub catalogs (as in CI), 424 pass and
43 are skipped (store-only tests). Phase F adds 85 tests in `tests/test_phase_f_*.py`.

## F1 HL7 v2, FHIR R4 and DOCX input (BR-001, BR-040, FR-101)
- `src/ingest/formats.py` turns each input into a plain note, which then goes through the normal
  pipeline. Evidence spans, assertion handling, injection screening and safety checks are unchanged.
  - **HL7 v2:** ORU and MDM narrative (OBX TX/FT/ST), numeric results (NM/SN), ORM (ORC + RXO +
    RXR) and RDE (RXE) orders, TQ1 timing, DG1 diagnoses and AL1 allergies. Escape sequences are
    decoded and optional MLLP framing is removed.
  - **FHIR R4 JSON:** a DocumentReference with an inline text/plain attachment, or a Bundle with
    one DocumentReference or Composition plus an optional Patient.
  - **DOCX:** paragraphs and tables in document order.
- **Privacy:** PID / Patient data becomes "Age: N years" and "Sex: X" only. Names and the date of
  birth never enter the text. The MRN, encounter and date of service go to the document record,
  and only fill fields the submitter left empty.
- **Refused inputs** (stored, not processed, 422 with a reason): a FHIR attachment given only as a
  URL (it is never fetched), a bundle with more than one document or patient, macro-enabled DOCX,
  oversized DOCX ("zip bomb"), and messages with no clinical content.
- Pasted HL7 or FHIR JSON in the text box is recognised.
- **Batch import:** `python -m src.ingest.batch`. Each file gets the same checks as an upload. The
  audit log holds counts and checksums, not file names (names can contain patient names).

## F2 CSV export and printable report (BR-043, FSD M9)
- **CSV:** `/v1/documents/{id}/export.csv` (one document) and `/v1/exports/results.csv` (whole
  tenant; coder, auditor or admin). Every row carries `review_status`, which stays
  `pending_review` until a human decides (BR-030). Cells that would run as spreadsheet formulas
  are neutralised (OWASP CSV injection).
- **Report:** `/v1/documents/{id}/report` is an escaped HTML page with no script, showing the
  disclaimer, routing reasons, codes, medications, alerts with override state, the source text and
  versions.
- Every export is audited.

## F3 FHIR Observations and DocumentReference (FSD §5.2)
- **New vitals extracted:** pulse, respiratory rate, temperature (°F converted to °C), SpO2 and
  height, with evidence spans. HR and RR are only read in capitals (lower-case "hr" usually means
  hours). "PR" is never read as pulse, because it also means "per rectum".
- **Plausibility check (FR-404):** an implausible value is not recorded. The document is flagged
  `implausible_vital:<name>`.
- **Observations:** they use LOINC and UCUM codes from
  `data/terminologies/loinc_observations.json`.
  - Vital-sign codes come from the FHIR R4 Vital Signs profile.
  - The lab codes (HbA1c, creatinine) are marked `pending_terminologist_review`.
  - A documented eGFR is exported as text only: LOINC eGFR codes depend on the equation, which is
    rarely stated. An eGFR the system calculated is labelled as CKD-EPI 2021.
- **DocumentReference:** the bundle now carries the analysed text, which is what the evidence
  offsets refer to, and Provenance points to it.

## F4 Random audit sampling (FSD M8)
- Accepted "ready for quick approval" documents are sampled at the tenant's `audit_sample_rate`
  (default 5%), using a cryptographic random generator.
- A different person does the second review and records agree or disagree. The disagreement rate
  (`/v1/audit-samples/stats`) is the signal that reviewers may be over-trusting the AI.

## F5 Malware scanning (FR-102)
- **ClamAV:** with `MALWARE_SCANNER=clamd`, every upload is streamed to ClamAV before it is stored.
  - An infected file is rejected and audited (signature name and checksum only).
  - An unreachable scanner means 503 and nothing is stored (fail closed).
- **PDF check:** PDFs containing JavaScript or a Launch action are always refused, including names
  hidden with `#xx` escapes.
- Production will not start without a scanner.

## F6 Deskew and page orientation before OCR (FSD M2)
- **Skew:** measured from the text-line profile and corrected when it is 0.75° or more (tested at
  4–9°).
- **Sideways pages:** OCR'd at both 90° and 270°; the more confident reading is kept.
- What was done is recorded per page in `intake.preprocessing`.
- Not detected: pages that are exactly upside down. RapidOCR's per-line classifier still reads the
  words on such pages, but the line order is reversed.

## F7 Multiple patients and other scripts (FSD §12)
- **Multiple patients:** two different patient names, two IDs or two ages on one document route it
  to **hold**, because the medications and allergies may belong to different people.
- **Other scripts:** Urdu/Arabic, Devanagari and similar text is flagged
  `language_not_supported:<script>` (mandatory review). Extraction is English-only.
- Roman Urdu is not detected, because it uses the Latin alphabet.

## F8 Reviewer UI (FSD §11)
- **Worklist** (`w`): To review / Reviewed / Audit samples. "Next document" is `n`.
- **Inline code change** with type-ahead search: the server accepts only codes from the ICD edition
  in force for that document. The reviewer's code becomes the first code, marked confirmed and
  `reviewer_selected`; the AI suggestion is kept as an alternative.
- **Shortcuts:** `a` approve (asks first), `h` hold, `r` reject, `/` results, `?` help. They are
  ignored while typing in a field.
- **Role-based order:** the pharmacist view shows alerts, then medications, then diagnoses; the
  coder view shows diagnoses first.
- **Accessibility:** dialogs are labelled, move focus inside, close with Esc and return focus.
  There are labels for every input, live regions for the routing status, a skip link and visible
  focus outlines. The CSV and printable-report buttons are on the review bar.

## F9 Retention (FSD §7)
- The retention settings existed but nothing applied them. `python -m src.storage.retention`
  now enforces `RETENTION_RESULT_DAYS` and `RETENTION_RAW_DOCUMENT_DAYS`:
  - It removes results, OCR text, originals and crops after the limit; the API returns 410.
  - Bytes still used by a newer document are kept.
  - `--dry-run` reports without changing anything, and each purge is audited.
- The audit trail is never edited. In production, `RETENTION_AUDIT_DAYS` must be 0 (keep) or at
  least six years (HIPAA 45 CFR 164.316(b)(2)(i)).

## F10 Docker and CI (FSD §10)
- **Docker:** `Dockerfile` (non-root, no auto-reload, health check, production settings, no
  secrets baked in) and `.dockerignore`, which keeps runtime data, PHI and tests out of the image.
- **Compose:** `docker-compose.yml` runs the agent with ClamAV and refuses to start without a JWT
  secret.
- **CI:** `.github/workflows/ci.yml` runs the tests, a `pip-audit` dependency scan and a CycloneDX
  SBOM.
- **Not built yet:** Docker is not installed on this machine, so the image has not been built or
  run. That needs one run on a machine with Docker.

## Other fixes
- `requirements.txt` lacked `python-docx` and `opencv-python-headless`; both are now pinned, along
  with PyYAML for the tests.

## Not done / needs a decision
- **Break-glass access:** everyone in a tenant can already read every document, so there is
  nothing to break into. It needs an access model the client defines (for example per site, per
  care team or restricted patients).
- **Audit trail in the database:** the file chain with an OS lock is safe on one host. Several API
  hosts need a database-backed chain, which ties into the open PostgreSQL decision.
- **MLLP listener for HL7 v2:** HL7 is accepted over HTTPS and by batch import. A TCP MLLP
  listener depends on the EHR integration list (open question).
- **Hold for multiple patients:** this is a routing choice made on clinical-safety grounds;
  please confirm it, or say whether mandatory review is enough.
- Still open from earlier phases: Phase E approval, the alert-precision definition (Q-E2-1),
  gold-set annotators, the handwriting/vision BAA, geography and regulator, external LLM use,
  PostgreSQL credentials, a licensed dose / indication source, and pharmacist and coder sign-off
  on the curated rules.
