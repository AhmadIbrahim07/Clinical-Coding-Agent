"""fixes-8 (ADR 0006): RB-41, a selected non-billable code is never the final code.

The fixes-7 resolution applies to every selected code, level by level (user decisions 2026-12-12):
1. every billable child differs only by side -> the documented-side child, else the unspecified-side child;
2. exactly one child is the "unspecified" form (its title, beyond the parent's title words, says unspecified / NOS
   / not otherwise specified, or it is <3-character category>.9), or there is only one child, and nothing in the
   diagnosis's own scope (line, owning heading, side cell) documents another child -> that child; a non-billable
   child is resolved again with the same rules (O14 -> O14.9 -> O14.90);
3. otherwise the code is kept, flag nonbillable_needs_specificity lists the billable descendants, NEEDS_REVIEW,
   and the clinician query asks which one (options: the direct children).
Resolved codes inherit confidence like fixes-7 replacements and are never auto-confirmed (user decision).
"""
import pytest

from src.coding import plausibility
from src.coding.query_generator import generate_query
from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
from src.schemas.canonical import CodeCandidate, CodedDiagnosis, CodingStatus, EvidenceSpan
from src.terminology.loader import get_icd_catalog

STORE = get_icd_catalog().backend == "store"
store = pytest.mark.skipif(not STORE, reason="needs the ICD-10-CM FY2027 store")


@pytest.fixture(scope="module")
def orch():
    return ClinicalPipelineOrchestrator()


@pytest.fixture(scope="module")
def cat():
    return get_icd_catalog().current


def run(orch, text):
    return orch.process_document(text, document_id="t", date_of_service="2026-11-01")


def _c(code, title, conf=0.9, mt="fts_title", billable=None):
    return CodeCandidate(code=code, title=title, confidence=conf, status=CodingStatus.NEEDS_REVIEW, match_type=mt,
                         billable=billable, confidence_features={"lexical_score": conf})


def _span(text, part):
    s = text.index(part)
    return (s, s + len(part))


def _diag(text, doc, *cands):
    s, e = _span(doc, text)
    return CodedDiagnosis(documented_text=text, codes=list(cands), evidence=[EvidenceSpan(start=s, end=e, text=text)])


def _billable(cat, code):
    r = cat._conn().execute("SELECT billable FROM codes WHERE code = ?", (code,)).fetchone()
    return bool(r and r[0])


def _resolve(cat, code, doc, dx):
    return plausibility.resolve_nonbillable(code, doc, _span(doc, dx), [], cat)


def _selected(res, text):
    got = [d for d in res.diagnoses if d.documented_text == text]
    assert got, [(d.documented_text, [c.code for c in d.codes]) for d in res.diagnoses]
    return got[0]


# ================================================================ resolver: rules 1 and 2
@store
@pytest.mark.parametrize("code,dx,expected,rule", [
    ("G56.0", "Carpal tunnel snydrome", "G56.00", "rule 1"),
    ("G56.0", "Left carpal tunnel syndrome", "G56.02", "rule 1"),
    ("H66.9", "Acute oittis media", "H66.90", "rule 1"),
    ("M67.A", "Plantar fasciitis", "M67.A09", "rule 1"),             # only child M67.A0, then side
    ("M67.A", "Right plantar fasciitis", "M67.A01", "rule 1"),
    ("O14", "Pre-eclampsia", "O14.90", "rule 2"),                    # O14 -> O14.9 -> O14.90
    ("C81", "Hodgkin lypmhoma", "C81.90", "rule 2"),                 # C81 -> C81.9 -> C81.90
    ("C83.0", "Small cell B-cell lymphoma", "C83.00", "rule 2"),
    ("O99.01", "Anemia complicating pregnancy", "O99.019", "rule 2"),
])
def test_resolves_to_a_billable_descendant(cat, code, dx, expected, rule):
    r = _resolve(cat, code, f"Diagnosis:\n{dx}", dx)
    assert (r.code, r.rule) == (expected, rule), r
    assert r.path[0] == code and r.path[-1] == expected
    assert _billable(cat, r.code)


