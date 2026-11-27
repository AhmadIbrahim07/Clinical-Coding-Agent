# Clinical Coding & Medication Intelligence Agent: Project Overview

As of 26 Nov 2026. Shared, editable version: https://claude.ai/artifact/99VGZYVeWnNrba9RnwvncK

The agent reads prescriptions and clinical notes, codes the diagnoses in ICD-10-CM, checks the medicines for safety problems, and hands everything to a human for review before anything reaches a patient record. It is clinical decision support for the US market: it suggests, a qualified person decides.

## How it works

```mermaid
flowchart TD
    A["Intake<br/>Upload or EHR feed<br/>Virus scan, OCR<br/>Unclear text flagged"] --> B["Extraction<br/>Diagnoses, drugs, allergies, vitals<br/>Negation, history"]
    B --> C["Coding<br/>ICD-10-CM by date<br/>Drugs to RxNorm<br/>Real codes only"]
    C --> D["Safety checks<br/>Interactions, doses, allergy, kidney<br/>Fixed rules only"]
    D -- routed by risk --> H1["Hold: verify prescriber<br/>Unknown drug, missing dose,<br/>frequency or unclear text"]
    D -- routed by risk --> H2["Mandatory review<br/>Severe alert, low code confidence,<br/>unreviewed drug"]
    D -- routed by risk --> H3["Ready for quick approval<br/>Nothing flagged; a person<br/>still signs it off"]
    H1 --> R["Human review: doctor, coder or pharmacist<br/>Approve, hold or reject. Every severe alert<br/>needs its own written override reason"]
    H2 --> R
    H3 --> R
    R -- approved only --> E1["Sent to the EHR<br/>FHIR R4, no duplicates<br/>medicines stay proposals"]
    R -- approved only --> E2["Exports<br/>CSV file<br/>Printable report"]
```

A document passes four automatic steps and is routed by risk; nothing reaches the EHR until a person approves it, and the audit trail records every step (every step is hash-chained and tamper-evident; logs hold no patient data).

## What it does and does not do

The agent never acts on its own. Every result goes to a doctor, coder or pharmacist, who approves, holds or rejects it, and only approved results are sent on.

**What it does**

- Reads typed notes, PDFs, scanned images, Word files, HL7 v2 messages and FHIR documents.
- Finds diagnoses, medicines (with dose, frequency and duration), allergies, vital signs and lab values.
- Tells apart diagnoses that are present, ruled out, historical, possible or in the family history.
- Suggests ICD-10-CM codes, using the official US edition in force on the date of service.
- Matches each medicine to RxNorm, the US drug vocabulary.
- Checks for drug interactions, allergy and cross-allergy risks, maximum daily dose, kidney dosing, drug–disease contraindications, pregnancy, children's weight-based dosing and older-adult risks.
- Sorts every document into one of three routes: hold and ask the prescriber, mandatory review, or ready for quick approval.
- Produces FHIR R4 output and can send approved results to the hospital's EHR.

**Rules it never breaks**

- **Closed vocabulary:** it only chooses among real codes and drugs found in the official catalogues. It never invents a code or a drug.
- **Abstain over guess:** an unknown drug, a missing dose or frequency, or unreadable text puts the document on hold. A missing frequency is never assumed to be "once daily".
- **Negated and historical diagnoses are never coded as active:** "no diabetes" or "history of asthma" never becomes an active condition in the record.
- **Drug-inferred diagnoses stay suggestions:** if a note lists metformin but no diabetes, diabetes is suggested for confirmation, not coded.
- **Safety checks are fixed rules and database lookups.** AI may only help draft explanations.
- **Every severe alert needs its own written override reason** before a reviewer can approve.
- **Low OCR confidence is flagged, never auto-corrected:** below 0.80 for text, 0.90 for drug names and doses.
- **Document text is treated as untrusted:** instructions hidden in a document are ignored.
- **No patient data in logs or to outside AI services.**

## Who uses it

Five roles sign in through the web review screen; each sees and does only what its job needs.

| Role | What they do |
| --- | --- |
| Doctor | Submits notes, reviews results, approves or holds them; can open a restricted record in an emergency (break-glass) |
| Coder | Reviews and edits the suggested ICD-10-CM codes |
| Pharmacist | Reviews medicine alerts; the only role that can approve documents with drug knowledge not yet reviewed; reviews the drug knowledge base |
| Auditor | Reads the audit trail, second-checks a 5% random sample of decisions, acknowledges break-glass alerts |
| Admin | Manages users, tenants, restricted records and knowledge reviewers; admins must use two-factor sign-in |

The review screen shows each finding next to the words it came from, a worklist ordered by urgency, keyboard shortcuts, CSV export and a printable report.

