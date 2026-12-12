# Resume: held-out v2 final evaluation (branch `heldout-final`)

State at 2026-12-12 stop: **corpus and tooling sealed and pushed (commit a245ee4). No held-out run has started. No results exist.**

## Done
- `src/evaluation/robustness/phrases_heldout_v2.py`: 15 areas in dev order, 21-23 diagnosis phrases each (324 in all), seed **7351**, which is used nowhere else in the repo.
  - No line is shared with `phrases_dev`, the old held-out tables, `synthetic_v1` or `synthetic_dev`.
  - Every code is billable in FY2027 and checked against the index, with no MCE age/sex conflict for its area's patient profile.
  - No obstetric code has a trimester axis, because the generator's gestation line varies.
- Seal: `data/eval/robustness_heldout_v2.lock.json` (sha256 `e892f804...`).
- Generator profile `heldout_v2`; `seal-heldout --profile heldout_v2`.
- `scripts/robustness_run.py`:
  - `--profile heldout_v2`, `--llm` (ADR 0004 config, synthetic tenant `eval-synthetic`, cache `data/build/llm_cache_heldout_v2_openai_gpt-oss-120b.json`, call cap 950).
  - A strict checkpoint: a mismatch refuses to run and nothing is discarded.
  - `--resume`: a finished note is never re-run, and the in-flight note is dropped when the budget runs out.
  - `--partial-report`.
  - New report fields: 3-char top-1, raw ECE, error buckets, LLM usage per session.
- `scripts/heldout_v2_summary.py`: a dev vs v2 flags-off vs v2 LLM table, a paired-prefix column, DoD status, the top-10 error types with examples, and phrase counts.
- `tests/test_robustness_heldout_v2.py`: these tests and the existing robustness tests pass (23).
- The fixes-8 dev checkpoint is backed up at `data/build/fixes8_dev_backup/robustness_checkpoint.jsonl` (git-ignored).

## Invariants to check before every run
- The pipeline fingerprint must be **`e0ec5f8033264848`**, the same as eb78965. Check it with:
  `.venv/Scripts/python.exe -c "import importlib.util as u;s=u.spec_from_file_location('r','scripts/robustness_run.py');m=u.module_from_spec(s);s.loader.exec_module(m);print(m.code_fingerprint())"`
- `git diff eb78965 -- src ':!src/evaluation' data/safety_rules data/knowledge` must be empty.
- The corpus hashes must not change: dev `c268887d1d56`, old held-out `cc66286198d2`, v2 (1,500 notes) `5106f230f88c`.
- Always use `.venv/Scripts/python.exe`. System Python lacks `rapidfuzz`.

## Next steps
1. **Full suite.** Run `.venv/Scripts/python.exe -m pytest tests -q`. It takes about 15 min, so run it in the background. If it fails in the new tooling, fix the tooling only. A pipeline bug goes into BACKLOG and is not fixed here.
2. **Flags-off run, once.** Run `.venv/Scripts/python.exe scripts/robustness_run.py --profile heldout_v2 --n 1500`. It takes about 55 min and writes `reports/heldout_v2_flags_off.*` and `heldout_v2_triage_flags_off.*`.
3. **LLM run, once.** Run `.venv/Scripts/python.exe scripts/robustness_run.py --profile heldout_v2 --n 1500 --llm`. Groq's free tier will probably stop it partway.
   - On a stop: run `... --llm --partial-report` for interim reports.
   - On later days: run `... --llm --resume` until all 1,500 notes are done. The final numbers then go in the ADR and README.
4. **Summary.** Run `.venv/Scripts/python.exe scripts/heldout_v2_summary.py --dev-checkpoint data/build/fixes8_dev_backup/robustness_checkpoint.jsonl`. It writes `reports/heldout_v2_summary.{json,md}`.
5. **Docs.**
   - Add an ADR 0006 section "Held-out v2 result" with the table, DoD-1..5, the top-10 errors and the drop vs dev, stated plainly. The old held-out set was not re-run, by instruction, so the DoD-1 clause for it stays open for the user to decide.
   - Add a README results table: dev / synthetic_v1 / held-out v2, flags off and LLM on. Fix "13 safety invariants" to 14.
   - Log new findings in BACKLOG as RB-47 onwards.
6. Run the full suite, commit, push, open a PR, wait for CI to go green, then merge. Never commit `audit_logs/`, `data/build/` or the caches.
