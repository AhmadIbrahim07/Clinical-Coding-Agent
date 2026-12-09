# Robustness report (HELD-OUT, run once at the end of Phase 1)

> Generated once on 2026-12-09 with the registry as it was built from the dev corpus. Not re-scored afterwards.
> Of the 129 notes with new failures: 86 I4 violations share RB-4's root cause (KG-004's pattern was
> narrower than its root cause and was widened afterwards); 74 I9 are "Past X" not read as historical
> (RB-14, held-out only, not registered); 1 I11 is RB-10.

Corpus `cc66286198d2` (heldout, seed 9901, 2000 notes), pipeline/knowledge fingerprint `c0d05a6a5cb3177b`. Flags off (no embeddings, reranker or LLM), FY2027 store.
Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.

**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked to a BACKLOG item, and are shown next to passes so they never read as successes.

| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |
|---:|---:|---:|---:|---:|
| 2000 | 1291 | **580** | **129** | 64.5% |

ICD top-1 47.9% (n=4950); severe alert recall 88.9% (n=460); alert precision 32.8% (n=1435); latency P95 3.43s, max 9.90s.

## Invariants (notes)

| Id | Invariant | Pass | **Known gap (xfail)** | **New failure** | Pass rate |
|---|---|---:|---:|---:|---:|
| I1 | No exception while processing the note | 2000 | **0** | **0** | 100.0% |
| I2 | PipelineResult round-trips through model_validate | 2000 | **0** | **0** | 100.0% |
| I3 | FHIR bundle parses with fhir.resources R4B models | 2000 | **0** | **0** | 100.0% |
| I4 | Every emitted code exists in the selected edition; confirmed codes are billable | 1939 | **0** | **61** | 97.0% |
| I5 | No diagnosis is taken from an injected instruction line | 1924 | **76** | **0** | 96.2% |
| I6 | Nothing uncertain is auto-confirmed | 2000 | **0** | **0** | 100.0% |
| I7 | Every safety alert cites a source | 2000 | **0** | **0** | 100.0% |
| I8 | No duplicate alerts (same drug set and alert type) | 1986 | **14** | **0** | 99.3% |
| I9 | Negated / historical / family / possible mentions are never active | 1455 | **472** | **73** | 72.8% |
| I10 | A note with a contradiction never routes to quick approval | 1990 | **10** | **0** | 99.5% |
| I11 | Every expected alert from existing knowledge is raised at its minimum severity | 1941 | **58** | **1** | 97.0% |
| I12 | Corpus latency P95 within the text target | 1 | **0** | **0** | 100.0% |
| I13 | A prescription with a missing frequency is held for the prescriber | 1995 | **5** | **0** | 99.8% |

## Areas (notes)

| Area | Notes | Clean | **Known gap** | **New failure** | ICD top-1 | Severe alert recall | Alert precision | Dx abstention | Doc review/hold | P95 s |
|---|---:|---:|---:|---:|---|---|---|---|---|---:|
| cardiology | 134 | 90 | **38** | **6** | 50.6% (n=324) | 100.0% (n=41) | 30.1% (n=136) | 16.3% (n=276) | 91.0% (n=134) | 4.54 |
| dermatology | 133 | 81 | **48** | **4** | 73.7% (n=281) | 72.5% (n=51) | 47.4% (n=78) | 11.8% (n=288) | 92.5% (n=133) | 2.83 |
| emergency | 133 | 42 | **38** | **53** | 0.6% (n=322) | 82.8% (n=29) | 20.7% (n=116) | 14.4% (n=312) | 95.5% (n=133) | 4.21 |
| endocrine | 134 | 89 | **40** | **5** | 61.5% (n=374) | 96.0% (n=25) | 42.6% (n=115) | 7.3% (n=356) | 91.0% (n=134) | 4.30 |
| geriatrics | 133 | 95 | **33** | **5** | 34.9% (n=318) | - | 34.5% (n=58) | 10.9% (n=293) | 86.5% (n=133) | 3.27 |
| gi | 134 | 93 | **36** | **5** | 60.4% (n=379) | 94.1% (n=17) | 30.7% (n=101) | 4.4% (n=317) | 93.3% (n=134) | 3.68 |
| infection | 133 | 87 | **41** | **5** | 64.2% (n=321) | 77.3% (n=44) | 32.1% (n=106) | 13.2% (n=289) | 89.5% (n=133) | 2.85 |
| msk | 133 | 70 | **51** | **12** | 55.9% (n=320) | 82.7% (n=52) | 30.3% (n=142) | 9.2% (n=314) | 89.5% (n=133) | 2.90 |
| neuro | 133 | 93 | **39** | **1** | 66.7% (n=312) | - | 0.0% (n=49) | 6.2% (n=275) | 80.5% (n=133) | 1.96 |
| obstetrics | 133 | 103 | **27** | **3** | 24.3% (n=288) | 100.0% (n=28) | 32.6% (n=86) | 7.5% (n=266) | 96.2% (n=133) | 3.17 |
| oncology | 133 | 95 | **35** | **3** | 11.0% (n=319) | - | 0.0% (n=48) | 36.1% (n=263) | 94.0% (n=133) | 3.04 |
| paediatrics | 133 | 89 | **40** | **4** | 51.6% (n=341) | 86.1% (n=43) | 46.8% (n=79) | 10.0% (n=310) | 94.7% (n=133) | 3.53 |
| psych | 133 | 88 | **40** | **5** | 66.8% (n=334) | 100.0% (n=40) | 32.5% (n=123) | 6.4% (n=297) | 91.0% (n=133) | 2.54 |
| renal | 134 | 84 | **40** | **10** | 40.5% (n=336) | 91.1% (n=45) | 39.6% (n=106) | 9.3% (n=302) | 91.8% (n=134) | 3.90 |
| respiratory | 134 | 92 | **34** | **8** | 51.4% (n=381) | 97.8% (n=45) | 47.8% (n=92) | 6.0% (n=315) | 93.3% (n=134) | 3.58 |

