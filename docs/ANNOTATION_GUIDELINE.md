# Annotation guideline: gold set for evaluation (E2)

Audience: certified medical coders and clinical pharmacists who annotate records, and the
adjudicator. Version 0.1 (draft, needs sign-off by the coding lead and the pharmacy lead).

## 1. Purpose and scale

The gold set measures the system against the acceptance targets (ICD accuracy, alert recall and
precision, extraction F1, calibration, OCR error rate, fairness). It is not used to train rules.

| Requirement | Value |
|---|---|
| Records | 1,000 or more, de-identified before annotation |
| Annotation | Every record annotated independently by two annotators |
| Agreement | Cohen's kappa 0.8 or more for assertion, 3-character code and full code; disagreements adjudicated |
| Split | 70 / 15 / 15 train / dev / test, grouped by patient **and** prescriber (no leakage) |
| Test set | Locked (hash per record) before any evaluation; never used for tuning or calibration |
| Strata | age band, sex, language, handwriting quality, specialty, site; at least 30 records per group to report a fairness gap |

Annotators must not see the system's output for a record before annotating it.

## 2. Record format

One JSON object per line (`src/evaluation/schema.py` validates every field):

```json
{"record_id": "g-000123", "patient_key": "pt-8f2c", "doctor_key": "dr-19aa", "provenance": "expert_gold",
 "date_of_service": "2026-10-24",
 "strata": {"age_band": "65+", "sex": "F", "language": "en", "handwriting_quality": "printed",
            "specialty": "cardiology", "site": "site_a"},
 "text": "<de-identified note or the reference transcript of a scan>",
 "file": "scans/g-000123.png",
 "diagnoses": [{"text": "Atrial fibrillation", "code": "I48.91", "assertion": "present"}],
 "medications": [{"text": "Tab Warfarin 5mg OD", "generic_name": "Warfarin", "dose_value": 5, "dose_unit": "mg",
                  "doses_per_day": 1, "route": "oral", "duration_days": null, "is_prn": false}],
 "expected_alerts": [{"alert_type": "drug_drug_interaction", "min_severity": "major", "drugs": ["Warfarin", "Ibuprofen"]}],
 "annotators": ["coder-07", "pharm-03"], "adjudicated": true}
```

- `patient_key` and `doctor_key` are pseudonyms. They only keep one patient's or one prescriber's
  records in the same split; they must not be derivable from real identifiers.
- `text` is required. For scanned records it is the reference transcript, typed exactly as
  written (including misspellings), and `file` points to the image or PDF.
- Spans are written as the exact text. If the same text occurs twice, give `start` and `end`
  character offsets; the loader rejects ambiguous spans.

## 3. Diagnoses

- Mark every condition, symptom or finding written in the document, including negated, ruled-out,
  historical and family-history mentions. The span is the shortest text that states the condition
  ("Type 2 diabetes mellitus with CKD stage 3", not the whole line with numbering).
- `assertion`: `present`, `absent` (negated: "no", "denies", "ruled out"), `possible` (suspected,
  "rule out", "?"), `conditional`, `hypothetical`, `historical` ("h/o", "past history of", resolved),
  `family` ("family history of").
- `code`: the single ICD-10-CM code a certified coder would assign from **this document alone**,
  using the edition in force on the date of service, the Official Guidelines and the tabular
  conventions (Excludes1, code first, use additional code, combination codes).
  - Give a code only for `present` diagnoses. Leave `code` empty for any other assertion.
    Uncertain diagnoses are not coded in outpatient records (OCG Section IV.H).
  - Choose the most specific code that the documentation supports. Do not assume details that are
    not written. If the documentation supports only an unspecified code, use it.
  - Do not add diagnoses that are not written, even when a drug implies one (for example,
    metformin without a diabetes diagnosis).
  - Additional codes required by "use additional code" notes are out of scope for v0.1. Record
    them in `notes`.

## 4. Medications

