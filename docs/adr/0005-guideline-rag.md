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
3. another ICD code named → dropped. *This rule was added during implementation; it was not in the
   request.*
4. a quoted string that is not an exact substring of the note span → dropped;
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

### Explanation faithfulness

Setup: the first 50 coded diagnoses of `synthetic_dev`, `openai/gpt-oss-120b`, tenant `eval-synthetic`.

| Metric | Value |
|---|---|
| Explanations produced | 74 % (37 / 50) |
| Rejected (no valid sentence) | 26 % (13 / 50) |
| Sentences with valid citations | 66.7 % (38 / 57) |
| Dropped: quote not in the note | 9 |
| Dropped: names another code | 10 |
| Groq usage | 45 calls, 6 cache hits, 38,870 + 6,469 tokens, 0 errors |

**Reading.**
- Quote drops are mostly the model quoting the *code title* or words like "unspecified" as if they
  were note text; one is a punctuation artefact (`“T2DM,”`).
- "Other code" drops are mostly chapter *ranges* ("D50‑D89", "I10‑I15"), not competing codes. One was
  a real disagreement: the note says "CKD4", the code is N18.9, and the LLM argued for N18.4 citing
  I.C.14.a.1. The sentence was correctly withheld, since explanations must not suggest code changes,
  but it points to a likely coding miss ("CKD4" was not read as stage 4). This is recorded in the
  backlog.
- The validator was **not** tuned on these results; doing so would be tuning on the eval.

## Consequences

- The pipeline is now retrieval-augmented end to end:
  - code retrieval (closed set);
  - guideline retrieval, shown as evidence;
  - LLM text grounded in both and validated.
- The LLM never decides a code here.
- Explanations remain synthetic-only until a self-hosted or approved endpoint exists (client decision:
  no external AI on PHI).

## Backlog

- Decide whether the "other code" rule should allow chapter ranges such as `D50-D89`.
- Decide whether a trailing comma inside a quote should be tolerated.
- Look into "CKD4" coded as N18.9 rather than N18.4.
- Refit the evidence mapping when the FY2028 guidelines arrive. A section-id shift shows up as
  MISMATCH or NOT_FOUND in the mapping report.
