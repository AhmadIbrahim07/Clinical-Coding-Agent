"""
Master Clinical Pipeline Orchestrator
Complies with FSD §2 (Pipeline architecture) and BRD §5.1, §8.
Coordinates Ingestion -> Clinical NLP -> ICD Hybrid Coder -> Medication Safety -> Guideline RAG -> Audit -> Routing.
"""

import hashlib
import re
import json
import time
import uuid
from typing import Optional, Dict, Any, List
from datetime import datetime, timezone

from src.schemas.canonical import (
    PipelineResult, OverallStatus, AlertSeverity, CodingStatus, CodedDiagnosis
)
from src.nlp.document_checks import multiple_patients, other_scripts
from src.nlp.ner import ClinicalNER
from src.coding.retriever import ICDRetriever
from src.coding.reranker import CombinationResolver
from src.coding.selector import CandidateSelector
from src.coding import calibration, plausibility
from src.coding.rule_engine import ICDRuleEngine
from src.safety.indication_checker import IndicationChecker
from src.safety.ddi_checker import DDIChecker
from src.safety.interaction_sources import SEVERITY_RANK
from src.safety.merge import alerts_needing_override, merge_duplicate_alerts
from src.safety.allergy_checker import AllergyChecker
from src.safety.dose_checker import DoseAndContraindicationChecker
from src.safety.guideline_rag import GuidelineRAGEngine
from src.safety.clinical_checks import ClinicalChecks
from src.safety.lab_checks import LabChecks
from src.knowledge import runtime as kb_runtime
from src.nlp.service_date import extract_service_date
from src.terminology.crosswalk import Crosswalk
from src.audit.logger import get_audit_logger
from src.terminology.loader import get_icd_catalog
from src.config import settings
from src.nlp.text_utils import drug_ingredients

# Medication parse flags that put the whole document on hold (FSD §3.8, FR-204, BR-034).
HOLD_MED_FLAGS = ("unresolved_drug", "missing_dose", "missing_frequency", "dose_unit_unverifiable", "ocr_uncertain_token")
# Document flags that make the whole output unreliable (F7): medications / allergies may belong to different people.
HOLD_DOCUMENT_FLAGS = ("multiple_patients_suspected",)

# RB-56: ICD retrieval time budget. A mention not searched before the budget ran out carries BUDGET_FLAG
# (never coded, never confirmed, routes to review); its line is flagged with BUDGET_REASON.
BUDGET_FLAG = "not_coded_time_budget_exceeded"
BUDGET_REASON = "not_coded_time_budget_exceeded"
_DIAGNOSIS_LINE_REASONS = ("diagnosis", "unheaded_diagnosis_candidate")


KB_NOTICE = ("Development knowledge base (open sources, partly curated, pending pharmacist review): "
             "NOT FOR CLINICAL USE.")


def knowledge_base_label() -> str:
    if settings.KNOWLEDGE_BASE_CLASS == "licensed":
        return f"licensed: {settings.KNOWLEDGE_BASE_NAME}"
    if settings.KNOWLEDGE_BASE_CLASS == "pharmacist_reviewed":
        return f"pharmacist-reviewed: {settings.KNOWLEDGE_BASE_NAME} (US public sources; approved rules only)"
    return "development (open sources, not for clinical use)"


def knowledge_base_notice() -> Optional[str]:
    return None if settings.KNOWLEDGE_BASE_CLASS in ("licensed", "pharmacist_reviewed") else KB_NOTICE


def code_confidence_threshold(code: str, tenant=None) -> float:
    """Per-chapter threshold (BRU-5): longest matching prefix; tenant settings override globals."""
    table = tenant.code_confidence_thresholds if tenant is not None else settings.CODE_CONFIDENCE_THRESHOLDS
    best_len, best = -1, (tenant.confidence_high if tenant is not None else settings.CONFIDENCE_HIGH)
    for prefix, thr in table.items():
        if code.upper().startswith(prefix.upper()) and len(prefix) > best_len:
            best_len, best = len(prefix), thr
    return best


