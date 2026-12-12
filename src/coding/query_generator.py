"""
Non-leading clinician query generator (C6, BR-012).

Generates a query ONLY when a documentation gap is detected for a documented, codable diagnosis:
  diabetes_type    - diabetes coded by default (E11) without a documented type
  ckd_stage        - CKD without a stage (N18.9)
  laterality       - the selected code has unspecified laterality and lateral alternatives exist
  non_billable     - the selected code is a category/header (more characters required); asked first,
                     options are its direct children (RB-41)
  unspecified_with_specific_alternatives - an 'unspecified' code with more specific siblings
Format follows the AHIMA/ACDIS 'Guidelines for Achieving a Compliant Query Practice' (2022
update): neutral wording, documented evidence quoted, multiple choice drawn from the code set,
always including 'Other (please specify)' and 'Clinically undetermined'; no codes, no
reimbursement impact, no leading toward a particular answer.
"""

import re
from typing import Any, Dict, List, Optional

from src.nlp.text_utils import has_any_term

COMPLIANCE = ("AHIMA/ACDIS Guidelines for Achieving a Compliant Query Practice (2022 update): "
              "multiple-choice, non-leading, includes 'Other' and 'Clinically undetermined'")
TAIL = ["Other (please specify)", "Clinically undetermined"]
DM_TYPE_TERMS = ["type 1", "type 2", "type i", "type ii", "t1dm", "t2dm", "dm1", "dm2", "iddm", "niddm",
                 "juvenile", "gestational", "secondary", "drug induced", "drug-induced", "steroid induced",
                 "due to underlying condition", "mody", "type 1 diabetes mellitus", "type 2 diabetes mellitus"]
_CODE = re.compile(r"\s*\([A-Z][0-9][0-9A-Z.\-]*\)")


def _clean(title: str) -> str:
    return _CODE.sub("", title).strip()


def _children(catalog, parent: str) -> List[Dict[str, Any]]:
    if not hasattr(catalog, "_conn"):
        return []
    return [{"code": r[0], "title": r[1], "laterality": r[2]} for r in catalog._conn().execute(
        "SELECT code, title, laterality FROM codes WHERE parent = ? AND billable = 1 ORDER BY code", (parent,))]


def _descendants(catalog, code: str) -> List[Dict[str, Any]]:
    """Billable codes under a header that has no billable children (T67.5 -> T67.5XXA ...)."""
    if not hasattr(catalog, "_conn"):
        return []
    return [{"code": r[0], "title": r[1]} for r in catalog._conn().execute(
        "SELECT code, title FROM codes WHERE code LIKE ? AND code != ? AND billable = 1 ORDER BY code LIMIT 8",
        (code + "%", code))]


def _all_children(catalog, parent: str) -> List[Dict[str, Any]]:
    """Every direct child, billable or not: the next axis of a category (O14 -> mild to moderate / severe /
    HELLP / unspecified; T67.5 -> initial / subsequent encounter / sequela)."""
    if not hasattr(catalog, "_conn"):
        return []
    return [{"code": r[0], "title": r[1]} for r in catalog._conn().execute(
        "SELECT code, title FROM codes WHERE parent = ? ORDER BY code", (parent,))]


def _make(diag, gap: str, axis: str, options: List[str], limit: int = 8) -> Dict[str, Any]:
    evidence = diag.evidence[0].text if diag.evidence else diag.documented_text
    opts = list(dict.fromkeys(_clean(o) for o in options if o))[:limit] + TAIL
    question = (f"The documentation states \"{evidence}\". Based on your clinical judgment, can the {axis} "
                f"be further specified? Please select one: " + "; ".join(opts) + ".")
    return {"diagnosis_id": diag.id, "gap_type": gap, "axis": axis, "question": question,
            "options": opts, "evidence": evidence, "compliance": COMPLIANCE}


def generate_query(diag, catalog) -> Optional[Dict[str, Any]]:
    if not diag.codes:
        return None
    top = diag.codes[0]
    code = top.code.upper()
    text = diag.concept_text or diag.documented_text
    entry = catalog.get_code(code) or {}

    if entry and entry.get("billable") is False:
        # Always a query, and asked first (RB-4, RB-41): which of the code's direct children applies. Without a
        # catalog that can list them, the billable codes below it, else the neutral tail alone.
        kids = ([c["title"] for c in _all_children(catalog, code)] or [c["title"] for c in _children(catalog, code)]
                or [c["title"] for c in _descendants(catalog, code)])
        return _make(diag, "non_billable", "specific type", kids, limit=12)
    if code.startswith("E11") and not has_any_term(text, DM_TYPE_TERMS):
        return _make(diag, "diabetes_type", "type of diabetes mellitus",
                     ["Type 1 diabetes mellitus", "Type 2 diabetes mellitus",
                      "Diabetes due to an underlying condition", "Drug or chemical induced diabetes"])
    if code == "N18.9":
        stages = [c["title"] for c in _children(catalog, "N18") + _children(catalog, "N18.3")]
        return _make(diag, "ckd_stage", "stage of chronic kidney disease",
                     sorted(set(stages)) or ["Stage 1", "Stage 2", "Stage 3", "Stage 4", "Stage 5", "End stage renal disease"])
    parent = entry.get("parent")
    if entry.get("laterality") == "unspecified" and parent:
        lateral = [c["title"] for c in _children(catalog, parent) if c["laterality"] in ("right", "left", "bilateral")]
        if lateral:
            return _make(diag, "laterality", "laterality (right, left or bilateral)", lateral)
    if "unspecified" in (entry.get("title") or "").lower() and parent:
        # Billable siblings are the more specific alternatives (e.g. J18.9 -> bronchopneumonia,
        # lobar pneumonia, ...), even when they themselves leave another axis unspecified.
        specific = [c["title"] for c in _children(catalog, parent) if c["code"] != code]
        if specific:
            return _make(diag, "unspecified_with_specific_alternatives", "specific type", specific)
    return None
