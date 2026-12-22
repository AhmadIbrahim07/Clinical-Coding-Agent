"""
Canonical Data Models for AI Clinical Coding & Medication Intelligence Agent
Complies with FSD §5.1 and BRD §8.
"""

from enum import Enum
from typing import List, Literal, Optional, Dict, Any
from pydantic import BaseModel, Field, field_validator
from datetime import datetime, timezone
import uuid


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AssertionType(str, Enum):
    PRESENT = "present"
    ABSENT = "absent"              # Negated (BRU-2: never coded as active)
    POSSIBLE = "possible"          # Suspected / rule out
    CONDITIONAL = "conditional"
    HYPOTHETICAL = "hypothetical"
    HISTORICAL = "historical"      # Past medical history (h/o)
    FAMILY = "family"              # Family history


class EntityType(str, Enum):
    DIAGNOSIS = "diagnosis"
    SYMPTOM = "symptom"
    MEDICATION = "medication"
    DOSE = "dose"
    STRENGTH = "strength"
    FREQUENCY = "frequency"
    DURATION = "duration"
    ROUTE = "route"
    ALLERGY = "allergy"
    LAB_VITAL = "lab_vital"
    PROCEDURE = "procedure"
    ADVICE = "advice"


class AlertSeverity(str, Enum):
    CONTRAINDICATED = "contraindicated"  # Critical: non-dismissible without justification (BRU-4)
    MAJOR = "major"
    MODERATE = "moderate"
    MINOR = "minor"
    # fixes-6 (user decision 2026-12-11): listed by a source that gives no severity (DDInter level "Unknown").
    # Shown in the UI and FHIR as "Interaction listed, severity not graded"; never action-required, never an
    # override, never a routing reason on its own. A graded finding for the same pair always wins.
    INFO = "info"


class AlertType(str, Enum):
    DDI = "drug_drug_interaction"
    DRUG_ALLERGY = "drug_allergy"
    DRUG_DISEASE = "drug_disease_contraindication"
    RENAL_DOSE = "renal_dose_adjustment"
    HEPATIC_DOSE = "hepatic_dose_adjustment"
    MAX_DOSE = "maximum_dose_exceeded"
    DOSE_UNVERIFIABLE = "dose_unit_unverifiable"
    THERAPEUTIC_DUPLICATION = "therapeutic_duplication"
    BEERS_GERIATRIC = "geriatric_risk_beers"
    PREGNANCY_LACTATION = "pregnancy_lactation_risk"
    HIGH_ALERT = "high_alert_medication"
    LASA = "look_alike_sound_alike"
    LAB_DRUG = "drug_lab_risk"               # an abnormal lab value with a drug that matters for it (ADR 0007)


class IndicationStatus(str, Enum):
    SUPPORTED = "supported"
    PLAUSIBLE = "plausible"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


class CodingStatus(str, Enum):
    CONFIRMED = "confirmed"
    SUGGESTED = "suggested"
    NEEDS_REVIEW = "needs_review"
    SUGGESTED_NOT_DOCUMENTED = "suggested_not_documented"  # Inferred from drug (BR-015, FR-601)


class OverallStatus(str, Enum):
    READY_FOR_QUICK_APPROVAL = "ready_for_quick_approval"
    MANDATORY_REVIEW = "mandatory_review"
    HOLD_VERIFY_PRESCRIBER = "hold_verify_prescriber"


class EvidenceSpan(BaseModel):
    page: int = 1
    start: int
    end: int
    text: str
    bbox: Optional[List[float]] = None  # [x0, y0, x1, y1]