def _concept_key(d: CodedDiagnosis) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (d.concept_text or d.documented_text or "").lower()))


def flag_assertion_conflicts(diagnoses: List[CodedDiagnosis]) -> None:
    """RB-6: one condition documented both present and absent ("Scabies" and "No Scabies") is a
    contradiction a human must resolve. Both mentions get assertion_conflict (routes to review).
    Present vs historical / family / possible is not a contradiction."""
    absent = {_concept_key(d) for d in diagnoses if d.assertion.value == "absent"}
    present = {_concept_key(d) for d in diagnoses if d.assertion.value == "present"}
    both = (absent & present) - {""}
    for d in diagnoses:
        k = _concept_key(d)
        if k in both and d.assertion.value in ("absent", "present"):
            flag = f"assertion_conflict:{d.concept_text or d.documented_text}"
            if flag not in d.rule_flags:
                d.rule_flags.append(flag)


_NOT_CONTENT = {"with", "without", "of", "the", "and", "for", "lower", "upper", "unspecified", "other", "due"}


def shares_content_word(line: str, title: str) -> bool:
    """A retrieval-only candidate for an unheaded line must share a content word with it (fuzzy, so
    misspellings still match): nonsense + a generic head ("Zzqx syndrome") never borrows a code."""
    from rapidfuzz import fuzz
    from src.nlp.sentence_ner import GENERIC_HEADS
    words = [w for w in re.findall(r"[a-z]+", line.lower())
             if len(w) >= 3 and w not in GENERIC_HEADS and w not in _NOT_CONTENT]
    title_words = [t for t in re.findall(r"[a-z]+", title.lower()) if len(t) >= 3]
    return any(fuzz.ratio(w, t) >= 80 for w in words for t in title_words)


def retrieve_within_budget(retriever, diagnoses: List[CodedDiagnosis], catalog, budget_s) -> List[CodedDiagnosis]:
    """RB-56: ICD candidates for each mention until `budget_s` wall-clock seconds have passed (None = no budget).
    Order: mentions from a heading or section first, then unheaded candidates (lines the dictionary does not know),
    each in document order. The mentions not searched get no codes and BUDGET_FLAG, and are returned; nothing is
    guessed for them. A search already running is not interrupted (one search is well under a second)."""
    def order(d):
        return ("unheaded_line_not_in_dictionary" in d.rule_flags, d.evidence[0].start if d.evidence else 0)
    t0 = time.monotonic()
    skipped = []
    for diag in sorted(diagnoses, key=order):
        if budget_s is not None and time.monotonic() - t0 >= budget_s:
            diag.codes = []
            if BUDGET_FLAG not in diag.rule_flags:
                diag.rule_flags.append(BUDGET_FLAG)
            skipped.append(diag)
            continue
        diag.codes = retriever.retrieve_for_diagnosis(diag, catalog=catalog)
    return skipped


def flag_budget_lines(diagnoses: List[CodedDiagnosis], skipped: List[CodedDiagnosis], line_accounting) -> List[CodedDiagnosis]:
    """RB-56: the lines of the mentions not searched are flagged BUDGET_REASON (I14: accounted for, a human looks).
    Only a line held by a diagnosis is re-marked; a line used by anything else (a medication in the same table
    row) keeps its reason. An unheaded candidate whose lines all carry BUDGET_REASON is dropped, as RB-10 drops
    an unheaded line with no candidate: its line says why. Every other skipped mention stays, uncoded and flagged."""
    if not skipped:
        return diagnoses
    from bisect import bisect_right
    starts = [a.start for a in line_accounting]          # one entry per line, in document order

    def lines_of(x):
        out, j = [], max(bisect_right(starts, x.start) - 1, 0)
        while j < len(line_accounting) and line_accounting[j].start < x.end:
            if x.start < line_accounting[j].end:
                out.append(j)
            j += 1
        return out

    drop = set()
    for d in skipped:
        covered = bool(d.evidence)
        for x in d.evidence:
            idx = lines_of(x)
            covered = covered and bool(idx)
            for j in idx:
                a = line_accounting[j]
                if a.reason in _DIAGNOSIS_LINE_REASONS:
                    line_accounting[j] = a.model_copy(update={"status": "flagged", "reason": BUDGET_REASON})
                    if j and line_accounting[j - 1].reason == "line_wrap":
                        line_accounting[j - 1] = line_accounting[j - 1].model_copy(update={"status": "flagged"})
                elif a.reason != BUDGET_REASON:
                    covered = False
        if covered and "unheaded_line_not_in_dictionary" in d.rule_flags:
            drop.add(id(d))
    return [d for d in diagnoses if id(d) not in drop]


