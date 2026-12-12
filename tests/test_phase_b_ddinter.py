"""
B3 tests: DDInter builder + interaction adapter (CuratedRuleSource, DDInterSource, CompositeSource).
Fixtures are synthetic; real-data checks skip unless the DDInter store is built.
"""
import json
import zipfile
from pathlib import Path

import pytest

from src.config import settings
from src.safety.ddi_checker import DDIChecker
from src.safety.interaction_sources import CuratedRuleSource, DDInterSource
from src.schemas.canonical import AlertSeverity, NormalizedMedication
from src.terminology.ingest import ddinter, rxnorm
from tests.test_phase_b_rxnorm import _conso, _rel

RX_CONSO = [_conso("36567", "IN", "simvastatin"), _conso("21212", "IN", "clarithromycin"),
            _conso("11289", "IN", "warfarin"), _conso("4450", "IN", "fluconazole"),
            _conso("435", "IN", "albuterol"), _conso("3638", "IN", "doxepin"),
            _conso("10689", "IN", "tramadol"), _conso("253182", "IN", "insulin, regular, human")]
CSV_HEADER = "DDInterID_A,Drug_A,DDInterID_B,Drug_B,Level\n"
CSV_A = CSV_HEADER + "\n".join([
    "DD1,Simvastatin,DD2,Clarithromycin,Major",
    "DD3,Warfarin,DD4,Fluconazole,Moderate",
    "DD5,Salbutamol,DD6,Doxepin (topical),Minor",
    "DD7,Tramadol,DD8,Insulin human (isophane),Moderate",
    "DD3,Warfarin,DD9,Unobtainium,Major",
    ",Broken,,Row,",
]) + "\n"
CSV_B = CSV_HEADER + "DD4,Fluconazole,DD3,Warfarin,Major\nDD5,Salbutamol,DD10,Tramadol,Unknown\n"


