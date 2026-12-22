# Robustness report

Corpus `6e4c234cae9b` (dev, seed 4201, 2000 notes), pipeline/knowledge fingerprint `cacec501ec7cc4ff`. Flags off (no embeddings, reranker or LLM), FY2027 store.
Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.

**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked to a BACKLOG item, and are shown next to passes so they never read as successes.

| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |
|---:|---:|---:|---:|---:|
| 2000 | 2000 | **0** | **0** | 100.0% |

ICD top-1 80.2% (n=4815); severe alert recall 100.0% (n=563); alert precision 68.1% (n=861) (actionable alerts); latency P95 1.18s, max 10.08s.

ICD top-1 3-character 89.5% (n=4815); ECE (raw confidences) 0.113 (n=4609).

Informational alerts (listed, severity not graded; not in alert precision): 656, of which matching an expected alert: 0. All displayed alerts: 38.6% (n=1517).

Alert precision with ISMP high-alert flags counted on their own (without the D4 fold): 60.0% (n=977); with every folded alert counted on its own (the scoring before Phase 2): 58.5% (n=1136).

**Review load** (a fix that only sends more notes to review is not an improvement):

- documents routed to review or hold: 94.0% (n=2000)
- of which ONLY because lines were flagged as not interpreted: 1.9% (n=2000)
- lines flagged: 1.1% (n=77396); lines ignored with a reason: 59.6% (n=77396)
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
| cardiology | 134 | 134 | **0** | **0** | 90.8% (n=337) | 100.0% (n=44) | 57.8% (n=83) | 6.5% (n=355) | 99.2% (n=134) | 0.0% (n=134) | 3.0% (n=2133) | 34.2% (n=2133) | 1.28 |
| dermatology | 133 | 133 | **0** | **0** | 100.0% (n=308) | 100.0% (n=31) | 86.1% (n=36) | 1.2% (n=339) | 94.0% (n=133) | 1.5% (n=133) | 3.2% (n=2013) | 34.0% (n=2013) | 0.92 |
| emergency | 133 | 133 | **0** | **0** | 82.0% (n=300) | 100.0% (n=38) | 71.7% (n=60) | 0.6% (n=328) | 95.5% (n=133) | 1.5% (n=133) | 0.4% (n=15911) | 62.8% (n=15911) | 1.17 |
| endocrine | 134 | 134 | **0** | **0** | 84.8% (n=354) | 100.0% (n=25) | 63.6% (n=55) | 1.6% (n=372) | 92.5% (n=134) | 1.5% (n=134) | 2.7% (n=2134) | 35.4% (n=2134) | 1.04 |
| geriatrics | 133 | 133 | **0** | **0** | 69.0% (n=329) | 100.0% (n=41) | 65.1% (n=66) | 8.4% (n=356) | 97.0% (n=133) | 2.3% (n=133) | 2.4% (n=2100) | 35.4% (n=2100) | 1.11 |
| gi | 134 | 134 | **0** | **0** | 68.0% (n=319) | 100.0% (n=15) | 62.5% (n=56) | 1.8% (n=338) | 96.3% (n=134) | 1.5% (n=134) | 0.4% (n=18143) | 71.7% (n=18143) | 1.57 |
| infection | 133 | 133 | **0** | **0** | 92.9% (n=310) | 100.0% (n=46) | 73.0% (n=63) | 6.3% (n=316) | 79.7% (n=133) | 10.5% (n=133) | 3.1% (n=2053) | 35.4% (n=2053) | 0.70 |
| msk | 133 | 133 | **0** | **0** | 94.8% (n=325) | 100.0% (n=74) | 61.1% (n=72) | 4.4% (n=341) | 95.5% (n=133) | 0.8% (n=133) | 2.9% (n=2175) | 36.7% (n=2175) | 0.90 |
| neuro | 133 | 133 | **0** | **0** | 87.0% (n=299) | 100.0% (n=13) | 45.6% (n=46) | 9.5% (n=315) | 97.0% (n=133) | 0.8% (n=133) | 2.4% (n=2047) | 38.0% (n=2047) | 1.34 |
| obstetrics | 133 | 133 | **0** | **0** | 73.1% (n=331) | 100.0% (n=43) | 100.0% (n=43) | 0.0% (n=340) | 95.5% (n=133) | 1.5% (n=133) | 3.0% (n=2140) | 34.2% (n=2140) | 1.53 |
| oncology | 133 | 133 | **0** | **0** | 12.7% (n=291) | 100.0% (n=19) | 56.6% (n=53) | 0.6% (n=317) | 85.7% (n=133) | 4.5% (n=133) | 0.3% (n=18181) | 78.0% (n=18181) | 1.26 |
| paediatrics | 133 | 133 | **0** | **0** | 89.7% (n=321) | 100.0% (n=46) | 100.0% (n=46) | 7.7% (n=337) | 100.0% (n=133) | 0.0% (n=133) | 2.7% (n=2032) | 36.1% (n=2032) | 1.15 |
| psych | 133 | 133 | **0** | **0** | 90.8% (n=335) | 100.0% (n=42) | 62.7% (n=67) | 4.0% (n=350) | 98.5% (n=133) | 0.0% (n=133) | 2.8% (n=2074) | 36.2% (n=2074) | 1.09 |
| renal | 134 | 134 | **0** | **0** | 74.5% (n=302) | 100.0% (n=51) | 69.8% (n=63) | 7.4% (n=322) | 96.3% (n=134) | 1.5% (n=134) | 2.1% (n=2154) | 37.9% (n=2154) | 1.17 |
| respiratory | 134 | 134 | **0** | **0** | 85.9% (n=354) | 100.0% (n=35) | 67.3% (n=52) | 0.5% (n=367) | 86.6% (n=134) | 1.5% (n=134) | 2.5% (n=2106) | 34.6% (n=2106) | 1.00 |

## ICD error buckets (present gold codes; first stage that lost the code)

| Bucket | Codes | Share |
|---|---:|---:|
| correct | 3860 | 80.2% |
| ranking_miss | 423 | 8.8% |
| retrieval_miss | 275 | 5.7% |
| cutoff_drop | 210 | 4.4% |
| ner_miss | 47 | 1.0% |
| assertion_wrong | 0 | 0.0% |
| abstained | 0 | 0.0% |
| wrong_code_unattributed | 0 | 0.0% |

## Known-gap registry

| Entry | Invariant | Hits (store) | Backlog | Root cause |
|---|---|---:|---|---|

See reports/failure_triage.md for every failure by cluster.
