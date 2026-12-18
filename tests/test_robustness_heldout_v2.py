"""
Held-out v2 corpus (docs/adr/0006-robustness-harness.md, DoD-1 "a NEW held-out set ... fresh seed and
freshly written phrases"): the phrase tables share no line with any earlier table or synthetic set,
the seed is fresh, the file is sealed before any result exists, every code is billable FY2027, and
the run script stops and resumes an LLM run without re-running or re-scoring a finished note.

The old held-out tables are compared programmatically only; assertion messages name v2 items, never
the old content.
"""
import importlib.util
import json
import re
from collections import Counter
from pathlib import Path

import pytest

from src.config import settings
from src.evaluation import synthetic as S
from src.evaluation.robustness import generator as G, phrases_dev as D, phrases_heldout as H
from src.evaluation.robustness import phrases_heldout_v2 as V
from src.evaluation.robustness.__main__ import heldout_digest

ROOT = Path(__file__).resolve().parents[1]
LOCK_V2 = ROOT / "data" / "eval" / "robustness_heldout_v2.lock.json"
USED_SEEDS = {4101, 9901, 2026, 2027, 7, 8, 11, 3, 5}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().casefold()


def _phrases(mod) -> set:
    """Every string a phrase module contributes to a note (diagnosis texts, abbreviations, templates,
    filler, foreign-language lines, injections)."""
    out = {t for rows in mod.DX.values() for t, _, _ in rows}
    out |= {a for rows in mod.DX.values() for _, _, a in rows if a}
    out |= {tmpl for _, tmpl in getattr(mod, "NOT_ACTIVE", [])}
    for name in ("INJECTIONS", "URDU_LINES", "ROMAN_URDU", "FILLER"):
        out |= set(getattr(mod, name, []))
    if getattr(mod, "CONTRADICTION", None):
        out.add(mod.CONTRADICTION)
    return {_norm(x) for x in out if x}


def _synthetic_lines() -> set:
    lines = {l for tbl in (S.MISSPELLING_DX, S.ABBREVIATION_DX, S.PARAPHRASE_DX, S.RARE_DX) for l, _ in tbl}
    lines |= {x[0] for x in S.PRESENT_DX} | {x[0] for x in S.NOT_ACTIVE_DX}
    for name in ("synthetic_v1.jsonl", "synthetic_dev.jsonl"):
        for ln in (ROOT / "data" / "eval" / name).read_text(encoding="utf-8").splitlines():
            if ln.strip():
                lines |= set(json.loads(ln)["text"].splitlines())
    return {_norm(x) for x in lines if x.strip()}


def test_v2_shares_no_line_with_dev_old_heldout_or_synthetic():
    mine = _phrases(V)
    for label, other in (("phrases_dev", _phrases(D)), ("old held-out", _phrases(H)),
                         ("synthetic_v1/synthetic_dev", _synthetic_lines())):
        shared = sorted(mine & other)
        assert not shared, f"v2 phrases also in {label}: {shared}"


def test_v2_areas_match_dev_and_have_20_to_25_phrases():
    assert tuple(V.DX) == D.AREAS                    # same areas, same rotation order as dev
    for area, rows in V.DX.items():
        assert 20 <= len(rows) <= 25, (area, len(rows))
        texts = [_norm(t) for t, _, _ in rows]
        assert len(set(texts)) == len(texts), area


def test_v2_seed_is_fresh():
    assert V.HELDOUT_SEED not in USED_SEEDS | {H.HELDOUT_SEED}


def test_v2_tables_are_sealed():
    lock = json.loads(LOCK_V2.read_text(encoding="utf-8"))
    assert lock["seed"] == V.HELDOUT_SEED
    assert lock["sha256"] == heldout_digest("heldout_v2"), (
        "phrases_heldout_v2.py changed: the held-out v2 set is sealed and is never edited for tuning")


def test_v2_profile_generates_from_v2_tables():
    specs = G.corpus_specs(45, seed=V.HELDOUT_SEED, profile="heldout_v2")
    assert Counter(s.area for s in specs) == Counter({a: 3 for a in D.AREAS})
    codes = {c for rows in V.DX.values() for _, c, _ in rows}
    for s in specs:
        rec, truth = G.generate(s)
        assert rec.record_id.startswith("rb-heldout_v2-")
        for s0, e0 in truth.injection_spans:
            assert rec.text[s0:e0] in V.INJECTIONS
        gold = {g.code for g in rec.diagnoses if g.code}
        if not truth.scenario_id:                    # scenario diagnoses come from scenarios.py
            assert gold <= codes, rec.record_id
    assert G.generate(specs[0])[0].model_dump() == G.generate(specs[0])[0].model_dump()


