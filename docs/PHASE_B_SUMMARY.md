# Phase B summary (data / accuracy ceiling), 24 Nov 2026

**Status:** Phase B complete. On the real data stores, 162 tests pass and 8 are expected failures (`xfail`) for declared gaps. With the stub backend (a fresh clone with nothing built), 153 pass, 15 are skipped and 2 are expected failures. All 9 legacy test modules also pass when run on their own.

## Checklist
- [x] **B1 ICD-10-CM code store.** Builder: `src/terminology/ingest/icd10cm.py`. Store: `src/terminology/icd_store.py`. Edition registry: `src/terminology/icd_service.py`.
  - Three official CDC releases: FY2026 (1 Oct 2025 – 31 Mar 2026), the FY2026 April-1 update (1 Apr – 30 Sep 2026; no code changes) and FY2027 (1 Oct 2026 – 30 Sep 2027). Each has about 98k codes, with official billable flags from the order file.
  - Excludes1/2, Includes, Code first, Use additional code, Code also and 7th-character definitions are parsed from the tabular XML and inherited from category/section/chapter level.
  - Alphabetic Index entries are scored as essential words plus optional nonessential modifiers, so index defaults win: Type 2 DM → E11.9, Fever → R50.9.
  - Addenda change logs are loaded. The edition is chosen by date of service and jurisdiction (BRU-7). If no edition is in force, coding abstains and the document is flagged.
  - The local overlay (`data/terminologies/icd10cm_overlay.json`) carries abbreviations, curated SNOMED maps and specificity queries. Entries naming codes not in the edition are rejected.
  - WHO ICD-10 loads through the same interface from a ClaML file (`src/terminology/ingest/claml.py`, tested with a fixture). The WHO file itself must be supplied under WHO's terms.
  - Editions can be updated without a redeploy: `python -m src.terminology.ingest`, then `POST /v1/admin/terminology/reload`.
- [x] **B2 RxNorm.** Builder: `src/terminology/ingest/rxnorm.py`. Store: `src/terminology/rx_store.py`.
  - Source: NLM Current Prescribable Content of 2 Nov 2026 (no UMLS licence needed).
  - Brands, precise ingredients (PIN), multi-ingredient names (MIN) and clinical drugs resolve to their base ingredients. FDA SPL substance names are loaded as synonyms (e.g. "insulin aspart").
  - INN→USAN aliases and 73 local brands are checked against RxNorm at load time; anything invalid is rejected and reported.
  - The stub catalog stays only as the fallback/test fixture.
  - RxNav live calls are now off by default (`RXNAV_LIVE_ENABLED=false`). Before this change, `/v1/drugs/rxnav` sent drug names to NLM on every request.
- [x] **B3 DDInter** (your choice). Builder: `src/terminology/ingest/ddinter.py`. Adapter: `src/safety/interaction_sources.py`.
  - 1,531 of 1,909 DDInter drugs are mapped to RxNorm ingredients, giving 59,445 of 83,647 pairs. The 378 unmapped drugs are listed in the store (mostly drugs outside the US prescribable subset).
  - Only route qualifiers are stripped when mapping. Formulation qualifiers are not: NPH insulin is not mapped to regular insulin.
  - The composite adapter merges DDInter with the 9 label-cited curated rules. The highest severity wins and every source is cited.
  - DDInter's "Unknown" level becomes `moderate`, flagged "not graded".
  - Every curated rule now carries `source_reference` and `version`.
- [x] **B4 Candidate cut-off.** `ICD_MIN_CANDIDATE_SCORE` (0.60) and `ICD_MAX_CANDIDATES` (5) are configurable. If nothing passes the cut-off, the diagnosis stays uncoded and is flagged `no_code_candidate_above_threshold`. UTI no longer suggests E11.9.
- [x] **B5 Safety test pack.** `tests/fixtures/safety_pack/safety_pack_v1.json` has 31 cases (DDI, allergy, renal, dose, paediatric, plus negative controls), each with a reference. Runner: `tests/test_safety_pack.py`. Known gaps are `xfail(strict)`, so closing a gap forces the pack to be updated.

## Safety pack result (store backend)
Severe-case recall is **18/25 (72%)**. All 7 misses are declared known gaps:

| Case | Expected (reference) | Gap |
|---|---|---|
| GAP-001 tizanidine + ciprofloxacin | contraindicated (tizanidine label) | not in DDInter download |
| GAP-002 digoxin + amiodarone | major (digoxin label) | not in DDInter download |
| GAP-003 lithium + ibuprofen | major (lithium label) | not in DDInter download |
| GAP-004 sildenafil + isosorbide mononitrate | contraindicated (sildenafil label) | not in DDInter; curated rule names nitroglycerin only |
| GAP-005 sertraline + linezolid | major (linezolid label) | not in DDInter download |
| GAP-006 methotrexate + trimethoprim | major (methotrexate label) | not in DDInter download |
| PED-002 paediatric paracetamol overdose by weight | major | weight-based dosing is task C4 |

Two more cases are caught but under-graded: DDInter says *major* where the label says *contraindicated* (DDI-007 colchicine + clarithromycin, DDI-008 itraconazole + simvastatin). BO-3 (≥95% recall) is **not met**.

## Licensing / data notes
- DDInter: **CC BY-NC-SA 4.0, non-commercial**. A commercial deployment needs a licensed source or DDInter's permission. The licence is recorded in the store and cited on every DDInter alert.
- RxNorm Prescribable has no ATC data. ATC codes exist only for the 25 knowledge-base drugs.
- Dose limits, renal thresholds and indications exist only for 25 drugs and are **unverified demo values**, labelled as such (`verification_status`). The contraindication (6) and allergy-class (4) rules are still curated stubs.
- `data/raw/` (downloads, 166 MB) and `data/build/` (stores, 250 MB) are git-ignored. Sources, URLs and SHA-256 checksums are in `data/terminologies/sources.json` and `data/build/manifest.json`.
- Stub fix: the stub mapped the brand "Sorhitrate" (Sorbitrate) to nitroglycerin; it is isosorbide dinitrate. That brand is excluded.

## Other changes
- Bug caught and fixed during Phase B: shell escaping had written the `` word boundaries in the new diagnosis-abbreviation patterns as backspace bytes. Expansion such as COPD → "Chronic obstructive pulmonary disease" silently never matched. Fixed, and a test now scans all source and data files for control bytes.
- Index terms of the form "X or Y" ("Fibrillation, atrial or auricular") treat Y as an alternative, so Atrial fibrillation → I48.91 and Acute bronchitis → J20.9.
- Safety alerts are now sorted most-severe first.
- `versions` and `/health` report the editions actually loaded (e.g. `ICD-10-CM FY2027`, `RxNorm 2026-11-02`, DDI source versions).
- `CodeCandidate` gained `code_system_version` and `billable`. `NormalizedMedication` gained `ingredient_rxcuis`.
- `process_document()` takes optional `date_of_service` and `jurisdiction`. When the date of service is missing, the document is flagged `date_of_service_not_documented`.
- Use-additional-code flags come straight from the official notes, and many of those notes are "if applicable" (e.g. tobacco exposure). They push documents to mandatory review and are advisory; C3 should refine them.
