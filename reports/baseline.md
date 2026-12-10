# Evaluation baseline (store, FY2027)

Dataset `data/eval/synthetic_v1.jsonl` (300 records, sha256 `e6fc08804bdf`), generated 2026-12-10T10:52:24Z.

> **NOT a gold set: records are not expert-annotated gold; these numbers are not evidence of clinical performance.**

| Metric | Value | Gated |
|---|---|---|
| icd_top1_3char | 0.8679 |  |
| icd_top1_full | 0.8446 | yes |
| candidate_recall_at_10 | 0.8184 |  |
| severe_alert_recall | 1.0 | yes |
| alert_precision | 0.6716 |  |
| ece | 0.0419 |  |
| latency_p95_seconds | 1.3346 |  |
| history_zcode_recall | 0.0 |  |
| latency_p95_excluding_llm_wait_seconds | 1.3346 |  |

## Per-stage

- NER F1 diagnoses: 0.9944, drugs: 1.0
- Assertion accuracy: 1.000 (530/530); by class: absent 1.000 (56/56), family 1.000 (32/32), historical 1.000 (31/31), possible 1.000 (31/31), present 1.000 (380/380)
- Candidate recall@10 (raw retriever): 0.818 (311/380)
- Candidate recall after cut-off: 0.871 (331/380)
- Final top-1 (full code): 0.845 (326/386)
- Drug-inferred suggestions: recall 1.000 (24/24), unexpected 0, leaked into active codes 0
- History Z codes (secondary, non-active): recall 0.000 (0/31), coded as active instead 0

ICD error attribution (386 present gold codes; first stage that lost the code):

| Bucket | Count |
|---|---|
| correct | 326 |
| ner_miss | 6 |
| assertion_wrong | 0 |
| retrieval_miss | 39 |
| cutoff_drop | 10 |
| ranking_miss | 5 |
| abstained | 0 |
| wrong_code_unattributed | 0 |

Tags: diagnosis-level tags slice the ICD and assertion columns; record-level tags slice records and alerts (a diagnosis tag is also a record tag).

| Tag | Records | ICD top-1 full | Recall@10 | Assertion acc. | Alerts raised | Alert precision |
|---|---|---|---|---|---|---|
| abbreviation | 56 | 0.607 (34/56) | 0.680 (34/50) | 1.000 (50/50) | 6 | 0.833 (5/6) |
| benign_pair | 45 | - | - | - | 0 | - |
| combination | 30 | 1.000 (69/69) | 0.565 (39/69) | 1.000 (69/69) | 0 | - |
| control | 51 | 1.000 (84/84) | 1.000 (84/84) | 1.000 (84/84) | 0 | - |
| drug_inferred | 24 | - | - | - | 0 | - |
| drug_inferred_control | 9 | - | - | - | 0 | - |
| hard_dx | 96 | - | - | - | 0 | - |
| missing_frequency | 7 | - | - | - | 0 | - |
| misspelling | 67 | 0.910 (61/67) | 1.000 (67/67) | 1.000 (67/67) | 23 | 0.522 (12/23) |
| not_active | 123 | - | - | 1.000 (150/150) | 26 | 0.808 (21/26) |
| paraphrase | 49 | 0.408 (20/49) | 0.531 (26/49) | 1.000 (49/49) | 3 | 0.667 (2/3) |
| rare | 61 | 0.951 (58/61) | 1.000 (61/61) | 1.000 (61/61) | 9 | 0.556 (5/9) |
| severe_alert | 45 | - | - | - | 67 | 0.672 (45/67) |
