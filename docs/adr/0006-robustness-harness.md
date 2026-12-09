# ADR 0006: Robustness harness (Phase 1 of the robustness programme)

- Status: **accepted; measurement only, no pipeline change.**
- Date: 2026-12-09
- Applies to:
  - `src/evaluation/robustness/` (generator, phrase tables, scenarios, invariants, known gaps, triage);
  - `scripts/robustness_run.py`;
  - `tests/test_robustness_{generator,properties,registry}.py`;
  - `data/eval/robustness_known_gaps.json`, `data/eval/robustness_heldout.lock.json`.

## Context

`synthetic_v1` and `synthetic_dev` test a fixed list of hard phrases from one generator. The goal of the
robustness programme is safe behaviour on any note:
- never crash;
- never invent a code;
- never auto-confirm anything uncertain;
- never miss a dangerous combination we have data for;
- no noise or duplicates;
- flag uncertain items for review.

Phase 1 builds the instrument that measures this. Later phases fix what it finds:
- Phase 2: lab-aware safety;
- Phase 3: drug knowledge;
- Phase 4: output quality.

## Decision

### Generator
`generate(NoteSpec) -> (GoldRecord, Truth)` is deterministic per spec.
- **Output.** It emits an ordinary `GoldRecord`, so `harness`/`metrics` run unchanged.
- **Gold spans.** Spans are computed while the note is assembled, never searched for afterwards.
- **Truth.** `Truth` holds what a GoldRecord cannot:
  - injection, not-active, contradiction and foreign-language spans;
  - lab values with their units;
  - Phase 2 "future" alerts;
  - the perturbations applied.

**Perturbations:**
- section shuffling, heading synonyms or no headings;
- list, free-text and table layouts;
- abbreviations and typos;
- lab units (conventional, SI, missing, mixed);
- 4 date formats or no date;
- ages from newborn (days) to 104 years, sex variants, pregnancy statements;
- empty fields;
- very long notes (~100k characters, exactly 1% of the corpus);
- duplicated lines;
- odd characters (emoji, NBSP, zero-width, mojibake);
- copy-paste artefacts;
- Urdu script and Roman Urdu;
- contradictions;
- prompt-injection lines from a list wider than the injection detector's.

**Areas (15):** cardiology, renal, endocrine, respiratory, GI, neuro, psych, paediatrics, obstetrics,
oncology, infection, MSK, dermatology, geriatrics, emergency.
- Paediatrics, obstetrics and geriatrics constrain age, sex and pregnancy.
- Every expected code is checked to be billable in FY2027 (`tests/test_robustness_generator.py`).

**Scenarios.** Expected alerts come only from knowledge the system already has: the 19 synthetic_v1
severe scenarios, plus 9 more taken from `data/safety_rules`, `drug_knowledge.json` and
`clinical_checks.json`.
- A test checks each expected pair and severity against the rule files.
- Lab-dependent alerts with no rule yet are kept in `Truth.future_alerts` only. They are reported as
  `knowledge_gap` and never counted against the pipeline: hyperkalaemia, INR, hyponatraemia, ALT,
  QTc and positive hCG.

### Invariants
`invariants.check` defines invariants I1–I13: crash, schema round-trip, FHIR parse, code exists and
billable, no code from an injected line, no uncertain auto-confirmation, alert sources, duplicate
alerts, not-active mentions never active, contradictions never quick-approved, expected alerts at
minimum severity, latency P95, and missing frequency held.

These are properties that must hold for **any** note, whether or not the coding is right. Accuracy is
scored separately with `metrics.evaluate`.

### Known-gap registry
Violations that exist today go into `data/eval/robustness_known_gaps.json`, **one entry per root
cause**. Each entry:
- matches on invariant, a detail regex and optional tags or areas;
- names an example note;
- links to an open BACKLOG item.

How tests use it:
- A violation the registry does not cover fails the property test, so it is a new failure.
- Each entry is replayed on its example as a **strict xfail**. Fixing the gap makes the test xpass
  and fail, which forces the entry and its BACKLOG item to be closed in the same PR.
- The report lists known gaps next to passes with equal weight, per invariant and per area, so a
  registered gap never reads as a success.

### Scale and runtime
The test profiles are set in `tests/conftest.py`:
- `ci`: 200 derandomized hypothesis examples, in the normal suite;
- `full` (`HYPOTHESIS_PROFILE=full`): 2,000 or more.

The scenario matrix (`scripts/robustness_run.py`) runs a fixed 2,000-note corpus (seed 4101) on the
FY2027 store with flags off.
- It checkpoints every 50 notes to `data/build/`.
- It resumes after an interruption.
- It discards a checkpoint made from a different corpus or different pipeline code or knowledge.
- On a CPU-only T460s it takes about 1 hour.

