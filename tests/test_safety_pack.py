"""
B5: curated safety test pack runner (tests/fixtures/safety_pack/safety_pack_v1.json).

- Each case is a parametrized test. Cases needing the built stores skip on the stub backend.
- known_gap cases are xfail(strict=True): when a gap is closed the test XPASSes and fails the
  run, forcing the pack to be updated (the gap is never silently forgotten).
- test_pack_recall_report computes severe-alert recall (BO-3) and severity under-grading and
  writes a JSON report to the pytest temp dir.
"""
import json
from pathlib import Path

import pytest

from src.config import settings
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.safety.interaction_sources import SEVERITY_RANK
from src.schemas.canonical import AlertSeverity

PACK = json.loads((Path(__file__).parent / "fixtures" / "safety_pack" / "safety_pack_v1.json").read_text(encoding="utf-8"))
STORE = settings.TERMINOLOGY_BACKEND != "stub" and (settings.BUILD_DIR / "manifest.json").exists() and \
    json.loads((settings.BUILD_DIR / "manifest.json").read_text()).get("ddinter")


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


def evaluate(orch, case):
    r = orch.process_document(case["text"])
    exp = case["expect"]
    if "forbid_alert_types" in exp:
        hits = [a for a in r.safety_alerts if a.alert_type.value in exp["forbid_alert_types"]]
        return not hits, r, None
    if "forbid_issues" in exp:                   # Phase 2 (ADR 0007): negative lab controls
        ok = not any(a.issue in exp["forbid_issues"] for a in r.safety_alerts)
        return ok and exp.get("line_reason") in [None] + [x.reason for x in r.line_accounting], r, None
    if "issue" in exp:                           # exactly one alert for the issue, naming the drugs and the value
        got = [a for a in r.safety_alerts if a.issue == exp["issue"]]
        ok = (len(got) == 1 and got[0].severity.value == exp["severity"] and sorted(got[0].implicated_drugs) == sorted(exp["drugs"])
              and exp["title_contains"] in got[0].title and exp.get("message_contains", "") in got[0].message
              and (not exp.get("first") or r.safety_alerts[0] is got[0]))
        return ok, r, got[0] if got else None
    if "review_flag" in exp:
        return exp["review_flag"] in r.review_flags, r, None
    need = SEVERITY_RANK[AlertSeverity(exp["min_severity"])]
    matching = [a for a in r.safety_alerts if a.alert_type.value == exp["alert_type"]]
    best = max(matching, key=lambda a: SEVERITY_RANK[a.severity], default=None)
    return bool(best and SEVERITY_RANK[best.severity] >= need), r, best


def _params():
    out = []
    for c in PACK["cases"]:
        marks = []
        if c["requires"] == "store" and not STORE:
            marks.append(pytest.mark.skip(reason="needs built RxNorm/DDInter stores"))
        if c.get("known_gap"):
            marks.append(pytest.mark.xfail(strict=True, reason=f"known gap: {c.get('gap')}"))
        out.append(pytest.param(c, id=c["id"], marks=marks))
    return out


@pytest.mark.parametrize("case", _params())
def test_safety_pack_case(orch, case):
    ok, result, best = evaluate(orch, case)
    assert ok, (case["id"], case["reference"], [(a.alert_type.value, a.severity.value, a.title) for a in result.safety_alerts])


def test_pack_ids_unique_and_referenced():
    ids = [c["id"] for c in PACK["cases"]]
    assert len(ids) == len(set(ids))
    assert all(c.get("reference") for c in PACK["cases"])


def test_pack_recall_report(orch, tmp_path):
    severe = [c for c in PACK["cases"] if (c["expect"].get("min_severity") or c["expect"].get("severity")) in ("contraindicated", "major")
              and (c["requires"] == "any" or STORE)]
    caught, missed, undergraded = [], [], []
    for c in severe:
        ok, _, best = evaluate(orch, c)
        (caught if ok else missed).append(c["id"])
        if ok and best and c.get("label_severity") and \
                SEVERITY_RANK[best.severity] < SEVERITY_RANK[AlertSeverity(c["label_severity"])]:
            undergraded.append({"id": c["id"], "label": c["label_severity"], "system": best.severity.value})
    report = {"pack_version": PACK["_meta"]["version"], "backend": "store" if STORE else "stub",
              "severe_cases": len(severe), "caught": len(caught), "recall": round(len(caught) / max(1, len(severe)), 3),
              "missed": missed, "missed_known_gaps": [m for m in missed if next(c for c in severe if c["id"] == m).get("known_gap")],
              "undergraded_vs_label": undergraded}
    (tmp_path / "safety_pack_report.json").write_text(json.dumps(report, indent=2))
    print("\nSAFETY PACK REPORT", json.dumps(report, indent=2))
    # Every miss must be a declared known gap: no undeclared critical misses (BO-3).
    assert set(missed) == set(report["missed_known_gaps"])
