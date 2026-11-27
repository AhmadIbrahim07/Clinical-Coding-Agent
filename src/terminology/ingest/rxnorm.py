"""
RxNorm builder (B2) - NLM RxNorm Current Prescribable Content (RRF).

Loads RXNORM-source concepts (IN, PIN, MIN, BN, SCD, SBD, SCDC, SBDC, SCDF, SBDF, SY, TMSY, PSN)
and the relationships needed to resolve any brand / precise ingredient / multi-ingredient /
clinical drug to its base ingredient(s):
  BN  -> IN   (tradename_of / has_tradename)
  PIN -> IN   (form_of / has_form)
  MIN -> IN   (has_part / part_of)
  SCD/SBD/... -> IN  via SCDC (consists_of / has_ingredient chains)
RxNorm relationship rows read 'RXCUI2 <RELA> RXCUI1'; orientation is decided by term type,
so the builder does not depend on that convention.

The Prescribable subset carries no ATC (UMLS-licensed source); ATC comes from the local
knowledge file instead (see data/knowledge/drug_knowledge.json).
"""

import io
import json
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Dict, Optional, Set

from src.terminology.ingest.common import fresh_db, finalize_db, now_iso, source_record

KEEP_TTY = {"IN", "PIN", "MIN", "BN", "SCD", "SBD", "SCDC", "SBDC", "SCDF", "SBDF", "SCDG", "SBDG",
            "SY", "TMSY", "PSN", "GPCK", "BPCK"}
LOOKUP_TTY = {"IN", "PIN", "MIN", "BN"}

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE concepts (rxcui TEXT PRIMARY KEY, tty TEXT, name TEXT);
CREATE TABLE names (name TEXT, rxcui TEXT, tty TEXT, is_synonym INTEGER);
CREATE INDEX names_name ON names(name);
CREATE TABLE ingredients (rxcui TEXT, in_rxcui TEXT);
CREATE INDEX ingredients_rxcui ON ingredients(rxcui);
CREATE TABLE ingredient_sets (key TEXT PRIMARY KEY, min_rxcui TEXT);
"""


def build(zip_path: Path, out_db: Path, release: str, subset: Optional[str] = None) -> Dict:
    z = zipfile.ZipFile(zip_path)
    conso = next(n for n in z.namelist() if n.upper().endswith("RXNCONSO.RRF"))
    rel = next(n for n in z.namelist() if n.upper().endswith("RXNREL.RRF"))

    tty_of: Dict[str, str] = {}
    name_of: Dict[str, str] = {}
    syn_rows = []
    with z.open(conso) as f:
        for line in io.TextIOWrapper(f, encoding="utf-8"):
            p = line.rstrip("\n").split("|")
            if len(p) < 17 or p[16] in ("O", "Y"):
                continue
            if p[11] == "MTHSPL" and p[12] == "SU":
                # FDA SPL substance names ("insulin aspart") for the same RXCUI as the RxNorm
                # ingredient ("insulin aspart, human"); used as lookup synonyms only.
                syn_rows.append((p[0], "SU", p[14]))
                continue
            if p[11] != "RXNORM":
                continue
            rxcui, tty, name = p[0], p[12], p[14]
            if tty not in KEEP_TTY:
                continue
            if tty in ("SY", "TMSY", "PSN"):
                syn_rows.append((rxcui, tty, name))
            elif rxcui not in tty_of:
                tty_of[rxcui], name_of[rxcui] = tty, name

    edges: Dict[str, Set[str]] = defaultdict(set)   # concept -> ingredient(s) (IN)
    links: Dict[str, Set[str]] = defaultdict(set)   # concept -> SCDC/SCD components for chaining
    with z.open(rel) as f:
        for line in io.TextIOWrapper(f, encoding="utf-8"):
            p = line.split("|")
            if len(p) < 11 or p[10] != "RXNORM":
                continue
            a, rela, b = p[0], p[7], p[4]
            ta, tb = tty_of.get(a), tty_of.get(b)
            if not ta or not tb:
                continue
            pair = {ta, tb}
            if rela in ("tradename_of", "has_tradename") and pair == {"BN", "IN"}:
                bn, ing = (a, b) if ta == "BN" else (b, a)
                edges[bn].add(ing)
            elif rela in ("form_of", "has_form") and pair == {"PIN", "IN"}:
                pin, ing = (a, b) if ta == "PIN" else (b, a)
                edges[pin].add(ing)
            elif rela in ("has_part", "part_of") and pair == {"MIN", "IN"}:
                mn, ing = (a, b) if ta == "MIN" else (b, a)
                edges[mn].add(ing)
            elif rela in ("has_ingredient", "ingredient_of") and "IN" in pair and pair & {"SCDC", "SCDF", "SCDG"}:
                comp, ing = (a, b) if tb == "IN" else (b, a)
                edges[comp].add(ing)
            elif rela in ("consists_of", "constitutes") and pair & {"SCDC"} and pair & {"SCD", "SBD"}:
                drug, comp = (a, b) if tb == "SCDC" else (b, a)
                links[drug].add(comp)

    def ingredients_of(rxcui: str) -> Set[str]:
        tty = tty_of.get(rxcui)
        if tty == "IN":
            return {rxcui}
        if rxcui in edges:
            return set(edges[rxcui])
        out: Set[str] = set()
        for comp in links.get(rxcui, ()):
            out |= edges.get(comp, set())
        return out

    conn = fresh_db(out_db)
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO concepts VALUES (?,?,?)", [(c, tty_of[c], name_of[c]) for c in tty_of])
    n_ing = 0
    for c in tty_of:
        ings = ingredients_of(c)
        if ings:
            conn.executemany("INSERT INTO ingredients VALUES (?,?)", [(c, i) for i in ings])
            n_ing += 1
    for c, tty in tty_of.items():
        if tty in LOOKUP_TTY:
            conn.execute("INSERT INTO names VALUES (?,?,?,0)", (name_of[c].lower(), c, tty))
    n_syn = 0
    for rxcui, tty, name in syn_rows:
        if tty == "SU" and tty_of.get(rxcui) != "IN":
            continue  # SPL substance names only for RxNorm ingredients
        if tty_of.get(rxcui) in LOOKUP_TTY:
            conn.execute("INSERT INTO names VALUES (?,?,?,1)", (name.lower(), rxcui, tty_of[rxcui]))
            n_syn += 1
    # Multi-ingredient sets -> MIN rxcui (so "amoxicillin / clavulanate" has one identifier)
    for c, tty in tty_of.items():
        if tty == "MIN":
            ings = ingredients_of(c)
            if len(ings) > 1:
                key = "|".join(sorted(ings))
                conn.execute("INSERT OR IGNORE INTO ingredient_sets VALUES (?,?)", (key, c))

    counts = defaultdict(int)
    for t in tty_of.values():
        counts[t] += 1
    meta = {"release": release, "subset": subset, "built_at": now_iso(), "sources": [source_record(zip_path)],
            "counts": {"concepts": len(tty_of), "ingredients_IN": counts["IN"], "brands_BN": counts["BN"],
                       "clinical_drugs_SCD": counts["SCD"], "branded_drugs_SBD": counts["SBD"],
                       "concepts_with_ingredient_links": n_ing, "synonyms": n_syn},
            "not_included": ["ATC (UMLS-licensed source; local mapping used)", "NDC", "SPL attributes"]}
    for k, v in meta.items():
        conn.execute("INSERT INTO meta VALUES (?,?)", (k, json.dumps(v)))
    finalize_db(conn, out_db)
    meta["db"] = out_db.name
    return meta
