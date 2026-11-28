"""
CSV export (F2, BR-043) and printable HTML review report (F2, FSD M9 (c)).

CSV: one row per item (diagnosis code, additional code, medication, safety alert, allergy) so it
loads straight into a spreadsheet or analytics tool. Every row carries the document's review
status (BR-030): anything exported before a human decision is marked "pending_review".
Cells that start with = + - @ TAB or CR get a leading apostrophe so spreadsheets show them as
text instead of running them (OWASP "CSV injection").

Report: a self-contained HTML page for printing or "Save as PDF". All document text is escaped,
there is no script, and the decision-support disclaimer, versions and review status are always
shown.
"""
from __future__ import annotations

import csv
import io
from html import escape
from typing import Any, Dict, Iterable, List, Optional

from src.config import DEMO_BANNER, settings
from src.schemas.canonical import PipelineResult

COLUMNS = ["document_id", "patient_ref", "encounter_ref", "review_status", "overall_status", "item_type",
           "text", "assertion", "status", "code_system", "code_system_version", "code", "title", "confidence",
           "rxnorm", "atc", "dose", "dose_unit", "frequency", "route", "duration_days", "indication_check",
           "severity", "alert_type", "rule_flags", "evidence", "knowledge_base"]

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def csv_safe(v: Any) -> str:
    if v is None:
        return ""
    s = str(v)
    return "'" + s if s.startswith(_FORMULA_START) else s


def _ev(spans) -> str:
    return "; ".join(f"{s.start}-{s.end}" for s in spans or [])


def result_rows(r: PipelineResult, review_status: str) -> List[Dict[str, Any]]:
    base = {"document_id": r.document_id, "patient_ref": r.patient_id, "encounter_ref": r.encounter_id,
            "review_status": review_status, "overall_status": r.overall_status.value,
            "knowledge_base": r.versions.get("knowledge_base")}
    rows: List[Dict[str, Any]] = []
    for d in r.diagnoses:
        common = dict(base, item_type="diagnosis", text=d.documented_text, assertion=d.assertion.value,
                      status=d.status.value, rule_flags=" ".join(d.rule_flags), evidence=_ev(d.evidence))
        if not d.codes:
            rows.append(common)
        for c in d.codes[:1]:                       # top suggestion; alternatives stay in JSON/FHIR
            rows.append(dict(common, code_system=c.code_system, code_system_version=c.code_system_version,
                             code=c.code, title=c.title, confidence=round(c.confidence, 3)))
        for c in d.additional_codes:
            rows.append(dict(common, item_type="diagnosis_additional_code", code_system=c.code_system,
                             code_system_version=c.code_system_version, code=c.code, title=c.title,
                             confidence=round(c.confidence, 3)))
    for m in r.medications:
        rows.append(dict(base, item_type="medication", text=m.generic_name, rxnorm=m.rxnorm_cui, atc=m.atc_code,
                         dose=m.dose.value, dose_unit=m.dose.unit, frequency=m.frequency, route=m.route,
                         duration_days=m.duration_days, indication_check=m.indication_check.value,
                         rule_flags=" ".join(m.parse_flags), evidence=_ev(m.evidence)))
    for a in r.safety_alerts:
        rows.append(dict(base, item_type="safety_alert", text=a.title, severity=a.severity.value,
                         alert_type=a.alert_type.value, status="overridden" if a.override_reason else "open"))
    for al in r.allergy_records:
        rows.append(dict(base, item_type="allergy", text=al.substance, severity=al.severity))
    return rows


