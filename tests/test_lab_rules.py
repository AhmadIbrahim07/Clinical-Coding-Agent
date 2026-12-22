"""Lab-aware safety rules (Phase 2, docs/adr/0007-lab-aware-safety.md). User decisions D1-D5 of 2026-12-22."""
import json

import pytest

from src.config import settings
from src.nlp.labs import extract_labs
from src.safety.lab_checks import LabChecks, analytes_read
from src.schemas.canonical import NormalizedMedication


def meds(*names):
    return [NormalizedMedication(raw_text=n, generic_name=n, rxnorm_cui="1") for n in names]


def alerts(text, *names, vitals=None):
    ms = meds(*names)
    return LabChecks().run(ms, [], vitals or {}, extract_labs(text))[0], ms


def one(text, *names, vitals=None):
    out, _ = alerts(text, *names, vitals=vitals)
    assert len(out) == 1, [(a.title, a.severity.value) for a in out]
    return out[0]


# ------------------------------------------------------------------ potassium (D2)
@pytest.mark.parametrize("text, names, vitals, severity", [
    ("K+ 5.4 mmol/L", ["Lisinopril", "Spironolactone"], {}, "major"),               # two drugs
    ("K+ 5.2", ["Potassium chloride"], {}, "major"),                                # a supplement
    ("K+ 5.1 mEq/L", ["Spironolactone"], {}, "major"),                              # potassium-sparing
    ("K+ 5.2", ["Lisinopril"], {"egfr": 50.0}, "major"),                            # eGFR <= 50
    ("K+ 5.2", ["Lisinopril"], {"egfr": 51.0}, "moderate"),
    ("K+ 5.4", ["Losartan"], {}, "moderate"),
    ("K+ 5.5", ["Losartan"], {}, "major"),
    ("K+ 6.8", ["Potassium chloride"], {}, "major"),       # the current label says "avoid", not "contraindicated"
    ("K+ 5.5", ["Spironolactone"], {}, "contraindicated"),
    ("K+ 5.5", ["Eplerenone"], {}, "major"),               # contraindicated only ABOVE 5.5
    ("K+ 5.6", ["Eplerenone"], {}, "contraindicated"),
    ("K+ 6.0", ["Sulfamethoxazole / Trimethoprim"], {}, "major"),
])
def test_potassium_severity(text, names, vitals, severity):
    a = one(text, *names, vitals=vitals)
    assert a.severity.value == severity and a.alert_type.value == "drug_lab_risk" and a.issue == "hyperkalaemia"
    assert a.implicated_drugs == names and a.action_required


def test_one_potassium_alert_names_the_value_and_every_contributing_drug_only():
    a = one("K+ 5.4 mmol/L\neGFR 22", "Lisinopril", "Furosemide", "Spironolactone", "Potassium chloride",
            vitals={"egfr": 22.0})
    assert a.implicated_drugs == ["Lisinopril", "Spironolactone", "Potassium chloride"]
    assert "5.4 mmol/L" in a.title and "Furosemide" not in a.title + a.message
    assert [e.text for e in a.lab_evidence] == ["K+ 5.4 mmol/L"]
    assert "pending pharmacist review" in a.source_reference and "set id" in a.source_reference


@pytest.mark.parametrize("text, names", [
    ("K+ 5.0", ["Lisinopril", "Spironolactone"]), ("K+ 4.2", ["Potassium chloride"]),
    ("K+ 6.5", ["Furosemide"]), ("K+ 6.5", ["Sodium chloride"]), ("K+ 54", ["Spironolactone"]),
    ("K+ <5.6", ["Lisinopril"]), ("", ["Lisinopril"]),
])
def test_no_potassium_alert(text, names):
    assert alerts(text, *names)[0] == []


def test_the_alert_is_attached_to_each_contributing_drug():
    out, ms = alerts("K+ 5.9", "Lisinopril", "Metformin")
    assert ms[0].alerts == out and ms[1].alerts == []


def test_unsigned_lab_rules_are_off_in_reviewed_mode(monkeypatch):
    from src.knowledge import runtime
    monkeypatch.setattr(runtime, "curated_allowed", lambda name: name != "lab_rules.json")
    assert alerts("K+ 6.9", "Spironolactone")[0] == []
    assert "potassium" not in analytes_read() and "egfr" in analytes_read()


