"""
Drug terminology service (B2): RxNorm store when built, JSON stub catalog otherwise.
Delegates every call to the active backend; reload() swaps backends at runtime (BR-044).

Phase I: get_drug_by_generic / check_indication overlay pharmacist-approved knowledge
(src/knowledge/runtime.py). development: approved values replace the development ones for that
drug. pharmacist_reviewed: dose, renal and indication values come only from approved rules, and a
drug whose review is not complete has no knowledge entry (it is flagged by the orchestrator).
"""

import json
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from rapidfuzz import fuzz

from src.config import settings
from src.nlp.text_utils import has_term

_SAFETY_KEYS = ("max_daily_dose_mg", "max_dose_source", "renal_contraindication_egfr", "renal_warning_egfr",
                "approved_indications")


def match_indication(indications: List[str], diagnosis_text: str) -> Tuple[str, Optional[str]]:
    """Shared by every catalogue. Word-boundary containment either way, then token-set ratio.
    Every indication is checked for a supported match before any plausible one is accepted (an early
    fuzzy hit such as 'Bacterial infection' must not hide a later exact 'urinary tract infection')."""
    diag_lower = diagnosis_text.lower()
    plausible = None
    for ind in indications:
        ind_lower = ind.lower()
        if has_term(diag_lower, ind_lower) or has_term(ind_lower, diag_lower):
            return "supported", ind
        ratio = fuzz.token_set_ratio(diag_lower, ind_lower)
        if ratio >= 80:
            return "supported", ind
        if ratio >= 60 and plausible is None:
            plausible = ind
    if plausible is not None:
        return "plausible", plausible
    return "unsupported", None   # no listed indication matches; the IndicationChecker reports this as "unknown"


def _read(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


class RxService:
    def __init__(self, build_dir: Optional[Path] = None, backend: Optional[str] = None):
        self.build_dir = Path(build_dir or settings.BUILD_DIR)
        self.backend_setting = backend or settings.TERMINOLOGY_BACKEND
        self._lock = threading.Lock()
        self._impl: Any = None
        self.reload()

    def reload(self):
        from src.terminology.rxnorm_catalog import RxNormCatalog
        from src.terminology.rx_store import StoreRxNormCatalog
        impl = None
        if self.backend_setting in ("auto", "store"):
            manifest = _read(self.build_dir / "manifest.json", {})
            rx = manifest.get("rxnorm")
            if rx and (self.build_dir / rx["db"]).exists():
                kd = settings.KNOWLEDGE_DIR
                know = _read(kd / "drug_knowledge.json", {"entries": []})
                impl = StoreRxNormCatalog(
                    self.build_dir / rx["db"], know.get("entries", []),
                    _read(kd / "local_brands.json", {}).get("brands", {}),
                    _read(kd / "drug_name_aliases.json", {}).get("aliases", {}),
                    knowledge_meta=know.get("_meta", {}))
            elif self.backend_setting == "store":
                raise RuntimeError(f"TERMINOLOGY_BACKEND=store but no RxNorm store in {self.build_dir}")
        if impl is None:
            impl = RxNormCatalog()
        with self._lock:
            self._impl = impl
        return impl.describe()

    # ---------------------------------------------------------------- Phase I overlay
    def get_drug_by_generic(self, generic_name: str) -> Optional[Dict[str, Any]]:
        from src.knowledge import runtime
        base = self._impl.get_drug_by_generic(generic_name)
        reviewed = runtime.reviewed_mode()
        snap = runtime.current()
        if not reviewed and not snap.has_any(generic_name):
            return base
        if reviewed and not snap.covered(snap.resolve(generic_name)):
            return None
        entry = dict(base or {"generic_name": generic_name})
        if reviewed:
            for k in _SAFETY_KEYS:
                entry.pop(k, None)
            entry["verification_status"] = "pharmacist_reviewed"
            entry["source_reference"] = "pharmacist-reviewed knowledge base"
        md = snap.max_dose(generic_name, entry.get("default_route"))
        if md:
            entry["max_daily_dose_mg"], entry["max_dose_source"] = md["max_daily_dose_mg"], md["source_reference"]
        renal = snap.renal(generic_name)
        if "contraindicated" in renal:
            entry["renal_contraindication_egfr"] = renal["contraindicated"]["threshold"]
            entry["renal_source"] = renal["contraindicated"]["source_reference"]
        if "adjust" in renal:
            entry["renal_warning_egfr"] = renal["adjust"]["threshold"]
            entry["renal_warning_source"] = renal["adjust"]["source_reference"]
        ind = snap.indications(generic_name)
        if ind:
            entry["approved_indications"] = list(dict.fromkeys(entry.get("approved_indications", []) + ind))
        return entry

    def check_indication(self, generic_name: str, diagnosis_text: str) -> Tuple[str, Optional[str]]:
        return self.indication_matcher(generic_name)(diagnosis_text)

    def indication_matcher(self, generic_name: str):
        """check_indication for one drug against many diagnoses: the drug's knowledge entry is looked up once
        (RB-56: a long note has thousands of diagnoses), the answer for each diagnosis is the same."""
        from src.knowledge import runtime
        if not runtime.reviewed_mode() and not runtime.current().has_any(generic_name):
            entry = self._impl.get_drug_by_generic(generic_name)
        else:
            entry = self.get_drug_by_generic(generic_name)
        if not entry:
            return lambda diagnosis_text: ("unknown", None)
        indications = entry.get("approved_indications", [])
        return lambda diagnosis_text: match_indication(indications, diagnosis_text)

    @property
    def backend(self) -> str:
        return self._impl.describe()["backend"]

    def __getattr__(self, name):
        # Only called for attributes not defined on RxService itself.
        return getattr(self._impl, name)
