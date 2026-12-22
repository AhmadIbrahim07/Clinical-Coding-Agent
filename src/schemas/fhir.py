"""
FHIR R4 Mapping & Exporter
Complies with FSD §5.2 and BRD §8.5.
Produces standard HL7 FHIR R4 JSON Bundles for interoperability with EHR/HIS systems.
"""

import base64
import hashlib
import re
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime, timezone
import uuid
import json
from src.schemas.canonical import (
    PipelineResult, CodedDiagnosis, NormalizedMedication, SafetyAlert, AssertionType, CodingStatus,
    AllergyRecord
)
from src.config import settings


from src.nlp.units import UCUM_CODE
from src.safety.interaction_sources import NOT_GRADED_LABEL

# SNOMED CT route concepts (Route of administration value set)
ROUTE_SNOMED = {
    "oral": ("26643006", "Oral route"),
    "sublingual": ("37161004", "Sublingual route"),
    "intravenous": ("47625008", "Intravenous route"),
    "intramuscular": ("78421000", "Intramuscular route"),
    "subcutaneous": ("34206005", "Subcutaneous route"),
    "topical": ("6064005", "Topical route"),
    "inhalation": ("447694001", "Respiratory tract route"),
    "rectal": ("37839007", "Rectal route"),
}

_CLINICAL_DISPLAY = {"active": "Active", "inactive": "Inactive", "resolved": "Resolved"}

# RB-47: FHIR R4 id datatype (http://hl7.org/fhir/R4/datatypes.html#id). Resource ids are built from values a
# client may send (document_id, patient_id, encounter_id), so every id is made valid at the end of the build.
_FHIR_ID = re.compile(r"[A-Za-z0-9\-.]{1,64}")
_FULLURL_NS = uuid.UUID("2b0d8f5e-6c1a-4f43-9a57-3e1c9d0b7a21")   # fixed namespace for fullUrl UUIDs (uuid5)
_ID_SYSTEMS = {"Patient": "urn:clinical-agent:patient-id", "Encounter": "urn:clinical-agent:encounter-id"}


def fhir_id(raw: str) -> str:
    """A valid FHIR id for raw: raw itself when it already is one; otherwise its readable part (invalid characters
    replaced, at most 31 characters) plus 32 hex characters of the SHA-256 of the whole value. Deterministic, at
    most 64 characters, and never equal to a look-alike valid id (the digest is appended)."""
    if _FHIR_ID.fullmatch(raw):
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    head = re.sub(r"[^A-Za-z0-9\-.]+", "-", raw)[:31].strip("-.")
    return f"{head}-{digest}" if head else digest


def full_url(resource_type: str, resource_id: str) -> str:
    """The bundle fullUrl of a resource: a urn:uuid with a real UUID (RFC 4122 v5 of type/id), as FHIR requires."""
    return f"urn:uuid:{uuid.uuid5(_FULLURL_NS, f'{resource_type}/{resource_id}')}"


def _replace_refs(obj: Any, mapping: Dict[str, str]) -> Any:
    if isinstance(obj, dict):
        return {k: (mapping.get(v, v) if k == "reference" and isinstance(v, str) else _replace_refs(v, mapping))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_replace_refs(x, mapping) for x in obj]
    return obj


