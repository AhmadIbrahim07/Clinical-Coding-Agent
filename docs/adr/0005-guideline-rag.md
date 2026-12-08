# ADR 0005: Guideline retrieval (OCG RAG) and grounded explanations

- Status: **accepted; both flags off by default.**
  - `OCG_GUIDELINE_EVIDENCE` shows reviewers the guideline evidence (display only).
  - `LLM_EXPLANATIONS` adds grounded explanations, for synthetic tenants only.
- Date: 2026-12-08
- Applies to:
  - `src/knowledge/guidelines_ingest.py`, `src/knowledge/guidelines.py`, `src/knowledge/citations.py`;
  - `src/coding/explain.py`;
  - the orchestrator step 4c;
  - `frontend/app.js` (diagnosis card).

## Context

The coding pipeline already retrieves candidate *codes* (lexical, embeddings, and the LLM rewrite and
selector, ADR 0001–0004). The rules that decide combinations, sequencing and queries cite sections of
the ICD-10-CM Official Guidelines for Coding and Reporting (OCG), such as I.A.13, I.C.9.a.2 and
I.C.4.a.2. Those citations were only strings: no guideline text was retrieved or shown.

This ADR adds three things:
- retrieval over the guidelines themselves;
- display of the cited passage;
- optional LLM explanations that may use only the note, the code and the retrieved passages.

**Coding decisions do not change.**

## Source

`ICD-10-CM Official Guidelines for Coding and Reporting FY 2027 -- UPDATED October 1, 2026`, valid
October 1, 2026 to September 30, 2027. It has 121 pages.

| | |
|---|---|
| Downloaded from | https://www.cms.gov/files/document/fy-2027-icd-10-cm-coding-guidelines.pdf |
| Mirror | the CDC/NCHS FY2027 folder; byte-identical |
| sha256 | `1f0065b609b678e98f85bf047b3b012c6a88ba3222e42be2f2435889e05738ab` |
| Registry entry | `data/terminologies/sources.json`, key "ocg" |
| Raw file | `data/raw/guidelines/` (git-ignored) |
| Licence | US federal government work |

## Parsing and section ids

pdfplumber reads every line with its indentation and whether its title is bold.

**Section ids follow the outline:** `Section I.` → `A.` → `1.` → `a.` → `1)` → `(a)` → `(i)`, giving
for example `I.A.12.a`, `I.C.4.a.2`, `I.C.9.a.2`. A line opens a section only when all three hold:

1. it starts with an outline marker;
2. its title is bold;
3. the marker is the next one expected at its level, or the first one of the next level down.

**Rejected as headings:**
- inline lists (not bold);
- the bold "narrative changes" text of each new edition (out of order).

**Ambiguous markers.** An ambiguous `(i)` or `(v)` continues the letter list when that letter is next
in order; otherwise it opens the roman level.

**Dropped as boilerplate:**
- the table of contents (dot leaders);
- the running footer: lines repeated on ≥ 50 % of pages, plus "Page N of M".

**Other rules:**
- A wrapped heading (the line reaches 90 % of the text width) takes the next bold line.
- `Appendix I` (POA) is its own top-level section, `Appendix.I`.

**Result:** 479 sections and no duplicate ids. Of those, 59 are heading-only parents whose text is all
in their children. Spot-checked ids include I.A.12.a "Excludes1" (p9), I.A.13 "Etiology/manifestation
convention (…)" (p10), I.C.4.a.2 "Type of diabetes mellitus not documented" (p40), I.C.9.a.2
"Hypertensive Chronic Kidney Disease" (p50) and IV.H "Uncertain diagnosis" (p114).

Tests use a line fixture: table of contents, footer, a wrapped heading, an out-of-order bold line,
`(a)` and roman levels, `(i)` after `(h)`, and an appendix.

## Store, index, retrieval

**Store:** `data/build/ocg_fy2027.sqlite`, with a `sections` table (`section_id, heading, path, text,
page, edition`) and FTS5 over heading, path and text. It is recorded in `manifest.json` under "ocg",
with the store, PDF and index hashes.

**Index:**
- model: fastembed bge-small (the ICD model, ADR 0001), with the same float16 `.npy` + ids file and
  model sha;
- text: heading. path. text (first 1,500 characters);
- the query side adds the bge query prefix.

**`GuidelineRetriever.search`** fuses BM25 top-20 and embedding top-20 with `rrf_fuse` (k=60) and
returns `section_id, heading, page, text, score`. Query words are quoted, so the FTS5 query syntax can
never be injected.