@store
def test_path_records_each_level(cat):
    r = _resolve(cat, "O14", "Diagnosis:\nPre-eclampsia", "Pre-eclampsia")
    assert r.path == ["O14", "O14.9", "O14.90"]


# ================================================================ resolver: rule 3
@store
@pytest.mark.parametrize("code,dx,must_list", [
    ("T67.5", "Heat exhaustion", ["T67.5XXA", "T67.5XXD", "T67.5XXS"]),          # 7th character: no unspecified
    ("N40", "Benign prostatic hyperplasia", ["N40.0", "N40.1", "N40.2", "N40.3"]),
    ("E11", "GDM", ["E11.8", "E11.9"]),                     # two unspecified forms (E11.8 words, E11.9 position)
    ("C90.0", "Multiple myeloma", ["C90.00", "C90.01", "C90.02"]),
    ("G44.2", "Tension-type headache", ["G44.201", "G44.209"]),   # G44.20: intractable or not
    ("T70.0", "Acute otiits media", ["T70.0XXA"]),
])
def test_rule_3_keeps_the_category_and_lists_billable_descendants(cat, code, dx, must_list):
    r = _resolve(cat, code, f"Diagnosis:\n{dx}", dx)
    assert r.code is None and r.rule == "rule 3", r
    assert set(must_list) <= set(r.billable_kids)
    assert all(_billable(cat, k) for k in r.billable_kids)


# ================================================================ scope: never outside the diagnosis's own scope
@store
@pytest.mark.parametrize("doc,dx,expected", [
    ("Diagnosis:\nAnemia complicating pregnancy, third trimester", "Anemia complicating pregnancy, third trimester", None),
    ("Diagnosis:\nSmall cell B-cell lymphoma of spleen", "Small cell B-cell lymphoma of spleen", None),
    ("Examination:\nSpleen palpable\nDiagnosis:\nSmall cell B-cell lymphoma", "Small cell B-cell lymphoma", "C83.00"),
    ("Diagnosis:\nSmall cell B-cell lymphoma, not in remission", "Small cell B-cell lymphoma, not in remission", None),
    ("Diagnosis:\nPre-eclampsia, no severe features", "Pre-eclampsia, no severe features", None),
    ("History:\nThird trimester\nDiagnosis:\nAnemia complicating pregnancy", "Anemia complicating pregnancy", "O99.019"),
])
def test_specificity_counts_only_in_the_diagnosis_scope(cat, doc, dx, expected):
    code = "C83.0" if "lymphoma" in dx else ("O14" if "eclampsia" in dx else "O99.01")
    r = _resolve(cat, code, doc, dx)
    assert r.code == expected, r
    if expected is None:
        assert r.rule == "rule 3"


# ================================================================ final pass on a diagnosis
@store
def test_resolved_child_is_injected_with_inherited_confidence_and_never_confirmed(cat):
    doc = "Diagnosis:\nPre-eclampsia"
    d = _diag("Pre-eclampsia", doc, _c("O14", "Pre-eclampsia", 0.91), _c("O14.93", "Unspecified pre-eclampsia, third trimester", 0.8))
    plausibility.resolve_nonbillable_selected([d], doc, catalog=cat)
    top = d.codes[0]
    assert top.code == "O14.90" and top.match_type == "catalog_sibling" and top.billable is True and top.rank == 1
    assert top.confidence == 0.91 and top.confidence_features.get("lexical_score") == 0.91
    assert "ADVISORY_NONBILLABLE_RESOLVED: O14 -> O14.9 -> O14.90 (rule 2)" in d.rule_flags
    assert "ADVISORY_REPLACED_FROM_CATALOG: O14 -> O14.90" in d.rule_flags
    assert [c.code for c in d.codes[1:]] == ["O14.93"]          # the category itself is gone
    top.status = d.status = CodingStatus.CONFIRMED
    plausibility.finalize_statuses([d])
    assert d.status != CodingStatus.CONFIRMED and top.status != CodingStatus.CONFIRMED


