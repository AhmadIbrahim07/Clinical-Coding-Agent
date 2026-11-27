# data/eval

- `synthetic_fixture.jsonl`: 14 fictional records, annotated by an engineer and **not** clinically
  reviewed (`provenance: synthetic_fixture`). They only exercise the evaluation harness. Their
  metrics are not evidence of performance, and the harness report says so.
- The expert gold set (`gold.jsonl`, at least 1,000 records) and `test_lock.json` will live here once
  annotation is done (see docs/ANNOTATION_GUIDELINE.md). Real records must be de-identified before
  they are placed here.
