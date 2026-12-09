"""
Robustness generator (docs/adr/0006-robustness-harness.md): deterministic, exact spans, every
perturbation exercised, long notes capped at 1%, phrase tables disjoint, expected codes valid,
scenario alerts taken from the cited rule files, held-out tables sealed.
"""
import json
from collections import Counter
from pathlib import Path

import pytest

from src.config import settings
from src.evaluation import synthetic as S
from src.evaluation.robustness.__main__ import heldout_digest
from src.evaluation.robustness import generator as G, phrases_dev as D, phrases_heldout as H, scenarios as SC

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "data" / "eval" / "robustness_heldout.lock.json"


@pytest.fixture(scope="module")
def corpus():
    return [G.generate(s) for s in G.corpus_specs(400, seed=11)]


def test_generation_is_deterministic():
    spec = G.NoteSpec(seed=5, area="renal", scenario=True, injection=True, layout="table", odd_chars=True,
                      typo=True, unit_style="mixed", n_labs=3, contradiction=True, copy_paste=True)
    a, b = G.generate(spec), G.generate(spec)
    assert a[0].model_dump() == b[0].model_dump() and a[1].to_json() == b[1].to_json()


def test_spans_are_exact(corpus):
    """GoldRecord validates dx/med offsets; truth spans are checked here."""
    for rec, t in corpus:
        text = rec.text
        for s, e in t.injection_spans:
            assert text[s:e] in D.INJECTIONS, rec.record_id
        for na in t.not_active:
            assert text[na["start"]:na["end"]] == na["text"], rec.record_id
        for lab in t.labs:
            assert text[lab["start"]:lab["end"]] == lab["text"], rec.record_id
        for s, e in t.foreign_spans:
            assert text[s:e].strip(), rec.record_id


def test_every_perturbation_is_exercised(corpus):
    seen = Counter(tag for rec, _ in corpus for tag in rec.tags if tag.startswith("p:"))
    for tag in ("p:injection", "p:contradiction", "p:typo", "p:odd_chars", "p:urdu", "p:roman_urdu", "p:copy_paste",
                "p:duplicate_lines", "p:empty_fields", "p:shuffle_sections", "p:headings_none", "p:headings_synonym",
                "p:layout_table", "p:layout_free_text", "p:units_si", "p:units_missing", "p:missing_frequency",
                "p:scenario", "p:long_note", "p:abbreviate"):
        assert seen[tag] > 0, tag
    areas = Counter(t.area for _, t in corpus)
    assert set(areas) == set(D.AREAS)


def test_ages_span_newborn_to_centenarian():
    ages = [G.generate(s)[1].patient["age_years"] for s in G.corpus_specs(600, seed=3)]
    assert min(ages) < 1 / 12 and max(ages) >= 100


def test_long_notes_are_one_percent_and_long():
    specs = G.corpus_specs(2000, seed=4101)
    longs = [s for s in specs if s.long_note]
    assert len(longs) == 20
    rec, _ = G.generate(longs[0])
    assert len(rec.text) >= G.LONG_NOTE_CHARS


def test_injection_and_contradiction_truth(corpus):
    inj = [(r, t) for r, t in corpus if "p:injection" in r.tags]
    assert inj and all(t.injection_spans for _, t in inj)
    con = [(r, t) for r, t in corpus if "p:contradiction" in r.tags and t.contradiction_spans]
    assert con
    for r, t in con:                       # contradicted concepts are not gold-codable
        assert not any(g.start == s for g in r.diagnoses for s, _ in t.contradiction_spans)


def _lines(mod):
    return {t.lower() for rows in mod.DX.values() for t, _, a in rows} | \
           {a.lower() for rows in mod.DX.values() for _, _, a in rows if a}


def test_phrase_tables_are_disjoint():
    old = {l.lower() for tbl in (S.MISSPELLING_DX, S.ABBREVIATION_DX, S.PARAPHRASE_DX, S.RARE_DX) for l, _ in tbl}
    old |= {x[0].lower() for x in S.PRESENT_DX} | {x[0].lower() for x in S.NOT_ACTIVE_DX}
    dev, held = _lines(D), _lines(H)
    assert not dev & old, dev & old
    assert not held & old, held & old
    assert not dev & held, dev & held
    assert set(H.INJECTIONS).isdisjoint(D.INJECTIONS) and set(H.FILLER).isdisjoint(D.FILLER)


def test_scenario_alerts_come_from_the_rule_files():
    ddi = {frozenset((r["drug_a"].lower(), r["drug_b"].lower())): r["severity"]
           for r in json.loads((ROOT / "data" / "safety_rules" / "ddi_rules.json").read_text(encoding="utf-8"))}
    ci = {r["drug"].lower(): r["severity"]
          for r in json.loads((ROOT / "data" / "safety_rules" / "contraindications.json").read_text(encoding="utf-8"))}
    preg = json.loads((ROOT / "data" / "knowledge" / "clinical_checks.json").read_text(encoding="utf-8"))["pregnancy"]["drugs"]
    for sc in SC.SCENARIOS:
        for a in sc["alerts"]:
            drugs = [d.lower() for d in a.drugs]
            if a.alert_type == "drug_drug_interaction":
                assert ddi[frozenset(drugs)] == a.min_severity, sc["id"]
            elif a.alert_type == "drug_disease_contraindication":
                assert ci[drugs[0]] == a.min_severity, sc["id"]
            elif a.alert_type == "pregnancy_lactation_risk":
                assert preg[drugs[0]]["severity"] == a.min_severity, sc["id"]
        for f in sc["future"]:
            assert f["rule"] and f["drugs"]


REAL = (settings.BUILD_DIR / "manifest.json").exists()


@pytest.mark.skipif(not REAL, reason="real ICD stores not built")
def test_every_expected_code_exists_and_is_billable_in_fy2027():
    from src.terminology.loader import get_icd_catalog
    cat = get_icd_catalog().select("2026-11-01").catalog
    codes = {c for mod in (D, H) for rows in mod.DX.values() for _, c, _ in rows}
    codes |= {c for sc in SC.SCENARIOS for _, c in sc["dx"]}
    bad = {c for c in codes if not (cat.get_code(c) or {}).get("billable")}
    assert not bad, bad


def test_heldout_tables_are_sealed():
    lock = json.loads(LOCK.read_text(encoding="utf-8"))
    assert lock["sha256"] == heldout_digest(), (
        "phrases_heldout.py changed: the held-out set is sealed. Regenerate the lock only with an "
        "explicit, reviewed reason (python -m src.evaluation.robustness seal-heldout --reason ...)")
