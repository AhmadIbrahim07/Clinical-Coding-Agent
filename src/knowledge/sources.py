"""
Fetch and cache public US drug-knowledge sources (Phase I2). Build-time only: requests carry drug
names and RxNorm ids, never document content or PHI, so the EXTERNAL_APIS_ENABLED switch (which
guards document content) does not apply. Everything fetched is cached under
data/raw/knowledge/<source>/<rxcui>.json with the URL, time and SHA-256, so an import is
reproducible offline and every candidate can be traced to the exact response.

- openFDA drug label API (FDA Structured Product Labeling, public domain): newest 50 human
  prescription labels whose substance matches the ingredient name.
- NLM RxClass API, MED-RT relations may_treat / ci_with (public domain).
"""
from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

from src.config import settings

OPENFDA = "https://api.fda.gov/drug/label.json"
RXCLASS = "https://rxnav.nlm.nih.gov/REST/rxclass/class/byRxcui.json"
_transport = None                  # tests inject httpx.MockTransport
PAUSE_SECONDS = 0.3                # openFDA allows 240 requests/minute without a key


def cache_dir() -> Path:
    return settings.BASE_DIR / "data" / "raw" / "knowledge"


def _get(client: httpx.Client, url: str, params: Dict[str, Any], attempts: int = 4) -> Optional[Dict[str, Any]]:
    for i in range(attempts):
        try:
            r = client.get(url, params=params)
        except httpx.HTTPError:
            r = None
        if r is not None and r.status_code == 404:
            return None                                       # openFDA: no matching labels
        if r is not None and r.status_code == 200:
            return r.json()
        if r is not None and r.status_code not in (429, 500, 502, 503, 504):
            r.raise_for_status()
        time.sleep(min(8.0, 1.0 * 2 ** i) if PAUSE_SECONDS else 0)
    raise RuntimeError(f"giving up on {url} after {attempts} attempts")


KEEP_SECTIONS = ("set_id", "id", "version", "effective_time", "boxed_warning", "indications_and_usage",
                 "dosage_and_administration", "contraindications", "warnings_and_cautions", "warnings",
                 "drug_interactions", "use_in_specific_populations", "pregnancy", "lactation", "nursing_mothers")
KEEP_OPENFDA = ("substance_name", "route", "product_type", "brand_name", "generic_name", "manufacturer_name",
                "rxcui", "spl_set_id")


def slim_labels(body: Dict[str, Any]) -> Dict[str, Any]:
    """Keep single-ingredient labels and only the sections the extractor reads (the cache stays small;
    the SHA-256 of the full response is recorded)."""
    out = []
    for lab in (body or {}).get("results", []):
        ofda = lab.get("openfda") or {}
        if len(ofda.get("substance_name") or []) != 1:
            continue
        slim = {k: lab[k] for k in KEEP_SECTIONS if k in lab}
        slim["openfda"] = {k: ofda[k] for k in KEEP_OPENFDA if k in ofda}
        out.append(slim)
    return {"meta": (body or {}).get("meta", {}), "results": out,
            "results_total_in_response": len((body or {}).get("results", []))}


def _save(kind: str, rxcui: str, url: str, params: Dict[str, Any], body: Any, full: Any = None) -> Dict[str, Any]:
    raw = json.dumps(full if full is not None else body, sort_keys=True)
    rec = {"source": kind, "url": url, "params": params, "fetched_at": datetime.now(timezone.utc).isoformat(),
           "sha256": hashlib.sha256(raw.encode()).hexdigest(), "body": body}
    d = cache_dir() / kind
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{rxcui}.json").write_text(json.dumps(rec), encoding="utf-8")
    return rec


def load(kind: str, rxcui: str) -> Optional[Dict[str, Any]]:
    p = cache_dir() / kind / f"{rxcui}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def fetch_openfda(client: httpx.Client, rxcui: str, name: str, refresh: bool = False) -> Dict[str, Any]:
    if not refresh and (cached := load("openfda", rxcui)):
        return cached
    params = {"search": f'openfda.substance_name:"{name}" AND openfda.product_type:"HUMAN PRESCRIPTION DRUG"',
              "sort": "effective_time:desc", "limit": 50}
    if settings.OPENFDA_API_KEY:
        params["api_key"] = settings.OPENFDA_API_KEY
    full = _get(client, OPENFDA, params) or {"results": []}
    params.pop("api_key", None)                              # never cached
    return _save("openfda", rxcui, OPENFDA, params, slim_labels(full), full)


def medrt_relations(body: Dict[str, Any], rxcui: str) -> List[Dict[str, str]]:
    items = (body or {}).get("rxclassDrugInfoList", {}).get("rxclassDrugInfo", [])
    out = []
    for x in items:
        if x.get("minConcept", {}).get("rxcui") != rxcui:
            continue                                          # keep the ingredient rows (PIN rows duplicate them)
        c = x["rxclassMinConceptItem"]
        out.append({"rela": x["rela"], "className": c["className"], "classId": c["classId"]})
    return out


def fetch_medrt(client: httpx.Client, rxcui: str, refresh: bool = False) -> Dict[str, Any]:
    if not refresh and (cached := load("medrt", rxcui)):
        return cached
    params = {"rxcui": rxcui, "relaSource": "MEDRT", "relas": "may_treat ci_with"}
    body = _get(client, RXCLASS, params) or {}
    return _save("medrt", rxcui, RXCLASS, params, body)


def fetch_all(drugs: List[Dict[str, str]], refresh: bool = False, progress=print) -> Dict[str, int]:
    counts = {"drugs": 0, "labels": 0, "medrt_relations": 0, "no_label": 0}
    with httpx.Client(transport=_transport, timeout=60, headers={"User-Agent": "clinical-coding-agent-kb-importer"}) as c:
        for i, d in enumerate(drugs, 1):
            lab = fetch_openfda(c, d["rxcui"], d["name"], refresh)
            med = fetch_medrt(c, d["rxcui"], refresh)
            n = len(lab["body"].get("results", []))
            counts["drugs"] += 1
            counts["labels"] += n
            counts["no_label"] += n == 0
            counts["medrt_relations"] += len(medrt_relations(med["body"], d["rxcui"]))
            if progress and i % 25 == 0:
                progress(f"[fetch] {i}/{len(drugs)}")
            if PAUSE_SECONDS:
                time.sleep(PAUSE_SECONDS)
    return counts