def _finalise_ids(entries: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Every resource id made valid (fhir_id), every fullUrl a real urn:uuid (full_url), every reference rewritten
    to match. A Patient / Encounter id changed this way keeps the value the client sent in an identifier; the
    DocumentReference already carries the document id in its identifier."""
    mapping: Dict[str, str] = {}
    for e in entries:
        res = e["resource"]
        rt, raw = res["resourceType"], str(res.get("id") or "")
        rid = fhir_id(raw) if raw else str(uuid.uuid4())
        if rid != raw:
            res["id"] = rid
            if rt in _ID_SYSTEMS and raw:
                res["identifier"] = [{"system": _ID_SYSTEMS[rt], "value": raw}] + list(res.get("identifier", []))
        url = full_url(rt, rid)
        mapping[e["fullUrl"]] = url
        e["fullUrl"] = url
    return _replace_refs(entries, mapping)
_VERIFICATION_DISPLAY = {"confirmed": "Confirmed", "provisional": "Provisional", "unconfirmed": "Unconfirmed"}


def _icd_catalog():
    from src.terminology.loader import get_icd_catalog
    return get_icd_catalog()


def condition_export_status(diag: CodedDiagnosis) -> Optional[Tuple[str, str]]:
    """
    (clinicalStatus, verificationStatus) for a diagnosis, or None if it must not be
    exported as a Condition (A2, BRU-2, BR-006, BR-015):
    - present                    -> active, provisional (AI output; confirmed only after review)
    - possible (policy codes it) -> active, provisional
    - historical                 -> inactive, provisional
    - absent / family / hypothetical / conditional / uncertain-not-coded -> not exported
      (family history belongs in FamilyMemberHistory, not yet implemented)
    - suggested_not_documented   -> not exported until a clinician confirms it
    """
    if diag.status == CodingStatus.SUGGESTED_NOT_DOCUMENTED:
        return None
    if diag.assertion == AssertionType.PRESENT:
        return "active", "provisional"
    if diag.assertion == AssertionType.POSSIBLE:
        if settings.UNCERTAIN_DIAGNOSIS_POLICY == "code_as_confirmed" and diag.codes:
            return "active", "provisional"
        return None
    if diag.assertion == AssertionType.HISTORICAL:
        return "inactive", "provisional"
    return None


_LOINC = None


def _loinc_map() -> Dict[str, Any]:
    """LOINC / UCUM map for Observations (data/terminologies/loinc_observations.json, cited there)."""
    global _LOINC
    if _LOINC is None:
        with open(settings.TERMINOLOGY_DIR / "loinc_observations.json", encoding="utf-8") as f:
            _LOINC = json.load(f)["observations"]
    return _LOINC


_AI_TAG = {"tag": [{"system": "http://hl7.org/fhir/StructureDefinition/meta-tag",
                    "code": "AI-generated-pending-review", "display": "AI-Generated, Pending Review"}]}


def _quantity(value: float, spec: Dict[str, Any]) -> Dict[str, Any]:
    v = int(value) if float(value).is_integer() else value
    return {"value": v, "unit": spec["unit_display"], "system": "http://unitsofmeasure.org", "code": spec["unit"]}


def _code(spec: Dict[str, Any]) -> Dict[str, Any]:
    cc: Dict[str, Any] = {"text": spec["display"]}
    if spec.get("loinc"):
        cc["coding"] = [{"system": "http://loinc.org", "code": spec["loinc"], "display": spec["display"]}]
    return cc


def build_observations(vitals: Dict[str, Any], patient_ref: str, encounter_ref: str, doc_ref: str,
                       date_of_service: Optional[str]) -> List[Dict[str, Any]]:
    """Vitals / labs -> FHIR R4 Observations (F3). Only values the document states (or the system
    derived, marked as such); nothing is defaulted. Status stays preliminary until review."""
    spec = _loinc_map()
    items: List[Tuple[str, Dict[str, Any], Dict[str, Any]]] = []   # (key, spec, value part)
    if "bp_systolic" in vitals and "bp_diastolic" in vitals:
        comps = [{"code": _code(c), "valueQuantity": _quantity(vitals[k], c)}
                 for k, c in spec["bp"]["components"].items()]
        items.append(("bp", spec["bp"], {"component": comps}))
    for key in ("heart_rate", "respiratory_rate", "temperature_c", "spo2", "weight_kg", "height_cm", "hba1c"):
        if vitals.get(key) is not None:
            items.append((key, spec[key], {"valueQuantity": _quantity(vitals[key], spec[key])}))
    inferred = vitals.get("units_inferred", [])
    if vitals.get("creatinine") is not None and "creatinine" not in inferred:
        unit = str(vitals.get("creatinine_unit", "")).replace("µ", "u").replace("μ", "u")
        key = "creatinine_umol_l" if "mol" in unit else "creatinine_mg_dl" if "mg" in unit else None
        if key:                                  # a creatinine without a unit is not exported as a quantity
            items.append((key, spec[key], {"valueQuantity": _quantity(vitals["creatinine"], spec[key])}))
    if vitals.get("egfr") is not None:
        s = dict(spec["egfr"])
        derived = vitals.get("egfr_source") == "calculated_ckd_epi_2021"
        s["display"] = "eGFR (calculated, CKD-EPI 2021)" if derived else "eGFR (as documented)"
        items.append(("egfr", s, {"valueQuantity": _quantity(vitals["egfr"], s)}))

    out = []
    for key, s, value in items:
        oid = f"observation-{uuid.uuid4()}"
        res: Dict[str, Any] = {
            "resourceType": "Observation", "id": oid, "meta": _AI_TAG, "status": "preliminary",
            "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category",
                                      "code": s["category"],
                                      "display": "Vital Signs" if s["category"] == "vital-signs" else "Laboratory"}]}],
            "code": _code(s), "subject": {"reference": patient_ref}, "encounter": {"reference": encounter_ref},
            "derivedFrom": [{"reference": doc_ref}], **value}
        if date_of_service:
            res["effectiveDateTime"] = date_of_service
        if key == "egfr" and vitals.get("egfr_source") == "calculated_ckd_epi_2021":
            res["note"] = [{"text": "Calculated by the system from creatinine, age and sex (CKD-EPI 2021)."}]
        if key in inferred:
            res.setdefault("note", []).append({"text": "Unit not written; inferred because only one unit is plausible."})
        if key == "temperature_c" and vitals.get("temperature_unit_assumed"):
            res.setdefault("note", []).append({"text": f"Unit not written; read as {vitals['temperature_unit_assumed']}."})
        out.append({"fullUrl": f"urn:uuid:{oid}", "resource": res})
    return out


def build_fhir_bundle(result: PipelineResult, patient_id: str = "patient-1", encounter_id: str = "encounter-1",
                      date_of_service: Optional[str] = None) -> Dict[str, Any]:
    """
    Assembles a FHIR R4 Collection/Transaction Bundle containing:
    - Patient
    - Encounter
    - Condition (Diagnoses with ICD-10-CM codes)
    - MedicationRequest (Drugs with RxNorm/ATC codes and dosageInstruction)
    - AllergyIntolerance
    - DetectedIssue (Safety alerts & DDI)
    - CarePlan (Treatment plan & lifestyle advice)
    - Provenance (AI pipeline versioning and audit trail)
    """
    bundle_id = str(uuid.uuid4())
    timestamp = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    entries: List[Dict[str, Any]] = []

    # 1. Patient Resource
    patient_res = {
        "fullUrl": f"urn:uuid:patient-{patient_id}",
        "resource": {
            "resourceType": "Patient",
            "id": patient_id,
            "meta": {"tag": [{"system": "http://terminology.hl7.org/CodeSystem/v3-ObservationValue", "code": "SUBJ"}]},
            "active": True
        }
    }
    entries.append(patient_res)

    # 2. Encounter Resource
    encounter_res = {
        "fullUrl": f"urn:uuid:encounter-{encounter_id}",
        "resource": {
            "resourceType": "Encounter",
            "id": encounter_id,
            "status": "finished",
            "class": {
                "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                "code": "AMB",
                "display": "ambulatory"
            },
            "subject": {"reference": f"urn:uuid:patient-{patient_id}"}
        }
    }
    entries.append(encounter_res)

    # 2b. DocumentReference: the analysed text (evidence offsets refer to it) - F3
    doc_ref_url = f"urn:uuid:documentreference-{result.document_id}"
    entries.append({"fullUrl": doc_ref_url, "resource": {
        "resourceType": "DocumentReference", "id": f"documentreference-{result.document_id}",
        "identifier": [{"system": "urn:clinical-agent:document-id", "value": result.document_id}],
        "status": "current", "docStatus": "preliminary",
        "type": {"text": "Prescription / clinical note (text as analysed)"},
        "subject": {"reference": f"urn:uuid:patient-{patient_id}"},
        "context": {"encounter": [{"reference": f"urn:uuid:encounter-{encounter_id}"}]},
        "content": [{"attachment": {"contentType": "text/plain; charset=utf-8",
                                    "data": base64.b64encode(result.raw_text.encode("utf-8")).decode("ascii")}}]}})

    # 2c. Observations (vitals / labs with LOINC) - F3
    entries.extend(build_observations(result.vitals_labs, f"urn:uuid:patient-{patient_id}",
                                      f"urn:uuid:encounter-{encounter_id}", doc_ref_url, date_of_service))

    # 3. Conditions (Diagnoses)
    condition_references = []
    exported_condition_ids = set()
    ordered = sorted(result.diagnoses, key=lambda d: d.sequence if d.sequence is not None else 10_000)
    for diag in ordered:
        export = condition_export_status(diag)
        if export is None:
            continue
        clinical_code, verification_code = export
        # Use top code if available
        top_code = diag.codes[0] if diag.codes else None
        icd_system = ("http://hl7.org/fhir/sid/icd-10" if top_code and top_code.code_system == "ICD-10"
                      else "http://hl7.org/fhir/sid/icd-10-cm")
        cond_id = f"condition-{diag.id}"
        codings = []
        if top_code:
            codings.append({
                "system": icd_system,
                "version": top_code.code_system_version,
                "code": top_code.code,
                "display": top_code.title
            })
            snomed = (_icd_catalog().get_code(top_code.code) or {}).get("snomed_ct")
            if snomed:
                codings.append({"system": "http://snomed.info/sct", "code": snomed})

        condition_res = {
            "fullUrl": f"urn:uuid:{cond_id}",
            "resource": {
                "resourceType": "Condition",
                "id": cond_id,
                "meta": {
                    "tag": [{
                        "system": "http://hl7.org/fhir/StructureDefinition/meta-tag",
                        "code": "AI-generated-pending-review",
                        "display": "AI-Generated, Pending Clinician Review"
                    }]
                },
                "clinicalStatus": {
                    "coding": [{
                        "system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                        "code": clinical_code,
                        "display": _CLINICAL_DISPLAY[clinical_code]
                    }]
                },
                "verificationStatus": {
                    "coding": [{
                        "system": "http://terminology.hl7.org/CodeSystem/condition-ver-status",
                        "code": verification_code,
                        "display": _VERIFICATION_DISPLAY[verification_code]
                    }]
                },
                "code": {
                    "coding": codings,
                    "text": diag.documented_text
                },
                "subject": {"reference": f"urn:uuid:patient-{patient_id}"},
                "encounter": {"reference": f"urn:uuid:encounter-{encounter_id}"},
                "note": [{"text": f"Rule flags: {', '.join(diag.rule_flags)}"} if diag.rule_flags else {"text": "AI suggested"}]
            }
        }
        entries.append(condition_res)
        condition_references.append(f"urn:uuid:{cond_id}")
        exported_condition_ids.add(diag.id)

        # Codes required alongside the primary code ('use additional code', C3), e.g. N18.30 with E11.22
        for extra in diag.additional_codes:
            extra_id = f"condition-{diag.id}-{extra.code.replace('.', '')}"
            extra_res = json.loads(json.dumps(condition_res))
            extra_res["fullUrl"] = f"urn:uuid:{extra_id}"
            extra_res["resource"]["id"] = extra_id
            extra_res["resource"]["code"]["coding"] = [{
                "system": icd_system, "version": extra.code_system_version, "code": extra.code, "display": extra.title}]
            extra_res["resource"]["note"] = [{"text": f"Additional code paired with {top_code.code if top_code else ''}: {extra.rationale}"}]
            entries.append(extra_res)

    # 4. MedicationRequests
    med_references = []
    for med in result.medications:
        med_id = f"medrequest-{med.id}"
        codings = []
        if med.rxnorm_cui:
            codings.append({
                "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                "code": med.rxnorm_cui,
                "display": med.generic_name
            })
        if med.atc_code:
            codings.append({
                "system": "http://www.whocc.no/atc",
                "code": med.atc_code,
                "display": med.generic_name
            })

        dosage: Dict[str, Any] = {"text": med.raw_text}
        timing: Dict[str, Any] = {}
        if med.frequency_standardized:
            timing["code"] = {"text": med.frequency_standardized}
        if med.timing:
            timing["repeat"] = dict(med.timing)
        if med.duration_days:
            timing.setdefault("repeat", {})["boundsDuration"] = {
                "value": med.duration_days, "unit": "d", "system": "http://unitsofmeasure.org", "code": "d"}
        if timing:
            dosage["timing"] = timing  # absent when frequency was not documented (never defaulted)
        if med.is_prn:
            dosage["asNeededBoolean"] = True
        if med.route:
            route_code = ROUTE_SNOMED.get(med.route)
            route_cc: Dict[str, Any] = {"text": med.route}
            if route_code:
                route_cc["coding"] = [{"system": "http://snomed.info/sct", "code": route_code[0], "display": route_code[1]}]
            dosage["route"] = route_cc
        if med.dose.value is not None and med.dose.unit:
            qty = med.dose.value * (med.units_per_dose or 1)
            dosage["doseAndRate"] = [{
                "doseQuantity": {
                    "value": qty,
                    "unit": med.dose.unit,
                    "system": "http://unitsofmeasure.org",
                    "code": UCUM_CODE.get(med.dose.unit, med.dose.unit)
                }
            }]

        med_res = {
            "fullUrl": f"urn:uuid:{med_id}",
            "resource": {
                "resourceType": "MedicationRequest",
                "id": med_id,
                "meta": {
                    "tag": [{
                        "system": "http://hl7.org/fhir/StructureDefinition/meta-tag",
                        "code": "AI-generated-pending-review",
                        "display": "AI-Generated, Pending Review"
                    }]
                },
                "status": "draft",
                "intent": "proposal",
                "medicationCodeableConcept": {
                    "coding": codings,
                    "text": med.generic_name
                },
                "subject": {"reference": f"urn:uuid:patient-{patient_id}"},
                "encounter": {"reference": f"urn:uuid:encounter-{encounter_id}"},
                "dosageInstruction": [dosage]
            }
        }
        # reasonReference only to the exported Condition that actually matched the indication
        if med.matched_diagnosis_id and med.matched_diagnosis_id in exported_condition_ids:
            med_res["resource"]["reasonReference"] = [
                {"reference": f"urn:uuid:condition-{med.matched_diagnosis_id}"}]

        entries.append(med_res)
        med_references.append(f"urn:uuid:{med_id}")

    # 5. DetectedIssue (Safety Alerts)
    for alert in result.safety_alerts:
        issue_id = f"issue-{alert.id}"
        severity_map = {
            "contraindicated": "high",
            "major": "high",
            "moderate": "moderate",
            "minor": "low",
            "info": "low",          # R4 DetectedIssue.severity has no informational level (fixes-6)
        }
        issue_res = {
            "fullUrl": f"urn:uuid:{issue_id}",
            "resource": {
                "resourceType": "DetectedIssue",
                "id": issue_id,
                "status": "preliminary",
                "code": {
                    "coding": [{
                        "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                        "code": alert.alert_type.value,
                        "display": alert.title
                    }]
                },
                "severity": severity_map.get(alert.severity.value, "moderate"),
                "detail": (f"{NOT_GRADED_LABEL} (informational, no action required). " if alert.severity.value == "info" else "")
                          + f"{alert.message}. Clinical Rationale: {alert.clinical_rationale} (Source: {alert.source_reference})" + alert.covered_text(),
                "identifiedDateTime": timestamp
            }
        }
        entries.append(issue_res)

    # 6. Allergies (AllergyIntolerance)
    ai_tag = {"tag": [{
        "system": "http://hl7.org/fhir/StructureDefinition/meta-tag",
        "code": "AI-generated-pending-review",
        "display": "AI-Generated, Pending Review"
    }]}
    records = list(result.allergy_records) or [
        AllergyRecord(substance=a) for a in result.allergies
    ]
    for rec in records:
        allergy_id = f"allergy-{uuid.uuid4()}"
        res = {
            "resourceType": "AllergyIntolerance",
            "id": allergy_id,
            "meta": ai_tag,
            "clinicalStatus": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-clinical",
                "code": "active", "display": "Active"}]},
            "verificationStatus": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification",
                "code": "unconfirmed", "display": "Unconfirmed"}]},
            "code": {"text": rec.substance},
            "patient": {"reference": f"urn:uuid:patient-{patient_id}"}
        }
        if rec.severity == "severe":
            res["criticality"] = "high"
        if rec.reaction:
            reaction = {"manifestation": [{"text": rec.reaction}]}
            if rec.severity in ("mild", "moderate", "severe"):
                reaction["severity"] = rec.severity
            res["reaction"] = [reaction]
        entries.append({"fullUrl": f"urn:uuid:{allergy_id}", "resource": res})

    if not records and result.allergy_status == "nkda":
        allergy_id = f"allergy-{uuid.uuid4()}"
        entries.append({"fullUrl": f"urn:uuid:{allergy_id}", "resource": {
            "resourceType": "AllergyIntolerance",
            "id": allergy_id,
            "meta": ai_tag,
            "verificationStatus": {"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/allergyintolerance-verification",
                "code": "unconfirmed", "display": "Unconfirmed"}]},
            "code": {"coding": [{"system": "http://snomed.info/sct", "code": "409137002",
                                 "display": "No known drug allergy"}], "text": "NKDA"},
            "patient": {"reference": f"urn:uuid:patient-{patient_id}"}
        }})
    # allergy_status == "not_documented": no resource is emitted (absence is not "none").

    # 7. CarePlan (Treatment Plan)
    plan_id = f"careplan-{uuid.uuid4()}"
    activities = []
    for item in result.treatment.lifestyle_advice:
        activities.append({
            "detail": {
                "kind": "CommunicationRequest",
                "description": f"Lifestyle / Patient Advice: {item}",
                "status": "not-started"
            }
        })
    for item in result.treatment.investigations:
        activities.append({
            "detail": {
                "kind": "ServiceRequest",
                "description": f"Diagnostic Investigation: {item}",
                "status": "not-started"
            }
        })

    plan_res = {
        "fullUrl": f"urn:uuid:{plan_id}",
        "resource": {
            "resourceType": "CarePlan",
            "id": plan_id,
            "status": "draft",
            "intent": "proposal",
            "subject": {"reference": f"urn:uuid:patient-{patient_id}"},
            "activity": activities,
            "note": [{"text": f"Guideline alignment: {result.treatment.guideline_alignment}. Ref: {', '.join(result.treatment.references)}"}]
        }
    }
    entries.append(plan_res)

    # 8. Provenance Resource (AI generation & audit trail)
    prov_id = f"provenance-{uuid.uuid4()}"
    prov_res = {
        "fullUrl": f"urn:uuid:{prov_id}",
        "resource": {
            "resourceType": "Provenance",
            "id": prov_id,
            "target": [{"reference": f"urn:uuid:encounter-{encounter_id}"}],
            "recorded": timestamp,
            "entity": [{"role": "source", "what": {"reference": doc_ref_url}}],
            **({"reason": [{"text": result.knowledge_base_notice}]} if result.knowledge_base_notice else {}),
            "activity": {
                "coding": [{
                    "system": "http://terminology.hl7.org/CodeSystem/v3-DocumentCompletion",
                    "code": "incomplete",
                    "display": "AI-Generated - Pending Human Approval"
                }]
            },
            "agent": [{
                "type": {
                    "coding": [{
                        "system": "http://terminology.hl7.org/CodeSystem/provenance-participant-type",
                        "code": "author",
                        "display": "Author"
                    }]
                },
                "who": {
                    "display": f"AI Clinical Coding & Medication Intelligence Agent v{result.versions.get('pipeline', '1.0.0')}"
                }
            }],
            "signature": [{
                "type": [{
                    "system": "urn:iso-astm:E1762-95:2013",
                    "code": "1.2.840.10065.1.12.1.1",
                    "display": "Author's Signature"
                }],
                "when": timestamp,
                "who": {"display": "AI Decision Support Engine"}
            }]
        }
    }
    entries.append(prov_res)
    entries = _finalise_ids(entries)                  # RB-47: valid ids, real urn:uuid fullUrls, references kept

    bundle = {
        "resourceType": "Bundle",
        "id": bundle_id,
        **({"meta": {"tag": [{"system": "urn:clinical-agent:knowledge-base", "code": "development-knowledge-base",
                              "display": result.knowledge_base_notice}]}} if result.knowledge_base_notice else {}),
        "type": "collection",
        "timestamp": timestamp,
        "total": len(entries),
        "entry": entries
    }
    return bundle