**It never raises:**
- with no store, `available()` is False and every call returns `[]`;
- with no index or no model, it runs BM25 only.

## Guideline evidence: display only

`src/knowledge/citations.py` maps each deterministic rule to the section it relies on. Every mapping
is checked against the parsed headings and listed in `reports/ocg_citation_map.md`; the user reviews
it before reviewers see the evidence.

| Rule | Section | Heading found | Status |
|---|---|---|---|
| EXCLUDES1 | I.A.12.a | Excludes1 | OK |
| CODE_FIRST / USE_ADDITIONAL_CODE | I.A.13 | Etiology/manifestation convention (…) | OK |
| symptom integral | I.B.5 | Conditions that are an integral part of a disease process | OK |
| symptom not principal (outpatient) | IV.D | Codes that describe symptoms and signs | OK |
| diabetes type default (query gap) | I.C.4.a.2 | Type of diabetes mellitus not documented | OK |
| uncertain diagnosis | IV.H | Uncertain diagnosis | OK |
| combination rules | I.C.9.a.1–3, I.A.15, I.C.4.a | (matching headings) | OK |
| age/sex edit | I.C.16.a.4 | Use of Chapter 16 Codes after the Perinatal Period | **MISMATCH**: never shown |

MISMATCH and NOT_FOUND mappings are skipped, not guessed.

The passage text (up to 2,000 characters), section id, page and the rule that cited it are added to
`CodedDiagnosis.guideline_evidence` after all coding steps, and shown in a "Guideline evidence" fold.
It is not exported to FHIR. A test checks that codes, confidence, status and flags are unchanged.

## Grounded explanations (`LLM_EXPLANATIONS`)

**Gating:** the same as ADR 0004. Calls run only when the provider is Groq, the tenant is synthetic,
the environment is not production and the key is present. The provider's cache, call cap, pacing and
budget pauses apply.

**What the LLM sees, per final code** (`codes[0]` of each coded, documented diagnosis):
- the evidence span, with instruction-like lines blanked, inside `<note>`;
- the code and its title;
- the guideline sections the rules cite, plus the top-3 retrieved passages, each tagged with its id.

**Reply:** temperature 0, JSON `{"sentences": [...]}`, 1–3 sentences.

**Validator, per sentence:**
1. no citation → dropped;
2. `[OCG x]` not among the provided passages → dropped;
3. another ICD code named → dropped. The explained code and chapter or category ranges such as
   `D50-D89` are allowed. *This rule was added during implementation; the ranges exception was added
   in round 2 (user decision).*
4. a quoted string that is not an exact substring of the note span → dropped. Trailing `, . ; :`
   inside the quotes is ignored (round 2).
5. `[note]` without at least one such quote → dropped (user tightening).

At most 3 sentences are kept. If none remain, `explanation.status = "explanation_rejected"` and no
text is shown. This is a field of the explanation, **not** a rule flag, so it cannot affect routing.
Explanations never change codes, confidence, status or routing; a test feeds a reply that names
another code and an injected instruction.

**Limitation:** a valid citation is not the same as support. The validator checks ids and quotes, not
whether the passage entails the sentence. Support must be judged by a human:
`reports/explanation_review.md` lists 10 explanations next to their cited passages.

## Results

### Guideline retrieval

The eval set is `data/eval/ocg_queries.jsonl`: 40 queries written from the guideline outline, not
from eval records. The gold sections were fixed before any retriever was run.

| Channel | recall@3 | MRR@10 |
|---|---|---|
| BM25 only | 0.975 | 0.900 |
| Embeddings only | 1.000 | 0.908 |
| **Fused (RRF)** | **1.000** | **0.925** |

Caveat: the queries were written by the engineer from the same document they search, so this measures
whether known sections can be found. It is not evidence of clinical usefulness, and recall is near the
ceiling.

### Explanation faithfulness: round 1 and round 2

**Round 1** used the original validator and prompt, on the first 50 coded diagnoses of
`synthetic_dev` (32 records).

After round 1 the user made three **spec fixes** (2026-12-08). They were decided before any new data
was looked at, and are not tuning:
1. The "names another code" rule allows chapter and category **ranges** (`D50-D89`, `I10–I15`) and
   the code being explained.