class TextEntity(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    text: str
    entity_type: EntityType
    assertion: AssertionType = AssertionType.PRESENT
    confidence: float = 1.0
    evidence: EvidenceSpan


class CodeCandidate(BaseModel):
    code_system: str = "ICD-10-CM"
    code_system_version: Optional[str] = None  # edition, e.g. "FY2027"
    code: str
    billable: Optional[bool] = None
    title: str
    rank: int = 1
    confidence: float
    evidence_spans: List[EvidenceSpan] = []
    rationale: str = ""
    rule_flags: List[str] = []
    alternatives: List[Dict[str, Any]] = []
    clinician_query: Optional[str] = None  # ACDIS/AHIMA compliant query suggestion (BR-012)
    status: CodingStatus = CodingStatus.NEEDS_REVIEW
    confidence_features: Dict[str, float] = {}  # retrieval, self_consistency, ocr, ... (C5 inputs)
    confidence_calibrated: bool = False          # True only when a fitted calibrator was applied (C5)
    # How the candidate was found: exact_* / fts_* / fuzzy_char (lexical), embedding, llm_rewrite.
    # embedding and llm_rewrite codes are review-only (confidence <= 0.85, never auto-confirmed).
    match_type: Optional[str] = None


class GuidelineEvidence(BaseModel):
    """An ICD-10-CM Official Coding Guidelines passage a rule cited (display only, ADR 0005)."""
    section_id: str
    heading: str
    page: Optional[int] = None
    text: str
    cited_by: str                   # the mapping key that cited it (EXCLUDES1, diabetes_type_default, ...)
    edition: Optional[str] = None


class CodedDiagnosis(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    documented_text: str
    concept_text: Optional[str] = None  # documented_text minus assertion trigger ("No pneumonia" -> "pneumonia")
    entity_type: str = "diagnosis"  # diagnosis | symptom (ICD chapter 18 R-codes)
    assertion: AssertionType = AssertionType.PRESENT
    assertion_trigger: Optional[str] = None
    is_primary: bool = False
    sequence: Optional[int] = None  # coding sequence (1 = principal / first-listed), C3
    codes: List[CodeCandidate] = []
    additional_codes: List[CodeCandidate] = []  # codes required alongside codes[0] ('use additional code')
    query: Optional[Dict[str, Any]] = None  # structured non-leading clinician query (C6)
    companion_query: Optional[Dict[str, Any]] = None  # query for missing 'use additional / code first' information
    crosswalks: Dict[str, Any] = {}  # icd11 / snomed_ct mappings (C6), review required
    evidence: List[EvidenceSpan] = []
    rule_flags: List[str] = []
    status: CodingStatus = CodingStatus.NEEDS_REVIEW
    guideline_evidence: List[GuidelineEvidence] = []   # OCG passages cited by rules (display only, ADR 0005)
    explanation: Optional[Dict[str, Any]] = None        # grounded LLM explanation (ADR 0005); never changes codes


class DoseInfo(BaseModel):
    value: Optional[float] = None
    unit: Optional[str] = None
    raw_text: Optional[str] = None


class LineDisposition(BaseModel):
    """What happened to one input line (DoD-3, I14): used, ignored with a reason, or flagged."""
    start: int
    end: int
    status: Literal["used", "ignored", "flagged"]
    reason: str


class LabValue(BaseModel):
    """One laboratory result as written in the note (src/nlp/labs.py, ADR 0007). `value` is in `unit`; it is None when
    the result could not be read safely, and `flags` says why. Never the source of a diagnosis code."""
    analyte: str
    display: str
    raw_value: str
    value: Optional[float] = None
    unit: Optional[str] = None               # canonical unit of `value`
    unit_read_as: Optional[str] = None       # the unit the written number was read in
    unit_source: str = "documented"          # documented | inferred | not_needed | not_recognised | missing
    comparator: Optional[str] = None         # "<" or ">" when the result was written as a limit
    ref_low: Optional[float] = None          # reference range written next to the result
    ref_high: Optional[float] = None
    context: Optional[str] = None            # glucose: random | fasting | after_meal
    used: bool = False                       # usable by the safety checks
    flags: List[str] = []                    # unit_inferred, unit_unclear, implausible, conflicting_values, previous ...
    evidence: EvidenceSpan


class AllergyRecord(BaseModel):
    substance: str
    reaction: Optional[str] = None
    severity: Optional[str] = None   # mild | moderate | severe (as documented; never inferred)
    evidence: Optional[EvidenceSpan] = None


class CoveredAlert(BaseModel):
    """A finding shown inside another alert (ADR 0007, D4 and D5). It keeps its own rule, severity and source."""
    kind: str = "issue"                 # issue: same clinical issue | high_alert: the drug's ISMP flag
    rule_id: Optional[str] = None
    alert_type: AlertType
    severity: AlertSeverity
    title: str
    message: str = ""
    drugs: List[str] = []
    source_reference: str = ""
    action_required: bool = True


class SafetyAlert(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    alert_type: AlertType
    severity: AlertSeverity
    title: str
    message: str
    implicated_drugs: List[str] = []
    implicated_conditions: List[str] = []
    clinical_rationale: str
    source_reference: str
    action_required: bool = True
    override_reason: Optional[str] = None
    evidence: List[EvidenceSpan] = []   # source quotes of the implicated medication lines (KG-005: merged)
    rule_id: Optional[str] = None       # the source rule (e.g. DDI-C05, allergy:direct:penicillin); BRU-4 merge guard
    issue: Optional[str] = None         # the named clinical issue (hyperkalaemia, bleeding, renal:<drug> ...), ADR 0007
    lab_evidence: List[EvidenceSpan] = []   # source quotes of the lab values the alert rests on
    covers: List[CoveredAlert] = []     # every finding this alert stands for, when it stands for more than itself

    def covered_text(self) -> str:
        """The covered findings as one line of text (FHIR, CDS cards); empty when the alert stands only for itself."""
        return "" if not self.covers else " Covered findings: " + "; ".join(
            f"{c.title} [{c.alert_type.value}, {c.severity.value}, {c.source_reference}]" for c in self.covers) + "."


class NormalizedMedication(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    raw_text: str
    extracted_brand: Optional[str] = None
    generic_name: str
    rxnorm_cui: Optional[str] = None
    ingredient_rxcuis: List[str] = []  # RxNorm IN rxcuis (for interaction lookup)
    atc_code: Optional[str] = None
    strength: Optional[str] = None
    dose_form: Optional[str] = None
    route: Optional[str] = None  # None when neither written nor implied by an oral form
    dose: DoseInfo = Field(default_factory=DoseInfo)  # strength per unit as written (value + unit)
    units_per_dose: Optional[float] = None  # e.g. "2 tabs" -> 2.0; None when not written
    frequency: Optional[str] = None  # None when not written (never defaulted, BR-004)
    frequency_standardized: Optional[str] = None  # e.g., "BID" -> "Twice daily"
    doses_per_day: Optional[float] = None  # None when not computable (missing / plain PRN)
    daily_units: Optional[float] = None  # schedules like 2-0-1 -> 3 units/day
    timing: Optional[Dict[str, Any]] = None  # FHIR Timing.repeat
    duration_days: Optional[int] = None
    quantity: Optional[int] = None
    is_prn: bool = False
    instructions: Optional[str] = None
    confidence: float = 1.0
    evidence: List[EvidenceSpan] = []
    indication_check: IndicationStatus = IndicationStatus.UNKNOWN
    matched_indication: Optional[str] = None
    matched_diagnosis_id: Optional[str] = None
    alerts: List[SafetyAlert] = []
    parse_flags: List[str] = []  # missing_dose, missing_frequency, unresolved_drug, dose_unit_unverifiable, ...
    normalization_candidates: List[Dict[str, Any]] = []  # fuzzy matches that need confirmation (FR-204)
    risk_class: List[str] = []  # e.g. high_alert, controlled (BRU-6)


class TreatmentPlan(BaseModel):
    medications: List[NormalizedMedication] = []
    investigations: List[str] = []
    procedures: List[str] = []
    lifestyle_advice: List[str] = []
    follow_up_interval: Optional[str] = None
    guideline_alignment: str = "concordant"
    references: List[str] = []


class OverrideReasonCode(str, Enum):
    BENEFIT_OUTWEIGHS_RISK = "benefit_outweighs_risk"
    PATIENT_PREVIOUSLY_TOLERATED = "patient_previously_tolerated"
    MONITORING_IN_PLACE = "monitoring_in_place"
    DOSE_VERIFIED_WITH_PRESCRIBER = "dose_verified_with_prescriber"
    ALERT_NOT_CLINICALLY_APPLICABLE = "alert_not_clinically_applicable"
    OTHER = "other"


class OverrideReason(BaseModel):
    """Per-alert override (BRU-4): a reason code plus a non-empty clinical justification."""
    reason_code: OverrideReasonCode
    justification: str

    @field_validator("justification")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("justification must be non-empty")
        return v.strip()


class ReviewAction(BaseModel):
    reviewer_id: Optional[str] = None    # set by the server from the authenticated token (D2); body value ignored
    reviewer_role: Optional[str] = None  # must be one of the reviewer's token roles
    action: str         # accept, edit, reject, hold
    timestamp: datetime = Field(default_factory=_utcnow)
    modified_codes: Optional[List[Dict[str, Any]]] = None
    modified_medications: Optional[List[Dict[str, Any]]] = None
    override_reasons: Dict[str, OverrideReason] = {}  # alert_id -> reason (BRU-4)
    comments: Optional[str] = None  # general notes; never satisfies BRU-4


class PipelineResult(BaseModel):
    document_id: str
    encounter_id: Optional[str] = None
    patient_id: Optional[str] = None
    created_at: datetime = Field(default_factory=_utcnow)
    date_of_service: Optional[str] = None          # ISO date the ICD edition was chosen by (None: not documented)
    date_of_service_source: Optional[str] = None   # submitted | document_text
    versions: Dict[str, str] = {}
    overall_status: OverallStatus = OverallStatus.MANDATORY_REVIEW
    diagnoses: List[CodedDiagnosis] = []
    medications: List[NormalizedMedication] = []
    allergies: List[str] = []                 # documented allergen substances
    allergy_records: List[AllergyRecord] = []
    allergy_status: str = "not_documented"    # documented | nkda | not_documented
    vitals_labs: Dict[str, Any] = {}
    labs: List[LabValue] = []                 # every lab value found, usable or not, with its flags (ADR 0007)
    treatment: TreatmentPlan = Field(default_factory=TreatmentPlan)
    safety_alerts: List[SafetyAlert] = []
    clinician_queries: List[str] = []
    routing_reasons: List[str] = []  # why overall_status was chosen (FSD §3.8)
    review_flags: List[str] = []
    line_accounting: List[LineDisposition] = []   # every non-blank input line: used / ignored (reason) / flagged (I14)
    excluded_text_spans: List[EvidenceSpan] = []  # instruction-like text kept out of extraction (C7), shown to reviewers  # document-level reasons a human must look (e.g. allergy_status_not_documented)
    raw_text: str = ""
    normalized_text: str = ""
    knowledge_base_notice: Optional[str] = None   # set while the knowledge base is development-class (G3)
    disclaimer: str = "Clinical Decision Support only. Requires review and verification by a licensed professional before entry into medical records or claims."
