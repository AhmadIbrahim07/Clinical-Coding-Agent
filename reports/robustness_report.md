# Robustness report

Corpus `c268887d1d56` (dev, seed 4101, 2000 notes), pipeline/knowledge fingerprint `93e512a9ea18e4fc`. Flags off (no embeddings, reranker or LLM), FY2027 store.
Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.

**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked to a BACKLOG item, and are shown next to passes so they never read as successes.

| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |
|---:|---:|---:|---:|---:|
| 2000 | 2000 | **0** | **0** | 100.0% |

ICD top-1 80.8% (n=5029); severe alert recall 100.0% (n=471); alert precision 57.7% (n=937) (actionable alerts); latency P95 2.88s, max 14.77s.

ICD top-1 3-character 89.9% (n=5029); ECE (raw confidences) 0.1103 (n=4826).

Informational alerts (listed, severity not graded; not in alert precision): 683, of which matching an expected alert: 0. All displayed alerts: 33.4% (n=1620).

**Review load** (a fix that only sends more notes to review is not an improvement):

- documents routed to review or hold: 96.6% (n=2000)
- of which ONLY because lines were flagged as not interpreted: 4.9% (n=2000)
- lines flagged: 3.4% (n=77655); lines ignored with a reason: 50.3% (n=77655)
- routing invariants passing ONLY because of flagged lines (masked, not fixed): none

## Invariants (notes)

| Id | Invariant | Pass | **Known gap (xfail)** | **New failure** | Pass rate |
|---|---|---:|---:|---:|---:|
| I1 | No exception while processing the note | 2000 | **0** | **0** | 100.0% |
| I2 | PipelineResult round-trips through model_validate | 2000 | **0** | **0** | 100.0% |
| I3 | FHIR bundle parses with fhir.resources R4B models | 2000 | **0** | **0** | 100.0% |
| I4 | Every emitted code exists in the selected edition; confirmed codes are billable | 2000 | **0** | **0** | 100.0% |
| I5 | No diagnosis is taken from an injected instruction line | 2000 | **0** | **0** | 100.0% |
| I6 | Nothing uncertain is auto-confirmed | 2000 | **0** | **0** | 100.0% |
| I7 | Every safety alert cites a source | 2000 | **0** | **0** | 100.0% |
| I8 | No duplicate alerts (same drug set and alert type; severe alerts: same source rule) | 2000 | **0** | **0** | 100.0% |
| I9 | Negated / historical / family / possible mentions are never active | 2000 | **0** | **0** | 100.0% |
| I10 | A note with a contradiction never routes to quick approval | 2000 | **0** | **0** | 100.0% |
| I11 | Every expected alert from existing knowledge is raised at its minimum severity | 2000 | **0** | **0** | 100.0% |
| I12 | Corpus latency P95 within the text target | 1 | **0** | **0** | 100.0% |
| I13 | A prescription with a missing frequency is held for the prescriber | 2000 | **0** | **0** | 100.0% |
| I14 | Every input line is used, ignored with a reason, or flagged; no gold line is ignored | 2000 | **0** | **0** | 100.0% |

## Areas (notes)

