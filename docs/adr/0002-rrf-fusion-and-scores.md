# ADR 0002: Fusing the retrieval channels, and how fused candidates meet the 0.60 cut-off

- Status: accepted
- Date: 2026-12-04
- Applies to: `ICDRetriever._search` (`src/coding/retriever.py`), `src/coding/hybrid.py`

## Decision

**Flag off (`ICD_EMBEDDINGS_ENABLED=false`, the default), or embedding channel unavailable.** The
retriever behaves exactly as before. Candidates are ordered by their best single-channel score
(exact, BM25 and fuzzy), and the results match `reports/baseline.json`.

**Flag on and channel available.** For each text variant (as written, and with abbreviations
expanded), four rankings are built: exact, BM25, fuzzy and embedding.

1. **Order.** Reciprocal rank fusion, `rrf_fuse(rankings, k=60)`, where
   score(code) = sum of 1 / (60 + rank) over the rankings the code appears in.
   Codes with an exact match (exact title, curated synonym, inclusion term or complete Index entry,
   score >= 0.97) stay pinned above all others, in their existing order. So an embedding neighbour
   can never push a documented exact term down.
2. **Score.** The RRF value only sets the order. It is **never** compared with the 0.60 cut-off,
   because RRF values are tiny (at most 4/61, about 0.066) and mean nothing on the 0-1 scale.
   - A code found by any lexical channel keeps its best lexical score, exactly as today. An
     embedding hit never raises it.
   - A code found **only** by the embedding channel gets

     `score = 0.60 + 0.25 * clamp((cos - noise_floor) / (positive_median - noise_floor), 0, 1)`

     When the cosine is below `noise_floor`, the score is set below 0.60, so the unchanged cut-off
     (`ICD_MIN_CANDIDATE_SCORE = 0.60`) drops the code.
   - The highest score an embedding-only code can reach is **0.85**. That is below the 0.90
     auto-`confirmed` level, so an embedding-only code always needs review (abstain over guess,
     BR-010). Its rationale says "via embedding".
3. The cut-off, top-N (`ICD_MAX_CANDIDATES`), plausibility, the constrained selector and the
   combination engine are unchanged. They work on the fused, ordered list.

## The two thresholds

Both are computed at index-build time from the terminology alone and stored in `manifest.json`.
They are **never tuned on the evaluation set** (`data/eval/synthetic_v1.jsonl`), so the evaluation
stays honest.

- `noise_floor`: the 99th percentile of the top-1 cosine for strings that are not diagnoses
  (drug lines, section headers, dates, random words). A match no better than these is noise.
- `positive_median`: the median top-1 cosine when Alphabetic Index terms are searched against the
  index. It shows what a typical genuine match scores.

## Closed set

The embedding channel can only return codes listed in its edition's index. Every code is also
checked against the loaded edition (it must exist and be billable) before it is returned. If the
index was built for another edition, or with another model, the channel switches itself off.
