"""
Which Official Coding Guidelines section each deterministic rule relies on, and the guideline
evidence shown to reviewers (docs/adr/0005-guideline-rag.md). Display only: nothing here changes a
code, a confidence, a status or a flag.

Every mapping names the rule (key), what triggers it on a coded diagnosis, the OCG section id and
the words its heading must contain. mapping_report() checks each one against the parsed guideline
store and prints the heading actually found; a mapping whose heading does not match (MISMATCH) or
whose section is absent (NOT_FOUND) is never displayed - skipped, not guessed
(reports/ocg_citation_map.md, user review before reviewers see evidence).
"""
import json
import re
from typing import Callable, Dict, List, Optional, Tuple

from src.config import settings
from src.schemas.canonical import AssertionType, CodedDiagnosis, GuidelineEvidence

EVIDENCE_TEXT_CHARS = 2000
_STOP = {"and", "the", "of", "in", "a", "an", "for", "to", "or", "on", "icd", "cm", "ocg"}


def _flag(*prefixes) -> Callable:
    return lambda d, _all: next((f.split(":")[0] for f in d.rule_flags if f.startswith(prefixes)), None)


def _diabetes_default(d, _all):
    return "query:diabetes_type" if (d.query or {}).get("gap_type") == "diabetes_type" else None


def _uncertain(d, _all):
    return "assertion:possible (not coded)" if d.assertion == AssertionType.POSSIBLE and not d.codes else None


def _symptom_not_principal(d, all_dx):
    if d.entity_type == "symptom" and d.codes and not d.is_primary and any(x.is_primary for x in all_dx):
        return "sequencing:symptom_not_principal"
    return None


# key -> trigger, OCG section id, words the section heading must contain (intended rule)
MAPPINGS: List[Dict] = [
    {"key": "EXCLUDES1", "trigger": _flag("EXCLUDES1"), "section_id": "I.A.12.a", "expect": ["excludes1"]},
    {"key": "CODE_FIRST", "trigger": _flag("CODE_FIRST", "QUERY_CODE_FIRST"), "section_id": "I.A.13",
     "expect": ["etiology", "manifestation", "code first"]},
    {"key": "USE_ADDITIONAL_CODE", "trigger": _flag("USE_ADDITIONAL", "ADVISORY_USE_ADDITIONAL", "QUERY_USE_ADDITIONAL"),
     "section_id": "I.A.13", "expect": ["etiology", "manifestation", "use additional code"]},
    {"key": "symptom_integral", "trigger": _flag("ADVISORY_symptom_possibly_integral"), "section_id": "I.B.5",
     "expect": ["integral", "disease process"]},
    {"key": "symptom_not_principal", "trigger": _symptom_not_principal, "section_id": "IV.D",
     "expect": ["symptoms", "signs"]},
    {"key": "diabetes_type_default", "trigger": _diabetes_default, "section_id": "I.C.4.a.2",
     "expect": ["type", "diabetes", "not documented"]},
    {"key": "age_sex_edit", "trigger": _flag("sex_diagnosis_conflict", "age_diagnosis_conflict"), "section_id": "I.C.16.a.4",
     "expect": ["age", "sex"]},
    {"key": "uncertain_diagnosis", "trigger": _uncertain, "section_id": "IV.H", "expect": ["uncertain"]},
]

_ID = re.compile(r"\b((?:I|II|III|IV)\.[A-Z](?:\.\d+(?:\.[a-z](?:\.\d+)?)?)?)\b")


def combination_mappings() -> List[Dict]:
    """One mapping per OCG section cited in data/coding/combination_rules.json ('guideline')."""
    p = settings.DATA_DIR / "coding" / "combination_rules.json"
    try:
        rules = json.loads(p.read_text(encoding="utf-8")).get("rules", [])
    except Exception:
        return []
    out = []
    for rule in rules:
        for part in (rule.get("guideline") or "").split(";"):
            m = _ID.search(part)
            if not m:
                continue
            desc = re.sub(r"\(.*?\)", " ", part[m.end():])
            words = [w for w in re.findall(r"[a-z0-9]+", desc.lower()) if w not in _STOP]
            out.append({"key": f"combination:{rule['id']}:{m.group(1)}", "section_id": m.group(1),
                        "expect": [" ".join(words)] if words else [], "match": "half",
                        "trigger": (lambda rid: lambda d, _all: next(
                            (f for f in d.rule_flags if f == f"combination_code:{rid}"), None))(rule["id"]),
                        "rule_text": part.strip()})
    return out


def all_mappings() -> List[Dict]:
    return MAPPINGS + combination_mappings()


def heading_matches(heading: str, expect: List[str], match: str = "all") -> bool:
    """match="all": every word of every expected phrase is in the heading. match="half" (rule
    descriptions such as "Hypertensive chronic kidney disease"): at least half of the words."""
    hw = set(re.sub(r"[^a-z0-9 ]+", " ", (heading or "").lower()).split())
    for e in expect:
        words = e.lower().split()
        need = len(words) / 2 if match == "half" else len(words)
        if sum(w in hw for w in words) < need:
            return False
    return True


def mapping_report(retriever) -> List[Dict]:
    rows = []
    for m in all_mappings():
        sec = retriever.section(m["section_id"], exact=True) if retriever is not None else None
        if sec is None:
            status, heading = "NOT_FOUND", None
        else:
            heading = sec["heading"]
            status = "OK" if heading_matches(heading, m["expect"], m.get("match", "all")) else "MISMATCH"
        rows.append({"key": m["key"], "section_id": m["section_id"], "expect": m["expect"],
                     "heading": heading, "page": sec["page"] if sec else None, "status": status,
                     "rule_text": m.get("rule_text")})
    return rows


def verified(retriever) -> Dict[str, Dict]:
    """Mappings whose heading matches (status OK), by key."""
    ok = {r["key"] for r in mapping_report(retriever) if r["status"] == "OK"}
    return {m["key"]: m for m in all_mappings() if m["key"] in ok}


def triggered(d: CodedDiagnosis, all_dx: List[CodedDiagnosis], mappings: Dict[str, Dict]) -> List[Tuple[str, str]]:
    """[(mapping key, section id)] that apply to this diagnosis."""
    out = []
    for key, m in mappings.items():
        try:
            if m["trigger"](d, all_dx):
                out.append((key, m["section_id"]))
        except Exception:
            continue
    return out


def attach_evidence(diagnoses: List[CodedDiagnosis], retriever) -> None:
    """Fill d.guideline_evidence from verified mappings. Display only."""
    if retriever is None or not retriever.available():
        return
    maps = verified(retriever)
    for d in diagnoses:
        seen = set()
        ev = []
        for key, sid in triggered(d, diagnoses, maps):
            if sid in seen:
                continue
            sec = retriever.section(sid, exact=True)
            if not sec:
                continue
            seen.add(sid)
            text = sec["text"] if len(sec["text"]) <= EVIDENCE_TEXT_CHARS else sec["text"][:EVIDENCE_TEXT_CHARS] + " ..."
            ev.append(GuidelineEvidence(section_id=sid, heading=sec["heading"], page=sec["page"], text=text,
                                        cited_by=key.split(":")[0] if key.startswith("combination:") else key,
                                        edition=sec.get("edition")))
        d.guideline_evidence = ev
