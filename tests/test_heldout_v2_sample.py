"""
Held-out v2 after it was spent (docs/adr/0006-robustness-harness.md, "Held-out v2: frozen result and the
300-note LLM sample"):
- a run of a frozen held-out set on changed code is labelled "post-fix, not independent" and written to
  separate files, so it can never overwrite the frozen result;
- the pre-registered 300-note sample is what scripts/heldout_v2_sample.py derives from its seed, and
  --sample runs and reports only those notes, reusing finished notes of the full run;
- the RB-52 timing wrapper attributes LLM time to the calling module and changes nothing it wraps.
"""
import importlib.util
import json
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_pipeline(RR, monkeypatch, tmp_path, calls):
    from src.evaluation import harness
    from src.evaluation.robustness import invariants as I

    def fake_run_note(orch, rec, tenant_id=None, reraise=()):
        calls.append(rec.record_id)
        return I.NoteRun(result=None, error=None, latency=0.01)

    monkeypatch.setattr(I, "run_note", fake_run_note)
    monkeypatch.setattr(I, "check", lambda rec, truth, nr: [])
    monkeypatch.setattr(harness, "_orchestrator", lambda: object())
    monkeypatch.setattr(RR, "ROOT", tmp_path)
    monkeypatch.setattr(RR, "_llm_preflight", lambda tenant, notes: None)
    (tmp_path / "reports").mkdir(exist_ok=True)


# ------------------------------------------------------------------ frozen result
def test_frozen_fingerprints_are_the_official_runs():
    RR = _load("robustness_run")
    assert RR.FROZEN == {"heldout": "c0d05a6a5cb3177b", "heldout_v2": "e0ec5f8033264848"}


def test_postfix_run_never_touches_the_frozen_checkpoint_and_is_labelled(tmp_path, monkeypatch):
    RR = _load("robustness_run")
    calls = []
    _fake_pipeline(RR, monkeypatch, tmp_path, calls)
    monkeypatch.setattr(RR, "code_fingerprint", lambda: "changedcode00000")
    frozen = tmp_path / "data" / "build" / "robustness_checkpoint_heldout_v2.jsonl"
    frozen.parent.mkdir(parents=True)
    frozen.write_text(json.dumps({"code": RR.FROZEN["heldout_v2"]}) + "\n", encoding="utf-8")
    before = frozen.read_bytes()

    assert RR.run(RR.parse_args(["--profile", "heldout_v2", "--n", "3"])) == 0
    assert len(calls) == 3
    assert frozen.read_bytes() == before                          # the frozen run's file is untouched
    assert (tmp_path / "data" / "build" / "robustness_checkpoint_heldout_v2_postfix.jsonl").exists()
    assert not (tmp_path / "reports" / "heldout_v2_flags_off.md").exists()
    md = (tmp_path / "reports" / "heldout_v2_postfix_flags_off.md").read_text(encoding="utf-8")
    assert md.startswith("# Robustness report (post-fix, not independent)")
    assert RR.FROZEN["heldout_v2"] in md and "changedcode00000" in md
    rep = json.loads((tmp_path / "reports" / "heldout_v2_postfix_flags_off.json").read_text(encoding="utf-8"))
    assert rep["label"]["postfix"] is True


def test_old_heldout_rerun_on_changed_code_is_labelled_too(tmp_path, monkeypatch):
    RR = _load("robustness_run")
    calls = []
    _fake_pipeline(RR, monkeypatch, tmp_path, calls)
    monkeypatch.setattr(RR, "code_fingerprint", lambda: "changedcode00000")
    original = tmp_path / "data" / "build" / "robustness_checkpoint_heldout.jsonl"
    original.parent.mkdir(parents=True)
    original.write_text(json.dumps({"code": RR.FROZEN["heldout"]}) + "\n", encoding="utf-8")
    assert RR.run(RR.parse_args(["--heldout", "--n", "2"])) == 0
    assert original.exists()                                      # a non-strict profile would discard it
    md = (tmp_path / "reports" / "robustness_report_heldout_postfix.md").read_text(encoding="utf-8")
    assert "post-fix, not independent" in md.splitlines()[0]


def test_frozen_code_keeps_the_original_names(tmp_path, monkeypatch):
    RR = _load("robustness_run")
    _fake_pipeline(RR, monkeypatch, tmp_path, [])
    monkeypatch.setattr(RR, "code_fingerprint", lambda: RR.FROZEN["heldout_v2"])
    assert RR.run(RR.parse_args(["--profile", "heldout_v2", "--n", "2"])) == 0
    md = (tmp_path / "reports" / "heldout_v2_flags_off.md").read_text(encoding="utf-8")
    assert "post-fix" not in md


# ------------------------------------------------------------------ the pre-registered sample
def test_stored_sample_is_the_seeded_draw():
    S = _load("heldout_v2_sample")
    stored = S.load()
    ids, area, _ = S.derive_ids(stored["sample_seed"], stored["size"])
    assert stored["sample_seed"] == S.SEED == 20261218 and stored["size"] == 300
    assert stored["ids"] == ids and len(set(ids)) == 300
    assert stored["corpus_hash"].startswith("5106f230f88c") and stored["corpus_n"] == 1500
    assert sum(stored["per_area"].values()) == 300


def test_sample_ids_are_recorded_in_adr_0006():
    S = _load("heldout_v2_sample")
    adr = (ROOT / "docs" / "adr" / "0006-robustness-harness.md").read_text(encoding="utf-8")
    assert "20261218" in adr
    missing = [i for i in S.load()["ids"] if i not in adr]
    assert not missing, missing[:5]


