"""
DDInter builder (B3) - drug-drug interactions keyed to RxNorm ingredient RXCUIs.

DDInter download files: DDInterID_A, Drug_A, DDInterID_B, Drug_B, Level (Major / Moderate /
Minor / Unknown), split into ATC-category files (A, B, D, H, L, P, R, V) - the same pair can
appear in several files; pairs are de-duplicated and the highest level kept.

DDInter drug names are mapped to RxNorm ingredients deterministically:
  1. exact RxNorm IN/PIN name (case-insensitive), then RxNorm synonym
  2. INN -> USAN alias table (data/knowledge/drug_name_aliases.json)
  3. base name without a route qualifier, e.g. "Doxepin (topical)" -> doxepin, qualifier kept
     on the rule so it only fires for that route
Unmapped names are recorded in the store and the manifest (never silently dropped).

Licence: CC BY-NC-SA 4.0 (non-commercial). Stored in the store metadata and on every alert.
"""

import csv
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Dict, Optional, Tuple

from src.terminology.ingest.common import fresh_db, finalize_db, now_iso, source_record

LEVEL_RANK = {"Major": 3, "Moderate": 2, "Minor": 1, "Unknown": 0}
# Only ROUTE qualifiers are stripped ("Doxepin (topical)" -> doxepin, rule limited to that route).
# Formulation qualifiers ("Insulin human (isophane)") are NOT stripped: NPH insulin is not
# regular insulin, so such names stay unmapped and are reported.
ROUTE_WORDS = {"topical", "ophthalmic", "nasal", "inhalation", "oral", "injection", "otic", "vaginal",
               "rectal", "systemic", "transdermal", "intravenous", "cutaneous", "buccal", "sublingual"}
_QUALIFIER = re.compile(r"^(?P<base>.+?)\s*\((?P<q>[^)]+)\)\s*$")

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE drug_map (ddinter_id TEXT PRIMARY KEY, ddinter_name TEXT, in_rxcui TEXT, in_name TEXT,
                       route_qualifier TEXT, method TEXT);
CREATE TABLE interactions (rxcui_a TEXT, rxcui_b TEXT, level TEXT, ddinter_id_a TEXT, ddinter_id_b TEXT,
                           name_a TEXT, name_b TEXT, qualifier_a TEXT, qualifier_b TEXT, files TEXT);