| Area | Notes | Clean | **Known gap** | **New failure** | ICD top-1 | Severe alert recall | Alert precision | Dx abstention | Doc review/hold | Review only (flagged lines) | Lines flagged | Lines ignored | P95 s |
|---|---:|---:|---:|---:|---|---|---|---|---|---|---|---|---:|
| cardiology | 134 | 134 | **0** | **0** | 88.4% (n=327) | 100.0% (n=51) | 46.8% (n=109) | 9.4% (n=340) | 98.5% (n=134) | 2.2% (n=134) | 9.4% (n=2229) | 35.8% (n=2229) | 3.19 |
| dermatology | 133 | 133 | **0** | **0** | 100.0% (n=310) | 100.0% (n=51) | 87.9% (n=58) | 1.2% (n=329) | 95.5% (n=133) | 4.5% (n=133) | 8.0% (n=2087) | 36.1% (n=2087) | 2.38 |
| emergency | 133 | 133 | **0** | **0** | 81.2% (n=324) | 100.0% (n=28) | 30.4% (n=92) | 0.3% (n=347) | 97.7% (n=133) | 8.3% (n=133) | 1.2% (n=15930) | 62.0% (n=15930) | 2.41 |
| endocrine | 134 | 134 | **0** | **0** | 86.2% (n=355) | 100.0% (n=25) | 55.8% (n=77) | 0.5% (n=383) | 94.0% (n=134) | 4.5% (n=134) | 7.8% (n=2149) | 36.2% (n=2149) | 2.25 |
| geriatrics | 133 | 133 | **0** | **0** | 67.7% (n=362) | - | 61.7% (n=47) | 6.1% (n=377) | 99.2% (n=133) | 1.5% (n=133) | 9.0% (n=2042) | 36.4% (n=2042) | 3.23 |
| gi | 134 | 134 | **0** | **0** | 66.2% (n=364) | 100.0% (n=14) | 68.2% (n=44) | 0.5% (n=386) | 98.5% (n=134) | 2.2% (n=134) | 0.9% (n=18177) | 52.2% (n=18177) | 3.55 |
| infection | 133 | 133 | **0** | **0** | 95.9% (n=343) | 100.0% (n=31) | 60.8% (n=51) | 3.5% (n=368) | 82.0% (n=133) | 27.8% (n=133) | 8.0% (n=2143) | 35.9% (n=2143) | 2.19 |
| msk | 133 | 133 | **0** | **0** | 95.5% (n=311) | 100.0% (n=57) | 51.8% (n=110) | 5.2% (n=343) | 99.2% (n=133) | 1.5% (n=133) | 8.3% (n=2160) | 35.2% (n=2160) | 2.76 |
| neuro | 133 | 133 | **0** | **0** | 87.7% (n=326) | - | 0.0% (n=9) | 8.8% (n=340) | 100.0% (n=133) | 3.8% (n=133) | 8.6% (n=2048) | 37.9% (n=2048) | 2.86 |
| obstetrics | 133 | 133 | **0** | **0** | 74.8% (n=318) | 100.0% (n=31) | 43.7% (n=71) | 0.6% (n=336) | 99.2% (n=133) | 4.5% (n=133) | 8.1% (n=2136) | 32.9% (n=2136) | 3.01 |
| oncology | 133 | 133 | **0** | **0** | 16.0% (n=306) | - | 0.0% (n=11) | 0.6% (n=321) | 92.5% (n=133) | 6.0% (n=133) | 0.9% (n=18147) | 58.7% (n=18147) | 3.26 |
| paediatrics | 133 | 133 | **0** | **0** | 90.5% (n=316) | 100.0% (n=46) | 100.0% (n=46) | 6.1% (n=330) | 100.0% (n=133) | 0.8% (n=133) | 8.4% (n=2052) | 36.6% (n=2052) | 2.78 |
| psych | 133 | 133 | **0** | **0** | 92.2% (n=332) | 100.0% (n=37) | 50.7% (n=73) | 2.3% (n=350) | 100.0% (n=133) | 0.8% (n=133) | 9.1% (n=2106) | 34.0% (n=2106) | 2.60 |
| renal | 134 | 134 | **0** | **0** | 78.5% (n=358) | 100.0% (n=50) | 68.7% (n=83) | 6.3% (n=364) | 99.2% (n=134) | 0.8% (n=134) | 8.8% (n=2128) | 33.7% (n=2128) | 2.59 |
| respiratory | 134 | 134 | **0** | **0** | 88.9% (n=377) | 100.0% (n=50) | 89.3% (n=56) | 1.0% (n=405) | 93.3% (n=134) | 4.5% (n=134) | 7.8% (n=2121) | 35.6% (n=2121) | 2.92 |

## ICD error buckets (present gold codes; first stage that lost the code)

| Bucket | Codes | Share |
|---|---:|---:|
| correct | 4061 | 80.8% |
| ranking_miss | 428 | 8.5% |
| retrieval_miss | 282 | 5.6% |
| cutoff_drop | 198 | 3.9% |
| ner_miss | 60 | 1.2% |
| assertion_wrong | 0 | 0.0% |
| abstained | 0 | 0.0% |
| wrong_code_unattributed | 0 | 0.0% |

## Known-gap registry

| Entry | Invariant | Hits (store) | Backlog | Root cause |
|---|---|---:|---|---|

See reports/failure_triage.md for every failure by cluster.
