"""
Top-N US ingredients from the AHRQ MEPS Prescribed Medicines file (Phase I1).

Source: Agency for Healthcare Research and Quality, Medical Expenditure Panel Survey, HC-248A
2023 Prescribed Medicines File (public use, public domain; one record per acquired prescription).
https://meps.ahrq.gov/mepsweb/data_stats/download_data_files_detail.jsp?cboPufNumber=HC-248A

Method (deterministic, reproducible):
- each record is one fill; national estimate = sum of the person weight (PERWTyyF) per drug name;
- RXDRGNAM (Multum drug name) is mapped to RxNorm ingredients: the full name first, then after
  stripping a trailing route word ("FLUTICASONE NASAL"), then each part of a combination split on
  "-" or "/" ("LISINOPRIL-HYDROCHLOROTHIAZIDE"); a combination credits every ingredient;
- names that do not map (class names used for confidentiality, abbreviations) are reported with
  their weight; negative codes ("-15" = cannot be computed) are counted as suppressed.
"""
from __future__ import annotations

import hashlib
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROUTE_WORDS = {"NASAL", "OPHTHALMIC", "OPHTH", "TOPICAL", "TOP", "OTIC", "INHALATION", "INHAL", "VAGINAL",
               "RECTAL", "TRANSDERMAL", "ORAL", "SYSTEMIC", "INJ", "INJECTION", "INJECTABLE", "TD", "SL", "MOUTHWASH"}
_INPUT = re.compile(r"@(\d+)\s+(\w+)\s+\$?(\d+)\.\d+")


def parse_sas_layout(text: str) -> Dict[str, Tuple[int, int]]:
    """{column: (0-based start, width)} from a MEPS SAS programming statements file."""
    return {m.group(2): (int(m.group(1)) - 1, int(m.group(3))) for m in _INPUT.finditer(text)}


def _resolve(name: str, catalog) -> Optional[List[Tuple[str, str]]]:
    def one(n: str):
        rec = catalog.lookup_exact(n)
        if not rec or not rec.get("ingredient_rxcuis"):
            return None
        names = [p.strip().lower() for p in rec["generic_name"].split("/")]
        return list(zip(rec["ingredient_rxcuis"], names)) if len(names) == len(rec["ingredient_rxcuis"]) else None

    def strip_route(n: str) -> str:
        words = n.split()
        while len(words) > 1 and words[-1] in ROUTE_WORDS:
            words = words[:-1]
        return " ".join(words)

    for cand in (name, strip_route(name)):
        r = one(cand)
        if r:
            return r
    parts = [strip_route(p.strip()) for p in re.split(r"\s*[-/]\s*", strip_route(name)) if p.strip()]
    if len(parts) > 1:
        out = []
        for p in parts:
            r = one(p)
            if not r:
                return None                                   # all parts or nothing: never a partial guess
            out.extend(r)
        return out
    return None


def rank(dat_zip: Path, layout_text: str, catalog, top_n: int = 300) -> Dict[str, Any]:
    lay = parse_sas_layout(layout_text)
    wcol = next((c for c in lay if re.fullmatch(r"PERWT\d\dF", c)), None)
    if "RXDRGNAM" not in lay or not wcol:
        raise ValueError("layout file lacks RXDRGNAM or the PERWTyyF weight column")
    (ns, nw), (ws, ww) = lay["RXDRGNAM"], lay[wcol]
    by_name: Dict[str, List[float]] = defaultdict(lambda: [0.0, 0])
    suppressed = 0
    with zipfile.ZipFile(dat_zip) as z:
        member = next(n for n in z.namelist() if n.lower().endswith(".dat"))
        with z.open(member) as f:
            for raw in f:
                line = raw.decode("latin-1")
                name = line[ns:ns + nw].strip().upper()
                weight = float(line[ws:ws + ww].strip() or 0)
                if not name or name.startswith("-"):
                    suppressed += 1
                    continue
                by_name[name][0] += weight
                by_name[name][1] += 1

    ingredients: Dict[str, Dict[str, Any]] = {}
    unmapped = []
    for name, (w, n) in by_name.items():
        ings = _resolve(name, catalog)
        if not ings:
            unmapped.append({"name": name, "weighted_fills": round(w, 2), "records": n})
            continue
        for rxcui, ing in ings:
            e = ingredients.setdefault(rxcui, {"rxcui": rxcui, "name": ing, "weighted_fills": 0.0, "records": 0,
                                               "meps_names": []})
            e["weighted_fills"] += w
            e["records"] += n
            e["meps_names"].append(name)
    ranked = sorted(ingredients.values(), key=lambda e: (-e["weighted_fills"], e["name"]))[:top_n]
    for i, e in enumerate(ranked, 1):
        e["rank"] = i
        e["weighted_fills"] = round(e["weighted_fills"], 2)
        e["meps_names"] = sorted(e["meps_names"])
    return {"meta": {"source": "AHRQ MEPS HC-248A 2023 Prescribed Medicines File (public domain)",
                     "url": "https://meps.ahrq.gov/mepsweb/data_stats/download_data_files_detail.jsp?cboPufNumber=HC-248A",
                     "file": Path(dat_zip).name, "sha256": hashlib.sha256(Path(dat_zip).read_bytes()).hexdigest(),
                     "weight_column": wcol, "top_n": top_n, "distinct_names": len(by_name),
                     "suppressed_or_missing_records": suppressed,
                     "method": "sum of person weights per fill; combinations credit each ingredient; RxNorm exact mapping"},
            "entries": ranked,
            "unmapped": sorted(unmapped, key=lambda u: -u["weighted_fills"])}
