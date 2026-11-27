# Phase G summary: applying the client decisions of 25 Nov 2026

Status: approved by the product owner on 2026-11-25.

Phase G builds what the product owner's answers unblocked. Tests: 525 pass with the terminology
stores built. On the stub catalogs (as in CI), 480 pass and 45 store-only tests are skipped.
Phase G adds 48 tests in `tests/test_phase_g_*.py`.

## Decisions applied
- **Market:** US, ICD-10-CM FY2027 by date of service. This was already the default; no change.
- **Languages:** English only and printed or digital text first. This matches the current
  behaviour; no change.
- **AI:** no external AI on real data; self-hosted models only (G1, G2).
- **Knowledge:** open sources for development, labelled non-clinical (G3).
- **Integration:** FHIR R4 push first, HL7 v2 later (G4).
- **Break-glass:** built to the specification (G5).
- **Data:** synthetic data for development (G6).
- **Database:** PostgreSQL (G7).

## G1 External-API policy
- **One switch:** `EXTERNAL_APIS_ENABLED`, off by default, covers every outbound call that can
  carry document content: the vision LLM, live RxNav lookups and any non-self-hosted LLM.
- **Synthetic tenants only:** even when the switch is on, a call is allowed only for a tenant an
  admin has marked `data_class: "synthetic"`. Every tenant starts as `real`.
- **Production:** refuses to start with the switch on.
- **Removed:** the earlier "PHI approved under a BAA" path for the vision LLM
  (`VISION_LLM_PHI_APPROVED`) and the `LLM_ALLOW_EXTERNAL_PHI` flag. Any LLM provider name other
  than `self_hosted` is refused.
- **Tests changed** (the client decision invalidates their old setup):
  - `test_phase_e_vision.py` now enables vision through the switch with a synthetic tenant. The
    "blocked without BAA" test became "blocked for real-data tenants".
  - `test_phase_c_injection.py` dropped the line that set the removed flag; its expectation is
    unchanged.

## G2 Self-hosted LLM provider
- **Protocol:** `LLM_PROVIDER=self_hosted` speaks the OpenAI-compatible chat-completions API
  exposed by vLLM, Ollama, llama.cpp server and TGI, so any open model works (Llama, Qwen, Mistral,
  MedGemma, ...).
- **Private network only:** the endpoint must resolve to loopback, RFC 1918 or IPv6 unique-local
  addresses. Public addresses, including documentation ranges, are refused.
- **Request rules:** temperature 0, JSON-schema output, no tools. Servers that ignore `n` are
  asked again.
- **Failures:** any error falls back to the rule-based result. The existing closed-vocabulary
  checks still reject codes and drugs outside the candidate set.
- **Not run against a real model yet:** none is installed here. Running one needs a GPU or a CPU
  build of Ollama, which is your choice.

## G3 Knowledge-base class
- **Labelled outputs:** while `KNOWLEDGE_BASE_CLASS=development` (the default), every result
  carries "Development knowledge base ... NOT FOR CLINICAL USE". It appears in the UI banner, the
  CSV (`knowledge_base` column), the printable report, the FHIR bundle meta tag and the Provenance
  reason.
- **Routing unchanged:** the label doesn't affect routing.
- **Production:** requires `KNOWLEDGE_BASE_CLASS=licensed` and a `KNOWLEDGE_BASE_NAME`.
- **Test changed:** the Phase F retention test now supplies these two settings, because production
  settings require them; its expectation is unchanged.

## G4 FHIR R4 REST push (BR-030)
- **When:** only an Approve decision queues a push; hold, reject or no review never do. Off by
  default. One transaction Bundle per document.
- **No new patients or encounters in the EHR:**
  - Resources point at the EHR's own records: `Patient/<id>` as received, or
    `Patient?identifier=<system>|<MRN>` when `FHIR_PATIENT_IDENTIFIER_SYSTEM` is set.
  - With no usable patient reference nothing is sent, and the status says `no_patient_reference`.
  - An unknown encounter is left out.
- **What is sent:** diagnoses go as confirmed with a `human-reviewed` tag, and the Provenance
  names the reviewer. Medications stay draft proposals and are never orders.
- **No duplicates on retry:** each resource has a stable identifier and is sent as a conditional
  create (`ifNoneExist`). fullUrls are valid `urn:uuid` UUIDs.
- **Retries:**
  - 5xx, 408, 429 and network errors back off and retry, then dead-letter after
    `FHIR_PUSH_MAX_ATTEMPTS`.
  - Other 4xx responses fail without retry.
  - Admins can retry with `/v1/admin/fhir-push/{id}/retry`.
  - Every attempt is audited with status codes and counts only.
- **Auth:** none, a static bearer token, or OAuth2 client credentials (token cached). SMART
  Backend Services (signed JWT) is not built.
- **Production:** requires https.
- **Not run against a real FHIR server yet:** tests use a simulated server. A run against a HAPI
  FHIR server (possible with Docker) is the next check.

## G5 Break-glass access
- **Restrictions:** admins restrict a patient or a single document. A restricted record is closed
  to everyone except the clinician who submitted it. The API returns 403 with
  `break_glass_available`. The worklist shows it without details, and tenant exports skip it.
