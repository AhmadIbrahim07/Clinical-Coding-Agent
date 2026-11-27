"""
Unsupported-qualifier rule for ALTERNATIVE codes (user request 2026-11-26), general, data-driven
(data/coding/alternative_qualifiers.json):

An alternative whose title adds a specific qualifier (stoma, neonatal, postprocedural, congenital,
pregnancy, drug-induced, ...) that the note never mentions is dropped. The SELECTED code is never
touched by this rule. A qualifier the note does mention keeps the alternative.
"""
import json

import pytest

from src.coding import plausibility
from src.config import settings
from src.schemas.canonical import CodeCandidate, CodedDiagnosis, CodingStatus


def _c(code, title, conf=0.9):
    return CodeCandidate(code=code, title=title, confidence=conf, status=CodingStatus.NEEDS_REVIEW)


def _diag(text, *cands):
    return CodedDiagnosis(documented_text=text, codes=list(cands))


@pytest.mark.parametrize("qualifier_title,doc", [
    ("Infection of continent stoma of urinary tract", "Diagnosis: Urinary tract infection"),
    ("Respiratory distress syndrome of newborn", "Diagnosis: Respiratory distress"),
    ("Postprocedural hypothyroidism", "Diagnosis: Hypothyroidism"),
    ("Congenital hypothyroidism without goiter", "Diagnosis: Hypothyroidism"),
    ("Drug or chemical induced diabetes mellitus without complications", "Diagnosis: Diabetes mellitus"),
    ("Unspecified infection of urinary tract in pregnancy, unspecified trimester", "Diagnosis: Urinary tract infection"),
    ("Urinary tract infection following delivery, unspecified", "Diagnosis: Urinary tract infection"),
])
def test_alternative_with_unmentioned_qualifier_is_dropped(qualifier_title, doc):
    d = _diag(doc.split(": ", 1)[1], _c("SEL.0", "Plain selected title", 0.99), _c("ALT.1", qualifier_title),
              _c("ALT.2", "Plain other alternative"))
    plausibility.apply_qualifiers([d], doc)
    assert [c.code for c in d.codes] == ["SEL.0", "ALT.2"], qualifier_title
    assert [c.rank for c in d.codes] == [1, 2]
    assert any(f.startswith("ADVISORY_QUALIFIER_NOT_DOCUMENTED") and "ALT.1" in f for f in d.rule_flags)


@pytest.mark.parametrize("qualifier_title,doc", [
    ("Infection of continent stoma of urinary tract", "Diagnosis: UTI\nUrostomy stoma site red and tender"),
    ("Postprocedural hypothyroidism", "Diagnosis: Hypothyroidism after thyroidectomy (postoperative)"),
    ("Congenital hypothyroidism without goiter", "Diagnosis: Hypothyroidism, congenital"),
    ("Respiratory distress syndrome of newborn", "Neonate, born at 34 weeks\nDiagnosis: Respiratory distress"),
    ("Unspecified infection of urinary tract in pregnancy, unspecified trimester", "Pregnant, 20 weeks\nDiagnosis: UTI"),
])
def test_qualifier_mentioned_in_the_note_keeps_the_alternative(qualifier_title, doc):
    d = _diag("x", _c("SEL.0", "Plain selected title", 0.99), _c("ALT.1", qualifier_title))
    plausibility.apply_qualifiers([d], doc)
    assert [c.code for c in d.codes] == ["SEL.0", "ALT.1"], qualifier_title


def test_selected_code_is_never_dropped_by_the_qualifier_rule():
    d = _diag("Hypothyroidism", _c("E89.0", "Postprocedural hypothyroidism", 0.95),
              _c("E03.9", "Hypothyroidism, unspecified", 0.9))
    plausibility.apply_qualifiers([d], "Diagnosis: Hypothyroidism")
    assert [c.code for c in d.codes] == ["E89.0", "E03.9"]


def test_rules_file_is_data_with_a_source():
    data = json.loads((settings.DATA_DIR / "coding" / "alternative_qualifiers.json").read_text(encoding="utf-8"))
    assert data["_meta"]["description"] and len(data["qualifiers"]) >= 6
    for q in data["qualifiers"]:
        assert q["title_terms"] and q["note_terms"]


def _real():
    p = settings.BUILD_DIR / "manifest.json"
    return settings.TERMINOLOGY_BACKEND != "stub" and p.exists() and json.loads(p.read_text()).get("icd")


@pytest.mark.skipif(not _real(), reason="ICD-10-CM store not built")
@pytest.mark.parametrize("note,banned_words", [
    ("Age: 34 years\nSex: Male\nDiagnosis:\nUTI", ("stoma", "newborn", "neonatal", "pregnancy", "delivery")),
    ("Diagnosis:\nRespiratory distress", ("newborn", "neonatal")),                         # age unknown
    ("Age: 50 years\nSex: Female\nDiagnosis:\nHypothyroidism", ("postprocedural", "congenital")),
])
def test_pipeline_alternatives(note, banned_words):
    from src.pipeline.orchestrator import ClinicalPipelineOrchestrator
    r = ClinicalPipelineOrchestrator().process_document(note, date_of_service="2026-11-03")
    alts = [c.title.lower() for d in r.diagnoses for c in d.codes[1:]]
    assert not [t for t in alts if any(w in t for w in banned_words)], alts
