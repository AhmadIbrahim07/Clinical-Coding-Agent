"""
Lab-aware safety rules (Phase 2, docs/adr/0007-lab-aware-safety.md). Work in progress: raises no alerts yet.
"""
from __future__ import annotations

from typing import FrozenSet

# Read by code that existed before the lab rules: renal checks, CKD-EPI and the FHIR observations.
BASE_ANALYTES = frozenset(("egfr", "crcl", "creatinine", "hba1c"))


def analytes_read() -> FrozenSet[str]:
    """Analytes a rule reads. A value of any other analyte keeps its line flagged (I14)."""
    return BASE_ANALYTES
