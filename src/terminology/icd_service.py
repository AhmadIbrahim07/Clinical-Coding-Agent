"""
ICD edition registry (B1, BRU-7).

Holds every loaded code-system edition (ICD-10-CM FY2026, FY2026 April update, FY2027, WHO
ICD-10, ...) and selects the one in force for a document's date of service and jurisdiction.
Backward compatible: get_code / search_candidates / validate_rules delegate to the edition
in force today, so callers that do not pass an edition keep working.

Reloadable at runtime (BR-044): reload() re-reads data/build/manifest.json.
"""

import json
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.config import settings


@dataclass
class EditionSelection:
    catalog: Optional[Any]
    flags: List[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.catalog.label if self.catalog is not None else "none"


def _parse_date(d: Any) -> Optional[date]:
    if d is None or d == "":
        return None
    if isinstance(d, datetime):
        return d.date()
    if isinstance(d, date):
        return d
    return date.fromisoformat(str(d)[:10])


class ICDService:
    def __init__(self, build_dir: Optional[Path] = None, backend: Optional[str] = None):
        self.build_dir = Path(build_dir or settings.BUILD_DIR)
        self.backend_setting = backend or settings.TERMINOLOGY_BACKEND
        self._lock = threading.Lock()
        self.editions: List[Any] = []
        self.backend = "none"
        self.overlay_rejected: Dict[str, List[str]] = {}
        self.reload()

    # ---------------------------------------------------------------- loading
    def _overlay(self) -> List[Dict[str, Any]]:
        p = settings.TERMINOLOGY_DIR / "icd10cm_overlay.json"
        if not p.exists():
            return []
        return json.loads(p.read_text(encoding="utf-8")).get("entries", [])

    def reload(self) -> Dict[str, Any]:
        from src.terminology.icd_store import StoreICDCatalog
        from src.terminology.icd_catalog import ICDCatalog

        editions: List[Any] = []
        backend = "stub"
        rejected: Dict[str, List[str]] = {}
        if self.backend_setting in ("auto", "store"):
            mpath = self.build_dir / "manifest.json"
            if mpath.exists():
                manifest = json.loads(mpath.read_text(encoding="utf-8"))
                overlay = self._overlay()
                for e in manifest.get("icd", []):
                    db = self.build_dir / e["db"]
                    if db.exists():
                        cat = StoreICDCatalog(db, overlay if e["code_system"] == "ICD-10-CM" else [])
                        editions.append(cat)
                        if cat.overlay_rejected:
                            rejected[cat.label] = cat.overlay_rejected
            if editions:
                backend = "store"
            elif self.backend_setting == "store":
                raise RuntimeError(f"TERMINOLOGY_BACKEND=store but no ICD stores in {self.build_dir}")
        if not editions:
            stub = ICDCatalog()
            stub.code_system, stub.edition = "ICD-10-CM", "STUB"
            stub.effective_from, stub.effective_to, stub.jurisdiction = "0001-01-01", "9999-12-31", "US"
            editions = [stub]
        with self._lock:
            self.editions, self.backend, self.overlay_rejected = editions, backend, rejected
        return self.describe()

    def describe(self) -> Dict[str, Any]:
        from src.coding.hybrid import get_embedding_retriever
        emb = get_embedding_retriever()
        return {
            "backend": self.backend,
            "editions": [{"code_system": e.code_system, "edition": e.edition,
                          "effective_from": e.effective_from, "effective_to": e.effective_to,
                          "jurisdiction": e.jurisdiction,
                          "counts": getattr(e, "meta", {}).get("counts"),
                          "embeddings": emb.status(e)} for e in self.editions],
            "overlay_rejected": self.overlay_rejected,
        }

    # ---------------------------------------------------------------- selection
    def select(self, date_of_service: Any = None, jurisdiction: Optional[str] = None) -> EditionSelection:
        flags: List[str] = []
        dos = _parse_date(date_of_service)
        if dos is None:
            dos = datetime.now(timezone.utc).date()
            flags.append("date_of_service_not_documented")
        jur = (jurisdiction or settings.DEFAULT_JURISDICTION).upper()
        system = settings.JURISDICTION_CODE_SYSTEMS.get(jur)
        if system is None:
            return EditionSelection(None, flags + [f"no_code_system_configured_for_jurisdiction:{jur}"])
        for e in self.editions:
            if e.code_system == system and e.effective_from <= dos.isoformat() <= e.effective_to:
                if e.edition == "STUB":
                    flags.append("icd_stub_catalog_in_use")
                return EditionSelection(e, flags)
        return EditionSelection(None, flags + [f"no_{system}_edition_for_date_of_service:{dos.isoformat()}"])

    @property
    def current(self):
        sel = self.select(None, settings.DEFAULT_JURISDICTION)
        return sel.catalog or self.editions[-1]

    # ---------------------------------------------------------------- delegation (today's edition)
    def get_code(self, code: str):
        return self.current.get_code(code)

    def search_candidates(self, query: str, top_k: int = 5):
        return self.current.search_candidates(query, top_k=top_k)

    def validate_rules(self, codes: List[str]):
        return self.current.validate_rules(codes)
