# LLM (openai/gpt-oss-120b, rewrite+selector) on synthetic_v1, FY2027

> **NOT a gold set: records are not expert-annotated gold; these numbers are not evidence of clinical performance.**

Baseline run reproduces reports/baseline.json: **True**

**Misspelling / rare drop vs baseline: none**

LLM usage (emb+llm run): 6 calls, 653 cache hits, 2238 prompt + 563 completion tokens, 0 retries, 8 s rate-limit waiting

| Metric | baseline | embeddings | emb+llm |
|---|---|---|---|
| icd_top1_full | 0.8446 | 0.8446 | 0.9482 |
| icd_top1_3char | 0.8679 | 0.8679 | 0.9715 |
| candidate_recall_at_10 | 0.8184 | 0.8289 | 0.8684 |
| ece | 0.0419 | 0.0419 | 0.0151 |
| severe_alert_recall | 1.0000 | 1.0000 | 1.0000 |
| latency_p95_seconds | 1.7058 | 2.4264 | 2.0259 |
| latency_p95_excluding_llm_wait_seconds | 1.7058 | 2.4264 | 2.0259 |

| Top-1 by tag | baseline | embeddings | emb+llm |
|---|---|---|---|
| paraphrase | 0.408 (20/49) | 0.408 (20/49) | 0.775 (38/49) |
| abbreviation | 0.607 (34/56) | 0.607 (34/56) | 0.893 (50/56) |
| misspelling | 0.910 (61/67) | 0.910 (61/67) | 1.000 (67/67) |
| rare | 0.951 (58/61) | 0.951 (58/61) | 0.951 (58/61) |
| combination | 1.000 (69/69) | 1.000 (69/69) | 1.000 (69/69) |
| control | 1.000 (84/84) | 1.000 (84/84) | 1.000 (84/84) |

| Error bucket | baseline | embeddings | emb+llm |
|---|---|---|---|
| correct | 326 | 326 | 366 |
| ner_miss | 6 | 6 | 6 |
| assertion_wrong | 0 | 0 | 0 |
| retrieval_miss | 39 | 35 | 9 |
| cutoff_drop | 10 | 14 | 0 |
| ranking_miss | 5 | 5 | 5 |
| abstained | 0 | 0 | 0 |
| wrong_code_unattributed | 0 | 0 | 0 |
