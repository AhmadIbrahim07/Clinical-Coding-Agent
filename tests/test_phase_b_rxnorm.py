"""
B2 tests: RxNorm store (builder, ingredient resolution, local brands, aliases, knowledge merge)
and RxNav live calls being opt-in. Unit tests use a synthetic RRF fixture; real-data tests
skip unless the RxNorm store is built.
"""
import json
import zipfile
from pathlib import Path

import pytest

from src.config import settings
from src.terminology.ingest import rxnorm
from src.terminology.rx_store import StoreRxNormCatalog


def _conso(rxcui, tty, name):
    # RXCUI|LAT|TS|LUI|STT|SUI|ISPREF|RXAUI|SAUI|SCUI|SDUI|SAB|TTY|CODE|STR|SRL|SUPPRESS|CVF|
    return f"{rxcui}|ENG||||||A{rxcui}{tty}|||| RXNORM|{tty}|{rxcui}|{name}||N||".replace("| RXNORM", "|RXNORM")


def _rel(rxcui1, rela, rxcui2):
    # RXCUI1|RXAUI1|STYPE1|REL|RXCUI2|RXAUI2|STYPE2|RELA|RUI|SRUI|SAB|SL|DIR|RG|SUPPRESS|CVF|
    return f"{rxcui1}||CUI|RO|{rxcui2}||CUI|{rela}|||RXNORM|RXNORM||||N|"


CONSO = [
    _conso("6809", "IN", "metformin"), _conso("151827", "BN", "Glucophage"),
    _conso("723", "IN", "amoxicillin"), _conso("48203", "IN", "clavulanate"),
    _conso("151392", "BN", "Augmentin"), _conso("19711", "MIN", "amoxicillin / clavulanate"),
    _conso("6918", "IN", "metoprolol"), _conso("221124", "PIN", "metoprolol succinate"),
    _conso("161", "IN", "acetaminophen"), _conso("18631", "IN", "azithromycin"),
    _conso("861007", "SCD", "metformin hydrochloride 500 MG Oral Tablet"),
    _conso("861006", "SCDC", "metformin hydrochloride 500 MG"),
]
REL = [
    _rel("6809", "tradename_of", "151827"), _rel("723", "tradename_of", "151392"),
    _rel("48203", "tradename_of", "151392"), _rel("19711", "has_part", "723"),
    _rel("19711", "has_part", "48203"), _rel("6918", "form_of", "221124"),
    _rel("861006", "has_ingredient", "6809"), _rel("861007", "consists_of", "861006"),
]
KNOWLEDGE = [
    {"ingredients": ["metformin"], "atc_code": "A10BA02", "approved_indications": ["Type 2 diabetes mellitus"],
     "max_daily_dose_mg": 2550},
    {"ingredients": ["amoxicillin", "clavulanate"], "atc_code": "J01CR02", "max_daily_dose_mg": 3000},
    {"ingredients": ["notadrug"], "atc_code": "X"},
]


