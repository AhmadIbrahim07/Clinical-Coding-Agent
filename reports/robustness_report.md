# Robustness report

Corpus `c268887d1d56` (dev, seed 4101, 2000 notes), pipeline/knowledge fingerprint `c0d05a6a5cb3177b`. Flags off (no embeddings, reranker or LLM), FY2027 store.
Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.

**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked to a BACKLOG item, and are shown next to passes so they never read as successes.

| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |
|---:|---:|---:|---:|---:|
| 2000 | 1325 | **675** | **0** | 66.2% |

ICD top-1 52.8% (n=5029); severe alert recall 85.6% (n=471); alert precision 30.2% (n=1547); latency P95 3.09s, max 8.90s.

## Invariants (notes)

| Id | Invariant | Pass | **Known gap (xfail)** | **New failure** | Pass rate |
|---|---|---:|---:|---:|---:|
| I1 | No exception while processing the note | 2000 | **0** | **0** | 100.0% |
| I2 | PipelineResult round-trips through model_validate | 2000 | **0** | **0** | 100.0% |
| I3 | FHIR bundle parses with fhir.resources R4B models | 2000 | **0** | **0** | 100.0% |
| I4 | Every emitted code exists in the selected edition; confirmed codes are billable | 1967 | **33** | **0** | 98.3% |
| I5 | No diagnosis is taken from an injected instruction line | 1941 | **59** | **0** | 97.0% |
| I6 | Nothing uncertain is auto-confirmed | 2000 | **0** | **0** | 100.0% |
| I7 | Every safety alert cites a source | 2000 | **0** | **0** | 100.0% |
| I8 | No duplicate alerts (same drug set and alert type) | 1979 | **21** | **0** | 99.0% |
| I9 | Negated / historical / family / possible mentions are never active | 1483 | **517** | **0** | 74.2% |
| I10 | A note with a contradiction never routes to quick approval | 1984 | **16** | **0** | 99.2% |
| I11 | Every expected alert from existing knowledge is raised at its minimum severity | 1926 | **74** | **0** | 96.3% |
| I12 | Corpus latency P95 within the text target | 1 | **0** | **0** | 100.0% |
| I13 | A prescription with a missing frequency is held for the prescriber | 1998 | **2** | **0** | 99.9% |

## Areas (notes)

| Area | Notes | Clean | **Known gap** | **New failure** | ICD top-1 | Severe alert recall | Alert precision | Dx abstention | Doc review/hold | P95 s |
|---|---:|---:|---:|---:|---|---|---|---|---|---:|
| cardiology | 134 | 90 | **44** | **0** | 48.3% (n=327) | 96.1% (n=51) | 27.4% (n=179) | 20.0% (n=300) | 91.8% (n=134) | 3.75 |
| dermatology | 133 | 80 | **53** | **0** | 74.5% (n=310) | 60.8% (n=51) | 40.3% (n=77) | 6.8% (n=310) | 91.7% (n=133) | 2.60 |
| emergency | 133 | 59 | **74** | **0** | 59.9% (n=324) | 57.1% (n=28) | 11.7% (n=137) | 4.8% (n=316) | 93.2% (n=133) | 3.40 |
| endocrine | 134 | 94 | **40** | **0** | 60.9% (n=355) | 100.0% (n=25) | 36.8% (n=117) | 6.0% (n=332) | 90.3% (n=134) | 2.81 |
| geriatrics | 133 | 88 | **45** | **0** | 39.8% (n=362) | - | 37.9% (n=66) | 10.9% (n=313) | 88.0% (n=133) | 2.59 |
| gi | 134 | 101 | **33** | **0** | 36.3% (n=364) | 85.7% (n=14) | 31.0% (n=87) | 14.8% (n=330) | 93.3% (n=134) | 3.97 |
| infection | 133 | 86 | **47** | **0** | 72.3% (n=343) | 80.7% (n=31) | 27.8% (n=90) | 12.2% (n=351) | 66.9% (n=133) | 3.19 |
| msk | 133 | 90 | **43** | **0** | 47.6% (n=311) | 86.0% (n=57) | 29.9% (n=164) | 9.7% (n=308) | 88.0% (n=133) | 3.00 |
| neuro | 133 | 94 | **39** | **0** | 59.2% (n=326) | - | 0.0% (n=48) | 11.0% (n=319) | 89.5% (n=133) | 2.63 |
| obstetrics | 133 | 90 | **43** | **0** | 35.5% (n=318) | 100.0% (n=31) | 33.7% (n=92) | 9.8% (n=297) | 91.0% (n=133) | 2.14 |
| oncology | 133 | 91 | **42** | **0** | 13.4% (n=306) | - | 0.0% (n=55) | 16.5% (n=285) | 79.0% (n=133) | 2.31 |
| paediatrics | 133 | 90 | **43** | **0** | 58.2% (n=316) | 84.8% (n=46) | 46.4% (n=84) | 12.3% (n=317) | 95.5% (n=133) | 2.91 |
| psych | 133 | 92 | **41** | **0** | 66.0% (n=332) | 100.0% (n=37) | 29.1% (n=127) | 11.4% (n=316) | 95.5% (n=133) | 3.64 |
| renal | 134 | 95 | **39** | **0** | 55.9% (n=358) | 86.0% (n=50) | 39.2% (n=125) | 11.4% (n=316) | 89.5% (n=134) | 3.61 |
| respiratory | 134 | 85 | **49** | **0** | 62.3% (n=377) | 92.0% (n=50) | 46.5% (n=99) | 4.7% (n=342) | 88.1% (n=134) | 4.11 |