- One entry per prescribed drug line. The span is the full prescription line as written.
- `generic_name`: the RxNorm ingredient name (Acetaminophen, not Paracetamol; Albuterol, not
  Salbutamol). Combination products list ingredients joined with " / ".
- `dose_value` and `dose_unit`: the strength per unit as written (250 for "250mg/5ml").
  Units are mg, mcg, g, mL, unit or IU.
- `doses_per_day`: administrations per day as written (OD 1, BD 2, TDS 3, QID 4, HS 1,
  1-0-1 2). **Null when the frequency is not written.** PRN or SOS without a stated maximum is
  null, with `is_prn: true`.
- `route`: oral, sublingual, topical, inhalation, subcutaneous, intramuscular, intravenous, rectal,
  ophthalmic, otic or nasal. Tablets, capsules and syrups imply oral. Otherwise, if no route is
  written or implied, leave it null.
- `duration_days`: as written ("x 5d" 5, "x 2 weeks" 14). Null when not written.
- Never correct the prescriber. A wrong dose is annotated as written, and the alert goes in section 5.

## 5. Expected alerts (pharmacist)

List every alert that a clinical pharmacist would want raised for this record, with:
- `alert_type`: one of `drug_drug_interaction`, `drug_allergy`,
  `drug_disease_contraindication`, `renal_dose_adjustment`, `hepatic_dose_adjustment`,
  `maximum_dose_exceeded`, `therapeutic_duplication`, `geriatric_risk_beers`,
  `pregnancy_lactation_risk`, `high_alert_medication` or `look_alike_sound_alike`;
- `min_severity`: the lowest severity that is clinically acceptable (minor, moderate, major or
  contraindicated);
- `drugs`: the RxNorm ingredient names involved.

Base each alert on the record's own facts (age, eGFR, allergies, diagnoses) and on a cited source
(FDA label, BNF, Beers 2023, a licensed interaction database). Put the source in `notes`.

Severe-alert recall is computed over `major` and `contraindicated` entries. Alert precision is
the share of system alerts that match an entry. Informational flags you do not want shown should
therefore not be listed. See open question Q-E2-1.

## 6. Strata

| Field | Values |
|---|---|
| `age_band` | 0-17, 18-39, 40-64, 65+ |
| `sex` | F, M, X (as recorded) |
| `language` | ISO 639-1 code of the main language (en, hi, ...); `mixed` for code-mixed text |
| `handwriting_quality` | printed, typed, hand_clear, hand_poor |
| `specialty` | prescriber specialty (free list agreed with the site) |
| `site` | pseudonymous site id |

## 7. Process

1. De-identify the records. Check them manually for remaining identifiers (the automated
   de-identifier is not validated).
2. Two annotators label each record independently.
3. Run agreement: `src/evaluation/agreement.py` (`agreement_report`). If kappa is below 0.8 on any
   axis, review the guideline with both annotators before continuing.
4. The adjudicator resolves every disagreement and sets `adjudicated: true`.
5. Lock the test split: `python -m src.evaluation.harness lock gold.jsonl --lock data/eval/test_lock.json`.
   The lock file is version-controlled. Changing a locked test record makes evaluation fail.
6. Tune and calibrate only on train and dev: `python -m src.evaluation.harness calibration-rows ...`
   then `python -m src.coding.calibration fit ...`.
7. Report on the test split: `python -m src.evaluation.harness run gold.jsonl --split test --lock ...`.

## 8. Open questions

- **Q-E2-1:** Should alert precision (BO-4, 70%) count minor informational flags (controlled
  substance, ISMP high-alert, look-alike/sound-alike)? The harness reports both
  `alert_precision` (all alerts) and `alert_precision_moderate_plus`.
- **Q-E2-2:** Which sites, specialties and languages will be sampled, and in what proportions?
- **Q-E2-3:** Who provides the annotators and the adjudicator, and under what data agreement?
