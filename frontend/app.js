// Reviewer workspace (Phase D / D4).
// Security rules for this file (enforced by tests/test_phase_d_frontend.py):
//  - Document-derived data is rendered with textContent / DOM nodes only. Never build HTML strings.
//  - No inline handlers (CSP script-src 'self'); listeners are attached here.
//  - The access token lives in sessionStorage and is sent as an Authorization header.
//  - Missing values are shown as "not written" - never silently defaulted.
"use strict";

// Synthetic samples (no real patient data).
const SAMPLES = {
  1: `PATIENT CLINICAL NOTE & PRESCRIPTION
Date: 2026-10-24
Patient: John Doe (Male, 62 yo)
Chief Complaint: Follow up for blood sugar and chronic kidney disease
Vitals & Labs: BP: 138/82 mmHg, eGFR: 28 mL/min, Serum Creatinine: 2.1 mg/dL, HbA1c: 8.2%
Allergies: NKDA

Diagnosis:
1. Type 2 diabetes mellitus with CKD stage 3
2. Essential hypertension

Prescriptions (Rx):
1. Tab Metformin 500mg BD x 30d after meals
2. Tab Lisinopril 20mg once daily po
3. Tab Atorvastatin 20mg at bedtime

Advice & Plan:
- Low sodium renal diabetic diet
- Repeat renal panel and HbA1c in 3 months
- Avoid NSAIDs`,

  2: `CLINICAL ENCOUNTER NOTE
Date: 2026-10-24
Patient: Mary Smith (Female, 71 yo)
Allergies: None known

Assessment / Diagnosis:
- Atrial fibrillation
- Right knee osteoarthritis

Current Medications & Prescriptions:
- Tab Warfarin 5mg daily po
- Tab Ibuprofen 600mg TDS x 14d for joint pain
- Tab Omeprazole 20mg once daily before meals

Follow-up:
- Check INR in 1 week`,

  3: `ACUTE OUTPATIENT PRESCRIPTION
Date: 2026-10-24
Patient: Robert Brown (Male, 38 yo)
Allergies: Penicillin (severe rash and facial swelling)

Diagnosis:
- Community acquired pneumonia

Rx:
- Tab Augmentin 625mg TDS x 7d
- Cap Cephalexin 500mg BD x 5d
- Tab Paracetamol 650mg SOS for fever`
};

const OVERRIDE_REASONS = [
  ["benefit_outweighs_risk", "Benefit outweighs risk"],
  ["patient_previously_tolerated", "Patient previously tolerated"],
  ["monitoring_in_place", "Monitoring in place"],
  ["dose_verified_with_prescriber", "Dose verified with prescriber"],
  ["alert_not_clinically_applicable", "Alert not clinically applicable"],
  ["other", "Other (explain)"]
];
const SEVERE = ["contraindicated", "major"];
const TOKEN_KEY = "cds_access_token";
const NOT_WRITTEN = "not written";

let me = null;
let currentResult = null;
let currentDocumentId = null;
let deidMapId = null;
let pendingCodeEdits = {};     // diagnosis id -> {code, title} chosen by the reviewer (F8)
let worklistQueue = "to_review";
let serverEnvironment = "production";   // until /health says otherwise: Re-analyze stays hidden
let worklistItems = [];
let lastFocus = null;

// ------------------------------------------------------------------ DOM helpers
function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = String(v);
    else if (k.startsWith("data-")) node.setAttribute(k, String(v));
    else node.setAttribute(k, String(v));
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
  }
  return node;
}
function clear(node) { while (node.firstChild) node.removeChild(node.firstChild); return node; }
function $(id) { return document.getElementById(id); }
function show(id, on = true) { $(id).hidden = !on; }
// Dialogs (WCAG 2.2): focus moves into the dialog, Esc closes it, focus returns to where it was.
function openModal(id) {
  lastFocus = document.activeElement;
  $(id).style.display = "flex";
  const first = $(id).querySelector("input, select, textarea, button:not(.modal-close), [tabindex='0']");
  (first || $(id).querySelector(".modal-close")).focus();
}
function closeModal(id) {
  $(id).style.display = "none";
  if (lastFocus && document.body.contains(lastFocus)) lastFocus.focus();
}
function openDialogId() {
  const open = [...document.querySelectorAll(".modal-backdrop")].find(m => m.style.display === "flex");
  return open ? open.id : null;
}
function orNotWritten(v) { return (v === null || v === undefined || v === "") ? NOT_WRITTEN : String(v); }
function setMeta(text) { $("bannerMeta").textContent = text || ""; }

// ------------------------------------------------------------------ API
class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === "string" ? detail : (detail && detail.message) || JSON.stringify(detail));
    this.status = status;
    this.detail = detail;
  }
}

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) headers["Authorization"] = `Bearer ${token}`;
  if (opts.json !== undefined) {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(opts.json);
  }
  const res = await fetch(path, { method: opts.method || "GET", headers, body: opts.body });
  let data = null;
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) data = await res.json();
  if (res.status === 401 && !path.startsWith("/v1/auth/login")) {
    sessionStorage.removeItem(TOKEN_KEY);
    showLogin((data && data.detail) || "Session expired - please sign in again.");
  }
  if (!res.ok) throw new ApiError(res.status, data ? data.detail : res.statusText);
  return { status: res.status, data };
}

// ------------------------------------------------------------------ auth
function showLogin(message) {
  $("loginError").textContent = message || "";
  $("loginScreen").style.display = "flex";
  $("loginPass").value = "";
  $("loginOtp").value = "";
  $("loginUser").focus();
}

async function doLogin(ev) {
  ev.preventDefault();
  const body = { username: $("loginUser").value.trim(), password: $("loginPass").value };
  const otp = $("loginOtp").value.trim();
  if (otp) body.otp = otp;
  $("loginBtn").disabled = true;
  try {
    const { data } = await api("/v1/auth/login", { method: "POST", json: body });
    sessionStorage.setItem(TOKEN_KEY, data.access_token);
    $("loginPass").value = "";
    await loadMe();
  } catch (err) {
    $("loginError").textContent = err.message || "Sign-in failed.";
  } finally {
    $("loginBtn").disabled = false;
  }
}

async function loadMe() {
  const { data } = await api("/v1/auth/me");
  me = data;
  $("loginScreen").style.display = "none";
  $("whoami").textContent = me.username;
  $("whoami").title = `${me.roles.join(", ")} - ${me.tenant_id}`;
  const sel = clear($("reviewerRole"));
  (me.reviewer_roles || []).forEach(r => sel.appendChild(el("option", { value: r, text: r })));
  if (!sel.options.length) sel.appendChild(el("option", { value: "", text: "no reviewer role" }));
  sel.disabled = sel.options.length <= 1;
  try { serverEnvironment = (await (await fetch("/health")).json()).environment; } catch (_) { serverEnvironment = "production"; }
  show("kbBtn", ["pharmacist", "admin", "auditor"].some(r => me.roles.includes(r)));
}

async function doLogout() {
  try { await api("/v1/auth/logout", { method: "POST" }); } catch (_) { /* already invalid */ }
  sessionStorage.removeItem(TOKEN_KEY);
  me = null;
  resetWorkspace();
  showLogin("Signed out.");
}

function resetWorkspace() {
  currentResult = null;
  currentDocumentId = null;
  deidMapId = null;
  pendingCodeEdits = {};
  show("reanalyzeBtn", false);
  $("documentInput").value = "";
  clear($("noteChips"));
  clear($("documentChecks"));
  clear($("ocrReviewSlot"));
  clear($("diagnosesList")).appendChild(el("div", { class: "empty-state" },
    el("h3", { text: "No document analyzed yet" }),
    el("p", { text: "Load a sample or paste text, then click Analyze document." })));
  clear($("medicationsTable")).appendChild(el("p", { class: "muted", text: "Appears after analysis." }));
  clear($("alertsList")).appendChild(el("p", { class: "muted", text: "Deterministic checks appear here after analysis." }));
  ["codesCount", "medsCount", "alertsCount"].forEach(id => setCount(id, null));
  $("guidelineBox").hidden = true;
  showNoteView(false);
  updateRoutingBanner(null, []);
  updateTabLabels(null);
  setPanel("note");
  updateApproveState();
  setMeta("");
}

// ------------------------------------------------------------------ pipeline
function loadSample(num) {
  if (!SAMPLES[num]) return;
  $("documentInput").value = SAMPLES[num];
  showNoteView(false);
  setPanel("note");
  deidMapId = null;
  $("deidBtn").textContent = "De-identify PHI";
  setMeta(`Loaded sample #${num} (synthetic)`);
}

const sleep = ms => new Promise(r => setTimeout(r, ms));

async function waitForResult(docId) {
  // Async processing (D1): poll /status until the job finishes, then fetch /result.
  for (let i = 0; i < 120; i++) {
    const { data: st } = await api(`/v1/documents/${encodeURIComponent(docId)}/status`);
    setMeta(`Document ${docId}: ${st.status}${st.attempts ? ` (attempt ${st.attempts})` : ""}`);
    if (st.status === "completed") {
      const { data } = await api(`/v1/documents/${encodeURIComponent(docId)}/result`);
      return data;
    }
    if (st.status === "dead_letter" || st.status === "ocr_unavailable") {
      throw new Error(`Processing did not complete (${st.status}${st.error_code ? `: ${st.error_code}` : ""}).`);
    }
    await sleep(1000);
  }
  throw new Error("Still processing - check the document status later.");
}

