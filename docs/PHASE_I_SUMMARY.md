# Phase I summary: pharmacist-reviewed drug knowledge base

Status: awaiting approval.

## Client decisions (26 Nov 2026)
- **Production:** a knowledge base built from free US sources may be used in production, but only
  rules signed off by a named, US-licensed pharmacist apply (class `pharmacist_reviewed`). This
  changes the 25 Nov rule that only a licensed knowledge base is allowed.
- **Uncovered drugs:** a drug without completed review is flagged, and the document needs a
  pharmacist's review.
- **First drugs:** the top 300 ingredients from AHRQ MEPS.
- **DDInter:** development only; its licence is CC BY-NC-SA, non-commercial.

## How it works
1. **Which drugs** (`python -m src.knowledge rank-meps`):
   - **Data:** the AHRQ MEPS 2023 Prescribed Medicines file (HC-248A, public domain); 192,275
     fill records.
   - **Ranking:** fills are weighted to national totals, and combination products credit each
     ingredient.
   - **Result:** 300 ingredients in `data/knowledge/drug_list_meps2023.json`.
   - **Unmapped:** 154 drug names, 8.5% of weighted fills, nearly all class names that MEPS uses
     for confidentiality. They are listed in the file, not guessed.
2. **Fetch** (`... fetch`):
   - **FDA labels:** for each drug, openFDA returns the newest 50 human prescription labels, and
     only single-ingredient labels are kept.
   - **MED-RT:** relations from NLM RxClass.
   - **Cache:** everything is cached in `data/raw/knowledge/` (232 MB, not committed), with the
     URL, time and SHA-256 of the full response.
   - **Content:** the requests contain drug names only.
   - **Result:** 300 drugs, 9,505 labels and 2,577 MED-RT relations. 38 drugs, mostly OTC
     products, vitamins and contraceptive components, have no single-ingredient prescription
     label.
3. **Extract candidates** (`... import`): deterministic, with no LLM.
   - **Kinds:** max daily dose, renal threshold, interaction, contraindication, indication,
     pregnancy and lactation.
   - **Evidence:** each candidate carries the source sentence, the section, a DailyMed link and
     the label version.
   - **Values:** a value is proposed only when the source states exactly one. If sources disagree,
     the values found are listed for the pharmacist to choose from. If the source states none, the
     pharmacist enters one or rejects.
   - **Interactions (ONC):** the high-priority list from Phansalkar et al. 2012, Table 2, is
     transcribed in `data/knowledge/sources/onc_high_priority_ddi_2012.json` with a citation and
     expanded to ingredient pairs.
     - **Not encoded:** the QT pair, because its member list (CredibleMeds) is licensed.
     - **Not resolved:** six withdrawn or non-US drugs (indinavir, saquinavir, telithromycin,
       ticlopidine, ergonovine, moclobemide). They are reported.
4. **Review** (UI: **Knowledge review**, or `/v1/knowledge/...`):
   - **Who:** an admin registers each pharmacist reviewer with name, state and licence number.
     Only active registered reviewers holding the pharmacist role can decide.
   - **Checks:** values are validated per kind; ICD-10-CM codes must exist in the loaded edition.
   - **Audit:** every import, decision, file sign-off and completion is in the audit chain.
   - **Finishing a drug:** the pharmacist marks the drug's review complete. This is refused while
     items are pending.
   - **Source updates:** if a re-import finds changed evidence for a decided rule, a new pending
     version is created. The old rule stays in force until the new version is decided.
5. **Use:**
   - **Development:** approved rules apply on top of the development knowledge.
   - **`pharmacist_reviewed`:**
     - Only approved rules apply, and DDInter is off.
     - The four curated JSON files (DDI overlay, contraindications, allergy cross-reactivity,
       clinical checks) apply only when signed off. A sign-off is bound to the file's SHA-256, so
       any edit voids it.
     - Unsigned files and drugs without completed review are flagged. Such documents can be
       accepted only by a pharmacist.
     - Production refuses to start without an active reviewer and at least one covered drug.
   - **Alerts:** alerts from approved rules cite the source and the reviewing pharmacist.

## First import (local PostgreSQL, 26 Nov 2026)
3,712 pending candidates. None is approved yet, because there is no registered pharmacist.

| Kind | Candidates | Value proposed | Pharmacist must enter or choose |
|---|---|---|---|
| Indication (MED-RT) | 1,417 | 1,417 | 0 |
| Contraindication (MED-RT) | 890 | 890 | 0 |
| Drug interaction | 562 | 435 | 127 |
| Max daily dose | 468 | 43 | 425 (21 with values to choose from) |
| Pregnancy | 218 | 0 | 218 |
| Lactation | 120 | 0 | 120 |
| Renal threshold | 37 | 30 | 7 |

**What a pharmacist should know:**
- **Dose limits:** most labels state no maximum daily dose in a form a rule can read. The values
  that were found match the labels, for example:
  - metformin: 2,000 mg extended-release and 2,550 mg immediate-release (offered as a choice);
  - amlodipine: 10 mg;
  - acetaminophen IV: 4,000 mg.
- **Pregnancy and lactation:** these are always the pharmacist's call. The label text is shown;
  no severity is proposed.
- **Contraindications:** MED-RT `ci_with` terms are broad (for example "Liver Diseases"). They
  match the diagnosis text by word boundary. ICD-10-CM codes can be added during review.
- **Workload:** a realistic estimate is 1–2 minutes per candidate, about 60–120 pharmacist hours
  for the 300 drugs. Indications are low risk and quick.

## Bug found by the real import, then fixed (test-first)
Labels that state weight-based limits ("maximum total daily dose of 75 mg/kg") were read as flat mg
values.
- **Fixed:** mg/kg and mg per m² values are never read as a mg limit. Per-dose amounts ("600 mg
  three times daily"), drug-interaction dose caps and paediatric-only sentences are skipped.
- **Recognised now:** more phrasings, such as "up to a maximum of 2000 mg once daily" and "maximum
  total daily dosage of".
- **Evidence:** the quoted evidence is now centred on the matched words; some labels have very
  long unpunctuated sentences.

## Tests
- **Results:** 605 passed, 5 skipped (the opt-in live-service tests).
- **New tests:** `tests/test_phase_i_importers.py` (25) and `tests/test_phase_i_review.py` (15).
- **Changed tests:** none. Existing behaviour in development mode is unchanged.

## Your local setup
- **Server:** it runs on PostgreSQL with the 3,712 candidates loaded.
- **Database upgrade:** I re-ran `pg_admin init` so the restricted login can use the new tables.
  Repeat this after each upgrade.
- **Demo account:** `demo.reviewer` holds the pharmacist role, so it can view the queue. Its
  decisions are refused until an admin registers a real pharmacist.

## Not done / needs you
- **Reviewers:** a named US-licensed pharmacist is needed (or several). A second-reviewer rule is
  not built; tell me if the client wants one.
- **LactMed:** not imported yet. Lactation candidates show the FDA label's lactation section only.
- **ICD codes for contraindications:** codes are not proposed automatically, because MeSH-to-ICD
  mapping isn't one-to-one. The reviewer can add them.
- **Combination products:** dose limits are per ingredient and are not applied to combinations.
- **Refresh:** re-run `fetch --refresh` and `import` periodically. Label changes create new
  pending versions.
