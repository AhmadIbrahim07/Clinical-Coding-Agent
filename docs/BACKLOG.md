# Backlog

Open items found while building the hard evaluation set (`data/eval/synthetic_v1.jsonl`,
reports in `reports/`). Each one goes on its own branch, with a failing test first and the
baselines regenerated in the same change.

## TODO

- [ ] **History mentions are coded inconsistently.** "Past history of tuberculosis" gets assertion
  `present` and code Z86.11, while "History of pulmonary embolism" and "h/o peptic ulcer" get
  `historical` and no code (so does "s/p appendectomy"). Decision (2026-12-04): every history
  mention gets its personal-history Z code (Z86/Z87), or for a past operation the status code
  (e.g. Z90.49), as a secondary needs_review code, never as an active condition. The gold labels
  follow this decision. `history_zcode_recall` in `reports/baseline.json` measures it (reported,
  not gated yet). Also 8 assertion errors on synthetic_v1.
- [ ] **Gate `history_zcode_recall` in CI** once the pipeline produces history Z codes.
- [ ] **Max-dose limit must depend on route/form.** The max-dose check uses one daily limit per drug.
  Nitroglycerin's limit (5 mg/day) is the sublingual one, so the oral capsule (6.5 mg BD) raises a
  false major alert (3 records in synthetic_v1; see `reports/alert_precision_analysis.md`).
- [ ] **"AF" and "RA" are missing from the NER abbreviations.** On synthetic_v1, 6 present
  diagnoses are not extracted (AF -> I48.91, RA -> M06.9). Word-boundary matching only.
- [ ] **Confidence needs a fitted calibrator.** ECE is 0.067 on the FY2027 store (target <= 0.05).
  Fit on train+dev only: `python -m src.evaluation.harness calibration-rows ...`, then
  `python -m src.coding.calibration fit ...`.

- [ ] **Embedding channel: fusion promotes undocumented complication codes. Keep
  ICD_EMBEDDINGS_ENABLED off until this is fixed.** With the flag on, "Crohn's disease" moves from
  K50.90 to K50.914 ("with abscess") on 4 records, because RRF rewards a code that appears in
  more rankings over the single lexical best. Fix idea: keep the lexical order among lexical
  candidates and add embedding-only codes after them (or weight the channels). Add a test that a
  fused top-1 never adds a qualifier the note does not state. See `reports/embeddings_eval.md`.
- [ ] **Embedding score thresholds are degenerate for bge-small.** The FY2027 build gives
  noise_floor 0.833 and positive_median 0.838, so the 0.60-0.85 mapping is almost a step and about
  half of the genuine index-term matches fall under the cut-off (cutoff_drop 10 -> 24). Options:
  relative scoring (margin over the query's own noise level), a larger model, or thresholds
  learned on a dev set that is separate from synthetic_v1.

## Pharmacist decisions pending

- Paracetamol + Cetirizine: DDInter lists a moderate interaction. It is kept out of the benign set
  until verified (`data/eval/README.md`).