@store
def test_a_retrieved_child_is_reused_not_injected(cat):
    doc = "Diagnosis:\nCarpal tunnel snydrome"
    sib = _c("G56.00", "Carpal tunnel syndrome, unspecified upper limb", 0.7)
    d = _diag("Carpal tunnel snydrome", doc, _c("G56.0", "Carpal tunnel syndrome", 0.9), sib)
    plausibility.resolve_nonbillable_selected([d], doc, catalog=cat)
    assert d.codes[0] is sib and len(d.codes) == 1
    assert not any(f.startswith("ADVISORY_REPLACED_FROM_CATALOG") for f in d.rule_flags)
    assert "ADVISORY_NONBILLABLE_RESOLVED: G56.0 -> G56.00 (rule 1)" in d.rule_flags


@store
def test_rule_3_diagnosis_is_flagged_for_review_with_a_which_one_query(cat):
    doc = "Diagnosis:\nHeat exhaustion"
    d = _diag("Heat exhaustion", doc, _c("T67.5", "Heat exhaustion, unspecified", 0.95))
    d.status = CodingStatus.CONFIRMED
    plausibility.resolve_nonbillable_selected([d], doc, catalog=cat)
    assert d.codes[0].code == "T67.5"
    assert "nonbillable_needs_specificity: T67.5 -> T67.5XXA, T67.5XXD, T67.5XXS" in d.rule_flags
    assert d.status == CodingStatus.NEEDS_REVIEW and d.codes[0].status == CodingStatus.NEEDS_REVIEW
    q = generate_query(d, cat)
    assert q["gap_type"] == "non_billable"
    assert any("initial encounter" in o for o in q["options"]) and any("sequela" in o for o in q["options"])
    assert "Other (please specify)" in q["options"]


@store
def test_which_one_query_lists_direct_children_before_the_diabetes_type_query(cat):
    doc = "Diagnosis:\nPre-eclampsia, no severe features"
    d = _diag("Pre-eclampsia, no severe features", doc, _c("O14", "Pre-eclampsia", 0.95))
    plausibility.resolve_nonbillable_selected([d], doc, catalog=cat)
    q = generate_query(d, cat)
    assert q["gap_type"] == "non_billable"
    assert {"Mild to moderate pre-eclampsia", "Severe pre-eclampsia", "HELLP syndrome",
            "Unspecified pre-eclampsia"} <= set(q["options"])
    d2 = _diag("GDM", "Diagnosis:\nGDM", _c("E11", "Type 2 diabetes mellitus", 0.9))
    plausibility.resolve_nonbillable_selected([d2], "Diagnosis:\nGDM", catalog=cat)
    assert generate_query(d2, cat)["gap_type"] == "non_billable"


@store
def test_billable_selected_and_drug_inferred_are_untouched(cat):
    doc = "Diagnosis:\nPresbycusis"
    d = _diag("Presbycusis", doc, _c("H91.10", "Presbycusis, unspecified ear"))
    inferred = CodedDiagnosis(documented_text="Pre-eclampsia", codes=[_c("O14", "Pre-eclampsia")],
                              status=CodingStatus.SUGGESTED_NOT_DOCUMENTED)
    plausibility.resolve_nonbillable_selected([d, inferred], doc, catalog=cat)
    assert d.codes[0].code == "H91.10" and not d.rule_flags
    assert inferred.codes[0].code == "O14" and not inferred.rule_flags


