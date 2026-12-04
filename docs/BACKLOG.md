# Backlog

Open items found while building the hard evaluation set (`data/eval/synthetic_v1.jsonl`,
reports in `reports/`). Each one goes on its own branch, with a failing test first and the
baselines regenerated in the same change.

## TODO

- [ ] **History mentions are coded inconsistently.** "Past history of tuberculosis" gets assertion
  `present` and code Z86.11, while "History of pulmonary embolism" gets `historical` and no code.
  Decision (2026-12-04): a history mention gets the personal-history Z code (Z86/Z87) as a
  secondary needs_review code, never as an active condition. The gold labels for the TB case
  already follow this decision. The pipeline should mark history mentions `historical`
  consistently and attach the Z code as a secondary needs_review code (8 assertion errors on
  synthetic_v1).
- [ ] **Max-dose limit must depend on route/form.** The max-dose check uses one daily limit per drug.
  Nitroglycerin's limit (5 mg/day) is the sublingual one, so the oral capsule (6.5 mg BD) raises a
  false major alert (3 records in synthetic_v1; see `reports/alert_precision_analysis.md`).
- [ ] **"AF" and "RA" are missing from the NER abbreviations.** On synthetic_v1, 6 present
  diagnoses are not extracted (AF -> I48.91, RA -> M06.9). Word-boundary matching only.
- [ ] **Confidence needs a fitted calibrator.** ECE is 0.067 on the FY2027 store (target <= 0.05).
  Fit on train+dev only: `python -m src.evaluation.harness calibration-rows ...`, then
  `python -m src.coding.calibration fit ...`.

## Pharmacist decisions pending

- Paracetamol + Cetirizine: DDInter lists a moderate interaction. It is kept out of the benign set
  until verified (`data/eval/README.md`).