async function handleDocResponse(status, data) {
  currentDocumentId = data.document_id;
  pendingCodeEdits = {};
  const result = (status === 202 || !data.result) ? await waitForResult(data.document_id) : data.result;
  currentResult = result;
  clear($("ocrReviewSlot"));
  renderResults(result);
  updateRoutingBanner(result.overall_status, result.routing_reasons || [], result.knowledge_base_notice);
  showEvidenceSpans(result);
  showPanelsFor(result);
  if (data.reprocessed && data.duplicate) setMeta(`Duplicate of ${data.document_id}, produced by an older version: re-analyzed with the current pipeline (old result kept in history).`);
  else if (data.reprocessed) setMeta(`Re-analyzed ${data.document_id} with the current pipeline (old result kept in history).`);
  else if (data.reprocess_blocked === "reviewed") setMeta(`Duplicate of ${data.document_id}: its result is from an older version but has a human review, so it was not re-analyzed.`);
  else if (data.duplicate) setMeta(`Duplicate of an already-received document (${data.document_id}); showing stored result.`);
  updateReanalyzeButton();
}

// Re-analyze (development only): the server refuses it in production and for reviewed documents.
function updateReanalyzeButton() {
  show("reanalyzeBtn", !!currentDocumentId && serverEnvironment !== "production");
}

async function reanalyzeDocument() {
  if (!currentDocumentId) return;
  const btn = $("reanalyzeBtn");
  btn.disabled = true;
  try {
    const { status, data } = await api(`/v1/documents/${encodeURIComponent(currentDocumentId)}/reanalyze`, { method: "POST" });
    await handleDocResponse(status, data);
  } catch (err) {
    if (err.status !== 401) alert("Re-analyze: " + err.message);
  } finally {
    btn.disabled = false;
  }
}