# ================================================================ survey of every non-billable FY2027 code
@store
def test_every_non_billable_fy2027_code_resolves_to_a_descendant_or_is_flagged(cat):
    conn = cat._conn()
    parent = dict(conn.execute("SELECT code, parent FROM codes"))
    billable = dict(conn.execute("SELECT code, billable FROM codes"))
    doc, rules = "Diagnosis:\nX", {}
    for (code,) in conn.execute("SELECT code FROM codes WHERE billable = 0"):
        r = plausibility.resolve_nonbillable(code, doc, (11, 12), [], cat)
        rules[r.rule] = rules.get(r.rule, 0) + 1
        if r.code is None:
            assert r.rule == "rule 3" and r.billable_kids, code
            assert all(billable[k] for k in r.billable_kids)
            continue
        assert billable[r.code], (code, r)
        node = r.code
        while node and node != code:
            node = parent.get(node)
        assert node == code, (code, r.code)                       # a descendant, never another category
    print("FY2027 non-billable codes by rule:", rules)
    assert rules.get("rule 1", 0) > 1000 and rules.get("rule 2", 0) > 1000 and rules.get("rule 3", 0) > 1000


# ================================================================ promoted replacements (fixes-7 path) still safe
@store
def test_non_billable_replacement_still_never_selected_when_rule_3(cat):
    doc = "Diagnosis:\nMonocular esotropia"
    d = _diag("Monocular esotropia", doc, _c("H50.011", "Monocular esotropia, right eye", 0.9),
              _c("H50.01", "Monocular esotropia", 0.88), _c("H50.0", "Esotropia", 0.85))
    plausibility.drop_overspecified_selected([d], doc, catalog=cat)
    assert d.codes == [] and d.status == CodingStatus.NEEDS_REVIEW


# ================================================================ end to end
@store
def test_pre_eclampsia_end_to_end(orch, cat):
    d = _selected(run(orch, "Age: 28 years\nSex: Female\nDiagnosis:\nPre-eclampsia\n"), "Pre-eclampsia")
    assert d.codes and d.codes[0].code == "O14.90"
    assert d.status != CodingStatus.CONFIRMED
    assert any(f.startswith("ADVISORY_NONBILLABLE_RESOLVED") for f in d.rule_flags)


@store
def test_resolved_code_meets_the_sex_edit(orch):
    # O14 (a category) is on no MCE list; O14.90 is female-only: the conflict is now seen (RB-17: no recoding)
    d = _selected(run(orch, "Age: 40 years\nSex: Male\nDiagnosis:\nPre-eclampsia\n"), "Pre-eclampsia")
    assert not d.codes and any(f.startswith(plausibility.SEX_CONFLICT) for f in d.rule_flags)


@store
def test_heat_exhaustion_end_to_end_is_flagged_with_a_query(orch):
    res = run(orch, "Age: 60 years\nSex: Male\nDiagnosis:\nHeat exhaustion\n")
    d = _selected(res, "Heat exhaustion")
    assert d.codes and d.codes[0].code == "T67.5"
    assert any(f.startswith("nonbillable_needs_specificity: T67.5") for f in d.rule_flags)
    assert d.status == CodingStatus.NEEDS_REVIEW
    assert any("initial encounter" in q for q in res.clinician_queries)


@store
@pytest.mark.parametrize("note", [
    "Age: 70 years\nSex: Male\nDiagnosis:\nBenign prostatic hyperplasia\nTension-type headache\nMultiple myeloma\n",
    "Age: 30 years\nSex: Female\nDiagnosis:\nAnemia complicating pregnancy\nGDM\nPre-eclampsia\n",
    "Age: 4 years\nGender: F\nAssessment:\nClinical impression - Acute otiits media. Acute tonsillitis.\n",
])
def test_no_unflagged_non_billable_final_code(orch, cat, note):
    for d in run(orch, note).diagnoses:
        if d.codes and d.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED and not _billable(cat, d.codes[0].code):
            assert any(f.startswith("nonbillable_needs_specificity") for f in d.rule_flags), (d.documented_text, d.codes[0].code)
            assert d.status == CodingStatus.NEEDS_REVIEW
