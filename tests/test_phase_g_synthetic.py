"""
Phase G6: synthetic labelled notes for development (client decision 2026-11-25: "Use synthetic
notes for development; target 1,000+ expert-labelled records for the gold set").

- `python -m src.evaluation.synthetic --n 300 --seed 7 --out data/eval/synthetic_generated.jsonl`
  writes records in the gold-record format, labelled by construction, provenance
  "synthetic_generated" (never counted as expert gold; the harness says so in every report).
- Deterministic for a seed. No names or other identifiers: only age, sex and clinical content.
- Covers the cases the BRD cares about: negated / historical / family / possible diagnoses, missing
  frequency, a drug-drug interaction, an allergy conflict and renal dosing.
- Regression floor: the pipeline must keep meeting the measured baseline on a fixed synthetic set.
"""
import json

import pytest

from src.evaluation.schema import GoldRecord
from src.evaluation.synthetic import generate
from src.terminology.loader import get_icd_catalog

STUB = get_icd_catalog().current.edition == "STUB"


def test_deterministic_and_valid():
    a, b = generate(60, seed=7), generate(60, seed=7)
    assert [r.model_dump() for r in a] == [r.model_dump() for r in b]
    assert [r.text for r in generate(60, seed=8)] != [r.text for r in a]
    for r in a:
        GoldRecord.model_validate(r.model_dump())                   # spans resolve uniquely
        assert r.provenance == "synthetic_generated" and "Name" not in r.text


def test_covers_the_important_cases():
    recs = generate(300, seed=7)
    assertions = {d.assertion for r in recs for d in r.diagnoses}
    assert {"present", "absent", "historical", "family", "possible"} <= assertions
    assert any(m.doses_per_day is None for r in recs for m in r.medications)            # missing frequency
    kinds = {a.alert_type for r in recs for a in r.expected_alerts}
    assert {"drug_drug_interaction", "drug_allergy", "renal_dose_adjustment"} <= kinds
    assert len({r.patient_key for r in recs}) > 100 and len({r.doctor_key for r in recs}) >= 5


@pytest.mark.skipif(STUB, reason="needs the ICD-10-CM store")
def test_every_gold_code_exists_in_the_edition():
    cat = get_icd_catalog().current
    codes = {d.code for r in generate(300, seed=7) for d in r.diagnoses if d.code}
    assert codes and all(cat.get_code(c) for c in codes)


@pytest.mark.skipif(STUB, reason="needs the ICD-10-CM store")
def test_regression_floor_on_synthetic_set():
    from src.evaluation.harness import run
    rep = run(generate(120, seed=11), split="all", min_n=30)
    assert rep["is_gold_set"] is False and "NOT a gold set" in rep["warning"]
    m = rep["metrics"]
    assert m["icd_top1_full"]["value"] >= 0.95
    assert m["assertion_accuracy"]["value"] >= 0.95
    assert m["severe_alert_recall"]["value"] == 1.0


def test_cli_writes_jsonl(tmp_path):
    from src.evaluation.synthetic import main
    out = tmp_path / "syn.jsonl"
    main(["--n", "25", "--seed", "3", "--out", str(out)])
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 25 and json.loads(lines[0])["provenance"] == "synthetic_generated"
