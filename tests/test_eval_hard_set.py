"""
Hard synthetic evaluation set (data/eval/synthetic_v1.jsonl).

The 14-record fixture scores 1.0 on most metrics, which leaves no headroom to measure a retrieval
change. synthetic_v1 is built to be hard: misspellings, abbreviations, paraphrases that share no
word with the ICD title, negated / historical / family / possible mentions, rare codes, combination
cases, drug-inferred diagnoses, benign drug pairs and planted severe alerts.

Edition: ICD-10-CM FY2027 (client decision 2026-12-04). Every date of service is on or after
2026-10-01 so FY2027 is the edition in force, and every gold code is checked against FY2027 itself
(not against whichever edition is "current" on the day the test runs).
"""
from collections import Counter
from pathlib import Path

import pytest

from src.evaluation.schema import GoldRecord, load_records
from src.evaluation.synthetic import HARD_SEED, generate, generate_hard
from src.terminology.loader import get_icd_catalog

DATASET = Path(__file__).resolve().parents[1] / "data" / "eval" / "synthetic_v1.jsonl"
STUB = get_icd_catalog().backend != "store"
MINIMUMS_DX = {"misspelling": 40, "abbreviation": 40, "paraphrase": 40, "rare": 40, "not_active": 80}
MINIMUMS_RECORDS = {"combination": 25, "drug_inferred": 20, "benign_pair": 40, "control": 45}


@pytest.fixture(scope="module")
def hard():
    return generate_hard(300, seed=HARD_SEED)


def _fy2027():
    return next(e for e in get_icd_catalog().editions if e.edition == "FY2027")


def test_deterministic_valid_and_synthetic(hard):
    assert [r.model_dump() for r in hard] == [r.model_dump() for r in generate_hard(300, seed=HARD_SEED)]
    assert [r.text for r in generate_hard(40, seed=HARD_SEED + 1)] != [r.text for r in hard[:40]]
    for r in hard:
        GoldRecord.model_validate(r.model_dump())            # offsets match the span text
        assert r.provenance == "synthetic_generated" and "Name" not in r.text
    assert len({r.record_id for r in hard}) == 300


def test_category_minimums(hard):
    dx_tags = Counter(d.tag for r in hard for d in r.diagnoses)
    for tag, n in MINIMUMS_DX.items():
        assert dx_tags[tag] >= n, (tag, dx_tags[tag])
    rec_tags = Counter(t for r in hard for t in r.tags)
    for tag, n in MINIMUMS_RECORDS.items():
        assert rec_tags[tag] >= n, (tag, rec_tags[tag])
    severe = [a for r in hard for a in r.expected_alerts if a.min_severity in ("major", "contraindicated")]
    assert len(severe) >= 40
    assertions = {d.assertion for r in hard for d in r.diagnoses}
    assert {"present", "absent", "historical", "family", "possible"} <= assertions
    assert sum(len(r.expected_suggestions) for r in hard) >= 20
    # drug-inferred controls: the drug is there but so is the diagnosis -> no suggestion expected
    assert any("drug_inferred_control" in r.tags and not r.expected_suggestions for r in hard)


def test_benign_and_control_records_expect_no_alert(hard):
    for r in hard:
        if "benign_pair" in r.tags:
            assert r.expected_alerts == [] and len(r.medications) == 2


def test_history_mentions_carry_a_personal_history_z_code_never_an_active_code(hard):
    # Decision 2026-12-04: a history mention gets the personal-history Z code (Z86/Z87), or for a
    # past operation the status code (Z90.-), as a secondary needs_review code, never as an active
    # condition.
    tb = [d for r in hard for d in r.diagnoses if d.text == "Past history of tuberculosis"]
    assert len(tb) == 8 and all(d.assertion == "historical" and d.code == "Z86.11" for d in tb)
    want = {"Past history of tuberculosis": "Z86.11", "History of pulmonary embolism": "Z86.711",
            "h/o peptic ulcer": "Z87.11",
            "s/p appendectomy": "Z90.49"}  # status code (acquired absence); never assume an unstated appendicitis
    hist = [d for r in hard for d in r.diagnoses if d.assertion == "historical"]
    assert hist and {d.text for d in hist} <= set(want)
    assert all(d.code == want[d.text] for d in hist)
    for r in hard:
        for d in r.diagnoses:
            if d.assertion != "present" and d.code:
                assert d.code.startswith(("Z86", "Z87", "Z90")), (r.record_id, d.text, d.code)
    assert "Z87.19" not in {d.code for r in hard for d in r.diagnoses}


def test_dates_select_fy2027(hard):
    assert all(r.date_of_service >= "2026-10-01" for r in hard)
    assert all(r.date_of_service <= "2026-11-30" for r in hard)     # never a future date


@pytest.mark.skipif(STUB, reason="needs the ICD-10-CM FY2027 store")
def test_dates_select_fy2027_in_the_registry(hard):
    svc = get_icd_catalog()
    for dos in {r.date_of_service for r in hard}:
        assert svc.select(dos, "US").catalog.edition == "FY2027", dos


@pytest.mark.skipif(STUB, reason="needs the ICD-10-CM FY2027 store")
def test_every_gold_code_exists_in_fy2027(hard):
    fy = _fy2027()
    codes = {d.code for r in hard for d in r.diagnoses if d.code} | {c for r in hard for c in r.expected_suggestions}
    missing = sorted(c for c in codes if not fy.get_code(c))
    assert codes and not missing, missing
    nonbillable = sorted(c for c in codes if not fy.get_code(c).get("billable"))
    assert not nonbillable, nonbillable


@pytest.mark.skipif(STUB, reason="needs the DDInter store (development source)")
def test_benign_pairs_absent_from_bundled_ddi_sources():
    from src.evaluation.synthetic import BENIGN_PAIRS, hard_med_line
    from src.nlp.ner import ClinicalNER
    from src.safety.ddi_checker import DDIChecker
    ner, ddi = ClinicalNER(), DDIChecker()
    for a, b in BENIGN_PAIRS:
        meds = ner.extract_entities("Rx:\n" + hard_med_line(a)[0] + "\n" + hard_med_line(b)[0])["medications"]
        assert len(meds) == 2, (a[1], b[1])
        assert ddi.source.find(meds) == [], (a[1], b[1])


@pytest.mark.skipif(STUB, reason="needs the ICD-10-CM FY2027 store")
def test_paraphrases_share_no_word_with_the_fy2027_title():
    import re
    from src.evaluation.synthetic import PARAPHRASE_DX
    fy = _fy2027()
    words = lambda s: set(re.findall(r"[a-z0-9]+", s.lower()))
    for line, code in PARAPHRASE_DX:
        shared = words(line) & words(fy.get_code(code)["title"])
        assert not shared, (line, code, shared)


def test_committed_dataset_matches_the_generator(hard):
    assert DATASET.exists(), "run: python -m src.evaluation.synthetic --profile hard --n 300 --out data/eval/synthetic_v1.jsonl"
    on_disk = load_records(DATASET)
    assert [r.model_dump(exclude={"base_dir"}) for r in on_disk] == [r.model_dump(exclude={"base_dir"}) for r in hard]


def test_basic_profile_is_unchanged():
    # the existing regression floor (test_phase_g_synthetic) depends on the basic generator
    recs = generate(5, seed=7)
    assert recs[0].record_id == "gen-00001" and not recs[0].tags and not recs[0].expected_suggestions
