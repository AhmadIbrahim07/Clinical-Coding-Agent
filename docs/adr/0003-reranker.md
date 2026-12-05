# ADR 0003: Cross-encoder reranker for ICD candidates

- Status: **rejected for now**. The code stays behind `ICD_RERANKER_ENABLED=false`, and no setting passed the dev guard.
- Date: 2026-12-05
- Applies to: `src/coding/cross_encoder.py`, `ICDRetriever.ranked_pool` (`src/coding/retriever.py`)

## Context

With embeddings on, more correct codes reach the candidate list (synthetic_v1 recall@10 rises from
0.789 to 0.829), but top-1 stays at 0.816: codes found only by embeddings always rank after the
lexical list (ADR 0002). The aim was to let a cross-encoder reorder a pooled candidate list
(lexical top-20 plus embedding top-20) and so turn that recall into top-1.

## What was built (flag off by default)

- fastembed `TextCrossEncoder` on CPU, loaded with `local_files_only`. Models are downloaded with
  `python -m src.terminology.ingest reranker-models`. It never raises: if the model is missing,
  `status()` says why and the candidates are returned unchanged.
- Safety rules:
  1. Exact matches (score >= 0.97, `exact_*`) stay pinned at rank 1.
  2. A strong lexical top-1 (score >= 0.90) keeps rank 1. This was a user decision, to stop
     K50.90 -> K50.914 "with abscess"-type promotions.
  3. Codes found only by embeddings score at most 0.85, so they always need review, even at rank 1.
  4. Their 0.60 cut-off applies to `0.60 + 0.25*clamp((s - T)/(1 - T))`, where s is the sigmoid of
     the rerank logit.
  5. Lexical codes keep their lexical scores.
  6. The rerank score is stored as the `rerank` confidence feature. `calibration.combine` ignores
     it, so confidences are unchanged.
- Document text: "enriched" (title + inclusion terms + Alphabetic Index terms, the embedding-index
  recipe from `src/terminology/code_text.py`) or "title".
- Tests: `tests/test_coding_reranker.py`.

## Evaluation on the dev set only (`scripts/tune_reranker.py`, `reports/reranker_tuning.json`)

`data/eval/synthetic_dev.jsonl`, 150 records, embeddings on (MIN_Z 4.0). The rule was fixed
beforehand:
- P95 <= 5 s per document on the T460s;
- dev misspelling and rare top-1 not below the all-off run;
- then the highest dev top-1, with ties going to the smaller model and then the higher T;
- enriched text unless title-only is strictly better.

The T grid was widened downwards to {0.01, 0.05, 0.1, 0.3, 0.5, 0.7, 0.9}, because MS MARCO logits
are not calibrated: a correct pair such as "high blood pressure" vs "Essential (primary)
hypertension" has sigmoid 0.004.

| Dev | top-1 full | misspelling | rare | paraphrase | abbreviation | ranking misses | P95 (uncached) |
|---|---|---|---|---|---|---|---|
| all off | 0.8155 | 0.917 | 0.938 | 0.36 | 0.545 | 3 | 2.5 s |
| embeddings only | 0.8155 | 0.917 | 0.938 | 0.36 | 0.545 | 3 | 1.9 s |
| MiniLM-L-6, enriched, T 0.5-0.9 (best) | 0.7621 | 0.694 | 0.938 | 0.36 | 0.455 | 12 | 5.5 s |
| MiniLM-L-6, enriched, T 0.01-0.1 | 0.7476 | 0.694 | 0.938 | 0.32 | 0.455 | 12 | 5.5 s |
| MiniLM-L-6, title only, T 0.5-0.9 (best) | 0.7476 | 0.611 | 0.938 | 0.36 | 0.455 | 13 | 1.8 s |
| MiniLM-L-6, title only, T 0.01 | 0.7330 | 0.611 | 0.938 | 0.24 | 0.455 | 10 | 1.8 s |
| bge-reranker-base (first 20 dev records) | - | - | - | - | - | - | **33.2 s: rejected, latency** |

- **Enriched vs title-only (MiniLM):** enriched is better, with best top-1 0.762 vs 0.748 and
  recall@10 0.803 vs 0.773. Enriched would be the choice, but it is just over the latency budget
  (5.5 s uncached).
- **No eligible setting.** Every MiniLM setting drops misspelling top-1 (0.917 -> 0.61-0.69) and
  abbreviation top-1 (0.545 -> 0.455). bge-reranker-base is more than 6x the latency budget.
- **Why.** The reranker only reorders lists whose lexical top-1 is neither exact nor >= 0.90. That
  is mostly the misspelling set: fuzzy matches such as "pnuemonia" -> J18.9 score about 0.8. The
  MS MARCO cross-encoder (web search, no clinical vocabulary) reads a misspelled word as different
  tokens and ranks a wrong code above the right fuzzy match (ranking misses 3 -> 12).

## Decision

No reranker model or threshold is chosen. `ICD_RERANKER_ENABLED` stays false. The module,
tests and scripts stay in the code base for a later attempt. `ICD_RERANKER_MODEL` /
`ICD_RERANKER_MIN_SCORE` in config are placeholders, not tuned values.

The 3-run synthetic_v1 evaluation (`scripts/eval_reranker.py`) was not run: there is no chosen
setting to evaluate, and running a rejected setting on synthetic_v1 would only invite tuning on it.

The dev phrase-level leakage caveat from ADR 0002 applies here too.

## Options for a later attempt

- Rerank only when no lexical candidate reaches the 0.60 cut-off. Lists that already have a
  usable lexical answer (most misspellings) would then be left alone.
- A clinical cross-encoder (for example a MedCPT-style model exported to ONNX via
  `TextCrossEncoder.add_custom_model`). It needs a latency check on the T460s first.
- Lay-term synonyms (backlog) attack paraphrases more directly than reranking does.