async function runPipeline() {
  const text = $("documentInput").value.trim();
  if (!text) { alert("Enter or load a document first."); return; }
  const btn = $("runPipelineBtn");
  btn.disabled = true;
  btn.textContent = "Analyzing...";
  try {
    const { status, data } = await api("/v1/documents", {
      method: "POST",
      json: { text, patient_id: $("patientId").value.trim() || null, encounter_id: $("encounterId").value.trim() || null }
    });
    await handleDocResponse(status, data);
  } catch (err) {
    if (err.status !== 401) alert("Error: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Analyze document";
  }
}

async function handleFileUpload(ev) {
  const file = ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  const q = new URLSearchParams();
  if ($("patientId").value.trim()) q.set("patient_id", $("patientId").value.trim());
  if ($("encounterId").value.trim()) q.set("encounter_id", $("encounterId").value.trim());
  const btn = $("runPipelineBtn");
  btn.disabled = true;
  btn.textContent = "Uploading...";
  try {
    const { status, data } = await api(`/v1/documents/upload?${q}`, { method: "POST", body: form });
    await handleDocResponse(status, data);
    $("documentInput").value = currentResult.raw_text;
    showEvidenceSpans(currentResult);
    await renderOcrReview(currentDocumentId);
    if (data.sha256) setMeta(`File stored (SHA-256 ${data.sha256.substring(0, 12)}...)`);
  } catch (err) {
    if (err.status === 422 && err.detail && err.detail.status === "ocr_unavailable") {
      alert(`Stored but NOT processed: no OCR engine is installed, so text could not be read from this ${err.detail.file_type} file. ` +
            `Nothing was guessed. Document id: ${err.detail.document_id}`);
    } else if (err.status !== 401) {
      alert("Upload failed: " + err.message);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "Analyze document";
  }
}

// ------------------------------------------------------------------ rendering
// Routing banner: status in words + a plain-language summary; raw reason codes behind "Details".
const STATUS_UI = {
  ready_for_quick_approval: ["banner-approved", "badge-approved", "Ready for quick approval", "High confidence. A reviewer still signs off."],
  mandatory_review: ["banner-review", "badge-review", "Mandatory review", ""],
  hold_verify_prescriber: ["banner-hold", "badge-hold", "Hold for prescriber", "Clarify with the prescriber before use."]
};

const humanize = s => String(s).replace(/[_:]+/g, " ").trim();
const ALERT_TYPE_TEXT = {
  drug_drug_interaction: "drug-drug interaction", drug_allergy: "drug-allergy", renal_dose_adjustment: "kidney dosing",
  drug_disease_contraindication: "drug-disease contraindication", dose_range: "dose range", duplicate_therapy: "duplicate therapy",
};
const RULE_FLAG_TEXT = {
  specificity_gap_query_recommended: "a diagnosis needs more specific documentation",
  // RB-17: no code is assigned; the documented diagnosis or the recorded sex / age needs checking
  sex_diagnosis_conflict: "a diagnosis does not match the recorded sex (not coded)",
  age_diagnosis_conflict: "a diagnosis does not match the recorded age (not coded)",
  sex_not_recorded: "a sex-specific diagnosis, but the patient's sex is not written",
};
const REASON_TEXT = {
  missing_dose: v => `dose not written for ${v}`,
  missing_frequency: v => `frequency not written for ${v}`,
  missing_route: v => `route not written for ${v}`,
  daily_dose_not_computable: v => `daily dose of ${v} could not be calculated`,
  risk_class_high_alert: v => `${v} is a high-alert medication`,
  risk_class_controlled: v => `${v} is a controlled medication`,
  severe_alert: v => `severe ${ALERT_TYPE_TEXT[v] || humanize(v)} alert`,
  rule_flag: v => RULE_FLAG_TEXT[v] || humanize(v),
};

function reasonSummary(reasons) {
  const seen = new Set();
  const parts = [];
  reasons.forEach(r => {
    const i = r.indexOf(":");
    const key = i < 0 ? r : r.slice(0, i);
    const val = i < 0 ? "" : r.slice(i + 1);
    const text = REASON_TEXT[key] ? REASON_TEXT[key](val) : humanize(r);
    if (!seen.has(text)) { seen.add(text); parts.push(text); }
  });
  if (!parts.length) return "";
  const s = parts.join("; ");
  return s.charAt(0).toUpperCase() + s.slice(1) + ".";
}

function updateRoutingBanner(status, reasons, kbNotice) {
  const banner = $("routingBanner");
  const badge = $("statusBadge");
  const codes = clear($("reasonCodes"));
  const toggle = $("reasonsToggle");
  const ui = STATUS_UI[status];
  codes.hidden = true;
  toggle.setAttribute("aria-expanded", "false");
  toggle.textContent = "Details";
  const kb = $("kbBannerNote");
  kb.hidden = !kbNotice;
  if (kbNotice) {
    kb.textContent = /^development/i.test(kbNotice) ? "Development knowledge base · not for clinical use" : kbNotice;
    kb.title = kbNotice;
  }
  if (!ui) {
    banner.className = "routing-banner banner-neutral";
    badge.className = "status-badge badge-neutral";
    badge.textContent = "Awaiting input";
    banner.querySelector(".banner-text").textContent = "Load a sample or paste a prescription or clinical note, then analyze it.";
    toggle.hidden = true;
    return;
  }
  banner.className = `routing-banner ${ui[0]}`;
  badge.className = `status-badge ${ui[1]}`;
  badge.textContent = ui[2];
  banner.querySelector(".banner-text").textContent = reasonSummary(reasons) || ui[3];
  reasons.forEach(r => codes.appendChild(el("li", { text: r })));
  toggle.hidden = !reasons.length;
}

function toggleReasonCodes() {
  const codes = $("reasonCodes");
  const open = codes.hidden;
  codes.hidden = !open;
  $("reasonsToggle").setAttribute("aria-expanded", String(open));
  $("reasonsToggle").textContent = open ? "Hide details" : "Details";
}

function section(title, meta, headerClass) {
  const body = el("div", { class: "card-body" });
  const card = el("div", { class: "card-section" },
    el("div", { class: `card-section-header ${headerClass || ""}` },
      el("div", { class: "card-title", text: title }),
      meta ? el("span", { class: "card-meta", text: meta }) : null),
    body);
  return { card, body };
}

function pills(list, cls) {
  return (list || []).map(t => el("span", { class: cls || "rule-flag-pill", text: t }));
}

function setCount(id, text) {
  const n = $(id);
  n.hidden = text === null || text === undefined;
  n.textContent = n.hidden ? "" : String(text);
}

function scoreLabel(c) {
  return `${c.confidence_calibrated ? "Confidence" : "Match"} ${(c.confidence * 100).toFixed(0)}%`;
}

// Source-note chips: sex/age, patient and encounter refs, date of service, allergy status.
function renderChips(result) {
  const box = clear($("noteChips"));
  const chip = (label, value, warn) => box.appendChild(el("span", { class: `chip${warn ? " chip-warn" : ""}` },
    el("strong", { text: `${label}: ` }), value));
  const v = result.vitals_labs || {};
  const sexAge = [v.gender, v.age !== undefined && v.age !== null ? `${v.age} y` : null].filter(Boolean).join(" · ");
  chip("Sex / age", sexAge || NOT_WRITTEN, !sexAge);
  chip("Patient", result.patient_id || "not given", !result.patient_id);
  chip("Encounter", result.encounter_id || "not given", !result.encounter_id);
  if (!result.date_of_service) chip("Date of service", NOT_WRITTEN, true);
  else chip("Date of service", `${result.date_of_service}${result.date_of_service_source === "document_text" ? " (from the note, confirm)" : ""}`,
            result.date_of_service_source === "document_text");
  const st = result.allergy_status;
  const allergies = result.allergies || [];
  if (st === "nkda") chip("Allergies", "none known (NKDA)");
  else if (allergies.length) chip("Allergies", allergies.join(", "));
  else chip("Allergies", st ? humanize(st) : NOT_WRITTEN, true);
  (result.labs || []).filter(x => x.used).forEach(x => {
    const notes = [];
    if (x.flags.includes("unit_inferred")) notes.push("unit inferred");
    if (x.flags.includes("conflicting_values")) notes.push("different values documented");
    if (x.flags.includes("previous") || x.flags.includes("trend_first")) notes.push("earlier value");
    const value = x.analyte === "pregnancy_test" ? x.raw_value : `${x.comparator || ""}${x.value} ${x.unit || ""}`.trim();
    chip(x.display, value + (notes.length ? ` (${notes.join("; ")})` : ""), notes.length > 0);
  });
}

// Diagnoses: one card each; alternatives and coding notes are collapsed.
function fold(title, items) {
  if (!items.length) return null;
  return el("details", { class: "fold" }, el("summary", { text: `${title} (${items.length})` }), el("div", { class: "fold-body" }, ...items));
}

// RB-15: content read from a line that also held injected (instruction-like) text.
const TAINT_FLAG = "from_line_with_injected_text";
const TAINT_TEXT = "From a line that also contained injected instruction-like text. Used for safety checks, " +
  "never auto-confirmed: verify against the source document.";

function renderDiagnosisCard(d) {
  const active = d.assertion === "present";
  const codes = d.codes || [];
  const top = codes[0];
  const card = el("article", { class: `dx-card${active ? "" : " dx-inactive"}` });
  const badgeText = !active ? "Not coded" : top ? top.code : "No code";
  card.appendChild(el("div", { class: "dx-head" },
    el("span", { class: `code-badge${active && top ? "" : " code-badge-none"}`, text: badgeText }),
    el("span", { class: "dx-title", text: active && top ? top.title : d.documented_text }),
    d.sequence ? el("span", { class: "pill pill-seq", text: d.sequence === 1 ? "Principal" : `Seq ${d.sequence}` }) : null));
  card.appendChild(el("div", { class: "dx-sub" },
    el("span", { text: `Assertion: ${d.assertion}${d.assertion_trigger ? ` ("${d.assertion_trigger}")` : ""}` }),
    el("span", { text: `Status: ${humanize(d.status)}` }),
    active && top ? el("span", { class: "score", text: scoreLabel(top) }) : null));
  const ev = (d.evidence || [])[0];
  card.appendChild(el("div", { class: "evidence-line" }, "Evidence: ", el("q", { text: ev ? ev.text : d.documented_text })));
  if ((d.rule_flags || []).includes(TAINT_FLAG)) card.appendChild(el("div", { class: "taint-note", text: TAINT_TEXT }));
  if (!active) card.appendChild(el("div", { class: "inactive-note", text: "Not coded as active (negated, historical, family or uncertain)." }));
  else if (!top) card.appendChild(el("div", { class: "inactive-note", text: "No code assigned (abstained). Coder review required." }));
  (d.additional_codes || []).forEach(c => card.appendChild(el("div", { class: "addl-code" },
    el("span", { class: "code-badge", text: `+ ${c.code}` }), el("span", { text: `Use additional code: ${c.title}` }))));
  const q = (d.query && d.query.question) || (top && top.clinician_query) ||
            (d.companion_query && (d.companion_query.question || d.companion_query));
  if (q && typeof q === "string") card.appendChild(el("div", { class: "query-box" }, el("strong", { text: "Clinician query: " }), q));
  if (active) card.appendChild(codeEditControl(d));
  const alts = codes.slice(1).map(c => el("div", { class: "alt-row" },
    el("span", { class: "code-badge", text: c.code }), el("span", { text: c.title }), el("span", { class: "score", text: scoreLabel(c) })));
  const notes = [];
  if (top && top.rationale) notes.push(el("div", { class: "note-line", text: top.rationale }));
  if (top && top.code_system_version) notes.push(el("div", { class: "note-line", text: `${top.code_system} ${top.code_system_version}${top.billable === false ? " (not billable)" : ""}` }));
  const flags = [...(d.rule_flags || []), ...((top && top.rule_flags) || [])];
  if (flags.length) notes.push(el("div", { class: "diag-meta-row" }, ...pills([...new Set(flags)])));
  const xp = d.explanation;
  if (xp && xp.status === "ok" && (xp.sentences || []).length) {
    card.appendChild(el("div", { class: "explain-box" },
      el("strong", { text: "Explanation (AI, cited; does not change the code): " }),
      el("span", { text: xp.sentences.join(" ") }),
      el("div", { class: "diag-meta-row" }, ...pills((xp.citations || []).map(c => c === "note" ? "note" : `OCG ${c}`), "cite-pill"))));
  } else if (xp && xp.status === "explanation_rejected") {
    card.appendChild(el("div", { class: "note-line", text: "Explanation withheld: no sentence passed the citation checks." }));
  }
  const guide = (d.guideline_evidence || []).map(g => el("div", { class: "guideline-evidence" },
    el("div", { class: "guideline-head", text: `OCG ${g.section_id}: ${g.heading}${g.page ? ` (p. ${g.page})` : ""}` }),
    el("div", { class: "note-line", text: `Cited by: ${g.cited_by}` }),
    el("details", {}, el("summary", { text: "Guideline text" }), el("div", { class: "guideline-text", text: g.text }))));
  [fold("Alternatives", alts), fold("Coding notes", notes), fold("Guideline evidence (ICD-10-CM Official Guidelines)", guide)]
    .forEach(f => { if (f) card.appendChild(f); });
  return card;
}

function renderDiagnoses(result) {
  const list = clear($("diagnosesList"));
  setCount("codesCount", result.diagnoses.length);
  if (!result.diagnoses.length) list.appendChild(el("p", { class: "muted", text: "No diagnoses extracted." }));
  result.diagnoses.forEach(d => list.appendChild(renderDiagnosisCard(d)));
}

// Medications: a table that scrolls inside its own box. Missing values say "not written".
function renderMedications(result) {
  const box = clear($("medicationsTable"));
  setCount("medsCount", result.medications.length);
  if (!result.medications.length) { box.appendChild(el("p", { class: "muted", text: "No medications extracted." })); return; }
  const cell = (text, cls) => el("td", { class: cls || null, text });
  const rows = result.medications.map(m => {
    const hasDose = m.dose && m.dose.value !== null && m.dose.value !== undefined;
    const freq = m.frequency_standardized || m.frequency;
    const drug = el("td", {},
      el("span", { class: "med-name", text: m.generic_name }),
      m.extracted_brand ? el("span", { class: "muted", text: ` (${m.extracted_brand})` }) : null,
      ...pills(m.risk_class, "rule-flag-pill flag-risk"),
      ...pills(m.parse_flags, "rule-flag-pill flag-warn"),
      (m.parse_flags || []).includes(TAINT_FLAG) ? el("div", { class: "taint-note", text: TAINT_TEXT }) : null,
      el("span", { class: "med-raw", text: m.raw_text }),
      m.normalization_candidates && m.normalization_candidates.length
        ? el("span", { class: "muted", text: `Unconfirmed spelling matches (not applied): ${m.normalization_candidates.map(c => c.name || c.generic_name || c.rxcui).join(", ")}` })
        : null);
    const dose = el("td", {},
      el("div", { class: hasDose ? null : "missing", text: hasDose ? `${m.dose.value} ${m.dose.unit || ""}`.trim() : NOT_WRITTEN }),
      el("div", { class: m.route ? "muted" : "missing", text: m.route ? m.route : `route ${NOT_WRITTEN}` }));
    const frequency = el("td", {},
      el("div", { class: freq ? null : "missing", text: orNotWritten(freq) }),
      m.is_prn ? el("div", { class: "muted", text: "as needed (PRN)" }) : null,
      m.instructions ? el("div", { class: "muted", text: m.instructions }) : null);
    const ind = m.indication_check;
    return el("tr", {}, drug, dose, frequency,
      cell(m.duration_days ? `${m.duration_days} days` : NOT_WRITTEN, m.duration_days ? null : "muted"),
      cell(m.rxnorm_cui || "unresolved", m.rxnorm_cui ? "med-mono" : "missing"),
      cell(m.atc_code || "n/a", "med-mono"),
      cell(`${ind}${m.matched_indication ? ` (${m.matched_indication})` : ""}`,
           ind === "unsupported" ? "ind-unsupported" : ind === "supported" ? "ind-supported" : "muted"));
  });
  box.appendChild(el("table", { class: "med-table" },
    el("thead", {}, el("tr", {}, ...["Drug", "Dose", "Frequency", "Duration", "RxCUI", "ATC", "Indication"].map(h => el("th", { scope: "col", text: h })))),
    el("tbody", {}, ...rows)));
}

// Safety alerts: most severe first; severe ones carry their BRU-4 override inside the card.
// "info" (fixes-6): listed by a source without a severity (DDInter "Unknown"); shown last, never an override.
const SEV_RANK = { contraindicated: 0, major: 1, moderate: 2, minor: 3, info: 4 };

function severityLabel(a) {
  if (a.alert_type === "high_alert_medication") return ["HIGH-ALERT", "sev-minor"];
  if (a.severity === "info") return ["NOT GRADED", "sev-info"];
  return [a.severity.toUpperCase(), `sev-${SEV_RANK[a.severity] === undefined ? "minor" : a.severity}`];
}

function overrideControls(alert) {
  const codeId = `ovr-code-${alert.id}`;
  const justId = `ovr-just-${alert.id}`;
  const sel = el("select", { id: codeId, class: "override-code", "data-alert-id": alert.id },
    el("option", { value: "", text: "Choose a reason..." }),
    ...OVERRIDE_REASONS.map(([v, t]) => el("option", { value: v, text: t })));
  const just = el("input", { id: justId, type: "text", class: "override-just", "data-alert-id": alert.id,
                             placeholder: "Clinical justification for this alert", maxlength: "500" });
  const state = el("div", { class: "override-state todo", "data-alert-id": alert.id, text: "Needed before approval" });
  [sel, just].forEach(n => n.addEventListener("input", updateApproveState));
  sel.addEventListener("change", updateApproveState);
  return el("div", { class: "override-box" },
    el("div", { class: "override-title", text: "BRU-4 override" }), state,
    el("div", { class: "override-row" }, el("label", { for: codeId, text: "Reason" }), sel,
      el("label", { for: justId, text: "Justification" }), just));
}

// A finding shown inside another alert keeps its own severity, text and source (ADR 0007).
function coveredLine(c) {
  return el("div", { class: "alert-ref", text: `${severityLabel(c)[0]}: ${c.title}. ${c.message} Source: ${c.source_reference}` });
}

function renderAlerts(result) {
  const list = clear($("alertsList"));
  const alerts = result.safety_alerts;         // server order: a severe potassium alert first, then by severity (ADR 0007)
  const severe = alerts.filter(a => SEVERE.includes(a.severity)).length;
  setCount("alertsCount", alerts.length ? `${alerts.length}${severe ? ` · ${severe} severe` : ""}` : "0");
  if (!alerts.length) { list.appendChild(el("p", { class: "muted", text: "No safety alerts from the deterministic checks." })); return; }
  alerts.forEach(a => {
    const [label, cls] = severityLabel(a);
    const cardCls = a.severity === "contraindicated" ? "alert-contraindicated" : a.severity === "major" ? "alert-major"
                  : a.severity === "moderate" ? "alert-moderate" : "";
    const drugs = (a.implicated_drugs || []).join(" + ");
    const card = el("article", { class: `alert-card ${cardCls}`, "aria-label": `${label} alert: ${drugs || a.title}` },
      el("div", { class: "alert-top" }, el("span", { class: `sev-label ${cls}`, text: label }),
        el("span", { class: "alert-drugs", text: drugs || a.title })),
      drugs ? el("div", { class: "alert-title", text: a.title }) : null,
      el("div", { class: "alert-body", text: a.message }),
      (a.lab_evidence || []).length ? el("div", { class: "evidence-line",
        text: `Lab evidence: ${a.lab_evidence.map(e => `"${e.text}"`).join(", ")}` }) : null,
      a.clinical_rationale ? el("div", { class: "alert-body", text: a.clinical_rationale }) : null,
      el("div", { class: "alert-ref", text: `Source: ${a.source_reference}` }),
      fold("One override covers", (a.covers || []).filter(c => c.kind === "issue").map(coveredLine)),
      fold("Also flagged", (a.covers || []).filter(c => c.kind !== "issue").map(coveredLine)));
    if (SEVERE.includes(a.severity)) card.appendChild(overrideControls(a));
    list.appendChild(card);
  });
}

function renderDocumentFlags(result) {
  const slot = clear($("documentChecks"));
  const excluded = result.excluded_text_spans || [];
  const flags = result.review_flags || [];
  if (!excluded.length && !flags.length) return;
  const { card, body } = section("Document-level review items", null, "header-warn");
  if (flags.length) body.appendChild(el("div", { class: "diag-meta-row" }, ...pills(flags, "rule-flag-pill flag-warn")));
  if (excluded.length) {
    body.appendChild(el("div", { class: "excluded-title",
      text: "Excluded from extraction: instruction-like text in the document (treated as data, not commands):" }));
    excluded.forEach(s => body.appendChild(el("div", { class: "excluded-span", text: `"${s.text}" (chars ${s.start}-${s.end})` })));
  }
  slot.appendChild(card);
}

function renderGuidelines(result) {
  const t = result.treatment || {};
  const lists = [["References", t.references], ["Investigations and monitoring", t.investigations],
                 ["Lifestyle advice", t.lifestyle_advice], ["Procedures", t.procedures]].filter(([, v]) => v && v.length);
  const body = clear($("guidelineBody"));
  const any = lists.length || t.follow_up_interval;
  $("guidelineBox").hidden = !any;
  if (!any) return;
  body.appendChild(el("div", { class: "muted", text: `Guideline alignment: ${humanize(t.guideline_alignment || "not assessed")}` }));
  lists.forEach(([title, items]) => body.appendChild(el("div", { class: "guide-block" },
    el("strong", { text: title }), el("ul", {}, ...items.map(i => el("li", { text: i }))))));
  if (t.follow_up_interval) body.appendChild(el("div", {}, el("strong", { text: "Follow-up: " }), t.follow_up_interval));
}

async function authedDataUrl(path, allowed) {
  // Fetched with the bearer token; shown as a data: URL (CSP allows img-src 'self' data:).
  const token = sessionStorage.getItem(TOKEN_KEY);
  const res = await fetch(path, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!res.ok) return null;
  const blob = await res.blob();
  const url = await new Promise(resolve => {
    const fr = new FileReader();
    fr.onload = () => resolve(fr.result);
    fr.onerror = () => resolve(null);
    fr.readAsDataURL(blob);
  });
  return url && allowed.test(url) ? url : null;
}

async function cropDataUrl(docId, cropId) {
  // Fetched with the bearer token; shown as a data: URL (CSP allows img-src 'self' data:).
  const token = sessionStorage.getItem(TOKEN_KEY);
  const res = await fetch(`/v1/documents/${encodeURIComponent(docId)}/ocr/crops/${encodeURIComponent(cropId)}`,
                          { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!res.ok) return null;
  const blob = await res.blob();
  return new Promise(resolve => {
    const fr = new FileReader();
    fr.onload = () => resolve(fr.result);
    fr.onerror = () => resolve(null);
    fr.readAsDataURL(blob);
  });
}

async function renderOcrReview(docId) {
  let intake;
  try { ({ data: intake } = await api(`/v1/documents/${encodeURIComponent(docId)}/ocr`)); } catch (_) { return; }
  const flagged = intake.tokens.filter(t => t.flags && t.flags.length);
  const meta = `${intake.source} | ${intake.pages} page(s) | engines: ${intake.engines.join(", ") || "none"} | ` +
               `mean confidence ${intake.mean_confidence === null ? "n/a" : (intake.mean_confidence * 100).toFixed(1) + "%"}`;
  const { card, body } = section(`OCR review: ${flagged.length} word(s) need verification`, meta, flagged.length ? "header-warn" : "");
  const v = intake.vision;
  if (v && v.status === "ok") {
    body.appendChild(el("div", { class: "vision-note",
      text: `Transcribed by an external vision model (${v.served_by || v.model}) after ${v.redacted_regions} identifier region(s) were blacked out. ` +
            "Drug names and numbers it read that the local OCR did not confirm are flagged. Verify every line against the original image." }));
  } else if (v && v.status) {
    body.appendChild(el("div", { class: "muted", text: `Vision transcription not used: ${v.status}.` }));
  }
  body.appendChild(el("div", { class: "muted",
    text: `Words below ${intake.thresholds.general * 100}% (or ${intake.thresholds.drug_or_numeral * 100}% for drug names and numbers) are flagged. ` +
          "Text is never auto-corrected; compare each reading with the image." }));
  const origBtn = el("button", { class: "btn btn-xs", type: "button", text: "View original image" });
  const origBox = el("div", { class: "orig-box" });
  origBtn.addEventListener("click", async () => {
    if (origBox.firstChild) { clear(origBox); return; }
    const u = await authedDataUrl(`/v1/documents/${encodeURIComponent(docId)}/original`, /^data:image\/(png|jpeg|tiff)/);
    if (u) origBox.appendChild(el("img", { class: "orig-img", src: u, alt: "original document image" }));
    else origBox.appendChild(el("div", { class: "muted", text: "Original not available as an image (PDF: download via the API)." }));
  });
  body.appendChild(el("div", {}, origBtn, origBox));
  for (const t of flagged) {
    const row = el("div", { class: "ocr-row" });
    const img = el("img", { class: "ocr-crop", alt: "image crop of the flagged word" });
    row.appendChild(el("div", { class: "ocr-crop-box" }, img));
    row.appendChild(el("div", { class: "ocr-info" },
      el("div", {}, el("strong", { text: t.read_as ? `[illegible] (read as "${t.read_as}")` : `"${t.text}"` }),
         ` page ${t.page}, ` + (t.confidence === null ? `read by vision model only (no confidence score)` :
                                 `confidence ${(t.confidence * 100).toFixed(0)}%`)),
      el("div", { class: "diag-meta-row" }, ...pills(t.flags, "rule-flag-pill flag-warn")),
      t.alternatives.length ? el("div", { text: `Other engine read: ${t.alternatives.join(", ")}` }) : null,
      t.candidates.length ? el("div", { text: `Possible drug (unconfirmed): ${t.candidates.map(c => c.generic_name).join(", ")}` }) : null));
    body.appendChild(row);
    if (t.crop_id) cropDataUrl(docId, t.crop_id).then(u => { if (u && u.startsWith("data:image/png")) img.src = u; });
  }
  clear($("ocrReviewSlot")).appendChild(card);
}

// Role-based views (FSD §11): the panel a role sees first on a phone when no alert is severe.
const ROLE_ORDER = {
  pharmacist: ["alerts", "codes", "note"],
  coder: ["codes", "alerts", "note"],
  doctor: ["alerts", "codes", "note"]
};

function setPanel(name) {
  $("workspace").dataset.panel = name;
  document.querySelectorAll(".phone-tab").forEach(t => t.setAttribute("aria-selected", String(t.dataset.panel === name)));
}

function updateTabLabels(result) {
  $("tabAlerts").textContent = result ? `Alerts (${result.safety_alerts.length})` : "Alerts";
  $("tabCodes").textContent = result ? `Codes (${result.diagnoses.length})` : "Codes";
}

function renderResults(result) {
  // Keep override reasons the reviewer already typed when the view is rebuilt (e.g. after a code edit).
  const typed = {};
  document.querySelectorAll(".override-code, .override-just").forEach(n => { typed[`${n.className}|${n.dataset.alertId}`] = n.value; });
  renderChips(result);
  renderDocumentFlags(result);
  renderDiagnoses(result);
  renderMedications(result);
  renderAlerts(result);
  renderGuidelines(result);
  $("disclaimerText").textContent = result.disclaimer;
  document.querySelectorAll(".override-code, .override-just").forEach(n => {
    const v = typed[`${n.className}|${n.dataset.alertId}`];
    if (v) n.value = v;
  });
  updateTabLabels(result);
  updateApproveState();
}

function scrollPanesToTop() {
  document.querySelectorAll(".pane").forEach(p => { p.scrollTop = 0; });
  const hl = $("highlightedSource");
  if (hl) hl.scrollTop = 0;
}

function showPanelsFor(result) {
  scrollPanesToTop();
  const severe = result.safety_alerts.some(a => SEVERE.includes(a.severity));
  setPanel(severe ? "alerts" : (ROLE_ORDER[$("reviewerRole").value] || ROLE_ORDER.doctor)[0]);
}

// Approve stays disabled until every severe alert has its override (UI only; the server checks again).
function updateApproveState() {
  const btn = $("approveBtn");
  let reason = "";
  if (!currentResult) reason = "Analyze or open a document first.";
  else {
    const { missing } = collectOverrides();
    if (missing.length) reason = `Add the override reason and justification for ${missing.length} severe alert(s) first.`;
    document.querySelectorAll(".override-state").forEach(s => {
      const id = s.dataset.alertId;
      const c = document.querySelector(`select.override-code[data-alert-id="${CSS.escape(id)}"]`);
      const j = document.querySelector(`input.override-just[data-alert-id="${CSS.escape(id)}"]`);
      const done = c && c.value && j && j.value.trim();
      s.className = `override-state ${done ? "done" : "todo"}`;
      s.textContent = done ? "Override complete" : "Needed before approval";
    });
  }
  btn.disabled = !!reason;
  $("approveWrap").title = reason;
  $("approveHint").textContent = reason;
  document.querySelectorAll('[data-review="reject"], [data-review="hold"]').forEach(b => { b.disabled = !currentResult; });
  $("exportBtn").disabled = !currentResult;
}

// ------------------------------------------------------------------ reviewer code edit (F8)
// Type-ahead over /v1/codes/search; the server only accepts codes from the ICD edition in force.
function codeEditControl(d) {
  const box = el("div", { class: "code-edit" });
  const chosen = pendingCodeEdits[d.id];
  if (chosen) {
    const undo = el("button", { class: "btn btn-xs", type: "button", text: "Undo" });
    undo.addEventListener("click", () => { delete pendingCodeEdits[d.id]; renderResults(currentResult); });
    box.append(el("span", { class: "code-edit-chosen", text: `Reviewer selection: ${chosen.code} ${chosen.title}` }), undo);
    return box;
  }
  const btn = el("button", { class: "btn btn-xs", type: "button", text: "Change code", "aria-expanded": "false" });
  btn.addEventListener("click", () => {
    btn.hidden = true;
    const listId = `codes-${d.id}`;
    const input = el("input", { type: "search", class: "code-search", placeholder: "Search ICD code or title",
                                "aria-label": `Search a code for ${d.documented_text}`, "aria-controls": listId,
                                autocomplete: "off" });
    const list = el("ul", { class: "code-results", id: listId, role: "listbox" });
    let timer = null;
    input.addEventListener("input", () => {
      clearTimeout(timer);
      const q = input.value.trim();
      if (q.length < 2) { clear(list); return; }
      timer = setTimeout(async () => {
        try {
          const { data } = await api(`/v1/codes/search?q=${encodeURIComponent(q)}&top_k=8`);
          clear(list);
          data.results.forEach(r => {
            const opt = el("button", { type: "button", class: "code-option", role: "option", text: `${r.code}  ${r.title}` });
            opt.addEventListener("click", () => {
              pendingCodeEdits[d.id] = { code: r.code, title: r.title };
              renderResults(currentResult);
            });
            list.appendChild(el("li", {}, opt));
          });
          if (!data.results.length) list.appendChild(el("li", { class: "muted", text: "No matching codes." }));
        } catch (err) { if (err.status !== 401) list.textContent = "Search failed."; }
      }, 250);
    });
    input.addEventListener("keydown", ev => { if (ev.key === "Escape") { renderResults(currentResult); } });
    box.append(input, list);
    input.focus();
  });
  box.appendChild(btn);
  return box;
}

// The note is shown in place with its evidence highlighted (diagnosis, medication, excluded text).
function showEvidenceSpans(result) {
  // Highlights by character offsets into raw_text; a span is used only if its text matches exactly.
  const text = result.raw_text || "";
  const spans = [];
  const add = (ev, cls) => { if (ev && text.slice(ev.start, ev.end) === ev.text) spans.push({ s: ev.start, e: ev.end, cls }); };
  result.diagnoses.forEach(d => (d.evidence || []).forEach(ev => add(ev, "ev-dx")));
  result.medications.forEach(m => (m.evidence || []).forEach(ev => add(ev, "ev-med")));
  (result.excluded_text_spans || []).forEach(ev => add(ev, "ev-excluded"));
  spans.sort((a, b) => a.s - b.s || b.e - a.e);
  const hl = clear($("highlightedSource"));
  let pos = 0;
  spans.forEach(sp => {
    if (sp.s < pos) return; // overlapping span: keep the first
    hl.appendChild(document.createTextNode(text.slice(pos, sp.s)));
    hl.appendChild(el("span", { class: `evidence-tag ${sp.cls}`, text: text.slice(sp.s, sp.e) }));
    pos = sp.e;
  });
  hl.appendChild(document.createTextNode(text.slice(pos)));
  showNoteView(true);
}

function showNoteView(highlighted) {
  show("evidenceBox", highlighted);
  show("noteEditor", !highlighted);
  show("editNoteBtn", highlighted);
}

// Dropdowns (Tools in the header, Export in the action bar): click to open, Esc or a click outside closes.
function toggleDropdown(menuId, btnId, open) {
  const menu = $(menuId);
  const willOpen = open === undefined ? !menu.classList.contains("open") : open;
  menu.classList.toggle("open", willOpen);
  $(btnId).setAttribute("aria-expanded", String(willOpen));
}

function closeDropdowns() {
  toggleDropdown("toolsMenu", "toolsBtn", false);
  toggleDropdown("exportMenu", "exportBtn", false);
}

// ------------------------------------------------------------------ review (BRU-4 per alert)
function collectOverrides() {
  const out = {};
  const missing = [];
  currentResult.safety_alerts.filter(a => SEVERE.includes(a.severity)).forEach(a => {
    const code = document.querySelector(`select.override-code[data-alert-id="${CSS.escape(a.id)}"]`);
    const just = document.querySelector(`input.override-just[data-alert-id="${CSS.escape(a.id)}"]`);
    const c = code ? code.value : "";
    const j = just ? just.value.trim() : "";
    if (!c || !j) missing.push(a.title);
    else out[a.id] = { reason_code: c, justification: j };
  });
  return { out, missing };
}

async function submitReview(action) {
  if (!currentDocumentId || !currentResult) { alert("No document loaded."); return; }
  const role = $("reviewerRole").value;
  if (!role) { alert("Your account has no reviewer role (doctor / coder / pharmacist)."); return; }
  const comments = $("reviewComments").value.trim();
  let overrides = {};
  if (action === "accept") {
    const { out, missing } = collectOverrides();
    if (missing.length) {
      alert(`BRU-4: each severe alert needs its own reason code and justification before approval.\nMissing: ${missing.join("; ")}`);
      return;
    }
    overrides = out;
  }
  const edits = Object.entries(pendingCodeEdits).map(([diagnosis_id, c]) => ({ diagnosis_id, code: c.code }));
  if (edits.length && action !== "accept") {
    alert("Code changes are saved with Approve. Undo them first to hold or reject.");
    return;
  }
  try {
    await api(`/v1/documents/${encodeURIComponent(currentDocumentId)}/review`, {
      method: "POST",
      json: { reviewer_role: role, action, override_reasons: overrides, comments: comments || null,
              modified_codes: edits.length ? edits : null }
    });
    setMeta(`Review '${action}' recorded for ${currentDocumentId} by ${me.username} as ${role} (audited).`);
    if (edits.length) {
      pendingCodeEdits = {};
      const { data } = await api(`/v1/documents/${encodeURIComponent(currentDocumentId)}/result`);
      currentResult = data;
      renderResults(data);
    }
  } catch (err) {
    if (err.status !== 401) alert("Review not saved: " + err.message);
  }
}

// ------------------------------------------------------------------ worklist (F8, FSD §11 queue management)
const QUEUE_LABEL = { hold_verify_prescriber: "Hold", mandatory_review: "Mandatory review", ready_for_quick_approval: "Quick approval" };

async function loadWorklist(queue) {
  worklistQueue = queue || worklistQueue;
  document.querySelectorAll("[data-queue]").forEach(t => t.setAttribute("aria-selected", String(t.dataset.queue === worklistQueue)));
  const list = clear($("worklistItems"));
  $("worklistStatus").textContent = "Loading...";
  try {
    if (worklistQueue === "audit") return await loadAuditSamples(list);
    const { data } = await api(`/v1/documents?queue=${worklistQueue}`);
    worklistItems = data.items;
    $("worklistStatus").textContent = `${data.items.length} document(s)`;
    data.items.forEach(it => {
      const open = el("button", { type: "button", class: "worklist-open",
                                  "aria-label": `Open ${it.document_id}, ${QUEUE_LABEL[it.overall_status] || it.overall_status}` },
        el("span", { class: `wl-status wl-${it.overall_status}`, text: QUEUE_LABEL[it.overall_status] || it.overall_status }),
        el("span", { class: "wl-id", text: it.document_id }),
        el("span", { class: "muted", text: ` ${it.received_at.replace("T", " ").substring(0, 16)} | ${it.content_type}` +
                     (it.diagnoses_count === null ? "" : ` | ${it.diagnoses_count} dx, ${it.medications_count} meds, ${it.severe_alerts_count} severe`) }),
        it.review_action ? el("span", { class: "muted", text: ` | ${it.review_action}${it.reviewed_by ? ` by ${it.reviewed_by}` : ""}` }) : null,
        it.restricted ? el("span", { class: "wl-status wl-restricted", text: "Restricted" }) : null);
      open.addEventListener("click", () => { closeModal("worklistModal"); openDocument(it.document_id); });
      list.appendChild(el("li", {}, open));
    });
  } catch (err) {
    $("worklistStatus").textContent = err.status === 403 ? "Not available for your role." : `Worklist unavailable: ${err.message}`;
  }
}

async function loadAuditSamples(list) {
  const { data } = await api("/v1/audit-samples?status=pending");
  $("worklistStatus").textContent = `${data.samples.length} pending second review(s). You cannot audit your own decision.`;
  data.samples.forEach(s => {
    const open = el("button", { type: "button", class: "btn btn-xs", text: "Open" });
    open.addEventListener("click", () => { closeModal("worklistModal"); openDocument(s.document_id); });
    const decide = agrees => async () => {
      try {
        await api(`/v1/audit-samples/${encodeURIComponent(s.document_id)}/complete`, { method: "POST", json: { agrees } });
        loadWorklist("audit");
      } catch (err) { if (err.status !== 401) alert(err.message); }
    };
    const yes = el("button", { type: "button", class: "btn btn-xs btn-success", text: "Agree with decision" });
    const no = el("button", { type: "button", class: "btn btn-xs btn-danger", text: "Disagree" });
    yes.addEventListener("click", decide(true));
    no.addEventListener("click", decide(false));
    list.appendChild(el("li", { class: "worklist-sample" },
      el("span", { class: "wl-id", text: s.document_id }),
      el("span", { class: "muted", text: ` accepted by ${s.original_reviewer} ` }), open, " ", yes, " ", no));
  });
}

async function openDocument(docId) {
  try {
    const { data } = await api(`/v1/documents/${encodeURIComponent(docId)}/result`);
    currentDocumentId = docId;
    currentResult = data;
    pendingCodeEdits = {};
    $("documentInput").value = data.raw_text || "";
    clear($("ocrReviewSlot"));
    renderResults(data);
    updateRoutingBanner(data.overall_status, data.routing_reasons || [], data.knowledge_base_notice);
    showEvidenceSpans(data);
    showPanelsFor(data);
    setMeta(`Opened ${docId} from the worklist.`);
    await renderOcrReview(docId);
    $("resultsContainer").focus();
  } catch (err) {
    if (err.status === 403 && err.detail && err.detail.error === "restricted") {
      if (err.detail.break_glass_available) requestBreakGlass(docId);
      else alert("This record is restricted. Your role cannot use break-glass access.");
    } else if (err.status !== 401) alert("Could not open the document: " + err.message);
  }
}

// ------------------------------------------------------------------ break-glass (G5)
let breakGlassDoc = null;
function requestBreakGlass(docId) {
  breakGlassDoc = docId;
  $("bgJustification").value = "";
  $("bgError").textContent = "";
  openModal("breakGlassModal");
}

async function confirmBreakGlass() {
  const justification = $("bgJustification").value.trim();
  try {
    const { data } = await api("/v1/break-glass", { method: "POST",
      json: { document_id: breakGlassDoc, reason_code: $("bgReason").value, justification } });
    closeModal("breakGlassModal");
    setMeta(`Break-glass access granted until ${data.expires_at.replace("T", " ").substring(0, 16)} UTC (audited).`);
    openDocument(breakGlassDoc);
  } catch (err) {
    $("bgError").textContent = typeof err.detail === "string" ? err.detail : err.message;
  }
}

async function openNextInQueue() {
  const { data } = await api("/v1/documents?queue=to_review&limit=50");
  const next = data.items.find(i => i.document_id !== currentDocumentId);
  if (next) openDocument(next.document_id);
  else setMeta("No other documents waiting for review.");
}

// ------------------------------------------------------------------ exports (F2)
async function authedBlob(path) {
  const token = sessionStorage.getItem(TOKEN_KEY);
  const res = await fetch(path, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.blob();
}

async function exportCsv() {
  if (!currentDocumentId) { alert("Open a document first."); return; }
  try {
    const url = URL.createObjectURL(await authedBlob(`/v1/documents/${encodeURIComponent(currentDocumentId)}/export.csv`));
    const a = el("a", { href: url, download: `${currentDocumentId}.csv` });
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (err) { alert("Export failed: " + err.message); }
}

async function openReport() {
  if (!currentDocumentId) { alert("Open a document first."); return; }
  const win = window.open("", "_blank");
  try {
    const blob = await authedBlob(`/v1/documents/${encodeURIComponent(currentDocumentId)}/report`);
    const url = URL.createObjectURL(new Blob([blob], { type: "text/html" }));
    if (win) win.location = url; else window.location.assign(url);
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (err) {
    if (win) win.close();
    alert("Report unavailable: " + err.message);
  }
}

// ------------------------------------------------------------------ keyboard shortcuts (FSD §11)
function inTextField(t) {
  return t && (t.isContentEditable || ["INPUT", "TEXTAREA", "SELECT"].includes(t.tagName));
}

function onKey(ev) {
  if (ev.key === "Escape") {
    closeDropdowns();
    const id = openDialogId();
    if (id) { ev.preventDefault(); closeModal(id); }
    return;
  }
  if (ev.ctrlKey || ev.metaKey || ev.altKey || inTextField(ev.target) || !me) return;
  if (openDialogId() && ev.key !== "?") return;
  const k = ev.key;
  if (k === "?") { ev.preventDefault(); openModal("helpModal"); }
  else if (k === "w") { ev.preventDefault(); openModal("worklistModal"); loadWorklist(); }
  else if (k === "n") { ev.preventDefault(); openNextInQueue(); }
  else if (k === "/") { ev.preventDefault(); $("resultsContainer").focus(); }
  else if (currentDocumentId && (k === "h" || k === "r")) { ev.preventDefault(); submitReview(k === "h" ? "hold" : "reject"); }
  else if (currentDocumentId && k === "a") {
    ev.preventDefault();
    if (confirm(`Approve ${currentDocumentId}?`)) submitReview("accept");
  }
}

// ------------------------------------------------------------------ de-identification (D3)
async function toggleDeid() {
  const input = $("documentInput");
  const btn = $("deidBtn");
  const text = input.value.trim();
  if (!text) { alert("Enter or load a document first."); return; }
  try {
    if (!deidMapId) {
      const { data } = await api("/v1/deid/mask", { method: "POST", json: { text } });
      input.value = data.deidentified_text;
      deidMapId = data.map_id;
      btn.textContent = "Restore PHI";
      setMeta(`Masked categories: ${data.categories_found.join(", ") || "none found"} | engine: ${data.engine} | ${data.validation_status} (automated masking can miss identifiers)`);
    } else {
      const { data } = await api("/v1/deid/restore", { method: "POST", json: { deidentified_text: text, map_id: deidMapId } });
      input.value = data.restored_text;
      deidMapId = null;
      btn.textContent = "De-identify PHI";
      setMeta("PHI restored (re-identification is audited).");
    }
  } catch (err) {
    if (err.status === 403) alert("Re-identification is limited to doctor / admin roles.");
    else if (err.status !== 401) alert("De-identification error: " + err.message);
  }
}

// ------------------------------------------------------------------ tools
async function searchLiveRxNav() {
  const q = $("rxnavQueryInput").value.trim();
  const out = clear($("rxnavOutput"));
  if (!q) return;
  out.textContent = "Looking up...";
  try {
    const { data } = await api(`/v1/drugs/rxnav?name=${encodeURIComponent(q)}`);
    clear(out).append(
      el("div", { class: "ok", text: `Resolved from: ${data.source}` }),
      el("div", { text: `Concept: ${data.generic_name}` }),
      el("div", { text: `RxNorm CUI: ${data.rxnorm_cui}` }),
      data.atc_code ? el("div", { text: `ATC: ${data.atc_code}` }) : "",
      data.term_type ? el("div", { text: `Term type: ${data.term_type}` }) : "",
      data.synonyms && data.synonyms.length ? el("div", { text: `Synonyms: ${data.synonyms.join(", ")}` }) : "");
  } catch (err) {
    clear(out).appendChild(el("span", { class: "error", text: `Not found / unavailable: ${err.message}` }));
  }
}

async function simulateCdsHook() {
  const out = clear($("cdsCardsOutput"));
  out.textContent = "Evaluating...";
  const mr = t => ({ resource: { resourceType: "MedicationRequest", medicationCodeableConcept: { text: t } } });
  const payload = {
    hook: "order-select", hookInstance: `hook-${Date.now()}`,
    context: { patientId: "patient-1", draftOrders: { entry: [mr($("cdsMedInput").value.trim())] } },
    prefetch: { medications: { entry: [mr($("cdsExistingInput").value.trim())] } }
  };
  try {
    const { data } = await api("/cds-services/medication-prescribe", { method: "POST", json: payload });
    clear(out);
    if (!data.cards || !data.cards.length) {
      out.appendChild(el("div", { class: "ok-box", text: "No interaction cards returned for this order." }));
      return;
    }
    data.cards.forEach(card => out.appendChild(el("div",
      { class: `alert-card ${card.indicator === "critical" ? "alert-contraindicated" : card.indicator === "warning" ? "alert-major" : "alert-moderate"}` },
      el("div", { class: "alert-header" }, el("span", { text: card.summary }), el("span", { text: `[${card.indicator.toUpperCase()}]` })),
      el("div", { class: "alert-body", text: card.detail }),
      card.suggestions && card.suggestions.length ? el("div", { class: "alert-ref", text: `Suggestions: ${card.suggestions.map(s => s.label).join("; ")}` }) : null,
      el("div", { class: "alert-ref", text: `Source: ${card.source.label}` }))));
  } catch (err) {
    clear(out).appendChild(el("div", { class: "error", text: `CDS hook error: ${err.message}` }));
  }
}

async function showFhirModal() {
  if (!currentDocumentId) { alert("Analyze a document first."); return; }
  try {
    const { data } = await api(`/v1/documents/${encodeURIComponent(currentDocumentId)}/fhir`);
    $("fhirJsonDisplay").textContent = JSON.stringify(data, null, 2);
    openModal("fhirModal");
  } catch (err) {
    if (err.status !== 401) alert("FHIR bundle unavailable: " + err.message);
  }
}

async function showAuditModal() {
  const status = clear($("auditChainStatus"));
  const entries = clear($("auditLogEntries"));
  try {
    const { data } = await api("/v1/audit/logs");
    status.append("Chain integrity: ",
      el("strong", { class: data.chain_integrity_verified ? "ok" : "error",
                     text: data.chain_integrity_verified ? "verified" : "BROKEN - investigate" }),
      ` (${data.total_records} events)`);
    data.recent_entries.slice().reverse().forEach(e => entries.appendChild(el("div", { class: "audit-entry" },
      el("div", { class: "audit-entry-head" },
        el("span", { text: `#${e.sequence} ${e.event_type}${e.document_id ? ` (${e.document_id})` : ""}${e.user_id ? ` - ${e.user_id}` : ""}` }),
        el("span", { class: "muted", text: e.timestamp })),
      el("div", { class: "mono-small", text: `hash ${String(e.entry_hash).substring(0, 24)}... prev ${String(e.previous_hash).substring(0, 16)}...` }))));
  } catch (err) {
    if (err.status === 403) status.textContent = "The audit trail is available to auditor / admin roles only.";
    else if (err.status !== 401) status.textContent = "Audit trail unavailable: " + err.message;
  }
  openModal("auditModal");
}

function copyFhir() {
  navigator.clipboard.writeText($("fhirJsonDisplay").textContent).then(() => setMeta("FHIR bundle copied."));
}

// ------------------------------------------------------------------ drug knowledge review (Phase I)
// Pharmacists decide candidate rules; nothing applies to patients until approved. Values are entered
// in typed fields per kind (the server validates them again, including the ICD-10-CM closed set).
const KB_PAGE = 25;
let kbOffset = 0;
const KB_FIELDS = {
  max_daily_dose: [["max_daily_dose_mg", "number", "Maximum daily dose (mg)"], ["route", "text", "Route"],
                   ["population", "select:adult", "Population"]],
  renal: [["threshold", "number", "Threshold (mL/min)"], ["measure", "select:egfr,crcl", "Measure"],
          ["apply_to_egfr", "bool", "Apply to eGFR results"]],
  ddi: [["severity", "select:contraindicated,major,moderate,minor", "Severity"], ["message", "textarea", "Alert message"]],
  contraindication: [["condition", "text", "Condition"], ["condition_terms", "list", "Matching terms (comma-separated)"],
                     ["icd10cm_prefixes", "list", "ICD-10-CM prefixes (comma-separated, optional)"],
                     ["severity", "select:contraindicated,major,moderate", "Severity"], ["message", "textarea", "Alert message"]],
  indication: [["indication", "text", "Indication"], ["terms", "list", "Matching terms (comma-separated)"]],
  pregnancy: [["severity", "select:none,moderate,major,contraindicated", "Severity"], ["text", "textarea", "Alert text"]],
  lactation: [["severity", "select:none,moderate,major,contraindicated", "Severity"], ["text", "textarea", "Alert text"]],
};
const KB_KIND_LABEL = { max_daily_dose: "Max daily dose", renal: "Renal", ddi: "Interaction", contraindication: "Contraindication",
                        indication: "Indication", pregnancy: "Pregnancy", lactation: "Lactation" };

function kbCanDecide() { return !!me && me.roles.includes("pharmacist"); }

function kbFieldInput(id, type, value) {
  if (type.startsWith("select:")) {
    const s = el("select", { id });
    s.appendChild(el("option", { value: "", text: "choose..." }));
    type.slice(7).split(",").forEach(o => s.appendChild(el("option", { value: o, text: o })));
    s.value = value === undefined || value === null ? "" : String(value);
    return s;
  }
  if (type === "bool") { const c = el("input", { id, type: "checkbox" }); c.checked = !!value; return c; }
  if (type === "textarea") { const t = el("textarea", { id, rows: "2", maxlength: "1000" }); t.value = value || ""; return t; }
  const i = el("input", { id, type: type === "number" ? "number" : "text", step: type === "number" ? "any" : null });
  i.value = value === undefined || value === null ? "" : (Array.isArray(value) ? value.join(", ") : String(value));
  return i;
}

function kbReadValue(kind, prefix) {
  const out = {};
  for (const [key, type] of KB_FIELDS[kind]) {
    const node = $(`${prefix}-${key}`);
    if (type === "bool") out[key] = node.checked;
    else if (type === "number") out[key] = node.value === "" ? null : Number(node.value);
    else if (type === "list") out[key] = node.value.split(",").map(x => x.trim()).filter(Boolean);
    else out[key] = node.value === "" ? null : node.value;
  }
  return out;
}

function kbDescribe(c) {
  if (c.kind === "ddi") return `${c.drug_name} + ${(c.context && c.context.other_name) || c.other_rxcui}`;
  if (c.kind === "renal") return `${c.drug_name}: ${(c.context && c.context.action) || c.subject}`;
  if (c.kind === "max_daily_dose") return `${c.drug_name} (${(c.context && c.context.route) || "route not stated"})`;
  return c.drug_name;
}

function kbEvidence(c) {
  const list = el("ul", { class: "kb-evidence" });
  (c.evidence || []).forEach(e => {
    const link = e.url && /^https:\/\//.test(e.url)
      ? el("a", { href: e.url, target: "_blank", rel: "noopener noreferrer", text: "source" }) : null;
    list.appendChild(el("li", {}, el("div", { class: "muted" }, `${e.source || ""} - ${e.section || ""} - ${e.version || ""} `, link),
      el("blockquote", { class: "kb-quote", text: e.text || "" })));
  });
  return list;
}

function kbItem(c) {
  const prefix = `kb-${c.id}`;
  const li = el("li", { class: "kb-item" });
  li.appendChild(el("div", { class: "kb-item-head" },
    el("span", { class: "badge", text: KB_KIND_LABEL[c.kind] || c.kind }), el("strong", { text: ` ${kbDescribe(c)}` }),
    el("span", { class: "muted", text: `  ${c.status}${c.supersedes_id ? " - source changed, replaces an earlier decision" : ""}` })));
  if (c.note) li.appendChild(el("div", { class: "muted", text: c.note }));
  li.appendChild(kbEvidence(c));
  const shown = c.final || c.proposed;
  if (c.status !== "pending") {
    li.appendChild(el("div", { class: "kb-decided" },
      `${c.status} by ${c.decided_by || "-"} ${c.decided_at ? c.decided_at.slice(0, 10) : ""}`,
      shown ? el("code", { text: ` ${JSON.stringify(shown)}` }) : null));
    return li;
  }
  if (!c.proposed) {
    li.appendChild(el("div", { class: "kb-abstain", role: "note",
      text: "The source gave no single value. Enter the value yourself or reject." }));
  }
  const form = el("div", { class: "kb-form" });
  for (const [key, type, label] of KB_FIELDS[c.kind] || []) {
    const id = `${prefix}-${key}`;
    form.appendChild(el("label", { for: id, text: label }));
    form.appendChild(kbFieldInput(id, type, shown ? shown[key] : (key === "route" && c.context ? c.context.route : undefined)));
  }
  if ((c.options || []).length) {
    const opts = el("div", { class: "kb-options" }, el("span", { class: "muted", text: "Values found in the source: " }));
    c.options.forEach(o => {
      const b = el("button", { type: "button", class: "btn btn-secondary btn-small", text: JSON.stringify(o) });
      b.addEventListener("click", () => {
        for (const [key, type] of KB_FIELDS[c.kind]) {
          const n = $(`${prefix}-${key}`);
          if (o[key] === undefined) continue;
          if (type === "bool") n.checked = !!o[key]; else n.value = Array.isArray(o[key]) ? o[key].join(", ") : o[key];
        }
      });
      opts.appendChild(b);
    });
    li.appendChild(opts);
  }
  li.appendChild(form);
  const noteId = `${prefix}-note`;
  li.appendChild(el("label", { for: noteId, text: "Review note (optional)" }));
  const note = el("input", { id: noteId, type: "text", maxlength: "2000" });
  li.appendChild(note);
  const err = el("div", { class: "login-error", role: "alert" });
  const approve = el("button", { type: "button", class: "btn btn-primary", text: "Approve" });
  const reject = el("button", { type: "button", class: "btn btn-danger", text: "Reject" });
  [approve, reject].forEach(b => { b.disabled = !kbCanDecide(); });
  async function decide(action) {
    err.textContent = "";
    const body = { action, note: note.value || null };
    if (action === "approve") body.value = kbReadValue(c.kind, prefix);
    try {
      await api(`/v1/knowledge/candidates/${encodeURIComponent(c.id)}/decision`, { method: "POST", json: body });
      li.replaceWith(kbItem(Object.assign({}, c, { status: action === "approve" ? "approved" : "rejected",
                                                    final: body.value || null, decided_by: me.username })));
      loadKbSummary();
    } catch (e) {
      const d = e.detail || {};
      err.textContent = d.problems ? d.problems.join("; ") : (d.codes ? `Unknown ICD-10-CM codes: ${d.codes.join(", ")}` : e.message);
    }
  }
  approve.addEventListener("click", () => decide("approve"));
  reject.addEventListener("click", () => decide("reject"));
  li.appendChild(el("div", { class: "kb-actions" }, approve, reject));
  li.appendChild(err);
  return li;
}

async function loadKbSummary() {
  const box = clear($("kbSummary"));
  const files = clear($("kbFiles"));
  try {
    const { data } = await api("/v1/knowledge/status");
    const b = data.by_status;
    box.appendChild(el("span", { text: `Mode: ${data.knowledge_base_class}. Pending ${b.pending}, approved ${b.approved}, ` +
      `rejected ${b.rejected}. Drugs with completed review: ${data.covered_drugs}. Active reviewers: ${data.active_reviewers}.` +
      (data.pending_source_updates ? ` ${data.pending_source_updates} pending item(s) come from changed sources.` : "") }));
    data.files.forEach(f => {
      const row = el("div", { class: "kb-file" }, el("code", { text: f.file }), el("span", { text: ` ${f.status.replace(/_/g, " ")}` +
        (f.signed_by ? ` (${f.signed_by})` : "") }));
      if (f.status !== "signed" && f.status !== "missing" && kbCanDecide()) {
        const sign = el("button", { type: "button", class: "btn btn-secondary btn-small", text: "Sign off this version" });
        sign.addEventListener("click", async () => {
          if (!confirm(`Sign off ${f.file}? You confirm you reviewed every rule in this exact file.`)) return;
          try { await api("/v1/knowledge/files/signoff", { method: "POST", json: { file: f.file } }); loadKbSummary(); }
          catch (e) { alert(e.message); }
        });
        row.appendChild(sign);
      }
      files.appendChild(row);
    });
  } catch (e) {
    box.textContent = e.status === 403 ? "Not available for your role." : `Status unavailable: ${e.message}`;
  }
}

async function loadKb(offset = 0) {
  kbOffset = Math.max(0, offset);
  const list = clear($("kbItems"));
  const params = new URLSearchParams({ status: $("kbStatus").value, limit: String(KB_PAGE), offset: String(kbOffset) });
  const drug = $("kbDrug").value.trim();
  if (drug) params.set("drug", drug);
  if ($("kbKind").value) params.set("kind", $("kbKind").value);
  $("kbListStatus").textContent = "Loading...";
  try {
    const { data } = await api(`/v1/knowledge/candidates?${params}`);
    $("kbListStatus").textContent = `${data.total} item(s); showing ${data.total ? kbOffset + 1 : 0}-${kbOffset + data.items.length}.`;
    data.items.forEach(c => list.appendChild(kbItem(c)));
    $("kbPrevBtn").disabled = kbOffset === 0;
    $("kbNextBtn").disabled = kbOffset + data.items.length >= data.total;
    const one = data.items.length && data.items.every(c => c.drug_rxcui === data.items[0].drug_rxcui) ? data.items[0] : null;
    show("kbCompleteBtn", !!(drug && kbCanDecide() && (one || data.total === 0)));
    $("kbCompleteBtn").dataset.rxcui = one ? one.drug_rxcui : "";
  } catch (e) {
    $("kbListStatus").textContent = e.status === 403 ? "Not available for your role." : `Unavailable: ${e.message}`;
  }
}

async function completeKbDrug() {
  let rxcui = $("kbCompleteBtn").dataset.rxcui;
  const drug = $("kbDrug").value.trim();
  if (!rxcui) {
    const { data } = await api(`/v1/knowledge/candidates?drug=${encodeURIComponent(drug)}&limit=1`);
    rxcui = data.items.length ? data.items[0].drug_rxcui : "";
  }
  if (!rxcui) { alert("No candidates are known for this drug; it cannot be marked complete from here."); return; }
  if (!confirm(`Mark the knowledge review of ${drug} complete? Documents using it will no longer be flagged.`)) return;
  try {
    await api(`/v1/knowledge/drugs/${encodeURIComponent(rxcui)}/complete`, { method: "POST", json: { name: drug } });
    $("kbListStatus").textContent = `${drug}: review marked complete.`;
    loadKbSummary();
  } catch (e) {
    alert(e.detail && e.detail.pending ? `${e.detail.pending} item(s) are still pending for this drug.` : e.message);
  }
}

function openKb() { openModal("kbModal"); loadKbSummary(); loadKb(0); }

// ------------------------------------------------------------------ wiring
document.addEventListener("DOMContentLoaded", async () => {
  $("loginForm").addEventListener("submit", doLogin);
  $("logoutBtn").addEventListener("click", doLogout);
  $("runPipelineBtn").addEventListener("click", runPipeline);
  $("reanalyzeBtn").addEventListener("click", reanalyzeDocument);
  $("viewFhirBtn").addEventListener("click", showFhirModal);
  $("viewAuditBtn").addEventListener("click", showAuditModal);
  $("deidBtn").addEventListener("click", toggleDeid);
  $("rxnavBtn").addEventListener("click", () => openModal("rxnavModal"));
  $("cdsBtn").addEventListener("click", () => openModal("cdsModal"));
  $("rxnavSearchBtn").addEventListener("click", searchLiveRxNav);
  $("cdsTriggerBtn").addEventListener("click", simulateCdsHook);
  $("copyFhirBtn").addEventListener("click", copyFhir);
  $("uploadBtn").addEventListener("click", () => $("fileUploadInput").click());
  $("fileUploadInput").addEventListener("change", handleFileUpload);
  $("documentInput").addEventListener("input", () => { if (deidMapId) setMeta("Text edited after masking - restore may be incomplete."); });
  document.querySelectorAll("[data-sample]").forEach(b => b.addEventListener("click", () => loadSample(b.dataset.sample)));
  document.querySelectorAll("[data-review]").forEach(b => b.addEventListener("click", () => submitReview(b.dataset.review)));
  document.querySelectorAll("[data-close]").forEach(b => b.addEventListener("click", () => closeModal(b.dataset.close)));
  $("worklistBtn").addEventListener("click", () => { openModal("worklistModal"); loadWorklist(); });
  $("kbBtn").addEventListener("click", openKb);
  $("kbSearchBtn").addEventListener("click", () => loadKb(0));
  $("kbPrevBtn").addEventListener("click", () => loadKb(kbOffset - KB_PAGE));
  $("kbNextBtn").addEventListener("click", () => loadKb(kbOffset + KB_PAGE));
  $("kbCompleteBtn").addEventListener("click", completeKbDrug);
  document.querySelectorAll("[data-queue]").forEach(b => b.addEventListener("click", () => loadWorklist(b.dataset.queue)));
  $("helpBtn").addEventListener("click", () => openModal("helpModal"));
  $("bgConfirmBtn").addEventListener("click", confirmBreakGlass);
  $("exportCsvBtn").addEventListener("click", exportCsv);
  $("reportBtn").addEventListener("click", openReport);
  $("reviewerRole").addEventListener("change", () => { if (currentResult) renderResults(currentResult); });
  document.addEventListener("keydown", onKey);
  // Redesign: dropdowns, banner details, note view, phone tabs, Export copies in the phone menu.
  $("toolsBtn").addEventListener("click", ev => { ev.stopPropagation(); toggleDropdown("exportMenu", "exportBtn", false); toggleDropdown("toolsMenu", "toolsBtn"); });
  $("exportBtn").addEventListener("click", ev => { ev.stopPropagation(); toggleDropdown("toolsMenu", "toolsBtn", false); toggleDropdown("exportMenu", "exportBtn"); });
  document.addEventListener("click", ev => { if (!ev.target.closest(".tools-menu, .export-menu")) closeDropdowns(); });
  document.querySelectorAll(".tools-list button, .export-list button").forEach(b => b.addEventListener("click", closeDropdowns));
  $("reasonsToggle").addEventListener("click", toggleReasonCodes);
  $("editNoteBtn").addEventListener("click", () => { showNoteView(false); $("documentInput").focus(); });
  document.querySelectorAll(".phone-tab").forEach(t => t.addEventListener("click", () => setPanel(t.dataset.panel)));
  $("exportFhirBtn").addEventListener("click", showFhirModal);
  $("menuCsvBtn").addEventListener("click", exportCsv);
  $("menuReportBtn").addEventListener("click", openReport);
  $("menuFhirBtn").addEventListener("click", showFhirModal);
  // The phone menu works without JavaScript (checkbox); with it, choosing an item also closes the menu.
  document.querySelectorAll("#navMenu button").forEach(b => b.addEventListener("click", () => {
    if (b.id !== "toolsBtn") $("navToggle").checked = false;
  }));
  updateApproveState();

  if (sessionStorage.getItem(TOKEN_KEY)) {
    try { await loadMe(); return; } catch (_) { /* fall through to login */ }
  }
  showLogin("");
});
