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
- [x] **Embedding channel: fusion promoted undocumented complication codes** (Crohn's K50.90 ->
  K50.914 "with abscess"). Fixed: the lexical ranking is never reordered, and embedding-only codes
  are appended after it (regression test in tests/test_coding_embeddings.py).
- [x] **Embedding score thresholds were degenerate for bge-small** (noise_floor 0.833 vs
  positive_median 0.838). Replaced by a per-query margin score tuned on synthetic_dev (ADR 0002).
- [ ] **Lay-term synonym overlay from an external source** (not from eval records), e.g. sugar ->
  diabetes; unspecified diabetes defaults to E11 per OCG I.C.4.a.2.
- [ ] **Reranker, second attempt** (ADR 0003: no setting passed). Options: rerank only when no lexical
  candidate passes the 0.60 cut-off; a clinical cross-encoder (ONNX, latency-checked on the T460s).
- [ ] **A dev set with phrases disjoint from synthetic_v1.** synthetic_dev shares no record text
  with synthetic_v1, but every diagnosis line comes from the same generator tables, so tuning on it
  is phrase-level leakage. Add separate dev phrase tables before tuning anything else.
- [x] **LLM rewrite merge order** (ADR 0004): rewrite-only codes (score up to 0.85) outranked weaker
  original candidates and cost misspelling top-1 on dev, e.g. "Essential hypertenshun" became
  O10.013. Fixed: originals that a rewrite re-finds are corroborated; rewrite-only codes go after
  every passing original.
- [ ] **Rank-1 qualifier check** (ADR 0004): demote or flag a top-1 whose title adds a qualifier
  the mention doesn't document (pregnancy/O-codes, episode of care, laterality).
- [x] **Rewrite retrieval returned non-billable category codes** (e.g. J45 for "asthma"). Rewrite
  retrieval is now restricted to billable codes of the loaded edition (ADR 0004).
- [ ] **Verify that non-billable codes never reach the FHIR export**, from any channel (separate
  verification item).
- [x] **"CKD4" was coded N18.9 instead of N18.4** (fixed on `fix-ckd-stage`). Compact stage forms
  ("CKD4", "CKD-4", "CKD IV", "CKD stage IIIb", "stage IV CKD"; stages 1-5, 3a/3b) are now expanded
  to "Chronic kidney disease stage N" before retrieval. The HTN + CKD combination then picks
  I12.9/I12.0 and I13.0/I13.2 by stage.
  - Regression tests: dev `hard-00034`, `hard-00067`, `hard-00118`, `hard-00143` (CKD4) and
    `hard-00013` (CKD3), in `tests/test_ckd_stage_fixed_phrases.py`.
  - Side effect (intended): contraindications keyed on N18.4/N18.5 condition codes
    (`src/safety/dose_checker.py`) can now fire for "CKD4"/"CKD5" notes, where N18.9 did not match
    before. The baseline's alert metrics did not change.
- [x] **"pins and needles in hands" was split on "and"** (fixed on `fix-ckd-stage`). The compound
  splitter keeps an explicit list of fixed phrases (`FIXED_PHRASES` in `src/nlp/compound.py`:
  "pins and needles", "hand, foot and mouth disease"); separators inside one never split.
  "no diabetes and no hypertension" still splits into two negated parts.
- [x] **"nausea and vomiting" → R11.2** (user decision 2026-12-09). Kept together as a combination
  phrase only when affirmed. After a negation cue ("no nausea and vomiting") the line splits as
  before, and "vomiting" is flagged `assertion_scope_ambiguous` rather than silently negated.
  "Nausea and no vomiting" still splits.
  - The Alphabetic Index search now treats words after "without" as absent findings: they never
    count as coverage, and a contradicting entry ("Vomiting without nausea") is not an exact match.
    The flags-off baselines are unchanged.
- [ ] **Age-band fairness gap 15.3 pts on synthetic_v1 — investigate on a larger, age-balanced set.**
  After PR #6, top-1 by age band is 0.903 (18–39), 0.824 (40–64) and 0.750 (65+, only 56
  diagnoses). The gap widened from 13.8 because 18–39 gained more than 65+; no band got worse.
- [ ] **Age/sex edit → OCG I.C.16.a.4 mapping: disabled.** The section's heading is "Use of
  Chapter 16 Codes after the Perinatal Period", which does not match an age/sex edit, so this is a
  MISMATCH in `reports/ocg_citation_map.md`. No guideline evidence is shown for this rule. If one is
  wanted, find the right section; the age/sex limits come from the Tabular List chapter notes, not
  from an OCG section.
- [x] **Explanation validator decisions** (user, ADR 0005 round 2): the "names another code" rule
  allows chapter and category ranges (`D50-D89`) and the explained code itself. Trailing `, . ; :`
  inside quotes is ignored.
- [ ] **Explanation support review**: a human must check `reports/explanation_review.md`. Citation
  validity does not prove the cited passage supports the sentence.

## Pharmacist decisions pending

- Paracetamol + Cetirizine: DDInter lists a moderate interaction. It is kept out of the benign set
  until verified (`data/eval/README.md`).
