"""
HL7 CDS Hooks Engine (EHR Real-Time Clinical Decision Support)
Complies with FSD §4 (CDS Hooks standard), §6 and BRD §8.3, §8.5.
Provides standard CDS Hooks Discovery (/cds-services) and Order-Select/Order-Sign execution endpoints.
Directly compatible with Epic, Cerner, and SMART on FHIR EHR platforms.
"""

from typing import Dict, List, Any, Optional
from pydantic import BaseModel, Field
import uuid

from src.schemas.canonical import AlertSeverity
from src.safety.ddi_checker import DDIChecker
from src.safety.allergy_checker import AllergyChecker
from src.safety.dose_checker import DoseAndContraindicationChecker
from src.safety.indication_checker import IndicationChecker
from src.nlp.labs import extract_labs, labs_to_vitals
from src.nlp.med_parser import MedicationParser
from src.safety.lab_checks import LabChecks
from src.safety.merge import finalize_alerts
from src.schemas.canonical import CodedDiagnosis


class CDSSource(BaseModel):
    label: str
    url: Optional[str] = None
    icon: Optional[str] = None


class CDSSuggestion(BaseModel):
    label: str
    uuid: str = Field(default_factory=lambda: str(uuid.uuid4()))
    actions: List[Dict[str, Any]] = []


class CDSCard(BaseModel):
    uuid: str = Field(default_factory=lambda: str(uuid.uuid4()))
    summary: str
    detail: str
    indicator: str  # "info", "warning", "critical"
    source: CDSSource
    suggestions: List[CDSSuggestion] = []
    selectionBehavior: Optional[str] = "at-most-one"
    links: List[Dict[str, str]] = []


class CDSServiceDefinition(BaseModel):
    id: str
    hook: str
    title: str
    description: str
    prefetch: Dict[str, str] = {}


class CDSHooksDiscoveryResponse(BaseModel):
    services: List[CDSServiceDefinition]


class CDSHookRequest(BaseModel):
    hook: str
    hookInstance: str
    fhirServer: Optional[str] = None
    context: Dict[str, Any] = {}
    prefetch: Dict[str, Any] = {}


class CDSHooksEngine:
    def __init__(self):
        self.ddi_checker = DDIChecker()
        self.allergy_checker = AllergyChecker()
        self.dose_checker = DoseAndContraindicationChecker()
        self.indication_checker = IndicationChecker()
        self.med_parser = MedicationParser()

    def get_discovery(self) -> CDSHooksDiscoveryResponse:
        """Returns the CDS Hooks discovery catalog for EHR integration."""
        return CDSHooksDiscoveryResponse(services=[
            CDSServiceDefinition(
                id="medication-prescribe",
                hook="order-select",
                title="AI Medication Safety & Indication Intelligence",
                description="Real-time clinical decision support evaluating drug-drug interactions, renal contraindications, allergies, and diagnosis consistency.",
                prefetch={
                    "patient": "Patient/{{context.patientId}}",
                    "conditions": "Condition?patient={{context.patientId}}&clinical-status=active",
                    "medications": "MedicationRequest?patient={{context.patientId}}&status=active"
                }
            )
        ])

    def evaluate_hook(self, request: CDSHookRequest) -> List[CDSCard]:
        """
        Executes real-time safety evaluation when clinician orders a drug in EHR.
        """
        cards: List[CDSCard] = []
        context = request.context
        prefetch = request.prefetch

        # 1. Parse Draft / Selected Orders
        draft_orders = context.get("draftOrders", {})
        draft_entries = draft_orders.get("entry", []) if isinstance(draft_orders, dict) else []

        med_strings = []
        for entry in draft_entries:
            res = entry.get("resource", {})
            if res.get("resourceType") == "MedicationRequest":
                med_code = res.get("medicationCodeableConcept", {})
                name = med_code.get("text") or (med_code.get("coding", [{}])[0].get("display"))
                if name:
                    med_strings.append(name)

        # Fallback to direct context text
        if not med_strings and context.get("medication"):
            med_strings.append(context.get("medication"))

        # Parse existing active medications from prefetch
        active_meds = prefetch.get("medications", {}).get("entry", [])
        for entry in active_meds:
            res = entry.get("resource", {})
            med_code = res.get("medicationCodeableConcept", {})
            name = med_code.get("text") or (med_code.get("coding", [{}])[0].get("display"))
            if name and name not in med_strings:
                med_strings.append(name)

        # Parse active patient conditions from prefetch
        active_conditions = prefetch.get("conditions", {}).get("entry", [])
        diag_objects = []
        for entry in active_conditions:
            res = entry.get("resource", {})
            cond_code = res.get("code", {})
            c_text = cond_code.get("text") or (cond_code.get("coding", [{}])[0].get("display", ""))
            if c_text:
                diag_objects.append(CodedDiagnosis(documented_text=c_text))

        # Parse patient allergies from prefetch
        allergies = context.get("allergies", [])
        egfr = context.get("egfr")

        # Parse all into NormalizedMedication objects
        normalized_meds = []
        for m_str in med_strings:
            parsed = self.med_parser.parse_line(m_str)
            if parsed:
                normalized_meds.append(parsed)

        # Run Safety Engines
        ddi_alerts = self.ddi_checker.check_interactions(normalized_meds)
        allergy_alerts = self.allergy_checker.check_allergies(normalized_meds, allergies)
        vitals, labs = {}, extract_labs("\n".join(str(x) for x in context.get("labs") or []))
        labs_to_vitals(labs, vitals)
        if egfr is not None:
            vitals["egfr"] = egfr
        dose_alerts = self.dose_checker.check_all(normalized_meds, diag_objects, vitals)
        lab_alerts = LabChecks().run(normalized_meds, diag_objects, vitals, labs)[0]

        all_alerts = finalize_alerts(ddi_alerts + allergy_alerts + dose_alerts + lab_alerts, normalized_meds)

        # Convert alerts to CDS Cards
        for alert in all_alerts:
            # Indicator mapping: contraindicated -> critical, major -> warning, moderate -> info
            indicator_map = {
                AlertSeverity.CONTRAINDICATED: "critical",
                AlertSeverity.MAJOR: "warning",
                AlertSeverity.MODERATE: "info",
                AlertSeverity.MINOR: "info",
                AlertSeverity.INFO: "info",      # severity not graded (fixes-6)
            }
            ind = indicator_map.get(alert.severity, "warning")

            card = CDSCard(
                summary=alert.title,
                detail=f"{alert.message} Rationale: {alert.clinical_rationale}" + alert.covered_text(),
                indicator=ind,
                source=CDSSource(
                    label=alert.source_reference,
                    url="https://www.fda.gov/drugs"
                ),
                suggestions=[
                    CDSSuggestion(
                        label=f"Review alternative therapy for {', '.join(alert.implicated_drugs)}"
                    )
                ]
            )
            cards.append(card)

        return cards
