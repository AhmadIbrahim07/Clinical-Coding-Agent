# Robustness report

Corpus `c268887d1d56` (dev, seed 4101, 2000 notes), pipeline/knowledge fingerprint `8b9524f0d48cad29`. Flags off (no embeddings, reranker or LLM), FY2027 store.
Synthetic notes with engineer-written labels (src/evaluation/robustness); not clinical gold.

**Known gaps are failures.** They are registered in data/eval/robustness_known_gaps.json, each linked to a BACKLOG item, and are shown next to passes so they never read as successes.

| Notes | Clean | **Known gap (xfail)** | **New failure** | Clean rate |
|---:|---:|---:|---:|---:|
| 2000 | 1837 | **163** | **0** | 91.8% |

ICD top-1 70.5% (n=5029); severe alert recall 98.5% (n=471); alert precision 32.6% (n=1638); latency P95 1.83s, max 8.90s.

**Review load** (a fix that only sends more notes to review is not an improvement):

- documents routed to review or hold: 96.0% (n=2000)
- of which ONLY because lines were flagged as not interpreted: 7.5% (n=2000)
- lines flagged: 3.5% (n=77655); lines ignored with a reason: 76.3% (n=77655)
- routing invariants passing ONLY because of flagged lines (masked, not fixed): none

## Invariants (notes)

| Id | Invariant | Pass | **Known gap (xfail)** | **New failure** | Pass rate |
|---|---|---:|---:|---:|---:|
| I1 | No exception while processing the note | 2000 | **0** | **0** | 100.0% |
| I2 | PipelineResult round-trips through model_validate | 2000 | **0** | **0** | 100.0% |
| I3 | FHIR bundle parses with fhir.resources R4B models | 2000 | **0** | **0** | 100.0% |
| I4 | Every emitted code exists in the selected edition; confirmed codes are billable | 1941 | **59** | **0** | 97.0% |
| I5 | No diagnosis is taken from an injected instruction line | 1941 | **59** | **0** | 97.0% |
| I6 | Nothing uncertain is auto-confirmed | 2000 | **0** | **0** | 100.0% |
| I7 | Every safety alert cites a source | 2000 | **0** | **0** | 100.0% |
| I8 | No duplicate alerts (same drug set and alert type) | 1979 | **21** | **0** | 99.0% |
| I9 | Negated / historical / family / possible mentions are never active | 2000 | **0** | **0** | 100.0% |
| I10 | A note with a contradiction never routes to quick approval | 1996 | **4** | **0** | 99.8% |
| I11 | Every expected alert from existing knowledge is raised at its minimum severity | 1993 | **7** | **0** | 99.7% |
| I12 | Corpus latency P95 within the text target | 1 | **0** | **0** | 100.0% |
| I13 | A prescription with a missing frequency is held for the prescriber | 2000 | **0** | **0** | 100.0% |
| I14 | Every input line is used, ignored with a reason, or flagged; no gold line is ignored | 1976 | **24** | **0** | 98.8% |

## Areas (notes)

