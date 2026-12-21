"""
Backlog fixes (docs/BACKLOG.md, branch fix-ckd-stage):

1. A staged CKD written compactly ("CKD4", "CKD IV", "stage IV CKD", ...) codes the staged N18.x,
   not N18.9, and the HTN + CKD combination then picks I12.9 (stage 1-4) or I12.0 (stage 5) /
   I13.0 with heart failure. Regression records: dev hard-00034 / -00067 / -00118 / -00143 (CKD4),
   hard-00013 (CKD3).
2. "pins and needles in hands" is one diagnosis (R20.2): a known fixed phrase is never split on
   its inner "and", while "no diabetes and no hypertension" still splits into two negated parts.
"""
import json
from pathlib import Path

import pytest

from src.config import settings
from src.nlp.compound import split_compound
from src.nlp.preprocessor import expand_condition_abbreviations

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------ 1. CKD stage normalisation (unit)
@pytest.mark.parametrize("text,stage", [
    ("CKD4", "4"), ("CKD 4", "4"), ("ckd4", "4"), ("CKD-4", "4"), ("CKD stage 4", "4"), ("CKD stage IV", "4"),
    ("CKD IV", "4"), ("stage 4 CKD", "4"), ("stage IV CKD", "4"), ("Stage-4 CKD", "4"),
    ("CKD1", "1"), ("CKD I", "1"), ("CKD2", "2"), ("CKD II", "2"), ("CKD3", "3"), ("CKD III", "3"),
    ("CKD3a", "3a"), ("CKD 3b", "3b"), ("CKD IIIb", "3b"), ("CKD5", "5"), ("CKD V", "5"),
])
def test_staged_ckd_is_expanded_with_its_stage(text, stage):
    assert expand_condition_abbreviations(text).lower() == f"chronic kidney disease stage {stage}"


@pytest.mark.parametrize("text", ["CKD", "CKD6", "CKD 0", "CKDX", "CKD Vitamin D", "CKD, IV access", "HTN"])
def test_unstaged_or_unrelated_text_gets_no_stage(text):
    out = expand_condition_abbreviations(text).lower()
    assert "stage" not in out, out


def test_ckd_stage_expansion_keeps_the_rest_of_the_line():
    assert expand_condition_abbreviations("HTN with CKD4 on dialysis") == \
        "Hypertension with Chronic kidney disease stage 4 on dialysis"


def test_stage_tokens_do_not_leak_into_the_ner_abbreviation_list():
    """NER builds its abbreviation phrases from CONDITION_ABBREVIATIONS' patterns: roman numerals
    or 'stage' must never become standalone abbreviations."""
    from src.nlp.preprocessor import CONDITION_ABBREVIATIONS
    import re
    toks = {a.strip() for pat in CONDITION_ABBREVIATIONS for a in re.findall(r"[A-Za-z0-9 ]+", pat.replace("\\b", " "))}
    assert not toks & {"I", "II", "III", "IV", "V", "stage", "s"}


# ------------------------------------------------------------------ 2. fixed phrases (unit)
@pytest.mark.parametrize("line", ["pins and needles in hands", "Pins and needles", "c/o pins and needles, both feet",
                                  "Hand, foot and mouth disease"])
def test_fixed_phrase_is_not_split(line):
    parts = split_compound(line)
    first = parts[0].text.lower()
    assert first.startswith(("pins and needles", "c/o pins and needles", "hand, foot and mouth")), [p.text for p in parts]
    assert all("needles" not in p.text.lower() or "pins" in p.text.lower() for p in parts)


def test_fixed_phrase_keeps_splitting_outside_the_phrase():
    assert [p.text for p in split_compound("pins and needles in hands and hypertension")] == \
        ["pins and needles in hands", "hypertension"]


@pytest.mark.parametrize("line,expected", [
    ("no diabetes and no hypertension", ["no diabetes", "no hypertension"]),
    ("HTN, DM; asthma", ["HTN", "DM", "asthma"]),
    ("HTN/DM", ["HTN", "DM"]),
    ("pins, needles", ["pins", "needles"]),               # not the fixed phrase
])
def test_ordinary_compounds_still_split(line, expected):
    assert [p.text for p in split_compound(line)] == expected