CREATE INDEX inter_pair ON interactions(rxcui_a, rxcui_b);
CREATE TABLE unmapped (ddinter_id TEXT, ddinter_name TEXT, occurrences INTEGER);
"""


def _rx_index(rx_db: Path) -> Tuple[Dict[str, Tuple[str, str]], Dict[str, Tuple[str, str]]]:
    """name -> (IN rxcui, IN name) for IN/PIN names, and for RxNorm synonyms."""
    c = sqlite3.connect(f"file:{rx_db.as_posix()}?mode=ro", uri=True)
    in_name = dict(c.execute("SELECT rxcui, name FROM concepts WHERE tty = 'IN'"))
    pin_to_in = {}
    for rxcui, in_rx in c.execute("SELECT i.rxcui, i.in_rxcui FROM ingredients i JOIN concepts k ON k.rxcui = i.rxcui WHERE k.tty = 'PIN'"):
        pin_to_in.setdefault(rxcui, in_rx)
    primary, synonyms = {}, {}
    for name, rxcui, tty, is_syn in c.execute("SELECT name, rxcui, tty, is_synonym FROM names WHERE tty IN ('IN','PIN')"):
        target = rxcui if tty == "IN" else pin_to_in.get(rxcui)
        if not target or target not in in_name:
            continue
        (synonyms if is_syn else primary).setdefault(name, (target, in_name[target]))
    c.close()
    return primary, synonyms


def build(ddinter_dir: Path, out_db: Path, rx_db: Path, aliases_path: Path, src: Dict) -> Dict:
    primary, synonyms = _rx_index(rx_db)
    aliases = {}
    if aliases_path.exists():
        aliases = {k.lower(): v.lower() for k, v in
                   json.loads(aliases_path.read_text(encoding="utf-8")).get("aliases", {}).items()}

    def map_name(name: str) -> Tuple[Optional[Tuple[str, str]], Optional[str], str]:
        n = " ".join(name.strip().lower().split())
        if n in primary:
            return primary[n], None, "exact"
        if n in synonyms:
            return synonyms[n], None, "rxnorm_synonym"
        if n in aliases and aliases[n] in primary:
            return primary[aliases[n]], None, "alias"
        m = _QUALIFIER.match(n)
        if m and m.group("q").strip() in ROUTE_WORDS:
            base, q = m.group("base").strip(), m.group("q").strip()
            hit, _, method = map_name(base)
            if hit:
                return hit, q, f"{method}+qualifier"
        return None, None, "unmapped"

    files = sorted(Path(ddinter_dir).glob("ddinter_downloads_code_*.csv"))
    pairs: Dict[Tuple[str, str], Dict] = {}
    names: Dict[str, str] = {}
    occurrences: Counter = Counter()
    rows = malformed = 0
    for fp in files:
        with open(fp, encoding="utf-8", newline="") as f:
            for r in csv.DictReader(f):
                rows += 1
                ida, idb, lvl = r.get("DDInterID_A"), r.get("DDInterID_B"), r.get("Level")
                if not (ida and idb and r.get("Drug_A") and r.get("Drug_B") and lvl in LEVEL_RANK):
                    malformed += 1
                    continue
                names[ida], names[idb] = r["Drug_A"], r["Drug_B"]
                occurrences[ida] += 1
                occurrences[idb] += 1
                key = tuple(sorted((ida, idb)))
                prev = pairs.get(key)
                if prev is None or LEVEL_RANK[lvl] > LEVEL_RANK[prev["level"]]:
                    pairs[key] = {"level": lvl, "files": set(prev["files"]) if prev else set()}
                pairs[key]["files"].add(fp.stem[-1])

    conn = fresh_db(out_db)
    conn.executescript(SCHEMA)
    mapping: Dict[str, Tuple[Optional[Tuple[str, str]], Optional[str], str]] = {}
    methods: Counter = Counter()
    for did, name in names.items():
        hit, q, method = map_name(name)
        mapping[did] = (hit, q, method)
        methods[method] += 1
        conn.execute("INSERT INTO drug_map VALUES (?,?,?,?,?,?)",
                     (did, name, hit[0] if hit else None, hit[1] if hit else None, q, method))
        if not hit:
            conn.execute("INSERT INTO unmapped VALUES (?,?,?)", (did, name, occurrences[did]))

    stored = skipped = 0
    for (ida, idb), info in pairs.items():
        (ha, qa, _), (hb, qb, _) = mapping[ida], mapping[idb]
        if not ha or not hb or ha[0] == hb[0]:
            skipped += 1
            continue
        (a, na, qa_, ia), (b, nb, qb_, ib) = sorted([(ha[0], names[ida], qa, ida), (hb[0], names[idb], qb, idb)])
        conn.execute("INSERT INTO interactions VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (a, b, info["level"], ia, ib, na, nb, qa_, qb_, ",".join(sorted(info["files"]))))
        stored += 1

    level_counts = Counter(p["level"] for p in pairs.values())
    meta = {
        "source": "DDInter", "release": src.get("release"), "license": src.get("license"),
        "disclaimer": src.get("disclaimer"), "url": src.get("url"), "built_at": now_iso(),
        "sources": [source_record(f) for f in files],
        "counts": {"rows": rows, "malformed_rows": malformed, "unique_pairs": len(pairs),
                   "pairs_stored": stored, "pairs_skipped_unmapped": skipped, "drugs": len(names),
                   "drugs_mapped": sum(1 for h, _, _ in mapping.values() if h),
                   "drugs_unmapped": sum(1 for h, _, _ in mapping.values() if not h),
                   "mapping_methods": dict(methods), "levels": dict(level_counts)},
        "rxnorm_db": rx_db.name,
    }
    for k, v in meta.items():
        conn.execute("INSERT INTO meta VALUES (?,?)", (k, json.dumps(v)))
    finalize_db(conn, out_db)
    meta["db"] = out_db.name
    return meta