def drop_uncoded_unheaded(diagnoses: List[CodedDiagnosis], line_accounting) -> List[CodedDiagnosis]:
    """RB-10: an unheaded line the dictionary does not know and retrieval found nothing above the
    cut-off for (or only candidates sharing no content word with it) is not a diagnosis. The mention
    is dropped and its line is flagged with the reason (no_code_candidate_above_threshold, sends the
    note to review); it is never ignored silently."""
    kept = []
    for d in diagnoses:
        if "unheaded_line_not_in_dictionary" in d.rule_flags and d.codes:
            text = d.concept_text or d.documented_text
            d.codes = [c for c in d.codes if shares_content_word(text, c.title)]
            for i, c in enumerate(d.codes, 1):
                c.rank = i
        if ("unheaded_line_not_in_dictionary" in d.rule_flags and not d.codes and BUDGET_FLAG not in d.rule_flags
                and d.assertion.value in ("present", "possible")):
            continue
        kept.append(d)
    # Lines held only by an unheaded candidate (NER reason unheaded_diagnosis_candidate): a kept
    # mention makes the line "diagnosis"; otherwise it is flagged with the reason. A line used by
    # anything else (a medication in the same table row) kept that reason in NER and is not touched.
    spans = [(x.start, x.end) for d in kept for x in d.evidence]
    for i, a in enumerate(line_accounting):
        if a.reason != "unheaded_diagnosis_candidate":
            continue
        if any(s < a.end and a.start < e for s, e in spans):
            line_accounting[i] = a.model_copy(update={"reason": "diagnosis"})
        else:
            line_accounting[i] = a.model_copy(update={"status": "flagged", "reason": "no_code_candidate_above_threshold"})
            # A hyphen-wrapped fragment before it follows its continuation (line_wrap).
            if i and line_accounting[i - 1].reason == "line_wrap":
                line_accounting[i - 1] = line_accounting[i - 1].model_copy(update={"status": "flagged"})
    return kept


