# Robustness report

Corpus `c268887d1d56` (dev, seed 4101, 2000 notes), pipeline/knowledge fingerprint `5be119869dfeb117`. Flags off (no embeddings, reranker or LLM), FY2027 store.
Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.

**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked to a BACKLOG item, and are shown next to passes so they never read as successes.

| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |
|---:|---:|---:|---:|---:|
| 2000 | 1979 | **21** | **0** | 99.0% |

ICD top-1 73.0% (n=5029); severe alert recall 100.0% (n=471); alert precision 32.9% (n=1646); latency P95 2.03s, max 6.45s.

**Review load** (a fix that only sends more notes to review is not an improvement):

- documents routed to review or hold: 96.4% (n=2000)
- of which ONLY because lines were flagged as not interpreted: 5.7% (n=2000)
- lines flagged: 3.5% (n=77655); lines ignored with a reason: 76.1% (n=77655)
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
| I8 | No duplicate alerts (same drug set and alert type) | 1979 | **21** | **0** | 99.0% |
| I9 | Negated / historical / family / possible mentions are never active | 2000 | **0** | **0** | 100.0% |
| I10 | A note with a contradiction never routes to quick approval | 2000 | **0** | **0** | 100.0% |
| I11 | Every expected alert from existing knowledge is raised at its minimum severity | 2000 | **0** | **0** | 100.0% |
| I12 | Corpus latency P95 within the text target | 1 | **0** | **0** | 100.0% |
| I13 | A prescription with a missing frequency is held for the prescriber | 2000 | **0** | **0** | 100.0% |
| I14 | Every input line is used, ignored with a reason, or flagged; no gold line is ignored | 2000 | **0** | **0** | 100.0% |

## Areas (notes)

| Area | Notes | Clean | **Known gap** | **New failure** | ICD top-1 | Severe alert recall | Alert precision | Dx abstention | Doc review/hold | Review only (flagged lines) | Lines flagged | Lines ignored | P95 s |
|---|---:|---:|---:|---:|---|---|---|---|---|---|---|---|---:|
| cardiology | 134 | 134 | **0** | **0** | 70.0% (n=327) | 100.0% (n=51) | 28.2% (n=181) | 9.4% (n=341) | 98.5% (n=134) | 2.2% (n=134) | 9.6% (n=2229) | 41.0% (n=2229) | 1.99 |
| dermatology | 133 | 133 | **0** | **0** | 100.0% (n=310) | 100.0% (n=51) | 52.0% (n=98) | 3.5% (n=340) | 95.5% (n=133) | 4.5% (n=133) | 7.9% (n=2087) | 41.6% (n=2087) | 1.97 |
| emergency | 133 | 121 | **12** | **0** | 81.2% (n=324) | 100.0% (n=28) | 18.5% (n=151) | 2.5% (n=358) | 97.7% (n=133) | 8.3% (n=133) | 1.2% (n=15930) | 92.1% (n=15930) | 2.03 |
| endocrine | 134 | 134 | **0** | **0** | 86.2% (n=355) | 100.0% (n=25) | 36.8% (n=117) | 0.5% (n=382) | 94.0% (n=134) | 4.5% (n=134) | 7.8% (n=2149) | 42.3% (n=2149) | 1.73 |
| geriatrics | 133 | 133 | **0** | **0** | 51.4% (n=362) | - | 41.4% (n=70) | 2.4% (n=380) | 99.2% (n=133) | 7.5% (n=133) | 9.1% (n=2042) | 41.7% (n=2042) | 2.23 |
| gi | 134 | 134 | **0** | **0** | 55.2% (n=364) | 100.0% (n=14) | 32.3% (n=93) | 1.3% (n=390) | 98.5% (n=134) | 0.8% (n=134) | 0.9% (n=18177) | 93.3% (n=18177) | 2.70 |
| infection | 133 | 133 | **0** | **0** | 95.9% (n=343) | 100.0% (n=31) | 31.6% (n=98) | 3.5% (n=369) | 82.0% (n=133) | 27.1% (n=133) | 8.1% (n=2143) | 41.5% (n=2143) | 1.94 |
| msk | 133 | 133 | **0** | **0** | 66.9% (n=311) | 100.0% (n=57) | 33.0% (n=173) | 6.8% (n=351) | 98.5% (n=133) | 5.3% (n=133) | 8.4% (n=2160) | 40.9% (n=2160) | 1.88 |
| neuro | 133 | 133 | **0** | **0** | 76.4% (n=326) | - | 0.0% (n=48) | 8.8% (n=341) | 98.5% (n=133) | 6.8% (n=133) | 8.6% (n=2048) | 44.2% (n=2048) | 1.83 |
| obstetrics | 133 | 133 | **0** | **0** | 52.2% (n=318) | 100.0% (n=31) | 30.1% (n=103) | 2.3% (n=342) | 97.7% (n=133) | 4.5% (n=133) | 8.2% (n=2136) | 38.7% (n=2136) | 2.00 |
| oncology | 133 | 133 | **0** | **0** | 15.7% (n=306) | - | 0.0% (n=55) | 1.2% (n=324) | 92.5% (n=133) | 6.0% (n=133) | 0.9% (n=18147) | 93.6% (n=18147) | 2.22 |
| paediatrics | 133 | 133 | **0** | **0** | 79.8% (n=316) | 100.0% (n=46) | 50.0% (n=92) | 7.3% (n=344) | 100.0% (n=133) | 0.8% (n=133) | 8.6% (n=2052) | 42.4% (n=2052) | 2.02 |
| psych | 133 | 124 | **9** | **0** | 92.2% (n=332) | 100.0% (n=37) | 28.9% (n=128) | 2.8% (n=355) | 100.0% (n=133) | 0.8% (n=133) | 9.2% (n=2106) | 39.6% (n=2106) | 2.11 |
| renal | 134 | 134 | **0** | **0** | 78.5% (n=358) | 100.0% (n=50) | 42.2% (n=135) | 7.8% (n=373) | 99.2% (n=134) | 1.5% (n=134) | 8.9% (n=2128) | 39.1% (n=2128) | 2.31 |
| respiratory | 134 | 134 | **0** | **0** | 88.9% (n=377) | 100.0% (n=50) | 48.1% (n=104) | 2.7% (n=412) | 93.3% (n=134) | 4.5% (n=134) | 7.7% (n=2121) | 40.8% (n=2121) | 2.06 |

## Known-gap registry

| Entry | Invariant | Hits (store) | Backlog | Root cause |
|---|---|---:|---|---|
| KG-005 | I8 | 21 | RB-5 | The high-alert-medication flag is raised twice for the same drug (tramadol) |

See reports/failure_triage.md for every failure by cluster.