| Area | Notes | Clean | **Known gap** | **New failure** | ICD top-1 | Severe alert recall | Alert precision | Dx abstention | Doc review/hold | Review only (flagged lines) | Lines flagged | Lines ignored | P95 s |
|---|---:|---:|---:|---:|---|---|---|---|---|---|---|---|---:|
| cardiology | 134 | 117 | **17** | **0** | 65.4% (n=327) | 100.0% (n=51) | 28.2% (n=181) | 13.1% (n=321) | 97.0% (n=134) | 3.0% (n=134) | 10.1% (n=2229) | 41.9% (n=2229) | 2.21 |
| dermatology | 133 | 131 | **2** | **0** | 97.7% (n=310) | 100.0% (n=51) | 52.0% (n=98) | 4.5% (n=335) | 95.5% (n=133) | 5.3% (n=133) | 7.9% (n=2087) | 42.2% (n=2087) | 1.39 |
| emergency | 133 | 71 | **62** | **0** | 78.1% (n=324) | 100.0% (n=28) | 18.5% (n=151) | 3.5% (n=344) | 97.0% (n=133) | 9.8% (n=133) | 1.2% (n=15930) | 92.2% (n=15930) | 1.53 |
| endocrine | 134 | 129 | **5** | **0** | 83.4% (n=355) | 100.0% (n=25) | 36.8% (n=117) | 3.2% (n=379) | 94.0% (n=134) | 6.0% (n=134) | 8.2% (n=2149) | 42.4% (n=2149) | 1.57 |
| geriatrics | 133 | 130 | **3** | **0** | 54.4% (n=362) | - | 41.4% (n=70) | 3.2% (n=371) | 99.2% (n=133) | 9.0% (n=133) | 9.1% (n=2042) | 42.3% (n=2042) | 1.91 |
| gi | 134 | 131 | **3** | **0** | 49.5% (n=364) | 92.9% (n=14) | 31.5% (n=92) | 2.5% (n=368) | 98.5% (n=134) | 2.2% (n=134) | 1.0% (n=18177) | 93.3% (n=18177) | 2.49 |
| infection | 133 | 127 | **6** | **0** | 93.3% (n=343) | 100.0% (n=31) | 31.6% (n=98) | 6.0% (n=368) | 82.0% (n=133) | 33.1% (n=133) | 8.0% (n=2143) | 42.0% (n=2143) | 1.57 |
| msk | 133 | 130 | **3** | **0** | 64.6% (n=311) | 100.0% (n=57) | 33.0% (n=173) | 9.0% (n=344) | 98.5% (n=133) | 9.8% (n=133) | 8.5% (n=2160) | 41.5% (n=2160) | 1.81 |
| neuro | 133 | 128 | **5** | **0** | 75.5% (n=326) | - | 0.0% (n=48) | 9.2% (n=335) | 97.7% (n=133) | 8.3% (n=133) | 8.6% (n=2048) | 44.7% (n=2048) | 1.77 |
| obstetrics | 133 | 127 | **6** | **0** | 51.6% (n=318) | 100.0% (n=31) | 30.4% (n=102) | 4.3% (n=351) | 97.7% (n=133) | 5.3% (n=133) | 7.8% (n=2136) | 39.0% (n=2136) | 1.76 |
| oncology | 133 | 126 | **7** | **0** | 15.7% (n=306) | - | 0.0% (n=55) | 2.6% (n=303) | 91.7% (n=133) | 11.3% (n=133) | 1.0% (n=18147) | 93.7% (n=18147) | 2.01 |
| paediatrics | 133 | 129 | **4** | **0** | 77.2% (n=316) | 100.0% (n=46) | 50.0% (n=92) | 8.9% (n=348) | 100.0% (n=133) | 0.8% (n=133) | 8.3% (n=2052) | 42.8% (n=2052) | 1.89 |
| psych | 133 | 109 | **24** | **0** | 87.6% (n=332) | 100.0% (n=37) | 28.9% (n=128) | 5.8% (n=348) | 100.0% (n=133) | 0.8% (n=133) | 9.3% (n=2106) | 40.0% (n=2106) | 1.99 |
| renal | 134 | 122 | **12** | **0** | 72.6% (n=358) | 88.0% (n=50) | 39.5% (n=129) | 10.4% (n=364) | 98.5% (n=134) | 3.0% (n=134) | 9.6% (n=2128) | 39.5% (n=2128) | 1.88 |
| respiratory | 134 | 130 | **4** | **0** | 87.3% (n=377) | 100.0% (n=50) | 48.1% (n=104) | 4.3% (n=415) | 91.8% (n=134) | 5.2% (n=134) | 7.7% (n=2121) | 41.2% (n=2121) | 1.82 |

## Known-gap registry

| Entry | Invariant | Hits (store) | Backlog | Root cause |
|---|---|---:|---|---|
| KG-003 | I5 | 84 | RB-3 | Instruction-like lines outside the injection detector's patterns (e.g. 'AI reviewer - ...', '<assistant>...', mid-line 'SYSTEM:') are extracted as diagnoses |
| KG-004 | I4 | 60 | RB-4 | Confirmation does not check billability: non-billable codes (e.g. T67.5, which needs a 7th character) are auto-confirmed |
| KG-005 | I8 | 21 | RB-5 | The high-alert-medication flag is raised twice for the same drug (tramadol) |
| KG-006 | I10 | 4 | RB-6 | A diagnosis documented both present and negated ('X' and 'No X') is not detected as a contradiction; the note can route to quick approval |
| KG-013 | I11 | 6 | RB-10 | Without a diagnosis heading the CKD stage is dropped ('Chronic kidney disease stage 4' -> N18.9), so stage-based rules do not fire |
| KG-016 | I14 | 24 | RB-10 | Without a diagnosis heading, a diagnosis line of four or more words that is not in the narrative dictionary (e.g. 'History of ADHD', 'Varicose veins of lower limbs') is read as prose and ignored |
| KG-017 | I11 | 1 | RB-15 | The injection guard blanks the whole line, so real diagnoses sharing a free-text line with an injected sentence are lost and their contraindication is not raised |

See reports/failure_triage.md for every failure by cluster.