# ------------------------------------------------------------------ pipeline (real FY2027 store)
REAL = (settings.BUILD_DIR / "manifest.json").exists()
real = pytest.mark.skipif(not REAL, reason="real ICD stores not built (python -m src.terminology.ingest icd)")


@pytest.fixture(scope="module")
def orch():
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    return ClinicalPipelineOrchestrator()


def _run(orch, dx_lines, doc_id):
    text = "Age: 60 years\nSex: Male\nDiagnosis:\n" + "\n".join(dx_lines) + "\nRx:\nTab Paracetamol 500 mg TID x 3 days\n"
    return {d.documented_text: d for d in orch.process_document(text, document_id=doc_id).diagnoses}


@real
@pytest.mark.parametrize("dx,code", [
    ("CKD1", "N18.1"), ("CKD2", "N18.2"), ("CKD3", "N18.30"), ("CKD4", "N18.4"), ("CKD5", "N18.5"),
    ("CKD stage 4", "N18.4"), ("CKD IV", "N18.4"), ("stage 4 CKD", "N18.4"), ("stage IV CKD", "N18.4"),
    ("CKD3b", "N18.32"),
])
def test_staged_ckd_codes_the_stage(orch, dx, code):
    d = _run(orch, [dx], f"CKD-{dx}")[dx]
    assert d.codes and d.codes[0].code == code, [c.code for c in d.codes[:3]]


@real
@pytest.mark.parametrize("lines,expected", [
    (["HTN", "CKD4"], {"HTN": "I12.9", "CKD4": "N18.4"}),
    (["HTN", "CKD5"], {"HTN": "I12.0", "CKD5": "N18.5"}),
    (["HTN", "CKD IV"], {"HTN": "I12.9", "CKD IV": "N18.4"}),
    (["HTN", "CKD4", "CHF"], {"HTN": "I13.0", "CKD4": "N18.4", "CHF": "I50.9"}),
    (["HTN", "CKD5", "CHF"], {"HTN": "I13.2", "CKD5": "N18.5", "CHF": "I50.9"}),
])
def test_htn_ckd_combination_uses_the_stage(orch, lines, expected):
    got = _run(orch, lines, "COMB-" + "-".join(lines))
    assert {k: got[k].codes[0].code for k in expected} == expected


