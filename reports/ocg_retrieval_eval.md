# OCG retrieval eval (40 queries, FY2027 guidelines, 479 sections)

> Queries and gold were written by the engineer from the same guideline document that is searched; this measures findability of known sections, not clinical usefulness.

| Channel | recall@3 | MRR@10 | misses@3 |
|---|---|---|---|
| bm25 | 0.975 | 0.900 | ocg-008 |
| embedding | 1.000 | 0.908 | - |
| fused | 1.000 | 0.925 | - |

| Query | gold | fused top-3 |
|---|---|---|
