"""
WHO ICD-10 builder (B1, second code system) from the WHO ClaML XML distribution.

The WHO file is obtained from WHO under its own licence terms (registration required), so it
is not downloaded automatically. Writes the same store schema as the ICD-10-CM builder so
StoreICDCatalog serves both. WHO ICD-10 has no billable concept: leaf categories (no
sub-classes) are marked valid for coding. WHO 'exclusion' rubrics are stored as excludes1
(ICD-10 does not split Excludes1/2). Dagger/asterisk is kept as a note on the code.
"""

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Dict, List, Optional

from src.terminology.ingest.common import fresh_db, finalize_db, now_iso, source_record
from src.terminology.ingest.icd10cm import SCHEMA, parse_refs, laterality

_RUBRIC_KIND = {
    "inclusion": "inclusion",
    "exclusion": "excludes1",
    "note": "note",
    "coding-hint": "note",
    "text": "note",
    "definition": "note",
}


def _label(rubric: ET.Element) -> str:
    lab = rubric.find("Label")
    return " ".join("".join(lab.itertext()).split()) if lab is not None else ""


def build(claml_path: Path, out_db: Path, code_system: str, edition: str,
          effective_from: str, effective_to: str, jurisdiction: str = "WHO") -> Dict:
    root = ET.parse(claml_path).getroot()  # expat: external entities are not resolved
    classes = root.findall("Class")
    by_code: Dict[str, ET.Element] = {c.get("code"): c for c in classes}
    parent_of: Dict[str, Optional[str]] = {}
    children: Dict[str, List[str]] = {}
    for c in classes:
        sup = c.find("SuperClass")
        parent_of[c.get("code")] = sup.get("code") if sup is not None else None
        children[c.get("code")] = [s.get("code") for s in c.findall("SubClass")]

    def chapter_and_block(code: str):
        ch = blk = None
        cur = code
        while cur:
            kind = by_code[cur].get("kind") if cur in by_code else None
            if kind == "block" and blk is None:
                blk = cur
            if kind == "chapter":
                ch = cur
            cur = parent_of.get(cur)
        return ch, blk

    conn = fresh_db(out_db)
    conn.executescript(SCHEMA)
    n_codes = n_valid = n_notes = 0
    for c in classes:
        code, kind = c.get("code"), c.get("kind")
        preferred = next((_label(r) for r in c.findall("Rubric") if r.get("kind") == "preferred"), code)
        if kind == "chapter":
            conn.execute("INSERT INTO chapters VALUES (?,?)", (code, preferred))
        elif kind == "block":
            ch, _ = chapter_and_block(code)
            conn.execute("INSERT INTO sections VALUES (?,?,?)", (code, preferred, ch))
        scope = f"CH:{code}" if kind == "chapter" else (f"SEC:{code}" if kind == "block" else code)
        for r in c.findall("Rubric"):
            nk = _RUBRIC_KIND.get(r.get("kind"))
            if nk:
                text = _label(r)
                conn.execute("INSERT INTO notes VALUES (?,?,?,?)", (scope, nk, text, json.dumps(parse_refs(text))))
                n_notes += 1
                if nk == "inclusion" and kind == "category":
                    conn.execute("INSERT INTO search_fts VALUES (?,?,?,?)", (code, "inclusion", None, text))
        if kind != "category":
            continue
        ch, blk = chapter_and_block(code)
        par = parent_of.get(code)
        par = par if par in by_code and by_code[par].get("kind") == "category" else None
        depth, cur = 1, par
        while cur:
            depth += 1
            up = parent_of.get(cur)
            cur = up if up in by_code and by_code[up].get("kind") == "category" else None
        valid = 0 if children.get(code) else 1
        usage = c.get("usage")
        if usage in ("aster", "dagger"):
            conn.execute("INSERT INTO notes VALUES (?,?,?,?)",
                         (code, "note", "asterisk code (manifestation)" if usage == "aster" else "dagger code (etiology)", "[]"))
        conn.execute("INSERT INTO codes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (code, code.replace(".", ""), preferred, preferred, valid, 1, code, par, ch, blk, depth,
                      laterality(preferred), None, None))
        conn.execute("INSERT INTO search_fts VALUES (?,?,?,?)", (code, "title", None, preferred))
        n_codes += 1
        n_valid += valid

    meta = {
        "code_system": code_system, "edition": edition, "effective_from": effective_from,
        "effective_to": effective_to, "jurisdiction": jurisdiction, "built_at": now_iso(),
        "sources": [source_record(claml_path)],
        "counts": {"codes": n_codes, "billable": n_valid, "notes": n_notes, "index_entries": 0},
        "not_loaded": ["alphabetical index (not part of ClaML tabular)", "modifiers (4th/5th character subdivisions)"],
    }
    for k, v in meta.items():
        conn.execute("INSERT INTO meta VALUES (?,?)", (k, json.dumps(v)))
    finalize_db(conn, out_db)
    meta["db"] = out_db.name
    return meta
