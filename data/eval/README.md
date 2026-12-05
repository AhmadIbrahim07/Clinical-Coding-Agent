# data/eval

- `synthetic_fixture.jsonl`: 14 fictional records, annotated by an engineer and **not** clinically
  reviewed (`provenance: synthetic_fixture`). They only exercise the evaluation harness. Their
  metrics are not evidence of performance, and the harness report says so.
- `synthetic_v1.jsonl`: 300 **hard** synthetic records (`provenance: synthetic_generated`) for
  measuring changes to retrieval, assertion and safety logic. Regenerate it with
  `python -m src.evaluation.synthetic --profile hard --n 300`; the fixed seed is 2026, and a test
  checks that the file matches the generator. The baselines are in `reports/baseline.json`
  (FY2027 store) and `reports/baseline_stub.json` (stub catalogs, used by the CI gate).
- The expert gold set (`gold.jsonl`, at least 1,000 records) and `test_lock.json` will live here once
  annotation is done (see docs/ANNOTATION_GUIDELINE.md). Real records must be de-identified before
  they are placed here.

## synthetic_v1: how it is built

Edition: **ICD-10-CM FY2027**. Every date of service falls between 2026-10-01 and 2026-11-30, and
every gold code is checked against FY2027 (billable) by `tests/test_eval_hard_set.py`.

| Record kind | Share | What it tests |
|---|---|---|
| hard_dx | 32% | 2–3 diagnoses taken in turn from the challenge tables below |
| benign_pair | 15% | two drugs that no bundled interaction source lists and that are not duplicates; **no alert expected** |
| severe_alert | 15% | one planted DDI / allergy / renal / drug-disease conflict, taken from the curated rule files with their severity |
| combination | 10% | hypertension + CKD / heart failure, T2DM + CKD: the combination code goes on the HTN or DM line |
| drug_inferred | 8% | Metformin or Levothyroxine with no documented diagnosis: an E11.9 / E03.9 suggestion is expected, never coded as active |
| drug_inferred_control | 3% | same drugs with the diagnosis documented: no suggestion expected |
| control | rest | exact official wording, one routine drug, sometimes a missing frequency (must stay missing) |

Diagnosis challenge tags (on each gold diagnosis): `misspelling`, `abbreviation`, `paraphrase` (lay
wording that shares no word with the FY2027 title; checked by a test), `rare` (outside the
E11/I10/N18/J44 guideline families), `not_active` (negated, historical, family or possible), plus
`combination` and `control`.

**Labels are engineer-constructed and not clinically reviewed.** The tables are in
`src/evaluation/synthetic.py`. Label decisions (2026-12-04), with their ICD-10-CM Official Guidelines
for Coding and Reporting (OCG) basis:
- "sugar problem" -> E11.9. OCG I.C.4.a.2: when the type of diabetes is not documented, the default
  is type 2 (E11.-).
- Hypertension with CKD and/or heart failure written on separate lines -> I12.- / I11.0 / I13.0 on
  the hypertension line, with the CKD (N18.-) and heart-failure (I50.-) lines keeping their own codes.
  OCG I.C.9.a presumes a causal link between hypertension and heart or kidney involvement.
  T2DM + CKD -> E11.22, based on the "with" convention, OCG I.A.15.
- History mentions get the personal-history Z code (Z86/Z87), or for a past operation the status
  code (Z90.-), as a secondary, needs-review code, never as an active condition (assertion
  `historical`): "Past history of tuberculosis" -> Z86.11, "History of pulmonary embolism" -> Z86.711,
  "h/o peptic ulcer" -> Z87.11, "s/p appendectomy" -> Z90.49 (acquired absence of other specified
  parts of digestive tract). Never Z87.19 for the appendectomy: the note does not state appendicitis.
  These codes are scored by `history_zcode_recall` (reported, not gated), not by the active-coding
  ICD metrics.

Still needing a clinician or coder review:
- other paraphrases: "kidneys failing" -> N19, "seizures" -> R56.9, "mini stroke" -> G45.9
- the gold alert set: it lists only the planted alerts, so every other alert counts as a false
  positive (see `reports/alert_precision_analysis.md`)

**Unverified pair kept out of the benign set:** Paracetamol + Cetirizine. DDInter (a development
source) lists it as a moderate interaction, and the pipeline raises that alert. A pharmacist has
to decide whether it is a real interaction before it can be labelled either way.

Never edit labels to make the pipeline pass. A wrong label is fixed in the generator, with a reason.
