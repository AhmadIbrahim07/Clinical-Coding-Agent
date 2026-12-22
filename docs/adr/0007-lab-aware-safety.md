# ADR 0007: Lab-aware safety

Status: accepted for development, 2026-12-22. Every clinical rule here is **pending pharmacist review**.

## Context
The pipeline read only eGFR, creatinine and HbA1c. Other lab lines were flagged and sent notes to review, and no rule
used potassium, INR, sodium, ALT/AST or a pregnancy test. Related findings also gave several alerts, each needing its own
override.

## Decision

### Reading lab values (`src/nlp/labs.py`, `data/knowledge/lab_analytes.json`)
- Potassium, sodium, creatinine, eGFR, CrCl, glucose, HbA1c, INR, ALT, AST, platelets, haemoglobin, QTc, pregnancy test.
- A value counts only next to a label on a word boundary. Doses ("KCl 600 mg"), targets ("target INR 2-3"), conditions
  ("if K > 5.5"), other specimens ("urine sodium") and reference ranges are not results.
- Outside every plausible range: kept, flagged, not used. Several different values: note goes to review and the more
  dangerous value is used.
- **D1, missing unit.** Used only when exactly one unit is physiologically plausible, and shown as "unit inferred". Two
  plausible units: flagged, not used. `LAB_UNIT_INFERENCE=false` never infers. The plausible ranges are unsourced.
- A lab line counts as "used" (I14) only when a rule reads that analyte. A second, unread result keeps the line flagged.
- A line that holds only results is never read as a diagnosis or a drug.

### Rules (`src/safety/lab_checks.py`, `data/knowledge/lab_rules.json`)
Deterministic. Each label citation carries its DailyMed set id, label date, section and a verbatim quote, read through
openFDA on 2026-12-22 (one current label per drug). The file is ignored in `pharmacist_reviewed` mode until signed off.

| Rule | Severity |
|---|---|
| **D2** Potassium > 5.0 with a potassium-raising drug | Severe at 5.5 or more, or at 5.1-5.4 with two such drugs, a supplement or potassium-sparing diuretic, or eGFR 50 or less. Otherwise moderate. Contraindicated only where the label says so |
| INR > 4 on warfarin | Major; NSAIDs, antiplatelets and other anticoagulants are named in it |
| **D3** INR 2.0 or more on a DOAC, no warfarin | Moderate note: INR does not measure the effect. Never a bleeding alert |
| INR 2.0 or more with an NSAID only | Moderate |
| Sodium < 125 / 125-129 with an SSRI or thiazide-type diuretic | Major / moderate |
| ALT or AST: isoniazid, amiodarone > 3 x ULN; ketoconazole ALT > ULN; others 3 x ULN or more | Major; moderate; moderate |
| Renal: eGFR or CrCl, whichever the label uses, saying starting or maintenance dose | As before, or as the label says |
| Pregnancy: documented, or a positive test | Per drug (21 drugs) |

- CrCl is calculated (Cockcroft-Gault, actual body weight) only from documented age, sex, weight and creatinine. When only
  the other measure is known it stands in and the alert says so. For a severe CrCl rule the lower of CrCl and eGFR decides.
- **Abnormal labs** add a neutral clinician query that names no condition. A lab value never creates a diagnosis or code.
- A potassium chloride label read for this release says "avoid" with potassium-sparing diuretics, not "contraindicated",
  so potassium chloride alone is major (accepted by the user).

### One alert per issue (`src/safety/merge.py`)
- **D5.** Findings of one named issue become one alert with one override: hyperkalaemia, bleeding, pregnancy, liver,
  low sodium, and renal risk per drug. Severity is the highest of the parts. `covers` lists every part with its rule,
  severity and source, and the audit entry records them. This replaces the RB-20 rule inside a named issue only.
  An alert without a named issue never joins another.
- **D4.** A drug's ISMP high-alert flag is shown inside its first action-required alert, otherwise on its own. A flag that
  also says "controlled substance" is never folded.
- A severe hyperkalaemia alert with a potassium value is shown first.
- The same function serves the pipeline, `/v1/safety/check` and CDS Hooks.

## Not verified (engineering defaults for a pharmacist to confirm)
| Item | Default |
|---|---|
| INR value that triggers the DOAC note, and the NSAID-only alert | 2.0 |
| ALT/AST threshold for statins, valproate, methotrexate, paracetamol | 3 x ULN, moderate, never severe |
| ULN when the note gives no range | 40 U/L |
| Severity given to each sodium band | The guideline grades by symptoms |
| Ibuprofen and naproxen warning at eGFR < 60; ibuprofen's 30 mL/min limit | Kept from the original catalogue |
| Spironolactone "contraindicated" at eGFR < 30; naproxen and ibuprofen "contraindicated" at < 30 | Severity kept; the current labels do not say "contraindicated" |
| Query cut-offs for high sodium, ALT/AST and eGFR < 60 | Usual values |
| Drugs marked in `bleeding_groups.not_in_label_table`; Slow-K and Septran brand mappings | Unsourced |

UKKA (potassium bands), the European hyponatraemia guideline, WHO haemoglobin, NIDDK, ADA and NHLBI cut-offs were read
only through search summaries, not the original documents. Each is marked "source not read directly" in `lab_rules.json`
and in the citation of any alert that uses it, until it is checked (RB-64).

## Left out
- **QTc.** No usable drug list: CredibleMeds needs a commercial licence. QTc lines stay flagged.
- Chlorthalidone and bendroflumethiazide with low sodium: no adequate label text read.
- Losartan's eGFR < 30 warning is removed: its label asks for no renal adjustment, and no expected alert used it.
- FHIR Observations for the new analytes: LOINC codes need terminologist review.

## Result
Full table: ADR 0006, "Phase 2 result". All notes are synthetic.
- **The alert precision target (0.70) is missed:** 0.681 on the lab corpus and 0.598 on dev.
  - Secondary note: dev is 0.706 if its 110 planned lab alerts count as expected. Dev's expected alerts were written
    before the lab rules existed, so those alerts otherwise count as false. This is not the official figure.
- Severe-alert recall is 1.000 on both corpora.
- **The drop in flagged lines depends partly on inferring missing units (D1).** On dev, 2,655 lines were flagged before;
  417 are flagged now, and 928 if units are never inferred.
- **All lab rules await pharmacist review.**
- **The lab corpus was written by the same author as the rules.** It shows that the rules do what was decided, not that
  they are clinically right.
