# Regulatory file notes (E3), draft for the regulatory lead

Audience: the client's regulatory or quality lead. These are engineering notes to start the
technical file. They are not a regulatory determination or legal advice. The applicable regime
depends on open question Q1 (target geography and regulator).

## 1. Is it a medical device (SaMD)?

The software reads clinical documents and produces medication safety alerts (interactions,
contraindications, renal dosing) and ICD codes for a professional to review.

- **US (FDA):** non-device clinical decision support is defined by section 520(o)(1)(E) of the
  FD&C Act and FDA's CDS guidance (Sept 2022). Two features point towards device software
  functions under that guidance:
  - it analyses images (OCR of scanned prescriptions);
  - it produces patient-specific alerts that may be time-critical.

  The ICD coding function alone is administrative. A pre-submission discussion with FDA is
  advisable.
- **EU (MDR 2017/745):** software that provides information used to take decisions for
  diagnostic or therapeutic purposes falls under Annex VIII Rule 11. That makes it Class IIa at
  least, and higher if a wrong decision could cause serious deterioration.
- **India (CDSCO, MDR 2017):** software intended for medical purposes is regulated as a medical
  device; the risk class is set by the classification rules. To be confirmed with CDSCO guidance.

## 2. IEC 62304 (software life cycle)

- The proposed software safety class is **B or C**, pending the risk analysis. A missed
  contraindicated interaction could contribute to serious injury. External risk controls lower
  the class only if they are independent of the software: mandatory pharmacist review, and
  per-alert override with a reason (BRU-4).
- Already in place, usable as evidence:
  - test-first development, with every requirement traced to tests (phase summaries in `docs/`);
  - version labels on every output (pipeline, rules, code-system editions, calibration);
  - a hash-chained audit trail;
  - a pinned dependency list (SOUP inventory: `requirements.txt` plus the terminology manifest).
- Still missing:
  - a formal software development plan, configuration management and release procedure;
  - a SOUP risk assessment per dependency (OCR models, spaCy, Presidio, ONNX Runtime);
  - an anomaly-management process and a maintenance plan.

## 3. ISO 14971 (risk management): initial hazard list

| Hazard | Cause | Existing control | Verification |
|---|---|---|---|
| Missed severe interaction or contraindication | Data gap, unresolved drug name, OCR misread | Curated safety pack (BO-3); unresolved drug or low OCR confidence routes to hold; licensed DB (Q4) | `test_safety_pack.py`, E1 tests |
| Wrong drug or dose accepted | OCR misread, fuzzy match | Confidence gating at 0.80 (0.90 for drugs and numbers); fuzzy matches need confirmation; never auto-corrected | `test_phase_e_ocr.py` |
| Negated or historical diagnosis coded as active | Assertion error | Assertion handling (BRU-2); FHIR excludes inactive | `test_regression_review.py` |
| Invented code or drug | LLM hallucination | Closed candidate sets; LLM disabled by default | `test_phase_c_coding.py` |
| Alert fatigue leading to overrides of real alerts | Low precision | Severity ranking; precision monitoring; override spike alerts | E2 harness, E3 monitoring |
| Prompt injection via document text | Untrusted input | Instruction-like spans excluded and shown | `test_phase_c_injection.py` |
| Privacy breach | PHI in logs or exports | No PHI in logs; de-identified exports; encrypted re-identification maps | D3 / E3 tests |
| Automation bias | Over-reliance by reviewers | Mandatory human decision; disclaimers; confidence and evidence displayed | UI tests; pilot measurement |

Residual risk acceptability, benefit-risk and post-market surveillance are to be defined with the
client.

## 4. Related standards to plan for

IEC 82304-1 (health software product safety); IEC 62366-1 (usability engineering, including the
reviewer UI); ISO 27001 / HIPAA / DPDP Act 2023 (India) for information security and privacy;
FDA and IMDRF guidance on AI-enabled device software (predetermined change control for model
updates).
