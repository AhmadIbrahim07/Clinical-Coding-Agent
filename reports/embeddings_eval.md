# Embedding channel: flag off vs on (ICD-10-CM FY2027 store, synthetic_v1)

> **NOT a gold set: records are not expert-annotated gold; these numbers are not evidence of clinical performance.**

Flag-off run reproduces reports/baseline.json: **True**

Embedding status with the flag on: FY2026: index not built for ICD-10-CM FY2026; using lexical channels | FY2026-APR: index not built for ICD-10-CM FY2026-APR; using lexical channels | FY2027: available for ICD-10-CM FY2027 (74879 codes, BAAI/bge-small-en-v1.5)

| Metric | Off | On | Change |
|---|---|---|---|
| icd_top1_full | 0.8161 | 0.8161 | +0.0000 |
| candidate_recall_at_10 | 0.7895 | 0.8289 | +0.0394 |
| icd_top1_3char | 0.8679 | 0.8679 | +0.0000 |
| ece | 0.0670 | 0.0670 | +0.0000 |
| severe_alert_recall | 1.0000 | 1.0000 | +0.0000 |
| latency_p95_seconds | 1.1866 | 1.2914 | +0.1048 |

| Tag | Top-1 off | Top-1 on | Recall@10 off | Recall@10 on |
|---|---|---|---|---|
| paraphrase | 0.408 (20/49) | 0.408 (20/49) | 0.531 (26/49) | 0.531 (26/49) |
| abbreviation | 0.482 (27/56) | 0.482 (27/56) | 0.540 (27/50) | 0.760 (38/50) |
| misspelling | 0.910 (61/67) | 0.910 (61/67) | 1.000 (67/67) | 1.000 (67/67) |
| rare | 0.951 (58/61) | 0.951 (58/61) | 1.000 (61/61) | 1.000 (61/61) |
| combination | 0.942 (65/69) | 0.942 (65/69) | 0.507 (35/69) | 0.565 (39/69) |
| control | 1.000 (84/84) | 1.000 (84/84) | 1.000 (84/84) | 1.000 (84/84) |

| Error bucket | Off | On |
|---|---|---|
| correct | 315 | 315 |
| ner_miss | 6 | 6 |
| assertion_wrong | 0 | 0 |
| retrieval_miss | 50 | 35 |
| cutoff_drop | 10 | 25 |
| ranking_miss | 5 | 5 |
| abstained | 0 | 0 |
| wrong_code_unattributed | 0 | 0 |
