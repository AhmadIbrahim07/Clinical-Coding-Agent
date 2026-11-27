"""
Combination-code engine (C3) driven by data/coding/combination_rules.json and the official
tabular notes - replaces the hard-coded if-statements of the original reranker.

Components: the top code of each documented, codable diagnosis, plus the codes of 'with'
sub-phrases of a single line ("Type 2 diabetes mellitus with CKD stage 3" -> E11.x + N18.30).
Selection: among a rule's candidate codes (that exist in the edition in force), the engine
picks the one whose 'Use additional code' note accepts the component named in
select_by_use_additional_of (e.g. I12.9 accepts N18.1-N18.4/N18.9, I12.0 accepts N18.5/N18.6).
Components that came from a sub-phrase of the same line are attached as additional codes;
components documented on their own line keep their own code.
"""

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from src.config import settings
from src.schemas.canonical import CodeCandidate, CodedDiagnosis, CodingStatus

_WITH = re.compile(r"\s+(?:with|w/|associated\s+with|complicated\s+by)\s+", re.IGNORECASE)
SUBPART_MIN_SCORE = 0.85


class CombinationEngine:
    def __init__(self, rules_path: Optional[Path] = None):
        path = Path(rules_path or settings.DATA_DIR / "coding" / "combination_rules.json")
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"rules": []}
        self.meta = data.get("_meta", {})
        self.rules: List[Dict[str, Any]] = sorted(data.get("rules", []), key=lambda r: r.get("priority", 9))

    @staticmethod
    def valid_candidates(rule: Dict[str, Any], catalog) -> List[str]:
        return [c for c in rule.get("candidates", []) if catalog.has_code(c)]

    @staticmethod
    def _accepts(catalog, candidate: str, component: str) -> Optional[bool]:
        """Does candidate's 'Use additional code' note accept component? None if the catalog has no notes."""
        if not hasattr(catalog, "notes"):
            return None
        from src.terminology.icd_store import ref_matches
        notes = catalog.notes(candidate, "use_additional")
        return any(ref_matches(component, ref) for n in notes for ref in n["refs"])

    def _components(self, diagnoses: List[CodedDiagnosis], search: Callable[[str], List[Dict[str, Any]]]):
        comps: List[Tuple[CodedDiagnosis, str, bool]] = []  # (diagnosis, code, from_subphrase)
        for d in diagnoses:
            comps.append((d, d.codes[0].code, False))
            parts = _WITH.split(d.concept_text or d.documented_text)
            if len(parts) > 1:
                for part in parts:
                    hits = search(part)
                    if hits and hits[0]["score"] >= SUBPART_MIN_SCORE:
                        comps.append((d, hits[0]["code"], True))
        return comps

    def apply(self, diagnoses: List[CodedDiagnosis], catalog, search: Callable[[str], List[Dict[str, Any]]]):
        from src.coding.retriever import is_codable
        active = [d for d in diagnoses if d.codes and is_codable(d)
                  and d.status != CodingStatus.SUGGESTED_NOT_DOCUMENTED]
        comps = self._components(active, search)
        consumed = set()
        for rule in self.rules:
            matched: Dict[str, Tuple[CodedDiagnosis, str, bool]] = {}
            for req in rule["requires"]:
                hit = next((c for c in comps
                            if any(c[1].upper().startswith(p) for p in req["prefixes"])
                            and c not in matched.values()), None)
                if hit is None:
                    break
                matched[req["role"]] = hit
            if len(matched) != len(rule["requires"]):
                continue
            target, target_code, _ = matched[rule["assign_to"]]
            if target.id in consumed:
                continue
            cands = self.valid_candidates(rule, catalog)
            if not cands:
                continue
            chosen, note = cands[0], None
            role = rule.get("select_by_use_additional_of")
            if role:
                comp_code = matched[role][1]
                accepting = [c for c in cands if self._accepts(catalog, c, comp_code)]
                if accepting:
                    chosen = accepting[0]
                elif self._accepts(catalog, cands[0], comp_code) is not None:
                    note = f"{comp_code} is outside the 'use additional code' range of {chosen}: verify specificity"
            entry = catalog.get_code(chosen) or {}
            existing = next((c for c in target.codes if c.code == chosen), None)
            if existing:
                target.codes.remove(existing)
            cand = existing or CodeCandidate(code=chosen, title=entry.get("title", chosen), confidence=0.94)
            cand.code_system = getattr(catalog, "code_system", "ICD-10-CM")
            cand.code_system_version = getattr(catalog, "edition", None)
            cand.billable = entry.get("billable")
            cand.confidence = max(cand.confidence, 0.94)
            cand.evidence_spans = target.evidence
            cand.rationale = (f"ICD-10-CM Combination Code ({rule['id']}; {rule['guideline']}): "
                              f"documented {', '.join(f'{r}={matched[r][1]}' for r in matched)}.")
            cand.status = CodingStatus.NEEDS_REVIEW
            target.codes.insert(0, cand)
            for i, c in enumerate(target.codes, 1):
                c.rank = i
            target.rule_flags.append(f"combination_code:{rule['id']}")
            if note:
                target.rule_flags.append(f"combination_specificity:{note}")
            for role_name in rule.get("additional_from", []):
                d, code, from_sub = matched[role_name]
                if from_sub and d is target and code not in [c.code for c in target.additional_codes]:
                    e = catalog.get_code(code) or {}
                    target.additional_codes.append(CodeCandidate(
                        code=code, title=e.get("title", code), confidence=0.9,
                        code_system=getattr(catalog, "code_system", "ICD-10-CM"),
                        code_system_version=getattr(catalog, "edition", None), billable=e.get("billable"),
                        evidence_spans=target.evidence, status=CodingStatus.NEEDS_REVIEW,
                        rationale=f"Additional code required with {chosen} ('Use additional code', {rule['id']})."))
            consumed.add(target.id)
        return diagnoses
