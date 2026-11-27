"""
NLM RxNav REST API Client with Offline Fallback
Complies with FSD §3.5 (RxNorm/RxNav API integration) and BRD §8.3.
Connects to the U.S. National Library of Medicine (NIH/NLM) RxNav service for 100,000+ national drug codes,
with automatic local disk caching and seamless offline fallback to the embedded formulary.
"""

import httpx
import json
from pathlib import Path
from typing import Dict, Any, Optional, List
from src.config import settings
from src.terminology.loader import get_rxnorm_catalog


class RxNavClient:
    BASE_URL = "https://rxnav.nlm.nih.gov/REST"

    def __init__(self, cache_file: Optional[Path] = None, timeout: float = 2.5):
        self.timeout = timeout
        self.cache_file = cache_file or (settings.DATA_DIR / "terminologies" / "rxnav_cache.json")
        self.cache: Dict[str, Dict[str, Any]] = {}
        self.embedded_catalog = get_rxnorm_catalog()
        self._load_cache()

    def _load_cache(self):
        if self.cache_file.exists():
            try:
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    self.cache = json.load(f)
            except Exception:
                self.cache = {}

    def _save_cache(self):
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(self.cache, f, indent=2)
        except Exception:
            pass

    def lookup_drug(self, drug_name: str, tenant_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """
        Looks up drug details from NLM RxNav:
        1. Checks in-memory/disk cache
        2. Queries live NLM RxNav REST API (drugs.json)
        3. If offline or not found, falls back gracefully to embedded catalog
        """
        clean_name = drug_name.strip().lower()
        if not clean_name:
            return None

        # 1. Local terminology first (RxNorm store / catalog) - no network, no data leaves the host
        local_match = self.embedded_catalog.normalize_drug(clean_name)
        if local_match and local_match.get("match_type") != "fuzzy":
            res = dict(local_match)
            res["source"] = local_match.get("source") or "Local_Catalog"
            return res

        # 2. Live NLM RxNav is opt-in only (B2, rule 10): drug names would leave the host.
        # G1: also needs EXTERNAL_APIS_ENABLED and a synthetic tenant (no real data leaves the host)
        from src.security.external_policy import external_block_reason
        if not settings.RXNAV_LIVE_ENABLED or external_block_reason(tenant_id) is not None:
            if local_match:
                res = dict(local_match)
                res["source"] = "Local_Catalog_Fuzzy_Candidate"
                return res
            return None

        if clean_name in self.cache:
            return self.cache[clean_name]

        # 3. Query Live NLM RxNav REST API (only when RXNAV_LIVE_ENABLED=true)
        try:
            url = f"{self.BASE_URL}/drugs.json"
            params = {"name": clean_name}
            resp = httpx.get(url, params=params, timeout=self.timeout)

            if resp.status_code == 200:
                data = resp.json()
                drug_group = data.get("drugGroup", {})
                concept_group = drug_group.get("conceptGroup", [])

                for group in concept_group:
                    concepts = group.get("conceptProperties", [])
                    if concepts:
                        top = concepts[0]
                        rxcui = top.get("rxcui")
                        name = top.get("name")
                        tty = top.get("tty")  # IN = Ingredient, BN = Brand Name, SCD = Clinical Drug

                        result = {
                            "generic_name": name,
                            "rxnorm_cui": rxcui,
                            "term_type": tty,
                            "source": "NLM_RxNav_Live",
                            "synonyms": [top.get("synonym")] if top.get("synonym") else []
                        }

                        # Retrieve ATC code if available
                        atc = self._fetch_atc_code(rxcui)
                        if atc:
                            result["atc_code"] = atc

                        # Cache and return
                        self.cache[clean_name] = result
                        self._save_cache()
                        return result

        except Exception:
            # Network timeout, air-gapped environment, or DNS resolution failure
            pass

        # 4. Fallback to local catalog fuzzy candidate
        if local_match:
            res = dict(local_match)
            res["source"] = "Embedded_Catalog_Fallback"
            self.cache[clean_name] = res
            return res

        return None

    def _fetch_atc_code(self, rxcui: str) -> Optional[str]:
        """Fetches ATC classification code for an RxCUI from RxClass."""
        try:
            url = f"https://rxnav.nlm.nih.gov/REST/rxclass/class/byRxcui.json"
            params = {"rxcui": rxcui, "relaSource": "ATC"}
            resp = httpx.get(url, params=params, timeout=1.5)
            if resp.status_code == 200:
                data = resp.json()
                classes = data.get("rxclassDrugInfoList", {}).get("rxclassDrugInfo", [])
                if classes:
                    return classes[0].get("rxclassMinConceptItem", {}).get("classId")
        except Exception:
            pass
        return None


_rxnav_client = None


def get_rxnav_client() -> RxNavClient:
    global _rxnav_client
    if _rxnav_client is None:
        _rxnav_client = RxNavClient()
    return _rxnav_client