@pytest.fixture(scope="module")
def cat(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("rx")
    z = tmp / "rx.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("rrf/RXNCONSO.RRF", "\n".join(CONSO) + "\n")
        zf.writestr("rrf/RXNREL.RRF", "\n".join(REL) + "\n")
    rxnorm.build(z, tmp / "rx.sqlite", "TEST", "fixture")
    return StoreRxNormCatalog(tmp / "rx.sqlite", KNOWLEDGE,
                              {"Glycomet": ["metformin"], "Fakebrand": ["unobtainium"]},
                              {"paracetamol": "acetaminophen", "bogus": "nothing"},
                              knowledge_meta={"source": "fixture", "verification_status": "unverified_demo_values"})


def test_brand_resolves_to_ingredient(cat):
    r = cat.lookup_exact("Glucophage")
    assert (r["generic_name"], r["rxnorm_cui"], r["match_type"], r["matched_brand"]) == \
           ("Metformin", "6809", "exact_brand", "Glucophage")
    assert r["atc_code"] == "A10BA02"


def test_multi_ingredient_brand_uses_min(cat):
    r = cat.lookup_exact("Augmentin")
    assert r["generic_name"] == "Amoxicillin / Clavulanate" and r["rxnorm_cui"] == "19711"
    assert sorted(r["ingredient_rxcuis"]) == ["48203", "723"]


def test_precise_ingredient_to_base(cat):
    assert cat.lookup_exact("Metoprolol Succinate")["rxnorm_cui"] == "6918"


def test_local_brand_and_alias(cat):
    assert cat.lookup_exact("Glycomet")["match_type"] == "local_brand"
    assert cat.lookup_exact("Paracetamol")["generic_name"] == "Acetaminophen"


def test_invalid_local_entries_rejected(cat):
    assert "Fakebrand" in cat.rejected["brands"]
    assert "bogus->nothing" in cat.rejected["aliases"]
    assert "notadrug" in cat.rejected["knowledge"]


def test_fuzzy_never_resolves(cat):
    assert cat.lookup_exact("Metfromin") is None
    cands = cat.fuzzy_candidates("Metfromin")
    assert cands and all(c["requires_confirmation"] for c in cands)
    assert cat.normalize_drug("Metfromin")["match_type"] == "fuzzy"


def test_resolved_drug_without_knowledge_is_unknown(cat):
    assert cat.lookup_exact("Azithromycin")["rxnorm_cui"] == "18631"
    assert cat.get_drug_by_generic("Azithromycin") is None
    assert cat.check_indication("Azithromycin", "Pneumonia") == ("unknown", None)
    k = cat.get_drug_by_generic("Metformin")
    assert k["max_daily_dose_mg"] == 2550 and k["verification_status"] == "unverified_demo_values"


def test_rxnav_live_calls_are_opt_in(monkeypatch):
    import httpx
    from src.terminology.rxnav_client import RxNavClient

    def boom(*a, **k):
        raise AssertionError("network call made while RXNAV_LIVE_ENABLED is false")

    monkeypatch.setattr(httpx, "get", boom)
    monkeypatch.setattr(settings, "RXNAV_LIVE_ENABLED", False)
    c = RxNavClient(cache_file=Path(settings.BUILD_DIR) / "_nonexistent_cache.json")
    assert c.lookup_drug("Metformin")["rxnorm_cui"] == "6809"
    assert c.lookup_drug("Zzzunknowndrug") is None


# ------------------------------------------------------------------ real RxNorm store (optional)
def _real():
    p = settings.BUILD_DIR / "manifest.json"
    return (settings.TERMINOLOGY_BACKEND != "stub" and p.exists()
            and json.loads(p.read_text()).get("rxnorm"))


real = pytest.mark.skipif(not _real(), reason="RxNorm store not built (python -m src.terminology.ingest rxnorm)")


@real
def test_real_rxnorm_lookups():
    from src.terminology.rx_service import RxService
    r = RxService(backend="store")
    assert r.lookup_exact("Glucophage")["rxnorm_cui"] == "6809"
    assert r.lookup_exact("Augmentin")["generic_name"] == "Amoxicillin / Clavulanate"
    assert r.lookup_exact("Lipitor")["rxnorm_cui"] == "83367"
    assert r.describe()["rejected"]["brands"] == []


@real
def test_real_uncatalogued_drug_resolves_but_indication_unknown():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    res = ClinicalPipelineOrchestrator().process_document(
        "Allergies: NKDA\nDiagnosis: Pneumonia\nRx:\nTab Azithromycin 500mg OD x 3 days")
    m = res.medications[0]
    assert m.rxnorm_cui == "18631" and "unresolved_drug" not in m.parse_flags
    assert m.indication_check.value == "unknown"
    assert res.overall_status.value == "mandatory_review"