2. Trailing `, . ; :` **inside quotes** is stripped before the substring check.
3. The prompt says: quote only text inside `<note>`, never the code title; cite an `[OCG …]` section
   only if it directly supports the sentence, otherwise cite `[note]` only.

All three have tests, written first.

**Round 2** used the fixed validator and prompt on a **fresh sample**: the next 50 coded diagnoses
from `synthetic_dev`, skipping every record used in round 1. That is 32 records, with no overlap.

The middle column re-scores round 1's stored sentences with the fixed validator. It makes no new
calls, and it separates the validator fix from the prompt fix.

| Metric | Round 1 | Round 1, re-scored with the fixed validator | **Round 2 (fresh sample)** |
|---|---|---|---|
| Diagnoses | 50 | 50 | 50 |
| Explanations produced | 74 % (37) | 86 % (43) | **86 % (43)** |
| Rejected (no valid sentence) | 26 % (13) | 14 % (7) | **14 % (7)** |
| Sentences with valid citations | 66.7 % (38/57) | 86.0 % (49/57) | **88.0 % (44/50)** |
| Dropped: quote not in the note | 9 | 7 | 4 |
| Dropped: names another code | 10 | 1 | 1 |
| Dropped: uncited | 0 | 0 | 1 |
| Groq calls (cache hits) | 45 (6) | 0 | 42 (8) |
| Tokens (prompt + completion) | 38,870 + 6,469 | - | 37,707 + 5,137 |
| Errors | 0 | - | 0 (1 retry) |

**Reading.**
- Most of the round-1 gain comes from the range fix: 9 of 10 "other code" drops were chapter ranges.
- The prompt fix lowers quote drops (9 → 4 on fresh data).
- The remaining quote drops are correct under the spec. The model quotes guideline words such as
  "unspecified" as if they were note text.
- The one "other code" drop in each round is the same real disagreement, on different records:
  - the note says "CKD4", the code is N18.9, and the model argues for N18.4;
  - it is withheld correctly, because explanations never suggest changes;
  - it is a **high-priority coding bug** in the backlog (example `hard-00034`).
- Round 2 kept 17 `[OCG …]` citations.

**Five round-1 examples (kept sentences).**
- K64.9 — "piles" without type or severity, so the unspecified code [note] "piles" [OCG I.A.9.b].
- F41.1 — "Generalised anxeity disorder" corresponds to F41.1 [note].
- N18.5 — "CKD stage 5" corresponds to N18.5 [note] [OCG I.C.14.a.1].
- J45.909 — "Asthama" indicates asthma [note] [OCG I.C.10.a.1].
- I10 — "HTN" indicates hypertension [note] [OCG I.C.9.a.8]. **Weak support:** I.C.9.a.8 is
  "Hypertension, Controlled". The citation is valid but does not support the sentence, which shows
  the limitation below.

**Five round-2 examples.**
- L93.0 — "Discoid lupus erythematosus" [note].
- J02.9 — "Acute pharyngitus", no specific etiology, so the unspecified code [note] [OCG I.A.9.b].
- I25.10 — "CAD" indicates coronary artery disease [note] [OCG I.C.9.b].
- R20.2 — "pins", a sensory disturbance consistent with paresthesia [note] [OCG IV.D].
- R20.2 — "needles in hands" [note]; symptom coding when no diagnosis is established [OCG IV.D].

  The two R20.2 examples expose a separate extraction bug: "pins and needles in hands" is split on
  "and" into two diagnoses (backlog).

**Limitation, unchanged.** A valid citation is not support; the validator checks ids and quotes, not
entailment. Side-by-side reviews for human judgement:
- `reports/explanation_review.md` (round 1);
- `reports/explanation_review_round2.md` (round 2).

## Consequences

- The pipeline is now retrieval-augmented end to end:
  - code retrieval (closed set);
  - guideline retrieval, shown as evidence;
  - LLM text grounded in both and validated.
- The LLM never decides a code here.
- Explanations remain synthetic-only until a self-hosted or approved endpoint exists (client decision:
  no external AI on PHI).

## Backlog

- The age/sex edit → I.C.16.a.4 mapping stays **disabled** (MISMATCH). It is in the backlog.
- HIGH: "CKD4" coded as N18.9 rather than N18.4 (`hard-00034`); this also affects the I12/I13
  combination code.
- "pins and needles" is split on "and" during extraction.
- Refit the evidence mapping when the FY2028 guidelines arrive. A section-id shift shows up as
  MISMATCH or NOT_FOUND in the mapping report.
