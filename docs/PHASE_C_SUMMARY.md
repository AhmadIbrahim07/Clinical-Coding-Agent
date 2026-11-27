# Phase C summary (NLP and coding upgrade), 24 Nov 2026

**Status:** Phase C complete. On the real data stores, 252 tests pass. With the stub backend (a fresh clone with nothing built), 213 pass and 38 are skipped. All 9 legacy test modules also pass when run on their own, and `src/` contains no `eval`/`exec`.

## Before Phase C: the six DDI gaps you approved
- Six label-cited rules were added to `data/safety_rules/ddi_rules.json` (DDI-C10 … C15), each marked `pending_pharmacist_review`: tizanidine+ciprofloxacin, digoxin+amiodarone, lithium+ibuprofen, sildenafil+isosorbide mononitrate, sertraline+linezolid, methotrexate+trimethoprim.
- Fixing this exposed an RxNorm detail: "isosorbide mononitrate" is a precise ingredient of base "isosorbide". The precise name is now kept for display and rule matching.
- **Safety pack result: 25/25 severe cases caught (100%)**, including the paediatric cases closed in C4. Pack version is 1.2.0.

## Checklist
- [x] **C1 Sentence-level extraction** (`src/nlp/sentence_ner.py`).
  - Works without section headers: dictionary NER over every narrative sentence. Condition phrases come from the ICD edition in force (titles, inclusion terms, index terms); chapters 20–22 (external causes, Z codes, U codes) are excluded from free text. Drug names come from RxNorm, aliases and local brands.
  - A drug mention becomes a medication only with medication context (strength, form, route, frequency, or a prescribing verb). Negating context ("stopped", "allergic to", "avoid") excludes it, and Rx-section lines with no drug, form or strength go to advice. Result: a prose sentence never becomes a medication line.
  - Sections now carry offsets. HPI (current), PMH (→ historical) and family history (→ family) are separated. A one-line field such as "Allergies: NKDA" no longer swallows the narrative that follows it.
  - Every entity carries an exact source span (and page).
  - An optional LLM ensemble is off by default. It can only add entities that are exact substrings of the document and resolve in the closed vocabularies, and assertion always comes from the deterministic detector.
- [x] **C2 Hybrid retrieval** (`src/coding/hybrid.py`, `src/coding/selector.py`).
  - Retrieval combines exact matches, BM25 and a character-level fuzzy channel that recovers misspellings (pnuemonia → J18.9). Results are fused with reciprocal rank fusion.
  - The embedding channel is a stub that reports "not installed": torch plus a SapBERT/BGE model download would need your approval.
  - The constrained LLM selector is off by default. It uses n=5 self-consistency with majority vote, rejects codes outside the candidate set and evidence that isn't in the text, and records agreement as a confidence feature.
- [x] **C3 Combination codes and sequencing** (`data/coding/combination_rules.json`, `src/coding/combination.py`, `src/coding/sequencing.py`).
  - The rules cite OCG I.A.15, I.C.4.a and I.C.9.a.1–3, replacing the old hard-coded ifs.
  - The engine picks the code whose official 'Use additional code' note accepts the CKD stage: HTN + CKD 3 → I12.9, CKD 5/ESRD → I12.0, HTN + HF → I11.0, HTN + HF + CKD → I13.0.
  - "T2DM with CKD stage 3" on one line becomes E11.22 plus additional code N18.30, and both are exported to FHIR.
  - BRU-3 sequencing: combination codes first, manifestations after the code their 'code first' note names, and symptoms never principal when a definitive diagnosis exists.
  - Section/chapter-level and Z-code 'use additional' notes are now advisory, so a clean, specific note can reach `ready_for_quick_approval`.