def test_every_rule_has_a_source_or_says_it_is_unsourced():
    data = json.loads((settings.KNOWLEDGE_DIR / "lab_rules.json").read_text(encoding="utf-8"))
    assert data["_meta"]["verification_status"] == "pending_pharmacist_review"

    def walk(x, path=""):
        if isinstance(x, dict):
            for k, v in x.items():
                if k == "source" or k.endswith("_source"):
                    assert v.get("document"), path
                    if v["document"].startswith("US label"):
                        assert v.get("set_id"), path
                    elif v["document"] != "unsourced":      # guidelines: only search summaries were read (RB-64)
                        assert v.get("access") == "source not read directly", path
                walk(v, f"{path}/{k}")
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{path}/{i}")
    walk(data)
    rows = data["hyperkalaemia"]["drugs"] + data["hyponatraemia"]["drugs"] + data["liver"]["drugs"] + data["queries"]
    assert all("source" in r for r in rows) and all("source" in b for bs in data["renal"].values() for b in bs)


def test_alert_says_when_its_guideline_was_not_read_directly():
    a = one("K+ 6.1", "Spironolactone")
    assert "UK Kidney Association" in a.source_reference and "[source not read directly]" in a.source_reference


# ------------------------------------------------------------------ INR (D3)
def test_high_inr_on_warfarin_is_severe_and_lists_other_bleeding_risk_drugs():
    a = one("INR 6.2", "Warfarin", "Ibuprofen", "Aspirin", "Metformin")
    assert a.severity.value == "major" and a.issue == "bleeding"
    assert a.implicated_drugs == ["Warfarin", "Ibuprofen", "Aspirin"] and "INR 6.2" in a.title


@pytest.mark.parametrize("text", ["INR 2.5", "INR 3.6", "INR 4.0", "target INR 4.5"])
def test_no_inr_alert_on_warfarin_up_to_four(text):
    assert alerts(text, "Warfarin")[0] == []


@pytest.mark.parametrize("drug", ["Apixaban", "Rivaroxaban", "Dabigatran"])
def test_a_doac_gets_a_note_and_never_an_inr_bleeding_alert(drug):
    a = one("INR 5.8", drug, "Ibuprofen")
    assert a.severity.value == "moderate" and a.issue == "inr_interpretation" and not a.action_required
    assert a.implicated_drugs == [drug] and "does not measure" in a.message
    assert alerts("INR 1.4", drug)[0] == []


def test_raised_inr_with_an_nsaid_alone_is_moderate_and_an_antiplatelet_alone_gives_nothing():
    a = one("INR 2.4", "Naproxen")
    assert a.severity.value == "moderate" and "unsourced" in a.source_reference
    assert alerts("INR 2.4", "Clopidogrel")[0] == [] and alerts("INR 1.1", "Naproxen")[0] == []


# ------------------------------------------------------------------ sodium
@pytest.mark.parametrize("text, names, severity", [
    ("Na+ 124", ["Escitalopram"], "major"), ("Sodium 125 mmol/L", ["Hydrochlorothiazide"], "moderate"),
    ("Na 129", ["Sertraline", "Indapamide"], "moderate"), ("Na+ 118 mEq/L", ["Losartan / Hydrochlorothiazide"], "major"),
])
def test_low_sodium_with_an_ssri_or_thiazide(text, names, severity):
    a = one(text, *names)
    assert a.severity.value == severity and a.issue == "hyponatraemia" and a.implicated_drugs == names


@pytest.mark.parametrize("text, names", [("Na 130", ["Sertraline"]), ("Na 138", ["Sertraline"]), ("Na 120", ["Metformin"]),
                                         ("Na 120", ["Chlorthalidone"])])
def test_no_sodium_alert(text, names):
    assert alerts(text, *names)[0] == []


# ------------------------------------------------------------------ ALT / AST
@pytest.mark.parametrize("text, drug, severity", [
    ("ALT 130 U/L", "Isoniazid", "major"), ("SGOT 200", "Amiodarone", "major"), ("ALT 45", "Ketoconazole", "moderate"),
    ("ALT 120", "Atorvastatin", "moderate"), ("ALT 900", "Atorvastatin", "moderate"),      # never severe: unsourced
])
def test_raised_liver_enzymes(text, drug, severity):
    a = one(text, drug)
    assert a.severity.value == severity and a.issue == "liver" and a.alert_type.value == "hepatic_dose_adjustment"


@pytest.mark.parametrize("text, drug", [("ALT 120", "Isoniazid"), ("ALT 119", "Atorvastatin"), ("ALT 900", "Metformin"),
                                        ("AST 60", "Ketoconazole"), ("ALT 130 U/L (0-55)", "Isoniazid")])
def test_no_liver_alert(text, drug):
    assert alerts(text, drug)[0] == []


def test_the_reference_range_written_in_the_note_is_used_for_the_upper_limit():
    assert "3.3 x the upper limit of 55" in one("ALT 182 U/L (0-55)", "Isoniazid").message
    assert "default upper limit of 40" in one("ALT 182", "Isoniazid").message


def test_alt_and_ast_give_one_alert_per_drug():
    a = one("ALT 300\nAST 280", "Isoniazid")
    assert "ALT 300" in a.message and "AST 280" in a.message and len(a.lab_evidence) == 2
