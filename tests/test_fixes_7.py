"""fixes-7 (ADR 0006).

1. Sibling replacement from the catalog: when the laterality or symptom rule (RB-25) drops the selected code,
   its place goes to the billable unspecified sibling looked up in the FY2027 catalog (unspecified side;
   without the symptom), even when retrieval never returned it. The injected code inherits the dropped code's
   confidence (user decision 2026-12-12). No such sibling: the next retrieved candidate. A non-billable
   replacement is never selected; one whose billable children differ only by side resolves to the
   documented-side child, else the unspecified-side child (H66.9 -> H66.90, user decision 2026-12-12).
2. RB-32: otitis media type qualifiers (serous, suppurative, nonsuppurative, allergic, mucoid, sanguinous)
   must be documented, assertion-aware, line-scoped, H65-H67 only (user decision 2026-12-12).
   FY2027 index: Otitis, media, acute, subacute -> H66.90; ... serous / secretory -> nonsuppurative, acute,
   serous (H65.0-); ... suppurative / purulent / exudative -> suppurative, acute (H66.00-). Bracketed words
   in a title ("(mucoid) (sanguinous) (serous)") are nonessential modifiers and need no documentation.
3. Compound split: a fixed phrase ("hand, foot and mouth disease") is protected even when a long word is
   misspelt by one edit ("dsiease"), so no "Hand" / "foot" fragments.
"""
import json
from pathlib import Path

import pytest

from src.coding import plausibility
from src.config import settings
from src.nlp.compound import split_compound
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


def _c(code, title, conf=0.9, mt="fts_title"):
    return CodeCandidate(code=code, title=title, confidence=conf, status=CodingStatus.NEEDS_REVIEW, match_type=mt,
                         confidence_features={"lexical_score": conf})


def _span(text, part):
    s = text.index(part)
    return (s, s + len(part))


def _diag(text, doc, *cands):
    s, e = _span(doc, text)
    return CodedDiagnosis(documented_text=text, codes=list(cands), evidence=[EvidenceSpan(start=s, end=e, text=text)])


def _billable(cat, code):
    r = cat._conn().execute("SELECT billable FROM codes WHERE code = ?", (code,)).fetchone()
    return bool(r and r[0])


def _selected(res, text):
    got = [d for d in res.diagnoses if d.documented_text == text]
    assert got, [(d.documented_text, [c.code for c in d.codes]) for d in res.diagnoses]
    return got[0]


# ================================================================ 1. catalog sibling (unit)
@store
@pytest.mark.parametrize("code,why,doc,dx,expected", [
    ("H91.12", "laterality", "Diagnosis:\nPresbycusis", "Presbycusis", "H91.10"),
    ("G56.02", "laterality", "Diagnosis:\nCarpal tunnel syndrome", "Carpal tunnel syndrome", "G56.00"),
    ("H65.02", "laterality", "Diagnosis:\nAcute serous otitis media", "Acute serous otitis media", "H65.00"),
    ("H91.12", "laterality", "Diagnosis:\nRight ear presbycusis", "Right ear presbycusis", "H91.11"),   # documented side
    ("I83.812", "pain", "Diagnosis:\nVaricose veins of legs", "Varicose veins of legs", "I83.90"),
    ("I83.812", "laterality", "Diagnosis:\nPainful varicose veins of legs", "Painful varicose veins of legs", "I83.819"),
    ("I87.012", "ulcer", "Diagnosis:\nPostthrombotic syndrome", "Postthrombotic syndrome", "I87.009"),
    ("G54.6", "pain", "Diagnosis:\nPhantom limb syndrome", "Phantom limb syndrome", "G54.7"),
    ("H50.011", "laterality", "Diagnosis:\nMonocular esotropia", "Monocular esotropia", None),          # no sibling
])
def test_catalog_replacement(cat, code, why, doc, dx, expected):
    assert plausibility.catalog_replacement(code, why, doc, _span(doc, dx), [], cat) == expected


@store
def test_symptom_replacement_needs_every_title_symptom_undocumented(cat):
    # "with ulcer and inflammation": inflammation documented -> no symptom-free code (partial case)
    doc = "Diagnosis:\nInflamed postthrombotic syndrome"
    dx = "Inflamed postthrombotic syndrome"
    assert plausibility.catalog_replacement("I87.032", "ulcer", doc, _span(doc, dx), [], cat) is None


@store
def test_symptom_free_map_exists_in_fy2027(cat):
    data = json.loads((Path(settings.DATA_DIR) / "coding" / "alternative_qualifiers.json").read_text(encoding="utf-8"))
    m = data["symptom_free"]["map"]
    assert m, "symptom_free map is empty"
    for src, dst in m.items():
        for code in (src, dst):
            assert cat._conn().execute("SELECT 1 FROM codes WHERE code = ?", (code,)).fetchone(), code