def route(result: PipelineResult, ocr_uncertain_tokens: Optional[List[Any]] = None, tenant=None) -> List[str]:
    """
    Decide overall_status (FSD §3.8). Returns the list of reasons and sets result.overall_status.
    hold_verify_prescriber > mandatory_review > ready_for_quick_approval.
    """
    hold: List[str] = []
    review: List[str] = []

    for m in result.medications:
        for flag in HOLD_MED_FLAGS:
            if flag in m.parse_flags:
                hold.append(f"{flag}:{m.generic_name}")
        if m.confidence < settings.MED_PARSE_CONFIDENCE_MIN:
            hold.append(f"low_parse_confidence:{m.generic_name}")
        if "daily_dose_not_computable" in m.parse_flags and "missing_frequency" not in m.parse_flags:
            review.append(f"daily_dose_not_computable:{m.generic_name}")
        for rc in m.risk_class:
            if rc in settings.MANDATORY_REVIEW_RISK_CLASSES:
                review.append(f"risk_class_{rc}:{m.generic_name}")
        if m.indication_check.value == "unsupported":    # "unknown" adds no review reason by itself
            review.append(f"indication_unsupported:{m.generic_name}")

    if tenant is not None and tenant.formulary is not None:
        allowed = {f.lower() for f in tenant.formulary}
        for m in result.medications:
            if m.rxnorm_cui and not (drug_ingredients(m.generic_name) <= allowed):
                review.append(f"non_formulary:{m.generic_name}")

    if ocr_uncertain_tokens:
        hold.append(f"ocr_uncertain_tokens:{len(ocr_uncertain_tokens)}")

    for a in alerts_needing_override(result.safety_alerts):     # INFO / moderate / minor never route on their own
        review.append(f"severe_alert:{a.alert_type.value}")

    for d in result.diagnoses:
        if d.codes and d.assertion.value != "absent":
            top = d.codes[0]
            if top.confidence < code_confidence_threshold(top.code, tenant):
                review.append(f"low_code_confidence:{top.code}")
        if d.status == CodingStatus.SUGGESTED_NOT_DOCUMENTED:
            review.append("suggested_not_documented_diagnosis")
        for f in d.rule_flags:
            if f.startswith(("ADVISORY", "QUERY_", "extracted_from_narrative", "extracted_from_unheaded_line",
                             "combination_code")):
                continue  # informational, or a clinician query was raised instead; no review by itself
            review.append(f"rule_flag:{f.split(':')[0]}")

    for f in result.review_flags:
        (hold if f.split(":")[0] in HOLD_DOCUMENT_FLAGS else review).append(f)

    if hold:
        result.overall_status = OverallStatus.HOLD_VERIFY_PRESCRIBER
    elif review:
        result.overall_status = OverallStatus.MANDATORY_REVIEW
    else:
        result.overall_status = OverallStatus.READY_FOR_QUICK_APPROVAL
    # de-duplicate, keep order
    return list(dict.fromkeys(hold + review))


class DocumentTooLarge(ValueError):
    """The document text is longer than settings.MAX_DOCUMENT_CHARS (RB-55). Nothing was analysed."""

    def __init__(self, chars: int, limit: int):
        self.chars, self.limit = chars, limit
        super().__init__(f"Document text has {chars:,} characters; the limit is {limit:,}. It was not analysed: "
                         f"submit it as separate documents (for example one per encounter or report).")


def check_document_size(text: str) -> None:
    """Raises DocumentTooLarge for text over the configured limit (RB-55: one note must never block a worker)."""
    if text is not None and len(text) > settings.MAX_DOCUMENT_CHARS:
        raise DocumentTooLarge(len(text), settings.MAX_DOCUMENT_CHARS)