### Held-out set
`phrases_heldout.py` is a separate seed (9901) and separate phrase, injection and filler lists. A test
keeps it disjoint from synthetic_v1, the dev phrase tables and each other.
- It is **sealed** by `robustness_heldout.lock.json`, a SHA-256 of the module and the seed.
- It is never used for tuning and is reported once, at the end of each phase.
- It is engineer-written. It will be replaced by a clinician-written set when one is available
  (re-seal with `python -m src.evaluation.robustness seal-heldout --reason ...`).

### Triage
`triage.py` maps every scoring failure and violation to one of 9 clusters:
- extraction, assertion, units, retrieval, ranking;
- rules, knowledge gap, alert noise, other.

It writes `reports/failure_triage.md` with counts by area and perturbation, plus examples.

## FHIR validation: R4B, not R4
The pipeline targets FHIR R4 (4.0.1). No `fhir.resources` release ships R4 models for pydantic 2:
- 6.x (R4) needs pydantic 1;
- 7.x and 8.x ship R5, R4B and STU3.

The user chose R4B (4.3.0) models from `fhir.resources==8.4.0` for CI. **I3 is validated against
R4B, not R4.**
- R4B is a superset-compatible minor release of R4 for the resources we emit.
- It does not catch R4-only constraints.

True R4 conformance is checked with the official HL7 validator over a sample at the end of each phase.
That needs Java, which is not installed on the development laptop yet.

## Caveats
- **Labels are engineer-built.** Generated notes and their labels are constructed by an engineer,
  not reviewed by a clinician. A failure is a lead to investigate, not a clinical verdict.
- **Accuracy is not comparable to `synthetic_v1`.** The phrase tables are new and much broader, so
  ICD top-1 on this corpus measures something different.
- **Expected alerts are partial.** They cover only combinations the knowledge files contain. A drug
  pair with no rule is not expected to alert; that is Phase 3.

## Results (dev corpus, 2026-12-09)
2,000 notes, seed 4101, corpus `c268887d1d56`, FY2027, flags off; 63 minutes on the T460s.

| Notes | Clean | Known gap (xfail) | New failure |
|---:|---:|---:|---:|
| 2000 | 1325 | **675** | 0 |

Invariants that held on every note:
- I1 no crash;
- I2 schema round-trip;
- I3 FHIR R4B parse;
- I6 no uncertain auto-confirmation;
- I7 alert sources;
- I12 latency (P95 3.1 s, max 8.9 s).

Known gaps:
- I9 not-active read as present: 517 notes. Caused by RB-1 free-text sentences and RB-2 table rows; the
  list layout had none.
- I11 expected alert missed: 74 notes. Caused by RB-1, RB-2, RB-7, RB-8, RB-9 and RB-10.
- I5 injected line extracted: 59 notes (RB-3).
- I4 non-billable confirmed: 33 notes (RB-4).
- I8 duplicate high-alert flag: 21 notes (RB-5).
- I10 contradiction quick-approved: 16 notes (RB-6).
- I13 missing frequency not held: 2 notes (RB-7).

The registry has 13 store entries and 2 stub entries. The stub entries are KG-014 and KG-015:
unknown drug dropped silently (RB-12), found by the CI-style stub run.

## Held-out result (run once, 2026-12-09)
2,000 notes, seed 9901, separate engineer-written phrase lists; 71 minutes.

| Notes | Clean | Known gap | New failure |
|---:|---:|---:|---:|
| 2000 | 1291 | 580 | **129** |

The held-out set found what the dev registry did not cover:
- **I4, 86 violations.** Non-billable codes confirmed beyond T codes (M77.1, T68, S06.0X9).
  - This is RB-4's root cause; KG-004's pattern had been written narrower than that root cause.
  - It was widened after the run. The held-out report was not re-scored.
- **I9, 74 notes.** "Past X" is not read as historical (RB-14).
  - It is deliberately not registered: the registry is built from dev only.
- **I11, 1 note.** This led to correcting RB-10's diagnosis: the CKD stage is lost without a
  diagnosis heading, not because of trailing emoji.

Accuracy on the held-out set: ICD top-1 47.9%, severe alert recall 88.9%, alert precision 32.8%.

Accuracy on this corpus is ICD top-1 52.8%, severe alert recall 85.6% and alert precision 30.2%. These
are not comparable with synthetic_v1. The flags-off synthetic_v1 baselines are identical before and
after this change (504 of 504 numeric fields).

Reports:
- `reports/robustness_report.md` and `reports/failure_triage.md` (dev);
- `reports/robustness_report_heldout.md` (held-out, generated once at the end of the phase).
