# Phase A summary (safety bugs), 24 Nov 2026

**Status:** Phase A complete. 88 tests pass (`python -m pytest tests -q`). That is the 27 legacy tests, the 18 Appendix A regression tests and 43 new tests in `tests/test_phase_a_extra.py`. All 9 legacy modules also pass when run with `python -m tests.<name>`. There is no `eval(` or `exec(` anywhere in `src/`.

## Checklist
- [x] **A0** Added `tests/test_regression_review.py` (all 18 failed on the old code), plus `requirements.txt` (pinned), `.gitignore`, and `tests/conftest.py` so test runs write audit records to a temp dir.
- [x] **A1** Rewrote `src/nlp/assertion.py`. Triggers are now detected inside the entity phrase as well as before it, scope ends ConText-style, pseudo-triggers are handled, and "cannot be ruled out" counts as possible. New `src/nlp/compound.py` splits lines on `and` `,` `;` `/` but keeps qualifiers together ("T2DM with CKD", "Diabetes mellitus, type 2", "h/o"). Parts after `,`/`or` inherit the previous assertion and are flagged. A part after `and` keeps its own assertion; if the part before it was negated, it is flagged `assertion_scope_ambiguous` for review.
- [x] **A2** FHIR Conditions follow the assertion:
  - present: active / provisional
  - historical: inactive
  - absent, family, uncertain (under the default policy) and `suggested_not_documented`: not exported

  `verificationStatus` display now matches its code. SNOMED coding is added. `reasonReference` points only to the condition that matched the indication.
- [x] **A3** New `src/nlp/allergy.py`. It detects allergy statements anywhere, splits multiple allergens, and captures reaction and severity. It records `allergy_status` as `documented`, `nkda` or `not_documented`; `not_documented` raises the `allergy_status_not_documented` review flag. Allergy checks match on word boundaries and drug ingredients, and also catch a direct same-drug allergy.
- [x] **A4** New `src/nlp/units.py` (UCUM conversion). The max-dose check converts g/mg/mcg, multiplies by tablet counts and schedules, and reads doses written in words. A unit that cannot be converted raises a `dose_unit_unverifiable` alert and holds the document. Renal checks no longer depend on the dose unit.
- [x] **A5** New `src/nlp/frequency.py`. Frequency is never defaulted. Supported forms: `1-0-1`, `1+0+1`, q8h, "every 8 hours", "x times a day", morning/night, PRN/SOS, STAT, weekly. Each maps to FHIR Timing. A missing frequency or dose holds the document. Quantity is no longer derived from duration.
- [x] **A6** `strip_list_marker()` strips only leading list markers. It is used for diagnosis, medication, allergy, investigation and advice lines.
- [x] **A7** New `src/nlp/text_utils.py` with `has_term`, `drug_matches` and `drug_ingredients`. These replaced the bare substring checks in the reranker, med-inference, DDI, allergy, contraindication, Beers, guideline, rule-engine flag mapping, indication and gender code. The reranker now considers only codable diagnoses, and does not apply E11.22 to type 1 diabetes.
- [x] **A8** Rewrote `src/audit/logger.py`:
  - all stored fields are hashed, and verification recomputes every hash (`verify_integrity_detailed()` reports the first bad sequence)
  - thread lock plus OS file lock (tested with 4 processes)
  - random genesis record
  - blank lines tolerated; a corrupt last line fails closed
  - `eval` removed; `AUDIT_CHAIN_ENABLED` removed

  Pipeline audit records hold the input and output SHA-256, versions and alert ids.
- [x] **A9** Routing in `orchestrator.route()` puts a document on `hold_verify_prescriber` for an unresolved drug, missing dose or frequency, unverifiable dose unit, low parse confidence, or uncertain OCR tokens. Fuzzy drug matches are never auto-applied; they are offered as `normalization_candidates`. Indication is `unknown` for drugs not in the knowledge base. Per-chapter thresholds are set with `CODE_CONFIDENCE_THRESHOLDS`. The risk classes in `MANDATORY_REVIEW_RISK_CLASSES` always get mandatory review. Each result carries `routing_reasons`.
- [x] **A10** `override_reasons[alert_id] = {reason_code, justification}` is required for every severe alert on accept. Comments alone do not count, and unknown alert ids give 422. Upload checks the file type by magic bytes (415 if not allowed) and rejects files over 25 MB (413). Images and PDFs return `422 {"status": "ocr_unavailable"}`, and the pipeline never runs on placeholder text.
- [x] Extra: a basic prompt-injection guard (`src/nlp/injection.py`). Instruction-like lines are blanked from extraction and flagged `instruction_like_content_detected`. The full defence is task C7.

## API / schema changes (all additive unless marked)
- **Changed:** `ReviewAction.override_reasons` was `Dict[str, str]` and is now `Dict[str, OverrideReason]`. The frontend has been updated to match.
- **Changed:** `NormalizedMedication.frequency`, `frequency_standardized` and `route` can now be `None` (they used to default to QD and oral). `dose_form` is `None` when it isn't written.
- **Changed:** `/v1/documents/upload` returns 422 / 413 / 415 as described above. `intake_metadata.mean_confidence` is `None` when OCR didn't run.
- **Changed:** `/v1/drugs/normalize` still returns fuzzy matches, now with `match_type: "fuzzy"` and `requires_confirmation: true`.
- **Added to `PipelineResult`:** `allergy_records`, `allergy_status`, `review_flags`, `routing_reasons`.
- **Added to `CodedDiagnosis`:** `concept_text`, `assertion_trigger`.
- **Added to `NormalizedMedication`:** `units_per_dose`, `doses_per_day`, `daily_units`, `timing`, `parse_flags`, `normalization_candidates`, `risk_class`, `matched_diagnosis_id`.
- **Added to `AlertType`:** `dose_unit_unverifiable`.
- **Added to `/v1/audit/logs`:** `integrity_detail`.
- FHIR: Condition `verificationStatus` is always `provisional`, and AllergyIntolerance is `unconfirmed` and tagged, until a human reviews it. NKDA is exported as SNOMED 409137002.

## Changed existing test (rule 7)
`tests/test_api.py::test_submit_document_and_review` used to accept a document with severe alerts using only `comments`. BRU-4 forbids that. The test now asserts that comments alone return 422, and submits a reason for each alert.

## Data added (please confirm)
- `rxnorm.json` now gives Warfarin `high_alert` (source: ISMP ambulatory list) and Tramadol `controlled` (US DEA Schedule IV, 79 FR 37623) plus `high_alert`. The controlled-substance flag is US-specific; see open question 1.

## Audit log migration
The old `audit_logs/audit_chain.jsonl` used the v1 format, which can't be verified. It was archived unchanged as `audit_logs/audit_chain.legacy-v1-20261124T114404Z.jsonl`; the new chain's genesis record references it by SHA-256.

## Known limitations deferred to later phases
- Junk low-ranked ICD candidates still appear (B4).
- I12.9 is not yet stage-aware (C3).
- Indication matching still uses fuzzy token-set similarity (C2).
- When there is no `Rx:` header, the medication fallback scans every line (C1).
- The UI uses one justification for all severe alerts; the API already requires one entry per alert id (D4).
- `feedback/store.py` still calls `utcnow()`; it wasn't touched in Phase A.
- README claims were corrected (Safe Harbor 18, "full" ICD, RAG, OCR upload), and a limitations section was added.
