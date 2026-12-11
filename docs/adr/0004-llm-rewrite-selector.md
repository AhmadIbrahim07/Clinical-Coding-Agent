# ADR 0004: LLM query rewrite and LLM code selector (Groq, synthetic data only)

- Status: **Accepted** (2026-12-11). Both flags are off by default. Round 1 on dev found a
  merge-order bug in the rewrite, which is now fixed. Round 2 on dev chose large rewrite+selector. The
  single synthetic_v1 evaluation completed on 2026-12-08: top-1 0.816 → 0.948, with no misspelling or
  rare drop. Re-measured unchanged after fixes-3/4 (2026-12-11). Use is limited to synthetic tenants.
- Date: 2026-12-05
- Applies to: `src/llm/provider.py` (`GroqProvider`), `src/llm/gate.py`,
  `src/coding/llm_rewrite.py`, `src/coding/selector.py`, `ICDRetriever.candidate_pool`
  (`src/coding/retriever.py`), `src/coding/calibration.py`

## Context

Paraphrases and abbreviations are still the weakest tags. On dev, paraphrase top-1 is 0.36 and
abbreviation top-1 is 0.545. Neither the local embeddings (ADR 0002) nor the cross-encoder
(ADR 0003) changed that. This ADR tries a large hosted LLM in two roles:

1. Rewrite a weak mention into standard clinical terms, then send those terms through the usual
   closed-set retrieval.
2. Choose among the final candidates.

The client decision of November 2026 still holds: **no external AI on PHI**. The Groq API is used
only for synthetic tenants.

## Gating (same rules as the vision LLM)

A call is made only when all of these hold:

- `LLM_PROVIDER=groq`;
- `EXTERNAL_APIS_ENABLED=true`;
- `ENVIRONMENT != production`;
- the document's tenant has `data_class` "synthetic";
- `GROQ_API_KEY` is set (read from the environment or `.env`).

The tenant reaches the coding stage through a context variable set by
`process_document(tenant_id=...)`. With no tenant, no call is made. The key is never logged,
printed or written to reports, and the provider's repr masks it. The eval harness runs as the
synthetic tenant `eval-synthetic` and refuses `expert_gold` records. CI never calls the API: tests
use `httpx.MockTransport` or a `FakeProvider`.

## Provider

- Groq OpenAI-compatible chat completions with `response_format: json_object` and
  `reasoning_effort: low`.
- Models (from `GET /models`, 2026-12-05):
  - large: `openai/gpt-oss-120b`;
  - small: `openai/gpt-oss-20b`.
- Free-tier limits seen in the `x-ratelimit-*` headers: 1,000 requests a day and 8,000 tokens a
  minute per model. There is also a daily token quota that the headers do not show. On
  2026-12-05 it stopped the large model after about 230k tokens (see "Round 1").
- Rate handling:
  - pacing: at least 2 s between calls, plus waiting for the per-minute token reset;
  - 429 and 5xx responses are retried with Retry-After or exponential backoff;
  - `LLM_MAX_CALLS_PER_RUN` (900) caps each run.
- **Pause, never score a partial run.** These raise `LLMBudgetExhausted`:
  - the daily request limit;
  - a Retry-After over 120 s;
  - a 429 that is still returned after the retries.

  `eval_baseline.py` then writes `<out>.incomplete.json` and exits with code 3. Any other failed
  call is counted in `errors`, and a run with any errors is also reported incomplete. The reason:
  the selector silently falls back on a failed call, which would bias the score.
- Prompt-hash cache:
  - the key is sha256 of model, system prompt, prompt, temperature, sample index and JSON flag;
  - stored under `data/build/` (git-ignored) and refused in production;
  - resuming a run costs nothing for calls already made.

## Design

- **Rewrite** (`LLM_QUERY_REWRITE`, temperature 0):
  - Triggers only when the lexical top-1 is below 0.90, or no candidate passes the 0.60 cut-off.
  - Only the mention is sent, as data, and the reply is up to 3 clinical terms.
  - A reply is rejected whole if a term contains a token matching the full dotted code pattern
    (`E11.9`), or a `[A-Z]dd` token that is a code in the loaded edition (`E11`). "vitamin B12
    deficiency" is therefore accepted.
  - Each term is retrieved as usual (lexical, plus embeddings when that flag is on), restricted to
    **billable codes of the loaded edition**, the same rule as the embedding channel. Before this,
    "asthma" brought in the category J45.
  - The evidence span is always the original text.