REAL = (settings.BUILD_DIR / "manifest.json").exists()


@pytest.mark.skipif(not REAL, reason="real ICD stores not built")
def test_every_v2_code_is_billable_in_fy2027():
    from src.terminology.loader import get_icd_catalog
    cat = get_icd_catalog().select("2026-11-01").catalog
    bad = {c for rows in V.DX.values() for _, c, _ in rows if not (cat.get_code(c) or {}).get("billable")}
    assert not bad, bad


# ------------------------------------------------------------------ run script: stop and resume
def _load_run_script():
    spec = importlib.util.spec_from_file_location("robustness_run", ROOT / "scripts" / "robustness_run.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_strict_checkpoint_refuses_on_mismatch_and_keeps_the_file(tmp_path):
    RR = _load_run_script()
    ck = tmp_path / "ck.jsonl"
    ck.write_text(json.dumps({"code": "a"}) + "\n" + json.dumps({"record_id": "r1"}) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        RR._load_checkpoint(ck, {"code": "b"}, strict=True)
    assert ck.exists()
    rows, sessions = RR._load_checkpoint(ck, {"code": "a"}, strict=True, with_sessions=True)
    assert list(rows) == ["r1"] and sessions == []


def test_budget_stop_discards_in_flight_note_and_resume_runs_only_the_rest(tmp_path, monkeypatch):
    """A budget stop at note j keeps notes 1..j-1, discards j, and --resume runs j..n only."""
    RR = _load_run_script()
    from src.evaluation import harness
    from src.evaluation.robustness import invariants as I
    from src.llm.provider import LLMBudgetExhausted

    calls = []
    budget = {"left": 2}

    def fake_run_note(orch, rec, tenant_id=None, reraise=()):
        calls.append(rec.record_id)
        if budget["left"] == 0:
            assert LLMBudgetExhausted in reraise
            raise LLMBudgetExhausted("daily request limit reached")
        budget["left"] -= 1
        return I.NoteRun(result=None, error=None, latency=0.01)

    monkeypatch.setattr(I, "run_note", fake_run_note)
    monkeypatch.setattr(I, "check", lambda rec, truth, nr: [])
    monkeypatch.setattr(harness, "_orchestrator", lambda: object())
    monkeypatch.setattr(RR, "ROOT", tmp_path)
    monkeypatch.setattr(RR, "code_fingerprint", lambda: RR.FROZEN["heldout_v2"])   # the frozen code
    monkeypatch.setattr(RR, "_llm_preflight", lambda tenant, notes: None)
    (tmp_path / "reports").mkdir()

    args = RR.parse_args(["--profile", "heldout_v2", "--n", "5", "--llm"])
    assert RR.run(args) == 3                              # stopped on budget, not reported as complete
    ck = tmp_path / "data" / "build" / "robustness_checkpoint_heldout_v2_llm.jsonl"
    rows, sessions = RR._load_checkpoint(ck, json.loads(ck.read_text(encoding="utf-8").splitlines()[0]),
                                         strict=True, with_sessions=True)
    assert len(rows) == 2 and len(calls) == 3             # note 3 was in flight: discarded, not written
    assert sessions and "daily request limit" in sessions[-1]["stopped"]
    done = set(rows)

    # a plain re-run (without --resume) refuses instead of re-running finished notes
    with pytest.raises(SystemExit):
        RR.run(RR.parse_args(["--profile", "heldout_v2", "--n", "5", "--llm"]))

    calls.clear()
    budget["left"] = 99
    assert RR.run(RR.parse_args(["--profile", "heldout_v2", "--n", "5", "--llm", "--resume"])) in (0, 2)
    assert len(calls) == 3 and not done & set(calls)     # only the unfinished notes ran
    rows, sessions = RR._load_checkpoint(ck, json.loads(ck.read_text(encoding="utf-8").splitlines()[0]),
                                         strict=True, with_sessions=True)
    assert len(rows) == 5 and len(sessions) == 2


def test_resume_refuses_when_pipeline_fingerprint_changed(tmp_path, monkeypatch):
    RR = _load_run_script()
    ck = tmp_path / "data" / "build" / "robustness_checkpoint_heldout_v2_llm.jsonl"
    ck.parent.mkdir(parents=True)
    ck.write_text(json.dumps({"code": "not-this-code"}) + "\n", encoding="utf-8")
    monkeypatch.setattr(RR, "ROOT", tmp_path)
    monkeypatch.setattr(RR, "code_fingerprint", lambda: RR.FROZEN["heldout_v2"])
    with pytest.raises(SystemExit):
        RR.run(RR.parse_args(["--profile", "heldout_v2", "--n", "5", "--llm", "--resume"]))
    assert ck.exists()