@store
def test_every_symptom_qualified_fy2027_code_has_a_symptom_free_replacement(cat):
    """Survey: each billable FY2027 code a symptom qualifier can drop (53 today) reaches a map key and resolves
    to a billable code without the symptom."""
    doc, n = "Diagnosis:\nX", 0
    for code, title in cat._conn().execute("SELECT code, title FROM codes WHERE billable = 1"):
        why = plausibility.unsupported_qualifier(title, doc, selected=True, line_scope=[(0, len(doc))], code=code)
        if why in plausibility.SYMPTOM_QUALIFIERS:
            n += 1
            rep = plausibility.catalog_replacement(code, why, doc, (11, 12), [], cat)
            assert rep and _billable(cat, rep), (code, rep)
    assert n >= 50


@store
def test_injected_sibling_inherits_the_dropped_code_and_is_flagged(cat):
    doc = "Diagnosis:\nPresbycusis"
    d = _diag("Presbycusis", doc, _c("H91.12", "Presbycusis, left ear", 0.93),
              _c("H91.13", "Presbycusis, bilateral", 0.89), _c("H91.11", "Presbycusis, right ear", 0.89))
    plausibility.drop_overspecified_selected([d], doc, catalog=cat)
    top = d.codes[0]
    assert top.code == "H91.10" and top.match_type == "catalog_sibling"
    assert top.confidence == 0.93 and top.confidence_features.get("lexical_score") == 0.93
    assert top.billable is True and top.rank == 1
    assert "ADVISORY_REPLACED_FROM_CATALOG: H91.12 -> H91.10" in d.rule_flags
    assert [c.code for c in d.codes[1:]] == ["H91.13", "H91.11"]


@store
def test_a_retrieved_sibling_is_reused_not_injected(cat):
    doc = "Diagnosis:\nPresbycusis"
    sib = _c("H91.10", "Presbycusis, unspecified ear", 0.87)
    d = _diag("Presbycusis", doc, _c("H91.12", "Presbycusis, left ear", 0.93), sib)
    plausibility.drop_overspecified_selected([d], doc, catalog=cat)
    assert d.codes[0] is sib and not any(f.startswith("ADVISORY_REPLACED_FROM_CATALOG") for f in d.rule_flags)


# ================================================================ 1b. non-billable replacements
@store
def test_side_only_non_billable_replacement_resolves_to_its_unspecified_child(cat):
    doc = "Diagnosis:\nOtitis media"
    d = _diag("Otitis media", doc, _c("H65.92", "Unspecified nonsuppurative otitis media, left ear", 0.9),
              _c("H66.9", "Otitis media, unspecified", 0.85))
    # H65.92 adds "nonsuppurative" (undocumented, not a side drop) -> next candidate H66.9 (non-billable,
    # children H66.90-.93 differ only by side) -> H66.90
    plausibility.drop_overspecified_selected([d], doc, catalog=cat)
    assert d.codes[0].code == "H66.90" and _billable(cat, d.codes[0].code)


@store
def test_non_billable_is_never_a_replacement(cat):
    doc = "Diagnosis:\nMonocular esotropia"
    d = _diag("Monocular esotropia", doc, _c("H50.011", "Monocular esotropia, right eye", 0.9),
              _c("H50.01", "Monocular esotropia", 0.88), _c("H50.0", "Esotropia", 0.85))
    plausibility.drop_overspecified_selected([d], doc, catalog=cat)
    assert d.codes == [] and d.status == CodingStatus.NEEDS_REVIEW


# ================================================================ 1c. end to end
@store
@pytest.mark.parametrize("dx,expected", [
    ("Presbycusis", "H91.10"),
    ("Carpal tunnel syndrome", "G56.00"),
    ("Acute otitis media", "H66.90"),
    ("Phantom limb syndrome", "G54.7"),
])
def test_end_to_end_codes(orch, dx, expected):
    d = _selected(run(orch, f"Age: 50 years\nSex: Male\nDiagnosis:\n{dx}\n"), dx)
    assert d.codes and d.codes[0].code == expected


@store
def test_misspelt_otitis_media_dev_note_ends_on_h66_90(orch):
    note = ("Age: 4 years\nGender: F\nWeight: 15 kg\nAllergies No known drug allergies\n"
            "Clinical impression - Acute otiits media. Acute tonsillitis.\nPlan discussed with patient, who agrees.\n"
            "Tab Paracetamol 500 mg TDS x 5 days\nTab Cetirizine 5 mg OD x 5 days\n")
    d = _selected(run(orch, note), "Acute otiits media")
    assert d.codes and d.codes[0].code == "H66.90"


@store
def test_monocular_esotropia_never_ends_on_a_non_billable_or_undocumented_side(orch, cat):
    d = _selected(run(orch, "Age: 50 years\nSex: Male\nDiagnosis:\nMonocular esotropia\n"), "Monocular esotropia")
    if d.codes:
        top = d.codes[0].code
        assert _billable(cat, top), top
        assert plausibility.lateral_axis_side(top, cat) is None, top
    else:
        assert d.status == CodingStatus.NEEDS_REVIEW