- **Merge** (fixed in round 2, see below):
  - An original candidate that a rewrite term re-finds is *corroborated*. Its score becomes
    max(original, min(rewrite score, 0.85)). It keeps its match type and position, its rationale
    says "corroborated by LLM rewrite '<term>'", and the `llm_corroborated` feature keeps it capped
    at 0.85 after calibration.
  - **Re-sort, limited** (user decision 2026-12-05, made *before* the round-2 dev run). A
    corroborated original may move up only when the term matched that code strongly (an exact/index
    match, or a term score ≥ 0.90). It moves above uncorroborated originals that score below its new
    (0.85-capped) score. It never moves above a pinned candidate (exact, or lexical ≥ 0.90), or above
    an uncorroborated original scoring ≥ its new score. It stays capped at 0.85 and needs_review.
    Weak corroborations (term score < 0.90) do not reorder.
    *Interpretation added during implementation, to cover two cases the decision didn't settle:*
    a strong corroboration may also pass weakly corroborated originals, and several strong ones are
    ordered by their term match (exact first, then term score). Without this, "Atrial fibrilation"
    stays wrong: "atrial fibrillation" weakly corroborates I48.20 (0.884) at rank 2 and strongly
    corroborates I48.21 (0.91), I48.0 (0.907) and I48.91 (0.98, exact). All are lifted to the same
    0.85, so I48.91 would stay behind I48.20, with I49.89 at rank 1. With the rule, I48.91 is rank 1.
  - Codes found only by the rewrite get match type `llm_rewrite` and a score of at most 0.85. They
    are appended after every original candidate that passes the cut-off (the same rule as
    embedding-only codes), so they can never outrank a passing original.
- **Selector** (`LLM_CODE_SELECTOR`):
  - Closed set with NONE allowed, a verbatim evidence check, and a majority vote over n=3 samples
    at temperature 0.5 (user decision 2026-12-05). The vote share becomes `self_consistency`.
  - Pinned: when the lexical top-1 is ≥ 0.90, the selector is not called.
  - Rewrite-only and embedding-only winners stay capped at 0.85 after calibration.

## Selection rule (fixed in advance, dev only)

The grid is {rewrite, selector, rewrite+selector} × {large, small}, with embeddings on, on
`data/eval/synthetic_dev.jsonl`. A configuration is eligible when:

- dev misspelling top-1 and rare top-1 are ≥ their all-off values, and
- P95 is ≤ 15 s per document.

P95 is judged without the free-tier rate-limit waiting; wall-clock P95 is reported next to it. Among
eligible configurations, the highest dev `icd_top1_full` wins, and ties go to the smaller model.

## Round 1 (2026-12-05, before the merge-order fix; superseded)

The table is from `reports/llm_tuning.json`, computed on dev. It is kept for the record; the rewrite
rows measure the bug described next.

| Run | top-1 | misspelling | rare | paraphrase | abbreviation | P95 s (excl. waits / wall) | calls | cache hits | tokens (prompt + completion) | eligible |
|---|---|---|---|---|---|---|---|---|---|---|
| all off | 0.8155 | 0.917 | 0.938 | 0.360 | 0.545 | 1.3 / 1.3 | 0 | 0 | 0 | - |
| embeddings only | 0.8155 | 0.917 | 0.938 | 0.360 | 0.545 | 1.3 / 1.3 | 0 | 0 | 0 | - |
| large rewrite+selector | 0.8495 | 0.778 | 0.938 | 0.560 | 0.758 | 11.3 / 21.2 | 277 | 117 | 104,734 + 30,605 | no |
| small rewrite+selector | 0.8447 | 0.806 | 0.938 | 0.560 | 0.758 | 10.5 / 20.3 | 280 | 117 | 108,064 + 33,591 | no |
| large rewrite | 0.8350 | 0.806 | 0.938 | 0.520 | 0.667 | 2.2 / 2.2 | 0 | 154 | (cached) | no |
| small rewrite | 0.8301 | 0.806 | 0.938 | 0.560 | 0.667 | 2.9 / 2.9 | 0 | 154 | (cached) | no |
| large selector | 0.8204 | 0.917 | 0.938 | 0.400 | 0.545 | 6.4 / 10.5 | 132 | 78 | 49,962 + 13,956 | yes (chosen) |
| small selector | 0.8155 | 0.917 | 0.938 | 0.360 | 0.545 | 5.9 / 9.9 | 147 | 63 | 55,554 + 17,334 | yes |

