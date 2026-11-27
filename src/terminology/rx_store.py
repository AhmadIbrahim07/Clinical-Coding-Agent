"""
Store-backed RxNorm catalog (B2). Same interface as the JSON stub RxNormCatalog.

Resolution order (exact only - fuzzy matches are candidates needing confirmation, FR-204):
  1. INN/BAN alias -> RxNorm ingredient name (data/knowledge/drug_name_aliases.json)
  2. RxNorm exact name: IN, MIN, PIN, BN (then RxNorm synonyms SY/TMSY)
  3. Local brand dictionary (data/knowledge/local_brands.json) -> RxNorm ingredients
Clinical knowledge (ATC, indications, dose limits, renal thresholds, risk classes) is merged
from data/knowledge/drug_knowledge.json by ingredient set. A drug can resolve in RxNorm and
still have no knowledge entry: callers then treat indication / dose limits as unknown.
"""

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from rapidfuzz import fuzz, process

from src.nlp.text_utils import has_term, normalize_drug_key

_TTY_RANK = {"IN": 0, "MIN": 1, "PIN": 2, "BN": 3}


def _cap(name: str) -> str:
    return name[:1].upper() + name[1:] if name else name


def _key(names) -> FrozenSet[str]:
    return frozenset(n.strip().lower() for n in names if n and n.strip())


