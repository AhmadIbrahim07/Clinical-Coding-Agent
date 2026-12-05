# ADR 0002: Combining the embedding channel with lexical retrieval, and scoring against the 0.60 cut-off

- Status: accepted (revision 2, 2026-12-05; supersedes the RRF design of 2026-12-04)
- Applies to: `ICDRetriever._search` (`src/coding/retriever.py`), `src/coding/hybrid.py`, `src/config.py`

## Decision

**Flag off (`ICD_EMBEDDINGS_ENABLED=false`, the default), or no index for the edition.** Retrieval is
unchanged: exact, BM25 and fuzzy matches are ranked by their best score. FY2026 and FY2026-APR have no
index; they report "index not built" and give exactly the flag-off results.

**Flag on, with an index:**

1. **Order.** The lexical ranking is kept exactly as it is, for every code the lexical channels found.
   Codes found **only** by the embedding channel are added after them, highest cosine first.
   `rrf_fuse` is kept for later use, but it no longer reorders lexical codes.
   - Why: in revision 1, RRF moved "Crohn's disease" from K50.90 to K50.914 ("with abscess") on 4
     synthetic_v1 records. K50.914 appeared in more of the rankings, which promoted a complication the
     note does not state. A regression test now covers this (`tests/test_coding_embeddings.py`).
2. **Queries** get the bge-small-en-v1.5 instruction
   `"Represent this sentence for searching relevant passages: "`. The indexed code texts do not, so
   no rebuild was needed. fastembed 0.9.1 `query_embed` does not add the instruction for this model,
   so we add it ourselves.
3. **Scores.**
   - A lexical code keeps its lexical score. An embedding hit never raises it.
   - An embedding-only code is scored by its **per-query margin**:
     `z = (cos - mean(top-20 cosines of this query)) / std(top-20 cosines)`, then
     `score = 0.60 + 0.25 * clamp((z - MIN_Z) / (FULL_Z - MIN_Z), 0, 1)`.
     Below `MIN_Z` the score is under 0.60, so the unchanged cut-off (`ICD_MIN_CANDIDATE_SCORE = 0.60`)
     drops the code.
   - The highest possible score is **0.85**. That is below the 0.90 auto-`confirmed` level, so an
     embedding-only code always needs review. Its rationale says "via embedding".
   - The cut-off, top-N, plausibility, selector and combination logic are unchanged.

Why a margin instead of global thresholds: revision 1 used two thresholds computed from the
terminology, `noise_floor` (0.833) and `positive_median` (0.838). bge-small puts nearly all cosines
in a narrow band, so these were 0.005 apart. The mapping became a step function, and about half of
genuine matches fell under the cut-off (cut-off drops rose from 10 to 24). A margin measures how far a
code stands out from the query's own neighbours, which does not depend on that band.

## Chosen values (tuned on the dev set only)

`ICD_EMBEDDING_MIN_Z = 4.0`, `ICD_EMBEDDING_FULL_Z = 5.5`, `ICD_EMBEDDING_MARGIN_WINDOW = 20`.

Tuning: `python scripts/tune_embeddings.py` on `data/eval/synthetic_dev.jsonl`
(`--profile hard --n 150 --seed 2027`). Full results are in `reports/embeddings_tuning.json`.
The rule was fixed before looking at the results: the highest dev `icd_top1_full`, ties going to the
larger (more conservative) MIN_Z, and a setting is only eligible if dev misspelling and rare top-1
are not below flag-off.

| Dev (150 records) | top-1 full | top-1 3-char | recall@10 | cut-off drops | retrieval misses |
|---|---|---|---|---|---|
| flag off | 0.8155 | 0.8689 | 0.798 | 6 | 26 |
| MIN_Z 2.0 / FULL_Z 3.5 | 0.8155 | 0.8835 | 0.8325 | 9 | 19 |
| MIN_Z 2.5 / FULL_Z 4.0 | 0.8155 | 0.8835 | 0.8325 | 13 | 19 |
| MIN_Z 3.0 to 4.0 | 0.8155 | 0.8689 | 0.8325 | 13 | 19 |

Dev top-1 full is the same for every setting. With lexical order kept, an embedding-only code can
only reach top-1 when no lexical candidate passes the 0.60 cut-off, and on dev that never produced a
correct full code. Lower MIN_Z only adds right-category, wrong-code answers (better 3-char top-1).
Under the rule, the tie went to MIN_Z 4.0.
The channel's measurable effect is better candidate recall for the reviewer, not better top-1.

**Leakage caveat.** synthetic_dev shares no record text with synthetic_v1 (0 of 150 records), but
every one of its 284 diagnosis lines also appears in synthetic_v1: both come from the same generator
phrase tables. Tuning on it is phrase-level leakage, so synthetic_v1 numbers for tuned settings are
optimistic. The grid was kept to 5 points for that reason. A dev set with separate phrase tables is
in `docs/BACKLOG.md`.

## Closed set

The embedding channel only returns codes listed in its edition's index, and every code is checked
against the loaded edition (it must exist and be billable) before it is returned. If the index was
built for another edition or another model, the channel switches itself off and says why.