The rewrite helped paraphrase (0.36 → 0.56) and abbreviation (0.545 → 0.758), but every rewrite
configuration lost misspelling top-1, so none was eligible.

**Diagnosis (merge-order bug).** In round 1, a rewrite-only code with its score capped at 0.85 was
inserted above any original candidate that scored lower. Misspellings are matched by the weaker
fuzzy and FTS channels (0.64–0.849), so codes the LLM's correct term pulled in jumped above the
correct original:

- **"Essential hypertenshun"** (gold I10; original top-1 I10 at 0.641, FTS). The term "essential
  hypertension" also retrieves O10.0xx (pre-existing hypertension complicating pregnancy) at about
  0.85, so the top-1 became O10.013, a pregnancy code for an undocumented pregnancy.
- **"Asthama"** (gold J45.909 at 0.849, fuzzy): J45.998 at 0.85 took rank 1.
- **"Atrial fibrilation"** (gold I48.91): I49.89 became I48.9.

**Where the examples come from.** The diagnosis was made on **dev**, from the dev response caches
(`llm_cache_dev_*`) only, with no API calls. No synthetic_v1 LLM run existed at that point. The
records are dev `hard-00019` and `hard-00099` (hypertenshun), `hard-00012` and `hard-00114`
(asthama), and `hard-00050`, `hard-00095` and `hard-00123` (fibrilation). The same phrases also
appear in synthetic_v1, 16 times, because the two sets share phrase tables (ADR 0002 caveat).

**Stopped v1 run.** One synthetic_v1 evaluation of the round-1 choice (large, selector only) was
started. The daily token quota stopped it before it scored anything: it made 60 calls and then got
Retry-After 298 s. The first attempt, before the long-wait fix, slept on the limit and was killed;
it also scored nothing. Both runs are **superseded** by the merge-order fix and were never reported.

## Round 2 (2026-12-07, after the merge-order fix and the limited re-sort)

Dev grid, same rule fixed in advance (`reports/llm_tuning.json`; all runs complete, 0 errors).

| Run | top-1 | misspelling | rare | paraphrase | abbreviation | P95 s (excl. waits / wall-clock) | new calls | cache hits | tokens (prompt + completion) | eligible |
|---|---|---|---|---|---|---|---|---|---|---|
| all off | 0.8155 | 0.917 | 0.938 | 0.360 | 0.545 | 1.8 / 1.8 | 0 | 0 | 0 | - |
| embeddings only | 0.8155 | 0.917 | 0.938 | 0.360 | 0.545 | 1.4 / 1.4 | 0 | 0 | 0 | - |
| **large rewrite+selector (chosen)** | **0.9369** | 1.000 | 0.938 | 0.680 | 0.909 | 11.0 / 20.4 | 168 | 229 | 72,621 + 18,747 | yes |
| small rewrite+selector | 0.9223 | 1.000 | 0.938 | 0.720 | 0.849 | 9.4 / 19.6 | 177 | 220 | 76,434 + 22,066 | yes |
| large rewrite | 0.8932 | 1.000 | 0.938 | 0.600 | 0.697 | 1.9 / 1.9 | 0 | 154 | (cached) | yes |
| small rewrite | 0.8786 | 1.000 | 0.938 | 0.600 | 0.667 | 2.9 / 2.9 | 0 | 154 | (cached) | yes |
| large selector | 0.8204 | 0.917 | 0.938 | 0.400 | 0.545 | 2.1 / 2.1 | 0 | 210 | (cached) | yes |
| small selector | 0.8155 | 0.917 | 0.938 | 0.360 | 0.545 | 1.8 / 1.8 | 0 | 210 | (cached) | yes |

- **New calls beyond the cache: 345** (168 large, 177 small). Rewrite-only and selector-only runs
  were served entirely from the cache. The fix changed the candidate lists, so the rewrite+selector
  runs sent new selector prompts.
- The fix removed the misspelling regression: every rewrite configuration now scores 1.000 (round 1:
  0.778–0.806). Selector-only results are identical to round 1, as expected.
- Error attribution, chosen configuration: 193 of 206 correct; retrieval_miss 19 → 6 and
  cutoff_drop 13 → 0 against selector only.