def to_csv(rows: Iterable[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore", lineterminator="\r\n")
    w.writeheader()
    for row in rows:
        w.writerow({k: csv_safe(row.get(k)) for k in COLUMNS})
    return buf.getvalue()


# ------------------------------------------------------------------ HTML report
_CSS = """
body{font:13px/1.45 system-ui,Segoe UI,Arial,sans-serif;color:#111;margin:24px;max-width:960px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:22px 0 6px;border-bottom:1px solid #ccc;padding-bottom:3px}
.banner{border:2px solid #b45309;background:#fffbeb;padding:8px 10px;margin:10px 0;font-weight:600}
table{border-collapse:collapse;width:100%}th,td{border:1px solid #ccc;padding:4px 6px;text-align:left;vertical-align:top}
th{background:#f3f4f6}.muted{color:#555}.sev-contraindicated,.sev-major{color:#b91c1c;font-weight:600}
pre{white-space:pre-wrap;border:1px solid #ddd;padding:8px;background:#fafafa}
@media print{body{margin:0}.noprint{display:none}}
@media (max-width:899.98px){body{margin:12px;font-size:14px;overflow-wrap:anywhere}
table{display:block;max-width:100%;overflow-x:auto}th,td{overflow-wrap:normal;min-width:5.5em}
pre,.banner,.muted{font-size:14px}}
"""


def _table(headers: List[str], rows: List[List[Any]], row_class: Optional[List[str]] = None) -> str:
    if not rows:
        return '<p class="muted">None documented.</p>'
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = []
    for i, row in enumerate(rows):
        cls = f' class="{escape(row_class[i])}"' if row_class and row_class[i] else ""
        body.append(f"<tr{cls}>" + "".join(f"<td>{escape('' if v is None else str(v))}</td>" for v in row) + "</tr>")
    return f"<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def html_report(r: PipelineResult, review: Optional[Dict[str, Any]]) -> str:
    status = (f"Reviewed: {review['action']} by {review['reviewer_role']} {review['reviewer_id']} "
              f"at {review['created_at']}") if review else "Pending review: no human decision recorded yet"
    dx_rows, dx_cls = [], []
    for d in sorted(r.diagnoses, key=lambda x: x.sequence if x.sequence is not None else 10_000):
        c = d.codes[0] if d.codes else None
        dx_rows.append([d.documented_text, d.assertion.value, c.code if c else "not coded",
                        c.title if c else "", f"{c.confidence:.2f}" if c else "", d.status.value,
                        ", ".join(d.rule_flags)])
        dx_cls.append("")
    med_rows = [[m.raw_text, m.generic_name, m.rxnorm_cui or "", m.atc_code or "",
                 f"{m.dose.value:g} {m.dose.unit}" if m.dose.value is not None and m.dose.unit else "not written",
                 m.frequency or "not written", m.route or "", m.duration_days or "", m.indication_check.value,
                 ", ".join(m.parse_flags)] for m in r.medications]
    al_rows = [[a.severity.value, a.title, a.message, a.source_reference,
                a.override_reason or ("override reason required" if a.severity.value in ("contraindicated", "major") else "")]
               for a in r.safety_alerts]
    al_cls = [f"sev-{a.severity.value}" for a in r.safety_alerts]
    allergies = ", ".join(a.substance for a in r.allergy_records) or {
        "nkda": "No known drug allergies (documented)", "not_documented": "Not documented"}.get(r.allergy_status, "")
    versions = ", ".join(f"{k}: {v}" for k, v in sorted(r.versions.items()))
    plan = r.treatment
    plan_rows = ([["Investigation", i] for i in plan.investigations] + [["Advice", i] for i in plan.lifestyle_advice]
                 + [["Procedure", i] for i in plan.procedures]
                 + ([["Follow-up", plan.follow_up_interval]] if plan.follow_up_interval else []))
    parts = [
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">",
        f"<title>Review report {escape(r.document_id)}</title><style>{_CSS}</style></head><body>",
        f'<div class="banner">{escape(DEMO_BANNER)}</div>' if settings.DEMO_MODE else "",
        "<h1>Clinical coding &amp; medication review report</h1>",
        f'<div class="muted">Document {escape(r.document_id)} &middot; patient ref {escape(r.patient_id or "-")} '
        f'&middot; encounter ref {escape(r.encounter_id or "-")} &middot; generated {escape(r.created_at.isoformat())}</div>',
        f'<div class="banner">{escape(r.disclaimer)}</div>',
        f'<div class="banner">{escape(r.knowledge_base_notice)}</div>' if r.knowledge_base_notice else "",
        f"<p><strong>Routing:</strong> {escape(r.overall_status.value)} &middot; <strong>{escape(status)}</strong></p>",
        "<h2>Why this routing</h2>" + (_table(["Reason"], [[x] for x in r.routing_reasons + r.review_flags])),
        "<h2>Diagnoses and suggested codes</h2>",
        _table(["Documented text", "Assertion", "Code", "Title", "Confidence", "Status", "Rule flags"], dx_rows, dx_cls),
        "<h2>Medications</h2>",
        _table(["As written", "Normalized", "RxNorm", "ATC", "Dose", "Frequency", "Route", "Days", "Indication",
                "Flags"], med_rows),
        "<h2>Safety alerts</h2>",
        _table(["Severity", "Alert", "Detail", "Source", "Override"], al_rows, al_cls),
        f"<h2>Allergies</h2><p>{escape(allergies)}</p>",
        "<h2>Treatment plan</h2>" + _table(["Type", "Item"], plan_rows),
        "<h2>Clinician queries</h2>" + _table(["Query"], [[q] for q in r.clinician_queries]),
        f"<h2>Source text</h2><pre>{escape(r.raw_text)}</pre>",
        f'<p class="muted">Versions: {escape(versions)}</p>',
        "</body></html>",
    ]
    return "\n".join(parts)
