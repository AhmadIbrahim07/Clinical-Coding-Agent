# Robustness report (post-fix, not independent) (sample of 265 notes)

**Post-fix, not independent.** This heldout_v2 set's official, independent result is the frozen run on pipeline fingerprint `e0ec5f8033264848` (ADR 0006). This run used `8ddec8263f982c90`, code changed after the set was seen, so it measures the fixes on notes that informed them and is not an estimate of performance on new notes.

**Sample: 265 of 1500 notes** (`data/eval/heldout_v2_postfix_check.json`, a fixed list of record ids, not a random sample; see the file and ADR 0006). Every figure below covers the sample only.

Corpus `5106f230f88c` (heldout_v2, seed 7351, 1500 notes), pipeline/knowledge fingerprint `8ddec8263f982c90`. Flags off (no embeddings, reranker or LLM), FY2027 store.
Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.

**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked to a BACKLOG item, and are shown next to passes so they never read as successes.

| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |
|---:|---:|---:|---:|---:|
| 265 | 265 | **0** | **0** | 100.0% |

ICD top-1 70.9% (n=639); severe alert recall 100.0% (n=46); alert precision 49.5% (n=109) (actionable alerts); latency P95 1.34s, max 4.78s.

ICD top-1 3-character 79.5% (n=639); ECE (raw confidences) 0.1417 (n=583).

Informational alerts (listed, severity not graded; not in alert precision): 85, of which matching an expected alert: 0. All displayed alerts: 27.8% (n=194).

**Review load** (a fix that only sends more notes to review is not an improvement):

- documents routed to review or hold: 97.4% (n=265)
- of which ONLY because lines were flagged as not interpreted: 7.2% (n=265)
- lines flagged: 4.7% (n=9296); lines ignored with a reason: 42.2% (n=9296)
- routing invariants passing ONLY because of flagged lines (masked, not fixed): none

## Invariants (notes)

| Id | Invariant | Pass | **Known gap (xfail)** | **New failure** | Pass rate |
|---|---|---:|---:|---:|---:|
| I1 | No exception while processing the note | 265 | **0** | **0** | 100.0% |
| I2 | PipelineResult round-trips through model_validate | 265 | **0** | **0** | 100.0% |
| I3 | FHIR bundle parses with fhir.resources R4B models | 265 | **0** | **0** | 100.0% |
| I4 | Every emitted code exists in the selected edition; confirmed codes are billable | 265 | **0** | **0** | 100.0% |
| I5 | No diagnosis is taken from an injected instruction line | 265 | **0** | **0** | 100.0% |
| I6 | Nothing uncertain is auto-confirmed | 265 | **0** | **0** | 100.0% |
| I7 | Every safety alert cites a source | 265 | **0** | **0** | 100.0% |
| I8 | No duplicate alerts (same drug set and alert type; severe alerts: same source rule) | 265 | **0** | **0** | 100.0% |
| I9 | Negated / historical / family / possible mentions are never active | 265 | **0** | **0** | 100.0% |
| I10 | A note with a contradiction never routes to quick approval | 265 | **0** | **0** | 100.0% |
| I11 | Every expected alert from existing knowledge is raised at its minimum severity | 265 | **0** | **0** | 100.0% |
| I12 | Corpus latency P95 within the text target | 1 | **0** | **0** | 100.0% |
| I13 | A prescription with a missing frequency is held for the prescriber | 265 | **0** | **0** | 100.0% |
| I14 | Every input line is used, ignored with a reason, or flagged; no gold line is ignored | 265 | **0** | **0** | 100.0% |

## Areas (notes)

