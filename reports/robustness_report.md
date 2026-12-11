# Robustness report

Corpus `c268887d1d56` (dev, seed 4101, 2000 notes), pipeline/knowledge fingerprint `3b947b07cd8f7c8b`. Flags off (no embeddings, reranker or LLM), FY2027 store.
Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.

**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked to a BACKLOG item, and are shown next to passes so they never read as successes.

| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |
|---:|---:|---:|---:|---:|
| 2000 | 2000 | **0** | **0** | 100.0% |

ICD top-1 73.8% (n=5029); severe alert recall 100.0% (n=471); alert precision 33.3% (n=1625); latency P95 1.64s, max 5.64s.

**Review load** (a fix that only sends more notes to review is not an improvement):

- documents routed to review or hold: 96.5% (n=2000)
- of which ONLY because lines were flagged as not interpreted: 5.8% (n=2000)
- lines flagged: 3.4% (n=77655); lines ignored with a reason: 61.2% (n=77655)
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
| cardiology | 134 | 134 | **0** | **0** | 70.0% (n=327) | 100.0% (n=51) | 28.2% (n=181) | 9.4% (n=340) | 98.5% (n=134) | 2.2% (n=134) | 9.4% (n=2229) | 37.6% (n=2229) | 2.05 |
| dermatology | 133 | 133 | **0** | **0** | 100.0% (n=310) | 100.0% (n=51) | 52.0% (n=98) | 2.4% (n=333) | 95.5% (n=133) | 4.5% (n=133) | 7.7% (n=2087) | 38.2% (n=2087) | 1.43 |
| emergency | 133 | 133 | **0** | **0** | 81.2% (n=324) | 100.0% (n=28) | 20.1% (n=139) | 0.9% (n=349) | 97.7% (n=133) | 8.3% (n=133) | 1.2% (n=15930) | 76.8% (n=15930) | 1.54 |
| endocrine | 134 | 134 | **0** | **0** | 86.2% (n=355) | 100.0% (n=25) | 36.8% (n=117) | 0.5% (n=382) | 94.0% (n=134) | 4.5% (n=134) | 7.8% (n=2149) | 38.2% (n=2149) | 1.43 |
| geriatrics | 133 | 133 | **0** | **0** | 51.4% (n=362) | - | 41.4% (n=70) | 6.1% (n=377) | 99.2% (n=133) | 7.5% (n=133) | 9.0% (n=2042) | 38.4% (n=2042) | 1.64 |
| gi | 134 | 134 | **0** | **0** | 66.2% (n=364) | 100.0% (n=14) | 32.3% (n=93) | 0.5% (n=386) | 98.5% (n=134) | 2.2% (n=134) | 0.9% (n=18177) | 67.5% (n=18177) | 2.49 |
| infection | 133 | 133 | **0** | **0** | 95.9% (n=343) | 100.0% (n=31) | 31.6% (n=98) | 3.5% (n=368) | 82.0% (n=133) | 27.8% (n=133) | 8.1% (n=2143) | 37.9% (n=2143) | 1.31 |
| msk | 133 | 133 | **0** | **0** | 66.9% (n=311) | 100.0% (n=57) | 33.0% (n=173) | 5.8% (n=345) | 98.5% (n=133) | 5.3% (n=133) | 8.2% (n=2160) | 37.4% (n=2160) | 1.52 |
| neuro | 133 | 133 | **0** | **0** | 76.4% (n=326) | - | 0.0% (n=48) | 8.8% (n=340) | 98.5% (n=133) | 6.8% (n=133) | 8.6% (n=2048) | 40.1% (n=2048) | 1.57 |
| obstetrics | 133 | 133 | **0** | **0** | 52.2% (n=318) | 100.0% (n=31) | 30.1% (n=103) | 0.6% (n=336) | 99.2% (n=133) | 4.5% (n=133) | 8.1% (n=2136) | 35.4% (n=2136) | 1.64 |
| oncology | 133 | 133 | **0** | **0** | 15.7% (n=306) | - | 0.0% (n=55) | 0.6% (n=321) | 92.5% (n=133) | 6.0% (n=133) | 0.9% (n=18147) | 74.2% (n=18147) | 1.58 |
| paediatrics | 133 | 133 | **0** | **0** | 79.8% (n=316) | 100.0% (n=46) | 50.0% (n=92) | 5.9% (n=336) | 100.0% (n=133) | 0.8% (n=133) | 8.5% (n=2052) | 38.8% (n=2052) | 1.72 |
| psych | 133 | 133 | **0** | **0** | 92.2% (n=332) | 100.0% (n=37) | 31.1% (n=119) | 2.3% (n=350) | 100.0% (n=133) | 0.8% (n=133) | 9.1% (n=2106) | 35.9% (n=2106) | 1.59 |
| renal | 134 | 134 | **0** | **0** | 78.5% (n=358) | 100.0% (n=50) | 42.2% (n=135) | 6.6% (n=365) | 99.2% (n=134) | 1.5% (n=134) | 8.9% (n=2128) | 35.8% (n=2128) | 1.45 |
| respiratory | 134 | 134 | **0** | **0** | 88.9% (n=377) | 100.0% (n=50) | 48.1% (n=104) | 1.7% (n=408) | 93.3% (n=134) | 4.5% (n=134) | 7.7% (n=2121) | 37.3% (n=2121) | 1.76 |

## Known-gap registry

| Entry | Invariant | Hits (store) | Backlog | Root cause |
|---|---|---:|---|---|

See reports/failure_triage.md for every failure by cluster.
