"""
Gold record format for E2 (see docs/ANNOTATION_GUIDELINE.md).

One JSON object per line. Spans may be given as `text` only; they are then resolved to the
unique occurrence in the record text (an ambiguous or missing span is an error, never guessed).
`provenance` must be "expert_gold" for records that count towards acceptance metrics; anything
else (e.g. "synthetic_fixture") is reported as not a gold set.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field, model_validator

STRATA_DIMENSIONS = ("age_band", "sex", "language", "handwriting_quality", "specialty", "site")
ASSERTIONS = ("present", "absent", "possible", "conditional", "hypothetical", "historical", "family")


class _Span(BaseModel):
    text: str
    start: Optional[int] = None
    end: Optional[int] = None


class GoldDiagnosis(_Span):
    code: Optional[str] = None                 # ICD-10-CM full code; None = not codable as documented
    assertion: Literal[ASSERTIONS] = "present"
    tag: Optional[str] = None                  # challenge category (misspelling, paraphrase, ...); slices metrics


class GoldMedication(_Span):
    generic_name: str
    rxcui: Optional[str] = None
    dose_value: Optional[float] = None         # strength per unit as written
    dose_unit: Optional[str] = None
    doses_per_day: Optional[float] = None      # None when not written (never inferred)
    route: Optional[str] = None
    duration_days: Optional[int] = None
    is_prn: bool = False


class GoldAlert(BaseModel):
    alert_type: str                             # AlertType value
    min_severity: Literal["minor", "moderate", "major", "contraindicated"]
    drugs: List[str] = []


class GoldRecord(BaseModel):
    record_id: str
    patient_key: str                            # pseudonymous; used only for leakage-free splits
    doctor_key: str
    provenance: Literal["expert_gold", "synthetic_fixture", "synthetic_generated"]
    text: Optional[str] = None                  # reference transcript for scanned records
    file: Optional[str] = None                  # image / PDF path relative to the dataset file
    date_of_service: Optional[str] = None
    strata: Dict[str, str] = {}
    diagnoses: List[GoldDiagnosis] = []
    medications: List[GoldMedication] = []
    expected_alerts: List[GoldAlert] = []       # every alert a pharmacist would want raised
    expected_suggestions: List[str] = []        # ICD codes expected as drug-inferred suggestions (BR-015)
    tags: List[str] = []                        # record-level challenge categories; slices metrics
    annotators: List[str] = []
    adjudicated: bool = False
    notes: Optional[str] = None
    base_dir: Optional[str] = Field(default=None, exclude=True)

    @model_validator(mode="after")
    def _resolve_spans(self):
        if not self.text:
            raise ValueError(f"{self.record_id}: text (or reference transcript) is required")
        for item in [*self.diagnoses, *self.medications]:
            if item.start is None or item.end is None:
                first = self.text.find(item.text)
                if first < 0:
                    raise ValueError(f"{self.record_id}: span {item.text!r} not found in text")
                if self.text.find(item.text, first + 1) >= 0:
                    raise ValueError(f"{self.record_id}: span {item.text!r} is ambiguous; give start/end")
                item.start, item.end = first, first + len(item.text)
            elif self.text[item.start:item.end] != item.text:
                raise ValueError(f"{self.record_id}: offsets do not match span text {item.text!r}")
        for k in self.strata:
            if k not in STRATA_DIMENSIONS:
                raise ValueError(f"{self.record_id}: unknown stratum {k!r}")
        return self

    def content_hash(self) -> str:
        body = self.model_dump(mode="json", exclude={"base_dir"})
        # Fields added after the first test lock are left out when unset, so existing hashes
        # (and any locked test set) stay valid.
        for k in ("tags", "expected_suggestions"):
            if not body[k]:
                body.pop(k)
        for d in body["diagnoses"]:
            if d.get("tag") is None:
                d.pop("tag", None)
        return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    @property
    def input_type(self) -> str:
        return "scanned" if self.file else "text"


def load_records(path: Path) -> List[GoldRecord]:
    path = Path(path)
    out, seen = [], set()
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        r = GoldRecord.model_validate(json.loads(line))
        if r.record_id in seen:
            raise ValueError(f"line {n}: duplicate record_id {r.record_id}")
        seen.add(r.record_id)
        r.base_dir = str(path.parent)
        out.append(r)
    return out