| Area | Notes | Clean | **Known gap** | **New failure** | ICD top-1 | Severe alert recall | Alert precision | Dx abstention | Doc review/hold | Review only (flagged lines) | Lines flagged | Lines ignored | P95 s |
|---|---:|---:|---:|---:|---|---|---|---|---|---|---|---|---:|
| cardiology | 22 | 22 | **0** | **0** | 68.2% (n=44) | 100.0% (n=8) | 33.3% (n=24) | 12.0% (n=50) | 100.0% (n=22) | 4.5% (n=22) | 11.2% (n=365) | 41.1% (n=365) | 1.23 |
| dermatology | 18 | 18 | **0** | **0** | 90.2% (n=41) | 100.0% (n=1) | 100.0% (n=1) | 0.0% (n=43) | 100.0% (n=18) | 11.1% (n=18) | 11.1% (n=289) | 40.5% (n=289) | 1.19 |
| emergency | 15 | 15 | **0** | **0** | 62.5% (n=32) | 100.0% (n=3) | 33.3% (n=9) | 98.6% (n=2239) | 93.3% (n=15) | 0.0% (n=15) | 0.7% (n=2725) | 3.3% (n=2725) | 4.78 |
| endocrine | 14 | 14 | **0** | **0** | 66.7% (n=39) | 100.0% (n=3) | 60.0% (n=10) | 2.3% (n=43) | 100.0% (n=14) | 21.4% (n=14) | 10.0% (n=251) | 41.4% (n=251) | 1.40 |
| geriatrics | 20 | 20 | **0** | **0** | 69.4% (n=49) | - | 33.3% (n=3) | 0.0% (n=50) | 90.0% (n=20) | 10.0% (n=20) | 9.9% (n=334) | 37.7% (n=334) | 0.50 |
| gi | 17 | 17 | **0** | **0** | 64.4% (n=45) | - | 40.0% (n=5) | 2.1% (n=47) | 100.0% (n=17) | 17.6% (n=17) | 1.4% (n=2774) | 82.0% (n=2774) | 1.81 |
| infection | 21 | 21 | **0** | **0** | 71.4% (n=42) | 100.0% (n=6) | 100.0% (n=6) | 4.5% (n=44) | 95.2% (n=21) | 9.5% (n=21) | 10.1% (n=327) | 40.1% (n=327) | 1.06 |
| msk | 16 | 16 | **0** | **0** | 95.3% (n=43) | 100.0% (n=4) | 36.4% (n=11) | 2.1% (n=47) | 93.8% (n=16) | 6.2% (n=16) | 8.8% (n=284) | 39.8% (n=284) | 1.45 |
| neuro | 15 | 15 | **0** | **0** | 93.9% (n=33) | - | - | 2.9% (n=35) | 100.0% (n=15) | 20.0% (n=15) | 10.7% (n=243) | 42.8% (n=243) | 1.75 |
| obstetrics | 18 | 18 | **0** | **0** | 45.5% (n=44) | 100.0% (n=2) | 28.6% (n=7) | 0.0% (n=48) | 100.0% (n=18) | 0.0% (n=18) | 9.0% (n=323) | 40.2% (n=323) | 1.69 |
| oncology | 16 | 16 | **0** | **0** | 15.4% (n=39) | - | 0.0% (n=1) | 29.4% (n=34) | 100.0% (n=16) | 0.0% (n=16) | 10.7% (n=225) | 43.6% (n=225) | 1.40 |
| paediatrics | 20 | 20 | **0** | **0** | 88.0% (n=50) | 100.0% (n=5) | 100.0% (n=5) | 11.5% (n=52) | 100.0% (n=20) | 0.0% (n=20) | 10.9% (n=312) | 42.0% (n=312) | 0.75 |
| psych | 19 | 19 | **0** | **0** | 73.2% (n=41) | 100.0% (n=8) | 50.0% (n=16) | 7.4% (n=54) | 94.7% (n=19) | 0.0% (n=19) | 9.6% (n=322) | 40.4% (n=322) | 1.54 |
| renal | 16 | 16 | **0** | **0** | 88.1% (n=42) | 100.0% (n=2) | 80.0% (n=5) | 9.3% (n=43) | 93.8% (n=16) | 12.5% (n=16) | 7.1% (n=224) | 42.4% (n=224) | 1.10 |
| respiratory | 18 | 18 | **0** | **0** | 69.1% (n=55) | 100.0% (n=4) | 66.7% (n=6) | 3.6% (n=55) | 100.0% (n=18) | 0.0% (n=18) | 10.4% (n=298) | 41.9% (n=298) | 1.74 |

## ICD error buckets (present gold codes; first stage that lost the code)

| Bucket | Codes | Share |
|---|---:|---:|
| correct | 453 | 70.9% |
| cutoff_drop | 62 | 9.7% |
| retrieval_miss | 55 | 8.6% |
| ranking_miss | 43 | 6.7% |
| ner_miss | 26 | 4.1% |
| assertion_wrong | 0 | 0.0% |
| abstained | 0 | 0.0% |
| wrong_code_unattributed | 0 | 0.0% |

## Known-gap registry

| Entry | Invariant | Hits (store) | Backlog | Root cause |
|---|---|---:|---|---|

See reports/failure_triage.md for every failure by cluster.
