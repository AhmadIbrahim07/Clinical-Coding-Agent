"""
RxNorm and ATC Medication Catalog Service
Complies with FSD §3.5, §3.7 and BRD §8.3.
Provides brand-to-generic mapping, RxNorm CUI lookup, ATC coding, and indication dictionaries.
"""

import json
from typing import List, Dict, Any, Optional, Tuple
from pathlib import Path
from rapidfuzz import fuzz, process
from src.config import settings
from src.nlp.text_utils import has_term


class RxNormCatalog:
    def __init__(self, data_path: Optional[Path] = None):
        self.data_path = data_path or (settings.TERMINOLOGY_DIR / "rxnorm.json")
        self.drugs: Dict[str, Dict[str, Any]] = {}
        self.brand_to_generic: Dict[str, str] = {}
        self.search_index: List[Dict[str, Any]] = []
        self._load()

    def _load(self):
        if not self.data_path.exists():
            return
        with open(self.data_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            for item in data:
                generic = item["generic_name"]
                self.drugs[generic.lower()] = item

                # Map brand names to generic
                for brand in item.get("brands", []):
                    self.brand_to_generic[brand.lower()] = generic

                # Search index
                brands_text = " ".join(item.get("brands", []))
                self.search_index.append({
                    "generic_name": generic,
                    "text_to_match": f"{generic} {brands_text}".lower(),
                    "record": item
                })

    def ner_names(self) -> List[str]:
        return [d["generic_name"] for d in self.drugs.values()] + list(self.brand_to_generic)

    def describe(self):
        return {"backend": "stub", "release": settings.RXNORM_VERSION, "drugs": len(self.drugs)}

    def reload(self):
        self.drugs, self.brand_to_generic, self.search_index = {}, {}, []
        self._load()

    @property
    def version_label(self) -> str:
        return f"RxNorm STUB ({settings.RXNORM_VERSION} demo catalog)"

    def lookup_exact(self, mention: str) -> Optional[Dict[str, Any]]:
        """Exact (case-insensitive) generic or brand match. The only path that resolves a drug."""
        clean_mention = " ".join(mention.strip().lower().split())
        if not clean_mention:
            return None
        if clean_mention in self.drugs:
            res = dict(self.drugs[clean_mention])
            res["match_type"] = "exact_generic"
            return res
        if clean_mention in self.brand_to_generic:
            generic = self.brand_to_generic[clean_mention]
            res = dict(self.drugs[generic.lower()])
            res["matched_brand"] = mention.strip()
            res["match_type"] = "exact_brand"
            return res
        return None

    def fuzzy_candidates(self, mention: str, limit: int = 3, min_score: float = 75) -> List[Dict[str, Any]]:
        """
        Fuzzy suggestions for a mention that did not resolve exactly. These are
        candidates for reviewer confirmation only (FR-204) - never auto-applied.
        """
        clean_mention = mention.strip().lower()
        if not clean_mention:
            return []
        names: List[Tuple[str, str]] = []
        for generic, item in self.drugs.items():
            names.append((generic, item["generic_name"]))
            for b in item.get("brands", []):
                names.append((b.lower(), item["generic_name"]))
        matches = process.extract(clean_mention, [n for n, _ in names], scorer=fuzz.ratio, limit=limit * 3)
        out, seen = [], set()
        for _, score, idx in matches:
            generic = names[idx][1]
            if score < min_score or generic in seen:
                continue
            seen.add(generic)
            rec = self.drugs[generic.lower()]
            out.append({"generic_name": generic, "rxnorm_cui": rec.get("rxnorm_cui"),
                        "matched_text": names[idx][0], "score": round(score / 100.0, 3),
                        "requires_confirmation": True})
            if len(out) >= limit:
                break
        return out

    def normalize_drug(self, mention: str) -> Optional[Dict[str, Any]]:
        """
        Normalizes a drug mention to a catalog entry. Exact generic/brand matches resolve;
        otherwise the best fuzzy candidate is returned with match_type="fuzzy" and
        requires_confirmation=True (API lookup use only; the pipeline never auto-applies it).
        """
        exact = self.lookup_exact(mention)
        if exact:
            return exact
        cands = self.fuzzy_candidates(mention, limit=1)
        if cands:
            res = dict(self.drugs[cands[0]["generic_name"].lower()])
            res["match_type"] = "fuzzy"
            res["match_score"] = cands[0]["score"]
            res["requires_confirmation"] = True
            return res
        return None

    def get_drug_by_generic(self, generic_name: str) -> Optional[Dict[str, Any]]:
        return self.drugs.get(generic_name.lower())

    def check_indication(self, generic_name: str, diagnosis_text: str) -> Tuple[str, Optional[str]]:
        """
        Evaluates whether the prescribed drug has an approved or plausible indication for the diagnosis.
        Returns: (status: 'supported' | 'plausible' | 'unsupported', matched_indication_text)
        """
        drug_entry = self.get_drug_by_generic(generic_name)
        if not drug_entry:
            return "unknown", None

        from src.terminology.rx_service import match_indication
        return match_indication(drug_entry.get("approved_indications", []), diagnosis_text)