## Knowledge sources

Coding uses official US vocabularies; the medicine-safety knowledge is still a development knowledge base, and every result says "not for clinical use" until a licensed or pharmacist-reviewed one is switched on.

| Source | Used for | Status |
| --- | --- | --- |
| ICD-10-CM FY2026, FY2026 April update, FY2027 (CDC) | Diagnosis codes, chosen by date of service | Official, public domain |
| RxNorm prescribable subset (NLM, Nov 2026) | Drug names and identifiers | Official, public domain |
| Curated rule files (interactions, contraindications, allergy cross-reactions, clinical checks) | Safety checks | Cited from drug labels; awaiting pharmacist sign-off |
| DDInter | Drug–drug interactions | Development only: non-commercial licence |
| WHO ICD-11 mapping | Optional crosswalk shown to reviewers | Always marked for review |
| LOINC and UCUM | Coding vital signs and lab values in FHIR | Standard vocabularies |
| FDA labels, MED-RT, ONC high-priority interaction list, MEPS top-300 drug list | Pharmacist-reviewed knowledge base (Phase I) | Built; 3,712 rules waiting for a pharmacist; on hold |
| Synthetic notes | Development and regression testing | No real patient data |

## Security, privacy and audit

Patient data stays inside the deployment, and every action leaves a tamper-evident trace.

- **Sign-in:** username and password, plus two-factor codes for admins. Every API route requires sign-in and checks the role.
- **Separate clinics:** each clinic (tenant) sees only its own documents.
- **Restricted records and break-glass:** an admin can restrict a patient or document. In an emergency, a doctor or pharmacist opens it for 60 minutes with a written reason. This is recorded and raises a compliance alert for an auditor.
- **No outside AI on patient data:** any outbound AI or lookup service is off by default. It is allowed only for tenants marked as synthetic, and it is refused in production. A self-hosted model on the hospital's own network can be used instead.
- **Uploads:** checked by a ClamAV virus scanner; files with active content are refused.
- **Tamper-evident audit trail:** every event is hash-chained. Changing, deleting or reordering a record is detected.
- **Audit trail in PostgreSQL:** the application's database login can only read and add audit records, and a database trigger blocks changes even by the owner.
- **Audit hash kept elsewhere:** every hour the latest chain hash is copied to another system, so even a full rewrite by a database administrator is caught.
- **Logs and data handling:** logs contain no patient data. Original documents are stored write-once, retention rules are configurable, and backups are encrypted (AES-256).

## Technology and deployment

It is a Python web service that runs in Docker containers with no cloud lock-in.

| Part | Technology |
| --- | --- |
| Application and API | Python 3.13, FastAPI, Pydantic |
| Database | PostgreSQL 17 in production; SQLite for local tests |
| Text reading (OCR) | RapidOCR on ONNX, pdfplumber for PDFs with text, OpenCV deskew and rotation |
| Standards in and out | FHIR R4 (output and REST push to the EHR), HL7 v2 (input), CSV, printable report |
| Optional AI | A self-hosted open model (vLLM or Ollama) on a private network, off by default |
| Virus scanning | ClamAV |
| Packaging | Docker image (about 1.65 GB, runs as a non-root user), Docker Compose stack with nightly encrypted backups |
| Quality checks | 605 automated tests; CI also runs them on PostgreSQL, scans dependencies for known vulnerabilities and produces a software bill of materials |

In production the service refuses to start if required settings are missing, for example the virus scanner, a certificate-verified database connection, the database audit trail or a named knowledge base.

## Client decisions that shape the build

The product owner settled the open questions on 25 and 26 Nov 2026; these are the ones that changed the design.

| Topic | Decision |
| --- | --- |
| Market and codes | US; ICD-10-CM FY2027, edition chosen by date of service (working default, client to confirm) |
| Language and input | English only; printed and digital text first, handwriting in Phase 2 |
| AI | No outside AI on patient data; self-hosted open models only; outside services only on synthetic data, behind a switch that is off by default |
| Hosting | Containers, no cloud lock-in |
| Database | PostgreSQL in production |
| EHR integration | FHIR R4 REST push first, HL7 v2 output later |
| Drug knowledge | Free US sources allowed in production only when every rule is signed off by a named US-licensed pharmacist; otherwise a licensed product |
| Drugs without reviewed knowledge | Flagged; the document needs a pharmacist's review |
| DDInter | Development only (non-commercial licence) |
| Emergency access | Break-glass for one patient or document, authorised roles, written reason, extra audit entry, compliance alert, auto-expiry |
| Data | Synthetic data for development; target 1,000+ expert-labelled real records for evaluation |
| Defaults accepted | Outpatient setting, hold documents that mention several patients, 5% random audit sampling, keep data unless a retention rule is set |