def _dev(record_id):
    for line in (ROOT / "data" / "eval" / "synthetic_dev.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["record_id"] == record_id:
            return r
    raise KeyError(record_id)


@real
@pytest.mark.parametrize("record_id", ["hard-00034", "hard-00067", "hard-00118", "hard-00143", "hard-00013",
                                       "hard-00039"])
def test_dev_regression_records_code_as_gold(orch, record_id):
    r = _dev(record_id)
    res = orch.process_document(r["text"], document_id=f"REG-{record_id}")
    by_text = {}
    for d in res.diagnoses:
        by_text.setdefault(d.documented_text, d)
    for g in r["diagnoses"]:
        if g["assertion"] != "present" or not g["code"]:
            continue
        assert g["text"] in by_text, (g["text"], list(by_text))
        assert by_text[g["text"]].codes[0].code == g["code"], (g["text"], [c.code for c in by_text[g["text"]].codes[:3]])


@real
def test_pins_and_needles_is_one_diagnosis(orch):
    got = _run(orch, ["pins and needles in hands"], "PINS-1")
    assert list(got) == ["pins and needles in hands"]
    assert got["pins and needles in hands"].codes[0].code == "R20.2"


@real
def test_negated_compound_still_yields_two_absent_parts(orch):
    got = _run(orch, ["no diabetes and no hypertension"], "NEG-1")
    assert set(got) == {"no diabetes", "no hypertension"}
    assert all(d.assertion.value == "absent" for d in got.values())


# ------------------------------------------------------------------ 3. "nausea and vomiting" -> R11.2
@pytest.mark.parametrize("line,expected", [
    ("nausea and vomiting", ["nausea and vomiting"]),
    ("Nausea and vomiting x 2 days", ["Nausea and vomiting x 2 days"]),
    ("nausea and vomiting and diarrhea", ["nausea and vomiting", "diarrhea"]),
    ("Nausea and no vomiting", ["Nausea", "no vomiting"]),          # the second part is negated
    ("nausea, vomiting", ["nausea", "vomiting"]),                    # not the fixed phrase
    # A negation cue right before the phrase leaves today's split (vomiting is flagged as an
    # ambiguous scope) instead of silently negating both symptoms.
    ("no nausea and vomiting", ["no nausea", "vomiting"]),
    ("denies nausea and vomiting", ["denies nausea", "vomiting"]),
])
def test_nausea_and_vomiting_split(line, expected):
    assert [p.text for p in split_compound(line)] == expected


@real
def test_nausea_and_vomiting_codes_the_combination(orch):
    got = _run(orch, ["Nausea and vomiting"], "NV-1")
    assert list(got) == ["Nausea and vomiting"]
    d = got["Nausea and vomiting"]
    assert d.assertion.value == "present" and d.codes[0].code == "R11.2", [c.code for c in d.codes[:3]]


@real
def test_nausea_and_no_vomiting_still_splits(orch):
    got = _run(orch, ["Nausea and no vomiting"], "NV-2")
    assert set(got) == {"Nausea", "no vomiting"}
    assert got["Nausea"].assertion.value == "present" and got["Nausea"].codes[0].code == "R11.0"
    assert got["no vomiting"].assertion.value == "absent"


@real
def test_negated_nausea_and_vomiting_negates_both(orch):
    """User decision 2026-12-18 (robustness-fixes-9, RB-49): a negation cue covers every item of an "and" list. It
    replaces the 2026-12-09 rule that left "vomiting" present with assertion_scope_ambiguous."""
    got = _run(orch, ["no nausea and vomiting"], "NV-3")
    assert got["no nausea"].assertion.value == "absent"
    assert got["vomiting"].assertion.value == "absent"
    assert "assertion_inherited_from_list" in got["vomiting"].rule_flags


# Alphabetic Index "without": a word after "without" marks an absent finding. It never counts as
# coverage, and an entry contradicting the query's with/without is not an exact match.
@real
@pytest.mark.parametrize("query,code", [
    ("Nausea and vomiting", "R11.2"),
    ("Nausea with vomiting", "R11.2"),
    ("Vomiting with nausea", "R11.2"),
    ("Vomiting without nausea", "R11.11"),
    ("Nausea without vomiting", "R11.0"),
    ("Nausea", "R11.0"),
    ("Vomiting", "R11.10"),
])
def test_index_without_is_an_absent_finding(query, code):
    from src.coding.retriever import get_icd_catalog
    cat = get_icd_catalog()
    cat = getattr(cat, "current", cat)
    got = [c["code"] for c in cat.search_candidates(query, top_k=5)]
    assert got[0] == code, got


@real
@pytest.mark.parametrize("query,code", [
    ("type 2 diabetes without complications", "E11.9"),
    ("Type 2 diabetes mellitus w/o complications", "E11.9"),
    ("inguinal hernia without obstruction or gangrene", "K40.90"),
    ("inguinal hernia w/o obstruction or gangrene", "K40.90"),
    ("inguinal hernia", "K40.90"),
    ("asthma without complication", "J45.909"),
    ("Vomiting w/o nausea", "R11.11"),
    ("Nausea w/o vomiting", "R11.0"),
])
def test_without_families_on_the_real_store(query, code):
    from src.coding.retriever import get_icd_catalog
    cat = get_icd_catalog()
    cat = getattr(cat, "current", cat)
    got = [c["code"] for c in cat.search_candidates(query, top_k=5)]
    assert got[0] == code, got


@real
def test_without_query_never_ranks_a_with_gangrene_code_first():
    """Before the rule, 'inguinal hernia without obstruction or gangrene' ranked K40.40 (with
    gangrene) first as an exact index match."""
    from src.coding.retriever import get_icd_catalog
    cat = get_icd_catalog()
    cat = getattr(cat, "current", cat)
    got = [c["code"] for c in cat.search_candidates("inguinal hernia without obstruction or gangrene", top_k=3)]
    assert not any(c.startswith(("K40.4", "K40.3")) for c in got), got
