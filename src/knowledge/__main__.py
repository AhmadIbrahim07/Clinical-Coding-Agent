"""
Drug knowledge base builder (Phase I). All steps are deterministic; only `fetch` uses the network.

    python -m src.knowledge rank-meps   [--dat data/raw/meps/h248adat.zip --layout data/raw/meps/h248asu.txt --top 300]
    python -m src.knowledge fetch       [--refresh] [--limit N]      # openFDA labels + MED-RT, cached
    python -m src.knowledge import      [--limit N]                  # cached sources -> pending candidates
    python -m src.knowledge status

The drug list is written to data/knowledge/drug_list_meps2023.json (derived from public-domain
MEPS data; committed so the list is reviewable). Candidates go to the database as `pending`;
pharmacists decide them in the UI / API.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from src.config import settings

DRUG_LIST = "drug_list_meps2023.json"


def _list_path() -> Path:
    return settings.KNOWLEDGE_DIR / DRUG_LIST


def load_drugs(limit: int = 0) -> List[Dict[str, Any]]:
    p = _list_path()
    if not p.exists():
        raise SystemExit(f"error: {p} not found; run `python -m src.knowledge rank-meps` first")
    entries = json.loads(p.read_text(encoding="utf-8"))["entries"]
    return entries[:limit] if limit else entries


def build_candidates(drugs: List[Dict[str, Any]], catalog) -> Dict[str, Any]:
    from src.knowledge import extract, sources
    onc = json.loads(extract.ONC_PATH.read_text(encoding="utf-8"))
    onc_cands = extract.from_onc(onc, catalog)
    names = {d["name"].lower(): d["rxcui"] for d in drugs}
    for c in onc_cands:
        names.setdefault(c["drug_name"], c["drug_rxcui"])
        names.setdefault(c["context"]["other_name"], c["context"]["other_rxcui"])
    cands, report = list(onc_cands), {"no_label": [], "no_cache": [], "labels_used": 0}
    for d in drugs:
        drug = {"rxcui": d["rxcui"], "name": d["name"].lower()}
        lab, med = sources.load("openfda", d["rxcui"]), sources.load("medrt", d["rxcui"])
        if lab is None or med is None:
            report["no_cache"].append(d["name"])
            continue
        chosen = extract.select_labels(lab["body"].get("results", []), d["rxcui"], catalog)
        if not chosen:
            report["no_label"].append(d["name"])
        for route, label in sorted(chosen.items()):
            cands.extend(extract.from_label(drug, route, label, names))
            report["labels_used"] += 1
        cands.extend(extract.from_medrt(drug, sources.medrt_relations(med["body"], d["rxcui"]),
                                        release=f"fetched {med['fetched_at'][:10]}"))
    merged = extract.merge(cands)
    report["onc_unresolved_members"] = extract.from_onc_unresolved(onc, catalog)
    return {"candidates": merged, "report": report}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.knowledge")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rank-meps")
    r.add_argument("--dat", type=Path, default=Path("data/raw/meps/h248adat.zip"))
    r.add_argument("--layout", type=Path, default=Path("data/raw/meps/h248asu.txt"))
    r.add_argument("--top", type=int, default=300)
    f = sub.add_parser("fetch")
    f.add_argument("--refresh", action="store_true")
    f.add_argument("--limit", type=int, default=0)
    i = sub.add_parser("import")
    i.add_argument("--limit", type=int, default=0)
    sub.add_parser("status")
    a = ap.parse_args(argv)

    from src.terminology.loader import get_rxnorm_catalog
    if a.cmd == "rank-meps":
        from src.knowledge import meps
        out = meps.rank(a.dat, a.layout.read_text(encoding="latin-1"), get_rxnorm_catalog(), a.top)
        out["meta"]["rxnorm"] = get_rxnorm_catalog().version_label
        out["meta"]["built_at"] = datetime.now(timezone.utc).isoformat()
        _list_path().write_text(json.dumps(out, indent=1), encoding="utf-8")
        print(f"[ok] {len(out['entries'])} ingredients -> {_list_path()}; "
              f"{len(out['unmapped'])} unmapped names (largest: {[u['name'] for u in out['unmapped'][:5]]})")
    elif a.cmd == "fetch":
        from src.knowledge import sources
        print(json.dumps(sources.fetch_all(load_drugs(a.limit), a.refresh)))
    elif a.cmd == "import":
        from src.knowledge import store
        built = build_candidates(load_drugs(a.limit), get_rxnorm_catalog())
        batch = datetime.now(timezone.utc).strftime("import-%Y%m%dT%H%M%SZ")
        counts = store.import_candidates(built["candidates"], batch)
        rep = built["report"]
        print(json.dumps({"batch": batch, "candidates": len(built["candidates"]), **counts,
                          "labels_used": rep["labels_used"], "drugs_without_label": rep["no_label"],
                          "drugs_not_fetched": rep["no_cache"],
                          "onc_unresolved_members": rep["onc_unresolved_members"]}, indent=1))
    else:
        from src.knowledge import store
        print(json.dumps(store.status(), indent=1))
    sys.exit(0)


if __name__ == "__main__":
    main()