@pytest.fixture(scope="module")
def stores(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("dd")
    z = tmp / "rx.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("rrf/RXNCONSO.RRF", "\n".join(RX_CONSO) + "\n")
        zf.writestr("rrf/RXNREL.RRF", "")
    rxnorm.build(z, tmp / "rx.sqlite", "TEST", "fixture")
    raw = tmp / "raw"
    raw.mkdir()
    (raw / "ddinter_downloads_code_A.csv").write_text(CSV_A, encoding="utf-8")
    (raw / "ddinter_downloads_code_B.csv").write_text(CSV_B, encoding="utf-8")
    aliases = tmp / "aliases.json"
    aliases.write_text(json.dumps({"aliases": {"salbutamol": "albuterol"}}), encoding="utf-8")
    meta = ddinter.build(raw, tmp / "dd.sqlite", tmp / "rx.sqlite", aliases,
                         {"release": "TEST", "license": "CC BY-NC-SA 4.0"})
    return tmp, meta, DDInterSource(tmp / "dd.sqlite")


def med(name, cui, route="oral"):
    return NormalizedMedication(raw_text=name, generic_name=name, rxnorm_cui=cui, ingredient_rxcuis=[cui], route=route)


def test_mapping_methods_and_unmapped_report(stores):
    tmp, meta, _ = stores
    import sqlite3
    c = sqlite3.connect(tmp / "dd.sqlite")
    m = dict(c.execute("SELECT ddinter_name, method FROM drug_map"))
    assert m["Salbutamol"] == "alias"
    assert m["Doxepin (topical)"] == "exact+qualifier"
    # Formulation qualifier must not collapse NPH insulin into regular insulin
    assert m["Insulin human (isophane)"] == "unmapped"
    assert {r[0] for r in c.execute("SELECT ddinter_name FROM unmapped")} >= {"Unobtainium", "Insulin human (isophane)"}
    assert meta["counts"]["malformed_rows"] == 1
    assert meta["license"] == "CC BY-NC-SA 4.0"


def test_duplicate_pairs_keep_highest_level(stores):
    _, _, dd = stores
    f = dd.find([med("Warfarin", "11289"), med("Fluconazole", "4450")])
    assert len(f) == 1 and f[0].severity == AlertSeverity.MAJOR  # Moderate in file A, Major in file B


def test_route_qualified_rule_only_for_that_route(stores):
    _, _, dd = stores
    assert dd.find([med("Albuterol", "435"), med("Doxepin", "3638", route="oral")]) == []
    assert dd.find([med("Albuterol", "435"), med("Doxepin", "3638", route="topical")])
    assert dd.find([med("Albuterol", "435"), med("Doxepin", "3638", route=None)])  # unknown route: conservative


def test_unknown_level_is_flagged_not_hidden(stores):
    _, _, dd = stores
    # Salbutamol (-> albuterol) + Tramadol appears only with level "Unknown"
    f = dd.find([med("Albuterol", "435"), med("Tramadol", "10689")])
    assert len(f) == 1
    # fixes-6 (user decision 2026-12-11): informational, never action-required (was moderate + action, Phase B)
    assert f[0].severity == AlertSeverity.INFO and not f[0].action_required
    assert any("not graded" in n for n in f[0].notes)


def test_composite_never_downgrades_and_cites_all_sources(stores, tmp_path):
    _, _, dd = stores
    rules = tmp_path / "rules.json"
    rules.write_text(json.dumps([{
        "drug_a": "Simvastatin", "drug_b": "Clarithromycin", "severity": "contraindicated",
        "title": "Rhabdomyolysis risk", "message": "Label contraindication.", "clinical_rationale": "CYP3A4",
        "source_reference": "Simvastatin label", "version": "T1"}]), encoding="utf-8")
    checker = DDIChecker(sources=[CuratedRuleSource(rules), dd])
    alerts = checker.check_interactions([med("Simvastatin", "36567"), med("Clarithromycin", "21212")])
    assert len(alerts) == 1
    a = alerts[0]
    assert a.severity == AlertSeverity.CONTRAINDICATED
    assert "Simvastatin label" in a.source_reference and "DD1" in a.source_reference
    assert "DDInter (major)" in a.message


def test_ddinter_only_pair_alerts_with_licence(stores, tmp_path):
    _, _, dd = stores
    empty = tmp_path / "none.json"
    empty.write_text("[]", encoding="utf-8")
    alerts = DDIChecker(sources=[CuratedRuleSource(empty), dd]).check_interactions(
        [med("Warfarin", "11289"), med("Fluconazole", "4450")])
    assert alerts and alerts[0].severity == AlertSeverity.MAJOR
    assert "CC BY-NC-SA 4.0" in alerts[0].source_reference


def test_curated_rules_carry_source_and_version():
    for f in ("ddi_rules.json", "contraindications.json", "allergy_cross_reactivity.json"):
        for r in json.loads((settings.SAFETY_DIR / f).read_text(encoding="utf-8")):
            assert r.get("source_reference") and r.get("version"), (f, r)


# ------------------------------------------------------------------ real DDInter store (optional)
def _real():
    p = settings.BUILD_DIR / "manifest.json"
    return settings.TERMINOLOGY_BACKEND != "stub" and p.exists() and json.loads(p.read_text()).get("ddinter")


real = pytest.mark.skipif(not _real(), reason="DDInter store not built (python -m src.terminology.ingest ddinter)")


@real
def test_real_ddinter_pair_found_via_rxnorm():
    from src.nlp.med_parser import MedicationParser
    p = MedicationParser()
    alerts = DDIChecker().check_interactions([p.parse_line("Tab Warfarin 5mg OD"), p.parse_line("Tab Fluconazole 150mg OD")])
    assert alerts and alerts[0].severity in (AlertSeverity.MAJOR, AlertSeverity.CONTRAINDICATED)
    assert "DDInter" in alerts[0].source_reference