- **Who and how:** a doctor or pharmacist (`BREAK_GLASS_ROLES`) opens one document or one patient,
  with a reason code and a justification of at least 20 characters. Access expires after 60
  minutes (`BREAK_GLASS_MINUTES`) or when ended. The UI offers a dialog when a restricted record
  is opened.
- **Audit:** `BREAK_GLASS_GRANTED` is recorded, plus `BREAK_GLASS_ACCESS` on every request under
  the grant. The justification is stored encrypted, readable only by auditors and admins; the
  audit log keeps only its hash.
- **Compliance alert:**
  - Each grant is an open alert in `/v1/monitoring/alerts` until an auditor acknowledges it.
  - It can also be sent to `COMPLIANCE_WEBHOOK_URL` with ids, roles and times only (no PHI).
  - A webhook failure never blocks clinical access.

## G6 Synthetic data for development
- **Generator:** `python -m src.evaluation.synthetic` writes labelled notes in the gold-record
  format with provenance `synthetic_generated`. It is deterministic per seed and contains no names
  or identifiers. Every gold code is checked against the loaded edition.
- **Coverage:** negated, historical, family and possible diagnoses; missing frequency; two
  drug-drug interactions, a penicillin allergy and renal dosing.
- **Measured on 300 notes:**
  - ICD exact and 3-character accuracy: 100% (442 codes)
  - Assertion accuracy: 100%
  - Severe-alert recall: 78 of 78
  - Drug extraction F1: 1.0
  These numbers only show the pipeline still does what it was built to do. The notes follow the
  same patterns the rules were written for, so they are not evidence of real-world performance;
  every harness report says so.
- **Regression floor:** a test fails if accuracy or recall drops on a fixed synthetic set.

## G7 PostgreSQL readiness
- **Audit chain in the database:** `AUDIT_BACKEND=database` stores the hash chain in
  `audit_events`, with the same hashing and verification as the file chain.
  - The sequence number is the primary key, so concurrent writers on different hosts cannot fork
    the chain (tested with 8 threads × 25 events).
  - Tampering with any field, or deleting or reordering rows, is detected.
  - Recommended hardening is documented: give the app's database user insert and read access only
    on that table, and export the latest chain hash to another system regularly.
- **Compose:** `docker-compose.yml` now runs the agent with PostgreSQL 17 (password required, no
  published port), the database audit chain and ClamAV. It defaults to `development`, because
  production needs a licensed knowledge base.
- **CI:** a new job runs the whole test suite against a PostgreSQL 17 service with the database
  audit chain.
## Live verification with Docker (26 Nov 2026)
Run on this laptop with Docker Desktop (4 CPUs, 3.8 GB for Docker). `tests/test_live_services.py`
holds the live checks; they run only when `CLINICAL_AGENT_LIVE_CLAMD` / `CLINICAL_AGENT_LIVE_FHIR`
point at real services.
- **PostgreSQL 17 + database audit chain:** the full suite (525 tests) passed against a real
  PostgreSQL server with `AUDIT_BACKEND=database`. The data was confirmed to be in PostgreSQL. The
  chain verified intact after the run (363 records, including the 8-thread concurrency test).
- **ClamAV (clamav/clamav:stable):** it detected the EICAR test file directly, inside a ZIP and
  through the upload API (422, not stored), and passed clean files. It needs about 1 GB of memory.
- **HAPI FHIR 8.12.0 (R4):** an approved document landed as Conditions, MedicationRequest (draft
  proposal), AllergyIntolerance, Observations, DocumentReference, CarePlan and Provenance, linked to
  the EHR's existing Patient and Encounter.
  - Sending the same transaction again created no duplicates (conditional creates work).
  - A reference to a patient the server doesn't have was refused, not invented.
  - **Bug found and fixed:** HAPI's `$validate` showed that `Provenance.recorded` lacked a time
    zone, which FHIR's `instant` type requires. A regression test was added; resources created
    after the fix validate with no errors.
- **Container image:** it built (1.65 GB) and runs as uid 10001. Started with no configuration, it
  refuses to run in production mode (JWT secret missing).
  - `docker compose up` brought the agent, PostgreSQL and ClamAV to healthy.
  - Through the containerised API, a document was coded (I10), an EICAR upload was rejected by the
    stack's ClamAV, and the review and audit events were written to PostgreSQL.
  - Memory: agent about 230 MB, PostgreSQL about 55 MB, ClamAV about 1 GB.
- **Windows note:** some high ports (for example 50000–50059 and 55068–55932) are reserved by
  Windows/Hyper-V, and 5432 is already used by a local PostgreSQL. The test database used port
  15432.

## Not done / next
- **A self-hosted model:** none is installed, so the LLM-assisted code selection hasn't been
  measured with a real model.
- **HL7 v2 outbound:** deferred, per your decision.
- **Client items still open:** confirming the ICD market, choosing the licensed knowledge base,
  naming the pharmacist and coder reviewers, gold data and annotators, pilot sites and a
  governance owner.
