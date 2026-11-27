"""
Code sequencing / principal (first-listed) selection (C3, BRU-3).

Order of codable, documented diagnoses:
  1. diagnoses that received a combination code
  2. other definitive diagnoses (documented order), etiology before manifestation
  3. manifestation codes - a code with an official 'Code first' note, or whose title says
     'in diseases classified elsewhere' (ICD-10-CM OCG I.A.13) - never principal
  4. symptoms/signs (chapter 18 R-codes) when a definitive diagnosis exists (OCG I.B.5 / IV.D)
Uncoded, non-codable and drug-inferred (suggested_not_documented) entries come last and are
never principal. Outpatient first-listed selection still requires coder confirmation.
"""

from typing import List

from src.schemas.canonical import CodedDiagnosis, CodingStatus


def is_manifestation(catalog, code: str, other_codes=()) -> bool:
    """
    True for manifestation codes ('in diseases classified elsewhere'), and for codes whose
    'Code first' note references a code that is actually present (that code must go first).
    Conditional notes ('code first, if applicable, ...') with no referenced code present do not
    make a code a manifestation.
    """
    entry = catalog.get_code(code) or {}
    if "in diseases classified elsewhere" in (entry.get("title") or "").lower():
        return True
    if not hasattr(catalog, "notes"):
        return False
    from src.terminology.icd_store import ref_matches
    for n in catalog.notes(code, "code_first"):
        if any(ref_matches(o, ref) for o in other_codes if o != code for ref in n["refs"]):
            return True
    return False


def sequence(diagnoses: List[CodedDiagnosis], catalog) -> List[CodedDiagnosis]:
    from src.coding.retriever import is_codable
    present = [d.codes[0].code for d in diagnoses if d.codes and is_codable(d)
               and d.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED]
    present += [c.code for d in diagnoses for c in d.additional_codes]

    def bucket(d: CodedDiagnosis) -> int:
        if not d.codes or not is_codable(d) or d.status == CodingStatus.SUGGESTED_NOT_DOCUMENTED:
            return 9
        if any(f.startswith("combination_code:") for f in d.rule_flags):
            return 1
        if d.entity_type == "symptom":
            return 4
        if is_manifestation(catalog, d.codes[0].code, present):
            return 3
        return 2

    order = sorted(range(len(diagnoses)), key=lambda i: (bucket(diagnoses[i]), i))
    has_definitive = any(bucket(d) in (1, 2) for d in diagnoses)
    for d in diagnoses:
        d.is_primary = False
        d.sequence = None
    seq = 0
    for i in order:
        d = diagnoses[i]
        b = bucket(d)
        if b == 9:
            continue
        seq += 1
        d.sequence = seq
        if b == 4 and has_definitive and "ADVISORY_symptom_possibly_integral_to_definitive_diagnosis" not in d.rule_flags:
            d.rule_flags.append("ADVISORY_symptom_possibly_integral_to_definitive_diagnosis")
    principal = next((diagnoses[i] for i in order if bucket(diagnoses[i]) in (1, 2)), None)
    if principal is None:
        principal = next((diagnoses[i] for i in order if bucket(diagnoses[i]) == 4), None)
    if principal is not None:
        principal.is_primary = True
    return diagnoses