**Choice: `openai/gpt-oss-120b`, rewrite + selector** (dev top-1 0.9369), under the rule as written
(user decision 2026-12-07: keep the rule).

**Latency: both P95 figures.**
- P95 excluding rate-limit waits: **11.0 s per document**, within the 15 s budget. The rule judges this
  figure.
- Wall-clock P95 on the Groq free tier: **20.4 s per document**, over the budget.
- The difference is the time the provider spends *waiting*, not computing:
  - the free tier allows 8,000 tokens a minute per model;
  - a rewrite+selector document sends several calls of about 400–500 tokens each (1 rewrite plus
    3 selector samples per weak mention);
  - so the client paces itself, or sleeps on Retry-After, to stay under that limit.
- This is an artefact of the free tier, not of the pipeline, and it disappears with a paid or
  self-hosted endpoint. The harness reports latency minus the measured wait
  (`latency_p95_excluding_llm_wait_seconds`) next to the wall-clock figure. Judged on wall-clock
  P95 alone, no rewrite+selector configuration would be eligible.

**Fast-mode alternative (documented for the demo): `openai/gpt-oss-120b`, rewrite only.**
- Dev top-1 0.893, misspelling 1.000, rare 0.938, P95 1.9 s, both excluding waits and wall-clock.
- One call per weak mention, temperature 0, no selector samples, so the free-tier waits barely
  arise.
- Use it when interactive latency matters more than the extra ~4 points of top-1. It is not
  separately evaluated on synthetic_v1.

### synthetic_v1: one evaluation of the chosen configuration (2026-12-08)

The chosen configuration is `openai/gpt-oss-120b`, rewrite + selector, with embeddings on, run as the
synthetic tenant `eval-synthetic`. Results are in `reports/llm_eval.json` and `.md`.

- **The all-off run reproduces `reports/baseline.json`: True.**
- **Misspelling and rare top-1 did not drop.**

| Metric | all off (baseline) | embeddings | embeddings + LLM |
|---|---|---|---|
| icd_top1_full | 0.8161 | 0.8161 | **0.9482** |
| icd_top1_3char | 0.8679 | 0.8679 | 0.9715 |
| candidate_recall_at_10 | 0.7895 | 0.8289 | 0.8684 |
| ece | 0.0670 | 0.0670 | 0.0198 |
| severe_alert_recall | 1.0000 | 1.0000 | 1.0000 |
| P95 s, wall-clock (free tier) | 2.63 | 3.16 | 13.29 |
| P95 s, excluding rate-limit waits | 2.63 | 3.16 | 9.42 |

| Top-1 by tag | all off | embeddings | embeddings + LLM |
|---|---|---|---|
| paraphrase | 0.408 (20/49) | 0.408 (20/49) | 0.775 (38/49) |
| abbreviation | 0.482 (27/56) | 0.482 (27/56) | 0.893 (50/56) |
| misspelling | 0.910 (61/67) | 0.910 (61/67) | 1.000 (67/67) |
| rare | 0.951 (58/61) | 0.951 (58/61) | 0.951 (58/61) |
| combination | 0.942 (65/69) | 0.942 (65/69) | 1.000 (69/69) |
| control | 1.000 (84/84) | 1.000 (84/84) | 1.000 (84/84) |

| Error bucket | all off | embeddings | embeddings + LLM |
|---|---|---|---|
| correct | 315 | 315 | 366 |
| ner_miss | 6 | 6 | 6 |
| retrieval_miss | 50 | 35 | 9 |
| cutoff_drop | 10 | 25 | 0 |
| ranking_miss | 5 | 5 | 5 |
| assertion_wrong / abstained / unattributed | 0 | 0 | 0 |

**LLM usage.** The daily token quota paused the run twice before it completed:

| Session | New calls | Tokens (prompt + completion) | Outcome |
|---|---|---|---|
| 2026-12-07 | 270 | 105,534 + 28,882 | paused |
| 2026-12-07 | 5 | not recorded (small) | paused |
| 2026-12-08 | 180 | 73,443 + 21,766 | completed |

Total: about 455 new calls. The completing session also had 549 cache hits, 0 retries and 0 errors,
and spent 260 s waiting on rate limits. No partial run was ever scored.

**Reading.**
- Top-1 rises 13 points (0.816 to 0.948). The gains are in paraphrase (+37 points) and abbreviation
  (+41 points).