class ClinicalPipelineOrchestrator:
    def __init__(self):
        self.ner = ClinicalNER()
        self.icd_service = get_icd_catalog()
        self.icd_retriever = ICDRetriever()
        self.combination_resolver = CombinationResolver()
        self.selector = CandidateSelector()
        self.icd_rule_engine = ICDRuleEngine()
        self.indication_checker = IndicationChecker()
        self.ddi_checker = DDIChecker()
        self.allergy_checker = AllergyChecker()
        self.dose_checker = DoseAndContraindicationChecker()
        self.guideline_rag = GuidelineRAGEngine()
        self.clinical_checks = ClinicalChecks()
        self.lab_checks = LabChecks()
        self.crosswalk = Crosswalk()
        self.audit_logger = get_audit_logger()

    @staticmethod
    def _fingerprint_versions() -> Dict[str, str]:
        """What produced this result, so a duplicate is reused only by the same version (versioning.py)."""
        from src.pipeline import versioning
        v = versioning.current_versions()
        return {"build": v["build"], "kb_revision": v["kb_revision"], "fingerprint": versioning.fingerprint(v)}

    def process_document(self, *args, tenant_id: Optional[str] = None, **kwargs) -> PipelineResult:
        """Process one document. `tenant_id` decides whether external LLM features may run for it
        (src/llm/gate.py: synthetic tenants only); without it they are blocked."""
        from src.llm import gate
        check_document_size(kwargs["text"] if "text" in kwargs else (args[0] if args else None))
        token = gate.set_tenant(tenant_id)
        try:
            return self._process_document(*args, **kwargs)
        finally:
            gate.reset_tenant(token)

    def _process_document(
        self,
        text: str,
        document_id: Optional[str] = None,
        patient_id: Optional[str] = "P-101",
        encounter_id: Optional[str] = "ENC-501",
        ocr_uncertain_tokens: Optional[List[Any]] = None,
        date_of_service: Optional[Any] = None,
        jurisdiction: Optional[str] = None,
        ocr_confidence: Optional[float] = None,
        tenant=None,
        ocr_tokens: Optional[List[Any]] = None,
    ) -> PipelineResult:
        doc_id = document_id or f"doc-{uuid.uuid4().hex[:8]}"

        # 0. Code-system edition in force for the date of service / jurisdiction (BRU-7)
        if jurisdiction is None and tenant is not None:
            jurisdiction = tenant.jurisdiction
        # The submitted date wins; otherwise a clearly labelled, unambiguous date line in the note.
        dos_source, dos_flags = ("submitted" if date_of_service else None), []
        if not date_of_service:
            date_of_service, dos_flags = extract_service_date(text)
            dos_source = "document_text" if date_of_service else None
        selection = self.icd_service.select(date_of_service, jurisdiction)
        icd = selection.catalog

        # 1. Clinical Extraction & Assertion
        entities = self.ner.extract_entities(text)
        diagnoses = entities["diagnoses"]
        medications = entities["medications"]
        allergies = entities["allergies"]
        allergy_records = entities["allergy_records"]
        allergy_status = entities["allergy_status"]
        review_flags = (list(entities["allergy_flags"]) + list(entities.get("document_flags", []))
                        + dos_flags + list(selection.flags))
        # F7 (FSD §12): one page holding several patients; text in a script the extractor cannot read
        mp = multiple_patients(text)
        if mp:
            review_flags.append(f"multiple_patients_suspected:{mp}")
        review_flags.extend(f"language_not_supported:{s}" for s in other_scripts(text))
        flag_assertion_conflicts(diagnoses)              # "X" and "No X" in one note (RB-6)
        investigations = entities["investigations"]
        advice = entities["advice"]
        vitals_labs = entities["vitals_labs"]
        labs = entities["labs"]

        # 2. ICD Coding - Candidate Retrieval
        # No edition in force -> abstain from coding entirely (flagged above).
        clinician_queries: List[str] = []
        if icd is not None:
            # RB-56: retrieval has a per-document time budget; mentions not searched stay uncoded and flagged
            skipped = retrieve_within_budget(self.icd_retriever, diagnoses, icd, settings.ICD_CODING_TIME_BUDGET_S)
            diagnoses = flag_budget_lines(diagnoses, skipped, entities.get("line_accounting", []))
            if skipped:
                review_flags.append(f"icd_time_budget_exceeded:{len(skipped)}")
            diagnoses = drop_uncoded_unheaded(diagnoses, entities.get("line_accounting", []))

            # Inferred Diagnoses from medications (BR-015, FR-601)
            inferred_diags = self.icd_retriever.infer_from_medications(medications, diagnoses, catalog=icd)
            diagnoses.extend(inferred_diags)

            # Age/sex plausibility (documented age / sex only) and minimum score for alternatives,
            # before selection so no implausible code can be chosen (src/coding/plausibility.py).
            plausibility.drop_overspecified_selected(diagnoses, text, catalog=icd)   # RB-23 coma, RB-25 side / symptom
            plausibility.apply(diagnoses, vitals_labs.get("age_years"), vitals_labs.get("gender"),
                              vitals_labs.get("gender_evidence"), text)
            plausibility.apply_qualifiers(diagnoses, text)   # alternatives with undocumented qualifiers

            # C2: constrained selection among retrieved candidates (deterministic unless LLM enabled)
            for diag in diagnoses:
                if diag.codes:
                    self.selector.apply(diag, text)

            # Symptoms vs diagnoses: ICD-10(-CM) chapter 18 (R00-R99) codes are symptoms/signs
            for diag in diagnoses:
                if diag.codes and diag.codes[0].code.upper().startswith("R"):
                    diag.entity_type = "symptom"

            # 3. ICD Combination Code Resolution & Re-ranking
            diagnoses = self.combination_resolver.resolve_combinations(diagnoses, catalog=icd)
            plausibility.drop_overspecified_selected(diagnoses, text, catalog=icd)
            plausibility.apply(diagnoses, vitals_labs.get("age_years"), vitals_labs.get("gender"),
                              vitals_labs.get("gender_evidence"), text)
            plausibility.apply_qualifiers(diagnoses, text)   # alternatives with undocumented qualifiers
            # RB-41: a selected non-billable code is never final (resolved to a billable descendant, or flagged
            # with a "which one" query); age/sex edits then see the resolved code (the MCE lists hold billable
            # codes only, so the category escaped them). apply() is idempotent for unchanged diagnoses.
            plausibility.resolve_nonbillable_selected(diagnoses, text, catalog=icd)
            plausibility.apply(diagnoses, vitals_labs.get("age_years"), vitals_labs.get("gender"),
                              vitals_labs.get("gender_evidence"), text)

            # C5: combine confidence features and apply the fitted calibrator (if any)
            extra = {"ocr_mean_confidence": ocr_confidence} if ocr_confidence is not None else None
            for diag in diagnoses:
                calibration.apply(diag.codes + diag.additional_codes, extra,
                                  icd_edition=selection.label, backend=self.icd_service.backend)

            # 4. Deterministic Rule Validation & Clinician Queries
            diagnoses, clinician_queries = self.icd_rule_engine.validate_diagnoses(diagnoses, catalog=icd)
            plausibility.finalize_statuses(diagnoses)     # only the selected code can be "confirmed"

        # DoD-3: lines that look clinical but were not interpreted go to review, never silently dropped
        from src.nlp.line_accounting import uninterpreted_count
        n_unread = uninterpreted_count(entities.get("line_accounting", []))
        if n_unread:
            review_flags.append(f"uninterpreted_lines:{n_unread}")

        # 4b. Crosswalks for coded diagnoses (C6, BR-014) - always marked for review
        for diag in diagnoses:
            if diag.codes and icd is not None:
                m11 = self.crosswalk.to_icd11(diag.codes[0].code, getattr(icd, "code_system", "ICD-10-CM"))
                if m11:
                    diag.crosswalks["icd11"] = m11
                sct = self.crosswalk.to_snomed(icd, diag.codes[0].code)
                if sct:
                    diag.crosswalks["snomed_ct"] = sct

        # 4c. Guideline evidence + grounded explanations (ADR 0005). Both flags default off; both run
        #     after every coding decision and only ADD display fields (never codes/status/flags).
        if settings.OCG_GUIDELINE_EVIDENCE:
            from src.knowledge import citations
            from src.knowledge.guidelines import get_guideline_retriever
            citations.attach_evidence(diagnoses, get_guideline_retriever())
        if settings.LLM_EXPLANATIONS:
            from src.coding import explain
            explain.explain_diagnoses(diagnoses)

        # 5. Indication Consistency Checking
        medications = self.indication_checker.check_indications(medications, diagnoses)

        # 6. Safety Checks (deterministic rule / DB lookups only)
        review_flags.extend(self.clinical_checks.enrich_vitals(vitals_labs))  # eGFR (CKD-EPI 2021) before renal checks
        review_flags.extend(f"implausible_vital:{n}" for n in vitals_labs.get("implausible_values", []))  # FR-404
        all_safety_alerts = []
        all_safety_alerts.extend(self.ddi_checker.check_interactions(medications))
        all_safety_alerts.extend(self.allergy_checker.check_allergies(medications, allergies))
        all_safety_alerts.extend(self.dose_checker.check_all(medications, diagnoses, vitals_labs))
        lab_alerts, lab_queries, lab_flags = self.lab_checks.run(medications, diagnoses, vitals_labs, labs)   # ADR 0007
        all_safety_alerts.extend(lab_alerts)
        clinician_queries = clinician_queries + lab_queries
        review_flags.extend(lab_flags)
        c4_alerts, c4_flags = self.clinical_checks.run(medications, diagnoses, vitals_labs, all_safety_alerts)
        all_safety_alerts.extend(c4_alerts)
        review_flags.extend(f for f in c4_flags if f not in review_flags)
        # Phase I: in pharmacist_reviewed mode, unsigned curated files and drugs without a completed
        # pharmacist review are flagged (client decision 2026-11-26: flag + pharmacist review).
        review_flags.extend(f for f in kb_runtime.document_flags(medications) if f not in review_flags)
        # One alert per (type, drug set) per document, keeping the highest severity (KG-005, I8).
        all_safety_alerts = merge_duplicate_alerts(all_safety_alerts, medications)
        # Most severe first, so reviewers see contraindicated/major alerts at the top (stable sort).
        all_safety_alerts.sort(key=lambda a: -SEVERITY_RANK[a.severity])

        # 7. Guideline Concordance & Treatment Plan Assembly
        treatment_plan = self.guideline_rag.evaluate_treatment_concordance(
            diagnoses=diagnoses,
            medications=medications,
            investigations=investigations,
            advice=advice
        )

        result = PipelineResult(
            document_id=doc_id,
            encounter_id=encounter_id,
            patient_id=patient_id,
            created_at=datetime.now(timezone.utc),
            date_of_service=(str(date_of_service)[:10] if date_of_service else None),
            date_of_service_source=dos_source,
            versions={
                "pipeline": settings.PIPELINE_VERSION,
                "icd": selection.label,
                "rxnorm": self.ner.rx_catalog.version_label,
                "rules": settings.RULES_VERSION,
                "calibration": calibration.calibration_label(selection.label, self.icd_service.backend),
                "knowledge_base": knowledge_base_label(),
                **self._fingerprint_versions(),
                **{f"ddi_{k}": v for k, v in self.ddi_checker.versions.items()},
            },
            diagnoses=diagnoses,
            medications=medications,
            allergies=allergies,
            allergy_records=allergy_records,
            allergy_status=allergy_status,
            vitals_labs=vitals_labs,
            labs=labs,
            treatment=treatment_plan,
            safety_alerts=all_safety_alerts,
            clinician_queries=clinician_queries,
            review_flags=review_flags,
            excluded_text_spans=entities.get("excluded_spans", []),
            line_accounting=entities.get("line_accounting", []),
            raw_text=text,
            normalized_text=text,
            knowledge_base_notice=knowledge_base_notice(),
        )

        # 7b. OCR: evidence -> page/bbox, and items touching a flagged OCR token are marked (E1)
        if ocr_tokens:
            from src.ocr.evidence import link_ocr_evidence
            link_ocr_evidence(result, ocr_tokens)

        # 8. Confidence, Risk & Routing Triage (FSD §3.8)
        result.routing_reasons = route(result, ocr_uncertain_tokens, tenant)

        # 9. Append to Immutable Audit Log (BR-032) - hashes only, no PHI
        output_json = result.model_dump_json()
        self.audit_logger.log_event(
            event_type="PIPELINE_EXECUTION",
            document_id=doc_id,
            payload={
                "input_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "output_sha256": hashlib.sha256(output_json.encode("utf-8")).hexdigest(),
                "overall_status": result.overall_status.value,
                "routing_reasons": [r.split(":")[0] for r in result.routing_reasons],
                "diagnosis_count": len(diagnoses),
                "medication_count": len(medications),
                "alert_count": len(all_safety_alerts),
                "alert_ids": [a.id for a in all_safety_alerts],
                "severe_alert_count": sum(1 for a in all_safety_alerts if a.severity in [AlertSeverity.CONTRAINDICATED, AlertSeverity.MAJOR]),
                "info_alert_count": sum(1 for a in all_safety_alerts if a.severity == AlertSeverity.INFO),
                "versions": result.versions
            }
        )

        return result