## Build history

The work ran in nine phases, each built test-first and approved by the product owner before the next began; Phase I is built but on hold.

| Phase | Date | What it delivered | Status |
| --- | --- | --- | --- |
| I | 26 Nov 2026 | Pharmacist-reviewed drug knowledge base: top-300 drug list from MEPS, FDA label and MED-RT importers, review screen, rules active only after sign-off | On hold |
| H | 26 Nov 2026 | PostgreSQL hardening: restricted database login, audit hash copied off-system, encrypted backups, local server moved to PostgreSQL | Approved |
| G | 25 Nov 2026 | Client decisions applied: outside-AI switch, self-hosted model support, knowledge-base labelling, FHIR push to the EHR, break-glass, synthetic data generator, audit trail in the database | Approved |
| F | 25 Nov 2026 | HL7, FHIR and Word input, batch import, CSV and printable report, vital signs in FHIR, 5% audit sampling, virus scanning, deskew, retention, Docker and CI | Approved |
| E | 25 Nov 2026 | OCR of scans and PDFs, evaluation harness, monitoring alerts, load and security tests, pilot plan | Approved |
| D | by 25 Nov 2026 | Production basics: database and job queue, sign-in and roles, de-identification, reviewer web screen, configuration, feedback governance | Approved |
| C | 24 Nov 2026 | Better extraction and coding: sentence-level reading, constrained code choice, confidence calibration, extra clinical checks, prompt-injection defence | Approved |
| B | 24 Nov 2026 | Real vocabularies: three ICD-10-CM editions (about 98,000 codes each), RxNorm, DDInter | Approved |
| A | 24 Nov 2026 | Safety bug fixes: negation and history handling, FHIR output follows them, regression tests | Approved |

## Where it stands and what is left

The software is built and tested; what stands between it and clinical use is real data, named reviewers, server setup and a compliance review.

**Verified so far**

- **Automated tests:** 605 pass on SQLite, and the suite also passes on a real PostgreSQL 17 server.
- **Synthetic evaluation:** 300 synthetic notes scored 100% on coding and caught 78 of 78 severe alerts. These notes follow the patterns the rules were written for, so they prove nothing about real-world accuracy.
- **Real services:** checked against real ClamAV, HAPI FHIR and PostgreSQL servers in Docker. This covered virus detection, a FHIR push with no duplicates on resend, the restricted database login and backup restore.

**Still to do in the software**

- **Self-hosted AI model:** none is installed yet, so the AI-assisted code choice has never been measured with a real model.
- **Handwriting:** reading is still weak. It needs a self-hosted vision model on a GPU (Phase 2).
- **HL7 v2 output:** deferred by decision.
- **Database migrations (Alembic):** needed before the first upgrade that changes existing tables.
- **SMART Backend Services sign-in for the EHR:** only needed if the hospital's EHR requires it.
- **Pharmacist-reviewed knowledge base (Phase I):** on hold.

**Server setup (not code)**

- Disk encryption.
- Off-site copies of backups and audit hashes.
- Point-in-time recovery targets.
- A secrets manager.
- An HTTPS front end, hosting and monitoring.

**Needs the client**

- [ ] About 1,000 expert-labelled real records to measure accuracy, from MIMIC-IV, n2c2 or a partner clinic under a data-use agreement
- [ ] A certified coder, a US-licensed pharmacist, a governance owner and pilot sites
- [ ] Confirm the market and code edition (US ICD-10-CM FY2027)
- [ ] HIPAA risk assessment, external security test, and a review of how FDA's clinical decision support guidance applies (scanned-image analysis and time-critical alerts point towards device software)

## Where to find more

The specifications (BRD, FSD, review and backlog) sit in a separate docs folder next to the project; everything else is in the repository's `docs/` folder.

| Document | What it covers |
| --- | --- |
| `BRD.md` (separate docs folder) | Business requirements: what the system must do and why |
| `FSD.md` (separate docs folder) | Functional specification: how each module works |
| `docs/PHASE_A_SUMMARY.md` to `docs/PHASE_I_SUMMARY.md` | What each phase built, tests, decisions and open items |
| `docs/REGULATORY_NOTES.md` | Draft notes for the regulatory lead (FDA, EU MDR) |
| `docs/SECURITY_TESTING.md` | Security test plan and results |
| `docs/PILOT_PLAN.md` | How a pilot at a clinic would run |
| `docs/ANNOTATION_GUIDELINE.md` | How coders and pharmacists label records for evaluation |
| `README.md` | Setup, running it, and every feature's settings |