- Misspelling (0.910 to 1.000) and combination (0.942 to 1.000) also improve; rare is unchanged.
- Retrieval misses fall from 50 to 9 and cut-off drops from 10 to 0. NER misses (6) and ranking
  misses (5) are untouched: they lie outside what the rewrite and selector can reach.
- Severe-alert recall stays 1.000, as expected: the safety checks are deterministic and do not
  use the LLM.
- Every rewrite-derived code stays at 0.85 or below and needs review.
- ECE falls to 0.020. The calibrator was not refitted for this configuration, so read this as
  indicative only.

**Status of the flags.**
- Both stay **off by default**.
- They are usable only for synthetic tenants, with external APIs enabled outside production.
- Real-data use needs a self-hosted or otherwise approved endpoint (client decision: no external AI
  on PHI).

### synthetic_v1: re-measured after PR #6 (2026-12-09)

The same configuration (`openai/gpt-oss-120b`, rewrite + selector, embeddings on, tenant
`eval-synthetic`) was re-run from the cache after PR #6 (staged CKD shorthand, fixed phrases). The
measured code also includes the follow-up on the same branch: affirmed "nausea and vomiting" →
R11.2, and the Alphabetic Index "without" convention in the store. Neither changes any flags-off
metric on synthetic_v1, and "nausea" does not occur in it. Results replace `reports/llm_eval.json`
and `.md`.

- **The all-off run reproduces the new `reports/baseline.json`: True.**
- **Misspelling and rare top-1 did not drop.**
- **Complete run:** 6 new Groq calls (2,238 prompt + 563 completion tokens), 653 cache hits,
  0 retries, 0 errors, 8 s waiting on rate limits.

| Metric | all off (baseline) | embeddings | embeddings + LLM |
|---|---|---|---|
| icd_top1_full | 0.8161 → **0.8446** | 0.8161 → **0.8446** | 0.9482 → **0.9482** |
| icd_top1_3char | 0.8679 → 0.8679 | 0.8679 → 0.8679 | 0.9715 → 0.9715 |
| candidate_recall_at_10 | 0.7895 → 0.8184 | 0.8289 → 0.8289 | 0.8684 → 0.8684 |
| ece | 0.0670 → 0.0419 | 0.0670 → 0.0419 | 0.0198 → 0.0151 |
| severe_alert_recall | 1.0000 → 1.0000 | 1.0000 → 1.0000 | 1.0000 → 1.0000 |

| Top-1 by tag | all off | embeddings | embeddings + LLM |
|---|---|---|---|
| abbreviation | 0.482 → 0.607 (34/56) | 0.482 → 0.607 (34/56) | 0.893 → 0.893 (50/56) |
| combination | 0.942 → 1.000 (69/69) | 0.942 → 1.000 (69/69) | 1.000 → 1.000 (69/69) |
| paraphrase / misspelling / rare / control | unchanged | unchanged | unchanged |

| Error bucket (after PR #6) | all off | embeddings | embeddings + LLM |
|---|---|---|---|
| correct | 326 | 326 | 366 |
| retrieval_miss | 39 | 35 | 9 |
| cutoff_drop | 10 | 14 | 0 |
| ner_miss / ranking_miss | 6 / 5 | 6 / 5 | 6 / 5 |

**Reading.**
- PR #6 raises the deterministic baseline by 2.9 points (0.816 → 0.845), but the LLM headline
  is unchanged at 0.948 (366 correct, the same error buckets). The rewrite and selector had
  already fixed the diagnoses PR #6 fixes ("CKD4" and the other compact stages, plus the
  HTN+CKD combinations that follow them). So the LLM's added value on synthetic_v1 shrinks from
  13.2 to 10.4 points: part of the earlier gain is now delivered deterministically, with no API
  call.
- ECE with the LLM falls from 0.020 to 0.015 (calibrator still not refitted; indicative only).
- **Latency is not comparable with the 2026-12-08 run.** 653 of 659 calls came from the cache, so
  the P95 of 2.03 s measures cache lookups, not Groq. The P95 figures of 9.4 s (excluding waits)
  and 13.3 s (wall-clock) above remain the latency reference.

### synthetic_v1: re-measured after fixes-3/4 (2026-12-11)