class StoreRxNormCatalog:
    def __init__(self, db_path: Path, knowledge: List[Dict[str, Any]], brands: Dict[str, List[str]],
                 aliases: Dict[str, str], knowledge_meta: Optional[Dict[str, Any]] = None):
        self.db_path = Path(db_path)
        self._local = threading.local()
        self.meta = {k: json.loads(v) for k, v in self._conn().execute("SELECT key, value FROM meta")}
        self.knowledge_meta = knowledge_meta or {}
        self.rejected: Dict[str, List[str]] = {"aliases": [], "brands": [], "knowledge": []}

        self.aliases: Dict[str, str] = {}
        for src, dst in aliases.items():
            if self._names(dst.lower()):
                self.aliases[src.lower()] = dst.lower()
            else:
                self.rejected["aliases"].append(f"{src}->{dst}")

        self.brands: Dict[str, List[str]] = {}
        for brand, ings in brands.items():
            if ings and all(self._in_rxcui(i) for i in ings):
                self.brands[brand.lower()] = [i.lower() for i in ings]
            else:
                self.rejected["brands"].append(brand)

        self.knowledge: Dict[FrozenSet[str], Dict[str, Any]] = {}
        for e in knowledge:
            k = _key(e.get("ingredients", []))
            if k and all(self._in_rxcui(i) for i in k):
                self.knowledge[k] = e
            else:
                self.rejected["knowledge"].append("/".join(e.get("ingredients", [])))

        self._fuzzy_names: List[Tuple[str, str]] = [
            (r["name"], r["rxcui"]) for r in self._conn().execute(
                "SELECT name, rxcui FROM names WHERE is_synonym = 0 AND tty IN ('IN','BN','MIN')")]
        self._fuzzy_names += [(b, "") for b in self.brands] + [(a, "") for a in self.aliases]

    # ---------------------------------------------------------------- plumbing
    def _conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(f"file:{self.db_path.as_posix()}?mode=ro", uri=True, check_same_thread=False)
            c.row_factory = sqlite3.Row
            self._local.conn = c
        return c

    def _names(self, name: str) -> List[sqlite3.Row]:
        rows = self._conn().execute("SELECT rxcui, tty, is_synonym FROM names WHERE name = ?", (name,)).fetchall()
        return sorted(rows, key=lambda r: (r["is_synonym"], _TTY_RANK.get(r["tty"], 9)))

    def _in_rxcui(self, ingredient: str) -> Optional[str]:
        for r in self._names(ingredient.strip().lower()):
            if r["tty"] == "IN":
                return r["rxcui"]
        return None

    def _concept(self, rxcui: str) -> Optional[sqlite3.Row]:
        return self._conn().execute("SELECT * FROM concepts WHERE rxcui = ?", (rxcui,)).fetchone()

    def _ingredients(self, rxcui: str) -> List[Tuple[str, str]]:
        c = self._concept(rxcui)
        if c is None:
            return []
        if c["tty"] == "IN":
            return [(rxcui, c["name"])]
        rows = self._conn().execute(
            "SELECT i.in_rxcui, c.name FROM ingredients i JOIN concepts c ON c.rxcui = i.in_rxcui WHERE i.rxcui = ?",
            (rxcui,)).fetchall()
        return sorted({(r[0], r[1]) for r in rows}, key=lambda x: x[1])

    def _min_for(self, in_rxcuis: List[str]) -> Optional[str]:
        r = self._conn().execute("SELECT min_rxcui FROM ingredient_sets WHERE key = ?",
                                 ("|".join(sorted(in_rxcuis)),)).fetchone()
        return r[0] if r else None

    # ---------------------------------------------------------------- record assembly
    def _record(self, ings: List[Tuple[str, str]], matched_rxcui: Optional[str], mention: str,
                match_type: str, brand: Optional[str]) -> Dict[str, Any]:
        names = [n for _, n in ings]
        rxcuis = [c for c, _ in ings]
        if len(rxcuis) == 1:
            cui = rxcuis[0]
        else:
            cui = self._min_for(rxcuis) or (matched_rxcui if matched_rxcui and
                                            (self._concept(matched_rxcui) or {"tty": ""})["tty"] == "MIN" else None)
        know = self.knowledge.get(_key(names), {})
        rec = {
            "generic_name": " / ".join(_cap(n) for n in names),
            "rxnorm_cui": cui,
            "ingredient_rxcuis": rxcuis,
            "matched_rxcui": matched_rxcui,
            "match_type": match_type,
            "atc_code": know.get("atc_code"),
            "drug_class": know.get("drug_class"),
            "default_route": know.get("default_route"),
            "risk_classes": know.get("risk_classes", []),
            "source": f"RxNorm {self.meta.get('release')}",
        }
        if brand:
            rec["matched_brand"] = brand
        return rec

    # ---------------------------------------------------------------- public API
    @property
    def version_label(self) -> str:
        return f"RxNorm {self.meta.get('release')} ({self.meta.get('subset') or 'full'})"

    def describe(self) -> Dict[str, Any]:
        return {"backend": "store", "release": self.meta.get("release"), "subset": self.meta.get("subset"),
                "counts": self.meta.get("counts"), "knowledge_entries": len(self.knowledge),
                "knowledge_verification": self.knowledge_meta.get("verification_status"),
                "local_brands": len(self.brands), "aliases": len(self.aliases), "rejected": self.rejected}

    def ner_names(self) -> List[str]:
        """Drug names for the sentence-level NER dictionary (C1)."""
        if getattr(self, "_ner_cache", None) is None:
            names = [r[0] for r in self._conn().execute("SELECT name FROM names")]
            self._ner_cache = names + list(self.aliases) + list(self.brands)
        return self._ner_cache

    def lookup_exact(self, mention: str) -> Optional[Dict[str, Any]]:
        m = " ".join(mention.strip().lower().split())
        if not m:
            return None
        alias_of = None
        if m in self.aliases:
            alias_of, m = m, self.aliases[m]
        rows = self._names(m)
        if rows:
            r = rows[0]
            ings = self._ingredients(r["rxcui"])
            if not ings:
                return None
            is_brand = r["tty"] == "BN"
            mt = "alias" if alias_of else ("exact_brand" if is_brand else ("exact_synonym" if r["is_synonym"] else "exact_generic"))
            rec = self._record(ings, r["rxcui"], mention, mt, mention.strip() if is_brand else None)
            if r["tty"] == "PIN" and len(ings) == 1:
                # Keep the precise ingredient for display and rule matching ("Isosorbide
                # mononitrate", not just "Isosorbide"); interactions still use the IN rxcui.
                pin = self._concept(r["rxcui"])
                rec["precise_ingredient"] = {"rxcui": r["rxcui"], "name": pin["name"]}
                rec["generic_name"] = _cap(pin["name"])
            return rec
        if m in self.brands:
            ings = [(self._in_rxcui(i), i) for i in self.brands[m]]
            return self._record(sorted(ings, key=lambda x: x[1]), None, mention, "local_brand", mention.strip())
        return self._hyphen_combination(mention, m)

    def _hyphen_combination(self, mention: str, m: str) -> Optional[Dict[str, Any]]:
        """'Amoxicillin-Clavulanate', 'Trimethoprim-Sulfamethoxazole': RxNorm writes combinations as
        'a / b'. Resolved only when EVERY part is an exact single ingredient (no partial match, no
        fuzzy part); the RxNorm multi-ingredient concept is used when it exists."""
        parts = [p.strip() for p in m.split("-") if p.strip()]
        if len(parts) < 2 or "-" not in m:
            return None
        ings = []
        for p in parts:
            rec = self.lookup_exact(p)
            if not rec or len(rec.get("ingredient_rxcuis") or []) != 1:
                return None
            ings.append((rec["ingredient_rxcuis"][0], rec["generic_name"].lower()))
        if len({r for r, _ in ings}) != len(ings):
            return None
        ings.sort(key=lambda x: x[1])
        min_rows = self._names(" / ".join(n for _, n in ings))
        cui = min_rows[0]["rxcui"] if min_rows else None
        return self._record(ings, cui, mention, "combination_parts", None)

    def fuzzy_candidates(self, mention: str, limit: int = 3, min_score: float = 75) -> List[Dict[str, Any]]:
        q = mention.strip().lower()
        if not q:
            return []
        out, seen = [], set()
        for name, score, idx in process.extract(q, [n for n, _ in self._fuzzy_names], scorer=fuzz.ratio, limit=limit * 4):
            if score < min_score:
                continue
            rec = self.lookup_exact(name)
            if not rec or rec["generic_name"] in seen:
                continue
            seen.add(rec["generic_name"])
            out.append({"generic_name": rec["generic_name"], "rxnorm_cui": rec["rxnorm_cui"], "matched_text": name,
                        "score": round(score / 100.0, 3), "requires_confirmation": True})
            if len(out) >= limit:
                break
        return out

    def normalize_drug(self, mention: str) -> Optional[Dict[str, Any]]:
        exact = self.lookup_exact(mention)
        if exact:
            return exact
        cands = self.fuzzy_candidates(mention, limit=1)
        if not cands:
            return None
        rec = dict(self.lookup_exact(cands[0]["matched_text"]) or {})
        rec.update({"match_type": "fuzzy", "match_score": cands[0]["score"], "requires_confirmation": True})
        return rec

    def get_drug_by_generic(self, generic_name: str) -> Optional[Dict[str, Any]]:
        """Knowledge entry (dose limits, renal thresholds, indications) for the ingredient set, or None."""
        names = [p.strip() for p in generic_name.split("/")]
        know = self.knowledge.get(_key(names)) or self.knowledge.get(_key(normalize_drug_key(n) for n in names))
        if know is None:
            return None
        rec = dict(know)
        rec["generic_name"] = generic_name
        rec["source_reference"] = self.knowledge_meta.get("source")
        rec["verification_status"] = self.knowledge_meta.get("verification_status")
        return rec

    def check_indication(self, generic_name: str, diagnosis_text: str) -> Tuple[str, Optional[str]]:
        entry = self.get_drug_by_generic(generic_name)
        if not entry:
            return "unknown", None
        from src.terminology.rx_service import match_indication
        return match_indication(entry.get("approved_indications", []), diagnosis_text)
