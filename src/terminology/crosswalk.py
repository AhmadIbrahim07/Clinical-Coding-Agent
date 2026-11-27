"""
Code crosswalks (C6, BR-014).

ICD-10 -> ICD-11: WHO mapping tables (10To11MapToOneCategory.txt, ICD-11 MMS release 2025-01;
CC BY-ND 3.0 IGO, used locally, not redistributed). The tables map WHO ICD-10. An ICD-10-CM
code is mapped through its nearest WHO ICD-10 ancestor (E11.22 -> E11.2 -> E11), so such
results are marked `approximate` and `requires_review`.

ICD-10-CM -> SNOMED CT: only the curated overlay maps (30 codes). The NLM SNOMED CT to
ICD-10-CM map requires a UMLS / SNOMED licence and is not loaded.
"""

import io
import json
import sqlite3
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional

from src.config import settings
from src.terminology.ingest.common import fresh_db, finalize_db, now_iso, source_record

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE map10to11 (icd10 TEXT PRIMARY KEY, icd10_title TEXT, icd11 TEXT, icd11_title TEXT, icd11_uri TEXT);
"""


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def build_icd11_map(zip_path: Path, out_db: Path, release: str) -> Dict[str, Any]:
    z = zipfile.ZipFile(zip_path)
    name = next(n for n in z.namelist() if n.endswith("10To11MapToOneCategory.txt") and not n.startswith("foundation"))
    lines = _decode(z.read(name)).splitlines()
    header = lines[0].split("\t")
    idx = {h: i for i, h in enumerate(header)}
    # Header spelling varies between WHO files ("Linearization (release) URI" / "(releaseURI)")
    uri_col = next((i for h, i in idx.items() if h.lower().startswith("linearization")), None)
    if uri_col is None:
        uri_col = next(i for h, i in idx.items() if "foundation" in h.lower())
    idx["Linearization (release) URI"] = uri_col
    conn = fresh_db(out_db)
    conn.executescript(SCHEMA)
    n = 0
    for line in lines[1:]:
        p = line.split("\t")
        if len(p) < len(header) - 1:
            continue
        code10, code11 = p[idx["icd10Code"]].strip(), p[idx["icd11Code"]].strip()
        if not code10 or "-" in code10 or not code11:
            continue  # chapters / blocks are not code-level mappings
        conn.execute("INSERT OR IGNORE INTO map10to11 VALUES (?,?,?,?,?)",
                     (code10, p[idx["icd10Title"]], code11, p[idx["icd11Title"]],
                      p[idx.get("Linearization (release) URI", idx.get("ICD-11 Foundation URI"))]))
        n += 1
    meta = {"source": "WHO ICD-10 to ICD-11 mapping tables", "release": release, "license": "CC BY-ND 3.0 IGO",
            "built_at": now_iso(), "sources": [source_record(zip_path)], "counts": {"mappings": n}}
    for k, v in meta.items():
        conn.execute("INSERT INTO meta VALUES (?,?)", (k, json.dumps(v)))
    finalize_db(conn, out_db)
    meta["db"] = out_db.name
    return meta


class Crosswalk:
    def __init__(self, build_dir: Optional[Path] = None):
        self.build_dir = Path(build_dir or settings.BUILD_DIR)
        self._conn = None
        mpath = self.build_dir / "manifest.json"
        entry = json.loads(mpath.read_text(encoding="utf-8")).get("icd11_map") if mpath.exists() else None
        if entry and (self.build_dir / entry["db"]).exists():
            self._conn = sqlite3.connect(f"file:{(self.build_dir / entry['db']).as_posix()}?mode=ro",
                                         uri=True, check_same_thread=False)
            self.release = entry.get("release")

    def available(self) -> bool:
        return self._conn is not None

    def to_icd11(self, code: str, code_system: str = "ICD-10-CM") -> Optional[Dict[str, Any]]:
        if not self._conn:
            return None
        c = code.upper()
        candidates = [c]
        nodot = c.replace(".", "")
        while len(nodot) > 3:
            nodot = nodot[:-1]
            candidates.append(f"{nodot[:3]}.{nodot[3:]}" if len(nodot) > 3 else nodot)
        for i, cand in enumerate(candidates):
            row = self._conn.execute("SELECT icd10, icd10_title, icd11, icd11_title, icd11_uri FROM map10to11 WHERE icd10 = ?",
                                     (cand,)).fetchone()
            if row:
                approximate = i > 0 or code_system != "ICD-10"
                return {"source_code": code, "via_icd10": row[0], "icd11_code": row[2], "icd11_title": row[3],
                        "icd11_uri": row[4], "release": self.release, "approximate": approximate,
                        "requires_review": approximate,
                        "method": ("exact WHO ICD-10 code" if not approximate else
                                   "same code in WHO ICD-10 (ICD-10-CM meaning may differ)" if i == 0 else
                                   "nearest WHO ICD-10 ancestor")}
        return None

    @staticmethod
    def to_snomed(catalog, code: str) -> Optional[Dict[str, Any]]:
        sct = (catalog.get_code(code) or {}).get("snomed_ct")
        if not sct:
            return None
        return {"source_code": code, "snomed_ct": sct, "source": "curated overlay (unverified against a SNOMED release)",
                "requires_review": True}