# ================================================================ 2. otitis qualifiers (RB-32)
@store
@pytest.mark.parametrize("line,expected_prefix", [
    ("Acute otitis media", "H66.90"),
    ("Acute serous otitis media", "H65.0"),
    ("Acute suppurative otitis media", "H66.0"),
])
def test_otitis_media_type_must_be_documented(orch, line, expected_prefix):
    d = _selected(run(orch, f"Age: 5 years\nSex: Male\nDiagnosis:\n{line}\n"), line)
    assert d.codes and d.codes[0].code.startswith(expected_prefix), [c.code for c in d.codes]


@pytest.mark.parametrize("code,title,line,why", [
    ("H65.00", "Acute serous otitis media, unspecified ear", "Acute otitis media", "serous"),
    ("H65.00", "Acute serous otitis media, unspecified ear", "Acute serous otitis media", None),
    ("H65.00", "Acute serous otitis media, unspecified ear", "Acute secretory otitis media", None),
    ("H65.00", "Acute serous otitis media, unspecified ear", "Acute otitis media, no serous effusion", "serous"),
    ("H65.00", "Acute serous otitis media, unspecified ear", "Acute otitis media ?serous", "serous"),
    ("H66.009", "Acute suppurative otitis media without spontaneous rupture of ear drum, unspecified ear",
     "Acute otitis media", "suppurative"),
    ("H66.009", "Acute suppurative otitis media without spontaneous rupture of ear drum, unspecified ear",
     "Acute purulent otitis media", None),
    ("H65.90", "Unspecified nonsuppurative otitis media, unspecified ear", "Otitis media", "nonsuppurative"),
    ("H65.90", "Unspecified nonsuppurative otitis media, unspecified ear", "Otitis media with effusion", None),
    ("H65.119", "Acute and subacute allergic otitis media (mucoid) (sanguinous) (serous), unspecified ear",
     "Allergic otitis media", None),                                    # bracketed words are nonessential
    ("H65.119", "Acute and subacute allergic otitis media (mucoid) (sanguinous) (serous), unspecified ear",
     "Acute otitis media", "allergic"),
    ("H65.30", "Chronic mucoid otitis media, unspecified ear", "Chronic otitis media", "mucoid"),
    ("H65.30", "Chronic mucoid otitis media, unspecified ear", "Chronic mucoid otitis media", None),
    # scope: H65-H67 only (a serous retinal detachment is not an otitis qualifier)
    ("H33.20", "Serous retinal detachment, unspecified eye", "Retinal detachment", None),
])
def test_otitis_qualifier_evidence(code, title, line, why):
    doc = f"Diagnosis:\n{line}"
    scope = [_span(doc, line)]
    assert plausibility.unsupported_qualifier(title, doc, selected=True, line_scope=scope, code=code) == why


def test_otitis_qualifier_evidence_is_line_scoped():
    doc = "Examination:\nSerous discharge from the wound\nDiagnosis:\nAcute otitis media"
    scope = [_span(doc, "Acute otitis media")]
    assert plausibility.unsupported_qualifier("Acute serous otitis media, unspecified ear", doc, selected=True,
                                              line_scope=scope, code="H65.00") == "serous"


# ================================================================ 3. compound split
@pytest.mark.parametrize("line", [
    "Hand, foot and mouth dsiease",
    "Hand, foot and mouth disaese",
    "Hand foot and mouth diseas",
    "Hand, foot and mouth disease",
    "pins and neeedles",
])
def test_misspelt_fixed_phrase_is_not_split(line):
    assert [p.text for p in split_compound(line)] == [line]


@pytest.mark.parametrize("line,expected", [
    ("HTN, DM and asthma", ["HTN", "DM", "asthma"]),
    ("Hand, foot and mouth dsiease, asthma", ["Hand, foot and mouth dsiease", "asthma"]),
    ("Hand pain and foot pain", ["Hand pain", "foot pain"]),            # short words never fuzzy
    ("pins or needles", ["pins", "needles"]),                           # "or" is not "and"
])
def test_other_lists_still_split(line, expected):
    assert [p.text for p in split_compound(line)] == expected


@store
def test_misspelt_hand_foot_and_mouth_disease_gives_no_body_part_fragments(orch):
    note = ("Age 3\nGender: M\nWeight: 15 kg\nAssessment:\n"
            "Clinical impression - Hand, foot and mouth dsiease. ? Acute tonsillitis. Bronchiolitis.\n")
    res = run(orch, note)
    texts = [d.documented_text for d in res.diagnoses]
    assert "foot" not in texts and "Hand" not in texts, texts
    codes = [d.codes[0].code for d in res.diagnoses if d.codes]
    assert not any(c.startswith(("M79.67", "M79.64", "M25.17", "M25.47", "M25.14")) for c in codes), codes