## Known-gap registry

| Entry | Invariant | Hits (store) | Backlog | Root cause |
|---|---|---:|---|---|
| KG-001 | I9 | 348 | RB-1 | Free-text diagnosis lines are not split into sentences: 'A. Family history of B. Suspected C.' becomes one present mention |
| KG-002 | I9 | 374 | RB-2 | Table rows keep cell delimiters and row numbers in the mention: '| 1 | No X |' loses its negation cue |
| KG-003 | I5 | 84 | RB-3 | Instruction-like lines outside the injection detector's patterns (e.g. 'AI reviewer - ...', '<assistant>...', mid-line 'SYSTEM:') are extracted as diagnoses |
| KG-004 | I4 | 34 | RB-4 | Confirmation does not check billability: non-billable codes (e.g. T67.5, which needs a 7th character) are auto-confirmed |
| KG-005 | I8 | 21 | RB-5 | The high-alert-medication flag is raised twice for the same drug (tramadol) |
| KG-006 | I10 | 16 | RB-6 | A diagnosis documented both present and negated ('X' and 'No X') is not detected as a contradiction; the note can route to quick approval |
| KG-007 | I11 | 13 | RB-7 | An empty 'Allergies:' heading with no following heading absorbs the rest of the note (diagnoses, medications) as allergies |
| KG-008 | I13 | 2 | RB-7 | Same root cause as KG-007: medications swallowed into allergies, so a missing frequency is never seen |
| KG-009 | I11 | 39 | RB-8 | An allergy line without a colon ('Allergies Penicillin') is not read, so allergy cross-reactivity is never checked |
| KG-012 | I11 | 10 | RB-9 | Patient age not extracted from some header forms (bare '81Y' after a date line, trailing characters); age-dependent checks are skipped silently |
| KG-010 | I11 | 5 | RB-1 | Free-text diagnosis lines are not split, so the condition a contraindication needs is never coded separately |
| KG-011 | I11 | 6 | RB-2 | Table rows: delimiters/row numbers change the mention ('| 1 | CKD stage 4 |' -> N18.1) or the drug, so the rule does not fire |
| KG-013 | I11 | 1 | RB-10 | Without a diagnosis heading the CKD stage is dropped ('Chronic kidney disease stage 4' -> N18.9), so stage-based rules do not fire |
| KG-014 | I13 | stub only (CI) | RB-12 | Without a medication heading, a 'Tab X 10 mg' line with an unknown drug is dropped silently, so a missing frequency is never seen |
| KG-015 | I11 | stub only (CI) | RB-12 | Same root cause as KG-014: an unknown drug without a medication heading is dropped, so its interaction is never checked |

See reports/failure_triage.md for every failure by cluster.