Same configuration (`openai/gpt-oss-120b`, rewrite + selector, embeddings on, tenant
`eval-synthetic`, same gating), run on `main` after robustness-fixes-1/2, fixes-3 (age/sex conflicts
never recode, MCE edit lists, alert merge) and fixes-4 (BRU-4 merge guard, negated-prefix qualifiers,
advice lines). Outputs went to a scratch directory; `reports/llm_eval.json` was not rewritten. A
scratch wrapper around the same harness also dumped each diagnosis's rule flags, for the checks below.

Stop conditions fixed in advance, all passed:
- no severe alert lost: 45/45 planted severe alerts found in every run, checked record by record;
- LLM-on top-1 full not more than 1 point below 0.9482: it is 0.9482;
- no by-tag top-1 drop over 2 points: no tag changed;
- no LLM-selected code with an age/sex conflict flag: no `sex_diagnosis_conflict` or
  `age_diagnosis_conflict` in any run (103 diagnoses were touched by the rewrite or the selector).

| Metric | all off 12-09 → 12-11 | embeddings 12-09 → 12-11 | embeddings + LLM 12-09 → 12-11 |
|---|---|---|---|
| icd_top1_full | 0.8446 → 0.8446 | 0.8446 → 0.8446 | 0.9482 → 0.9482 |
| icd_top1_3char | 0.8679 → 0.8679 | 0.8679 → 0.8679 | 0.9715 → 0.9715 |
| candidate_recall_at_10 | 0.8184 → 0.8184 | 0.8289 → 0.8289 | 0.8684 → 0.8684 |
| ece | 0.0419 → 0.0419 | 0.0419 → 0.0419 | 0.0151 → 0.0151 |
| severe_alert_recall | 1.000 → 1.000 | 1.000 → 1.000 | 1.000 → 1.000 |
| alert_precision | 0.672 → 0.714 | not recorded → 0.714 | not recorded → 0.714 |
| P95 s, wall-clock | 1.71 → 1.22 | 2.43 → 1.29 | 2.03 → 1.68 (cache) |
| P95 s, excluding rate-limit waits | 1.71 → 1.22 | 2.43 → 1.29 | 2.03 → 1.68 (cache) |

Top-1 by tag, embeddings + LLM (unchanged): paraphrase 0.775 (38/49), abbreviation 0.893 (50/56),
misspelling 1.000 (67/67), rare 0.951 (58/61), combination 1.000 (69/69), control 1.000 (84/84).
All off and embeddings: unchanged too (paraphrase 0.408, abbreviation 0.607, misspelling 0.910,
rare 0.951, combination 1.000, control 1.000).

Error buckets (unchanged): all off 326 correct / 39 retrieval_miss / 10 cutoff_drop; embeddings 326 /
35 / 14; embeddings + LLM 366 / 9 / 0; ner_miss 6 and ranking_miss 5 in every run.

**Groq usage:** 0 new calls, 0 tokens, 619 cache hits, 0 retries, 0 errors, 0 s waiting (12-09: 6
calls, 2,238 + 563 tokens, 653 cache hits). Every prompt sent was byte-identical to one already
cached, so every mention and candidate list the LLM did see was unchanged. 40 fewer LLM lookups than on 12-09 (619
vs 659); the cause was not traced (no per-record dump exists for 12-09) and it changed no result.
Alert precision 0.672 → 0.714 comes from the fixes-3 alert merge and is the same with or without the
LLM, which never touches safety checks.

**Reading.** fixes-3 and fixes-4 did not change the LLM result: top-1 0.9482, every tag and every
error bucket are identical. The negated-qualifier filter could in principle reach the 16 "without
complications" mentions; it did not change any prompt. The latency figures measure cache lookups;
the 2026-12-08 figures (9.4 s excluding waits, 13.3 s wall-clock) remain the latency reference.
Status set to Accepted; the flags stay off by default and synthetic-tenant only.

## Caveats

- Dev and synthetic_v1 share phrase tables, so dev tuning leaks at the phrase level (ADR 0002). The
  synthetic_v1 numbers are not an independent test of generalisation.
- Synthetic, engineer-labelled records: not evidence of clinical performance.

## Backlog

- A rank-1 qualifier check: a top-1 whose title adds an undocumented qualifier (pregnancy, episode
  of care, laterality and similar) should be demoted or flagged. The merge fix stops the observed
  O10.013 case, but the same thing could come in through other channels.
