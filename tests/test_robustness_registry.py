"""
Known-gap registry hygiene (docs/adr/0006-robustness-harness.md). CI-runnable (no store needed):
- every entry is well-formed, root-cause level, and links to an OPEN item in docs/BACKLOG.md;
- the committed robustness report was produced from the current corpus and the current registry,
  and every registry entry still has hits in it (a fixed gap must be removed in the fixing PR).
"""
import json
import re
from pathlib import Path

import pytest

from src.evaluation.robustness import generator as G, invariants as I, known_gaps as KG
from src.evaluation.robustness.triage import CLUSTERS

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "reports" / "robustness_report.json"
ENTRIES = KG.load()
STORE_IDS = {e["id"] for e in ENTRIES if e.get("backend", "store") == "store"}   # the report runs on the store


def test_registry_entries_are_well_formed():
    ids = [e["id"] for e in ENTRIES]
    assert len(ids) == len(set(ids))
    for e in ENTRIES:
        assert e.get("backend", "store") in ("store", "stub"), e["id"]
        assert set(e) >= {"id", "invariant", "cluster", "match", "example", "since", "backlog", "summary"}, e["id"]
        assert e["invariant"] in I.INVARIANTS and e["cluster"] in CLUSTERS, e["id"]
        assert re.fullmatch(r"rb-dev-[a-z]+-\d{9}", e["example"]), e["id"]
        if e["match"].get("detail"):
            re.compile(e["match"]["detail"])


def test_every_entry_links_to_an_open_backlog_item():
    backlog = (ROOT / "docs" / "BACKLOG.md").read_text(encoding="utf-8")
    for e in ENTRIES:
        assert re.search(rf"^- \[ \] \*\*{re.escape(e['backlog'])}\b", backlog, re.M), \
            f"{e['id']}: backlog item {e['backlog']} missing or closed"


@pytest.fixture(scope="module")
def report():
    if not REPORT.exists():
        pytest.skip("no committed robustness report")
    return json.loads(REPORT.read_text(encoding="utf-8"))


def test_committed_report_matches_current_corpus_and_registry(report):
    c = report["corpus"]
    specs = G.corpus_specs(c["n"], seed=c["seed"], profile=c["profile"])
    assert G.corpus_hash(specs) == c["corpus_hash"], "generator changed: re-run scripts/robustness_run.py"
    assert report["registry_sha256"] == KG.registry_digest(), "registry changed: re-run with --report-only"


def test_every_registry_entry_still_has_hits(report):
    hits = {g["id"]: g["hits"] for g in report["known_gaps"] if g["id"] in STORE_IDS}
    assert STORE_IDS == set(hits)
    assert not [i for i, h in hits.items() if not h], "stale registry entries: remove them with their fix"