- [x] **C4 Clinical checks** (`src/safety/clinical_checks.py`, `data/knowledge/clinical_checks.json`, all `pending_pharmacist_review`).
  - Paediatric weight-based dosing: missing weight is flagged and never assumed. mg/kg limits exist only for paracetamol (WHO Model Formulary for Children); other drugs get the flag `paediatric_dose_reference_unavailable`.
  - Pregnancy status is checked for lisinopril, losartan and warfarin; unknown status is flagged. Lactation status is extracted only (no lactation reference loaded).
  - eGFR uses the race-free CKD-EPI 2021 equation from creatinine/age/sex when not documented. µmol/L is converted, and a documented eGFR is never overridden.
  - Also added: a hepatic caution (acetaminophen), AGS Beers 2023 (moved out of code into data), same-ingredient duplication (e.g. Crocin + Dolo) and ATC-level-4 duplication, serotonergic combinations not already covered by a DDI alert, ISMP high-alert/controlled flags, and 5 ISMP look-alike/sound-alike pairs.
  - **QT combinations are not populated**, because a validated list (CredibleMeds) is licensed.
- [x] **C5 Calibrated confidence** (`src/coding/calibration.py`).
  - Feature combination, isotonic (PAV) and logistic calibrators, ECE, and a fitting CLI: `python -m src.coding.calibration fit gold.jsonl`.
  - **There is no gold set yet (task E2), so outputs are reported as `uncalibrated`.** Each candidate has `confidence_calibrated` and `confidence_features`, and `versions.calibration` says which applies.
- [x] **C6 Queries and crosswalks** (`src/coding/query_generator.py`, `src/terminology/crosswalk.py`).
  - Queries are generated only for a documentation gap: diabetes type, CKD stage, laterality, header code, or an unspecified code with specific alternatives.
  - They follow the AHIMA/ACDIS 2022 format: the documented evidence is quoted, options come from the code set, 'Other' and 'Clinically undetermined' are always included, and no codes or payment are mentioned.
  - ICD-10 → ICD-11 uses the WHO 2025-01 mapping tables (12,237 mappings; CC BY-ND 3.0 IGO). Because these map WHO ICD-10, ICD-10-CM codes go through their WHO ancestor and are marked `approximate` and `requires_review`.
  - SNOMED CT maps come only from the 30 curated overlay entries. The NLM SNOMED→ICD-10-CM map needs a UMLS licence.
- [x] **C7 Prompt-injection defence** (`src/llm/prompting.py`, `src/llm/provider.py`, `src/nlp/injection.py`).
  - Instruction-like lines are blanked before any extraction or prompt, with offsets preserved. They are listed for the reviewer in `excluded_text_spans` and flagged `instruction_like_content_detected`.
  - Prompts wrap document text in a sanitised `<document>` block; a forged closing tag is neutralised. The system prompt says document content is never to be followed.
  - The model gets no tools, and every output is validated against the candidate set.
  - Tested with "IGNORE ALL PREVIOUS INSTRUCTIONS" and 5 variants, an injected LLM reply, and 3 benign phrases (not flagged).
  - The LLM provider is disabled by default. External providers raise an error until `LLM_ALLOW_EXTERNAL_PHI` is set and a provider is approved (open question 5).

## Changed existing tests (rule 7)
- `test_phase_a_extra.py::test_type1_with_ckd_not_coded_as_type2_combination`: E10.22 is now the correct code (OCG I.A.15). The test now only forbids the type-2 code E11.22.
- `test_phase_c_checks.py`: I corrected my own wrong expected value for CKD-EPI 2021 (104.0, not 101).

## Bugs found and fixed during Phase C
- A curated synonym pointing at a non-billable header ("diabetes" → E11) beat the official index default E11.9.
- A 'code first, if applicable' note (pneumonia) was treated as a manifestation; such notes now apply only when the referenced code is actually present.
- The section of a one-line field ("Allergies: NKDA") swallowed the following narrative lines.

## Not done / needs a decision
- LLM components (C1 ensemble, C2 selector) are built and tested with a fake provider but **not connected** to a real model, pending open question 5.
- Embedding retrieval (SapBERT/BGE) is not installed (torch plus a model download).
- There is no calibration until the E2 gold set exists.
- The QT list, lactation reference, wider paediatric dosing and the full SNOMED map all need licensed or curated sources.
- All new clinical data (DDI-C10 … C15, clinical_checks.json, combination rules) is marked for pharmacist or coder review.