def _sample_file(tmp_path, RR, n, k, corpus_hash=None):
    from src.evaluation.robustness import generator as G
    specs = G.corpus_specs(n, seed=7351, profile="heldout_v2")
    ids = [f"rb-{s.profile}-{s.area}-{s.seed:06d}" for s in specs]
    p = tmp_path / "sample.json"
    p.write_text(json.dumps({"profile": "heldout_v2", "corpus_hash": corpus_hash or G.corpus_hash(specs),
                             "sample_seed": 1, "size": k, "ids": ids[1:1 + k]}), encoding="utf-8")
    return p, ids


def test_sample_runs_and_reports_only_its_notes_and_reuses_finished_ones(tmp_path, monkeypatch):
    RR = _load("robustness_run")
    calls = []
    _fake_pipeline(RR, monkeypatch, tmp_path, calls)
    monkeypatch.setattr(RR, "code_fingerprint", lambda: RR.FROZEN["heldout_v2"])
    # a full run finished note 2 earlier (it is also in the sample), then stopped
    assert RR.run(RR.parse_args(["--profile", "heldout_v2", "--n", "6", "--llm"])) == 0
    ck = tmp_path / "data" / "build" / "robustness_checkpoint_heldout_v2_llm.jsonl"
    lines = ck.read_text(encoding="utf-8").splitlines()
    keep = [lines[0]] + [ln for ln in lines[1:] if json.loads(ln).get("record_id", "").endswith("01")]
    ck.write_text("\n".join(keep) + "\n", encoding="utf-8")

    sample, ids = _sample_file(tmp_path, RR, 6, 3)
    calls.clear()
    args = ["--profile", "heldout_v2", "--n", "6", "--llm", "--resume", "--sample", str(sample)]
    assert RR.run(RR.parse_args(args)) == 0
    assert calls == [ids[2], ids[3]]                              # the finished sample note is not re-run
    rep = json.loads((tmp_path / "reports" / "heldout_v2_llm_sample3.json").read_text(encoding="utf-8"))
    assert rep["headline"]["notes"] == 3 and rep["completion"]["notes_planned"] == 3
    assert rep["label"]["sample"]["size"] == 3
    md = (tmp_path / "reports" / "heldout_v2_llm_sample3.md").read_text(encoding="utf-8")
    assert "(sample of 3 notes)" in md.splitlines()[0]


def test_sample_from_another_corpus_is_refused(tmp_path, monkeypatch):
    RR = _load("robustness_run")
    _fake_pipeline(RR, monkeypatch, tmp_path, [])
    monkeypatch.setattr(RR, "code_fingerprint", lambda: RR.FROZEN["heldout_v2"])
    sample, _ = _sample_file(tmp_path, RR, 6, 3, corpus_hash="0" * 64)
    with pytest.raises(SystemExit, match="drawn from"):
        RR.run(RR.parse_args(["--profile", "heldout_v2", "--n", "6", "--sample", str(sample)]))


# ------------------------------------------------------------------ RB-52 timing
def test_profiler_attributes_llm_time_to_the_calling_module_and_changes_nothing(monkeypatch):
    RR = _load("robustness_run")
    from src.llm import provider as P
    P.reset_groq()
    slept = []
    monkeypatch.setattr(P, "_sleep", lambda s: slept.append(s))

    def fake_post(self, body):                    # stands in for the HTTP request: pacing, then a reply
        self._pace()
        self._last = time.monotonic()
        P._bump("calls")
        return json.dumps({"code": "I10", "evidence_span": "x"})

    monkeypatch.setattr(P.GroqProvider, "_post", fake_post)
    monkeypatch.setattr(P.settings, "LLM_MIN_SECONDS_BETWEEN_CALLS", 2.0)
    monkeypatch.setattr(P.settings, "LLM_CACHE_PATH", None)
    prov = P.GroqProvider("openai/gpt-oss-120b", "k")
    prof = RR.LLMProfiler().install()
    try:
        prof.start()
        ns = {"prov": prov}
        exec(compile("out = prov.complete('s', 'p', 0.5, 3, {})", "selector.py", "exec"), ns)
        assert len(ns["out"]) == 3
        exec(compile("again = prov.complete('s', 'p', 0.5, 3, {})", "selector.py", "exec"), ns)
        exec(compile("rw = prov.complete('s2', 'm', 0.0, 1, {})", "llm_rewrite.py", "exec"), ns)
        p = prof.take(latency=10.0)
    finally:
        RR.LLMProfiler.uninstall()
    assert not hasattr(P.GroqProvider, "_rb52_original") and P.GroqProvider._post is fake_post
    sel, rw = p["selector"], p["rewrite"]
    assert (sel["calls"], sel["requests"], sel["cache_hits"]) == (2, 6, 3)   # second call answered from cache
    assert (rw["calls"], rw["requests"], rw["cache_hits"]) == (1, 1, 0)
    assert sel["pacing_s"] > 0 and sel["retry_wait_s"] == 0
    assert abs(sum(slept) - (sel["pacing_s"] + rw["pacing_s"])) < 1e-3          # take() rounds to 4 places
    assert 0 <= p["local_s"] <= 10.0
    s = RR.llm_profile_summary([{"latency": 10.0, "latency_ex_wait": 9.0, "llm_profile": p}])
    assert s["notes"] == 1 and "selector_http_s" in s["mean_all_notes"] and "local_s" in s["mean_slow_notes"]
    P.reset_groq()
