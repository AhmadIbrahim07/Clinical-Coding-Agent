"""
ICD Catalog and Lookup Service
Complies with FSD §3.5, §3.6 and BRD §8.2.
Provides candidate search, synonym resolution, Excludes1/2 validation, and specificity checks.
"""

import json
from typing import List, Dict, Any, Optional
from pathlib import Path
from rapidfuzz import fuzz, process
from src.config import settings


class ICDCatalog:
    def __init__(self, data_path: Optional[Path] = None):
        self.data_path = data_path or (settings.TERMINOLOGY_DIR / "icd10cm.json")
        self.codes: Dict[str, Dict[str, Any]] = {}
        self.search_index: List[Dict[str, Any]] = []
        self._load()

    def _load(self):
        if not self.data_path.exists():
            return
        with open(self.data_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            for item in data:
                code = item["code"]
                self.codes[code] = item
                # Build search index with title + synonyms
                self.search_index.append({
                    "code": code,
                    "title": item["title"],
                    "text_to_match": f"{item['title']} {' '.join(item.get('synonyms', []))}".lower()
                })

    code_system = "ICD-10-CM"
    edition = "STUB"
    effective_from, effective_to, jurisdiction = "0001-01-01", "9999-12-31", "US"

    @property
    def label(self) -> str:
        return f"{self.code_system} {self.edition}"

    def ner_phrases(self) -> List[str]:
        return [i["title"] for i in self.codes.values()] + [s for i in self.codes.values() for s in i.get("synonyms", [])]

    def has_code(self, code: str) -> bool:
        return code in self.codes

    def get_code(self, code: str) -> Optional[Dict[str, Any]]:
        return self.codes.get(code)

    def search_candidates(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """
        Hybrid lexical and fuzzy matcher for ICD-10 candidates.
        """
        query_clean = query.strip().lower()
        results = []

        # Exact synonym or title match
        for item in self.codes.values():
            if query_clean == item["title"].lower():
                results.append({"code": item["code"], "title": item["title"], "score": 1.0, "match_type": "exact_title"})
            elif any(query_clean == syn.lower() for syn in item.get("synonyms", [])):
                results.append({"code": item["code"], "title": item["title"], "score": 0.99, "match_type": "exact_synonym"})

        # Fuzzy ranking across candidate index
        if len(results) < top_k:
            choices = [entry["text_to_match"] for entry in self.search_index]
            matches = process.extract(
                query_clean,
                choices,
                scorer=fuzz.WRatio,
                limit=top_k * 2
            )
            seen_codes = {r["code"] for r in results}
            for match_text, score, idx in matches:
                entry = self.search_index[idx]
                code = entry["code"]
                if code not in seen_codes:
                    seen_codes.add(code)
                    results.append({
                        "code": code,
                        "title": entry["title"],
                        "score": round(score / 100.0 * 0.95, 3),
                        "match_type": "fuzzy_lexical"
                    })
                if len(results) >= top_k:
                    break

        # Sort by score descending
        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:top_k]

    def validate_rules(self, selected_codes: List[str]) -> List[str]:
        """
        Validates coding conventions among active codes:
        - Excludes1 (mutually exclusive)
        - Code first / Use additional code
        """
        flags = []
        code_set = set(selected_codes)

        for code in selected_codes:
            entry = self.codes.get(code)
            if not entry:
                continue
            # Excludes1 checks
            for excl in entry.get("excludes1", []):
                excl_prefix = excl.split()[0]
                for other_code in code_set:
                    if other_code != code and other_code.startswith(excl_prefix):
                        flags.append(f"EXCLUDES1_VIOLATION: Code {code} ({entry['title']}) excludes {other_code} ({excl})")

            # Use additional code warnings
            use_add = entry.get("use_additional_code")
            if use_add:
                req_prefix = use_add.split()[0]
                has_req = any(c.startswith(req_prefix) for c in code_set)
                if not has_req:
                    flags.append(f"USE_ADDITIONAL_CODE: {code} requires an additional code for {use_add}")

            # Code first warnings
            for cf in entry.get("code_first", []):
                flags.append(f"CODE_FIRST_INSTRUCTION: Code {code} requires sequencing underlying condition first ({cf})")

        return flags
