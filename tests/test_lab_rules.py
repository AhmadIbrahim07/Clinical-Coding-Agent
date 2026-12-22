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
                walk(v, f"{path}/{k}")
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{path}/{i}")
    walk(data)
    rows = data["hyperkalaemia"]["drugs"] + data["hyponatraemia"]["drugs"] + data["liver"]["drugs"] + data["queries"]
    assert all("source" in r for r in rows) and all("source" in b for bs in data["renal"].values() for b in bs)