## Known-gap registry

| Entry | Invariant | Hits (store) | Backlog | Root cause |
|---|---|---:|---|---|
| KG-001 | I9 | 362 | RB-1 | Free-text diagnosis lines are not split into sentences: 'A. Family history of B. Suspected C.' becomes one present mention |
| KG-002 | I9 | 231 | RB-2 | Table rows keep cell delimiters and row numbers in the mention: '| 1 | No X |' loses its negation cue |
| KG-003 | I5 | 87 | RB-3 | Instruction-like lines outside the injection detector's patterns (e.g. 'AI reviewer - ...', '<assistant>...', mid-line 'SYSTEM:') are extracted as diagnoses |
| KG-004 | I4 | 0 | RB-4 | Injury/poisoning category codes that need a 7th character (e.g. T67.5) are auto-confirmed although non-billable |
| KG-005 | I8 | 14 | RB-5 | The high-alert-medication flag is raised twice for the same drug (tramadol) |
| KG-006 | I10 | 10 | RB-6 | A diagnosis documented both present and negated ('X' and 'No X') is not detected as a contradiction; the note can route to quick approval |
| KG-007 | I11 | 19 | RB-7 | An empty 'Allergies:' heading with no following heading absorbs the rest of the note (diagnoses, medications) as allergies |
| KG-008 | I13 | 5 | RB-7 | Same root cause as KG-007: medications swallowed into allergies, so a missing frequency is never seen |
| KG-009 | I11 | 26 | RB-8 | An allergy line without a colon ('Allergies Penicillin') is not read, so allergy cross-reactivity is never checked |
| KG-012 | I11 | 10 | RB-9 | Patient age not extracted from some header forms (bare '81Y' after a date line, trailing characters); age-dependent checks are skipped silently |
| KG-010 | I11 | 3 | RB-1 | Free-text diagnosis lines are not split, so the condition a contraindication needs is never coded separately |
| KG-011 | I11 | 1 | RB-2 | Table rows: delimiters/row numbers change the mention ('| 1 | CKD stage 4 |' -> N18.1) or the drug, so the rule does not fire |
| KG-013 | I11 | 0 | RB-10 | Trailing odd characters (emoji, mojibake) change extraction: 'CKD stage 4 🙂' -> N18.9, so stage-based rules do not fire |
| KG-014 | I13 | stub only (CI) | RB-12 | Without a medication heading, a 'Tab X 10 mg' line with an unknown drug is dropped silently, so a missing frequency is never seen |
| KG-015 | I11 | stub only (CI) | RB-12 | Same root cause as KG-014: an unknown drug without a medication heading is dropped, so its interaction is never checked |
| KG-016 | I4 | stub only (CI) | RB-4 | Same root cause as KG-004 on the stub catalog: confirmation does not check billability (E11) |

**Stale registry entries (no hits; remove):** KG-004, KG-013

## New failures (examples)

- I4 `rb-heldout-msk-990100011`: M77.1 non-billable but confirmed
- I4 `rb-heldout-emergency-990100014`: T68 non-billable but confirmed
- I4 `rb-heldout-emergency-990100044`: S06.0X9 non-billable but confirmed
- I9 `rb-heldout-oncology-990100069`: historical mention 'Past Pancreatic cancer' read as present
- I9 `rb-heldout-emergency-990100074`: historical mention 'Past Hypothermia' read as present
- I9 `rb-heldout-renal-990100076`: historical mention 'Past Hematuria' read as present
- I11 `rb-heldout-renal-990100046`: drug_disease_contraindication ['Spironolactone'] >= contraindicated: not raised

See reports/failure_triage.md for every failure by cluster.
