# AI Clinical Coding & Medication Intelligence Agent

An evidence-grounded, human-in-the-loop clinical decision support and automated documentation intelligence system complying with the **Business Requirements Document (BRD v1.0)** and **Functional Specification Document (FSD v1.0)**.

---

## 🌟 Core Architecture & Capabilities

### 1. Ingestion & Clinical NLP (`src/nlp/`)
- **Clinical Abbreviation Expansion:** Expands clinical shorthand (e.g. `T2DM`, `HTN`, `BD`, `TDS`, `HS`, `SOS`, `PRN`, `Tab`, `Cap`) into standardized clinical terms.
- **Assertion & Negation Detection:** Rule-based NegEx/ConText-style detector (triggers inside and before the entity, scope termination, pseudo-triggers) for `present`, `absent`, `possible`, `historical` and `family`. Compound lines (`no diabetes and no hypertension`) are split and asserted per part. Only `present` diagnoses are coded; `possible` follows `UNCERTAIN_DIAGNOSIS_POLICY` (default outpatient: not coded) (**BRU-2**).
- **Medication Attribute Parser:** Extracts drug, strength (g/mg/mcg/mL/IU, doses in words), units per dose, form, route, frequency (OD/BD/TDS, `1-0-1` schedules, q8h, "x times a day", PRN), duration and instructions. Nothing is defaulted: a missing frequency or dose is flagged and the document is held (`hold_verify_prescriber`).
- **Sentence-level extraction (no headers needed):** Dictionary-based NER over every narrative sentence. Conditions come from ICD titles, inclusion terms and index terms of the edition in force; drugs come from RxNorm names, INN aliases and local brands. A drug becomes a medication only with medication context (strength, form, route, frequency or a prescribing verb); "stopped…", "allergic to…" and prose instructions never become medication lines. Past/family-history sections set the assertion. An optional LLM ensemble (off by default) can only add entities that are exact substrings and resolve in the vocabularies.
- **Allergy Extraction:** Allergy statements anywhere in the note ("allergic to", "hypersensitive to", ...), multiple allergens, reaction/severity; `NKDA` is recorded as explicitly none, and no mention is flagged `allergy_status_not_documented`.

### 2. Terminology Catalogs (`src/terminology/`, `data/terminologies/`)
- **ICD-10-CM code store:** official CDC/NCHS releases FY2026 (Oct 2025), FY2026 April-1 update and FY2027 (Oct 2026), about 98,000 codes each, with official billable flags. Excludes1/2, Includes, Code first, Use additional code, Code also and 7th-character definitions are parsed from the tabular XML and inherited from category/section/chapter. The Alphabetic Index (nonessential modifiers handled) and addenda change logs are loaded too. The edition is chosen by date of service and jurisdiction (BRU-7). A local overlay adds abbreviations, curated SNOMED maps and specificity queries, and is rejected if it names codes not in the edition. WHO ICD-10 loads from a WHO ClaML file you supply (not downloaded automatically). Not loaded: neoplasm table, drug/chemical table, external-cause index.
- **RxNorm store:** NLM RxNorm Current Prescribable Content (2 Nov 2026; about 5,900 ingredients, 4,100 brands). Brands, precise and multi-ingredient names resolve to base ingredients; INN names (e.g. Paracetamol) and 73 local (Indian) brands map to RxNorm ingredients; fuzzy matches are only candidates needing confirmation. **ATC is not in the Prescribable subset**, so ATC codes exist only for the 25 drugs in `data/knowledge/drug_knowledge.json`. Dose limits, renal thresholds and indications also exist only for those 25 drugs and are **unverified demo values**. RxNav live calls are off by default (`RXNAV_LIVE_ENABLED`).

### 3. ICD Hybrid Coding Engine (`src/coding/`)
- **Hybrid Retrieval:** Exact (title / inclusion / Alphabetic Index / curated synonym) + FTS5 BM25 + character-level fuzzy channel (misspellings), restricted to the loaded code set, with an ICD candidate cut-off. Optional, all off by default: an embedding channel (fastembed bge-small, ADR 0001-0002); an LLM query rewrite that turns weak mentions into clinical terms for normal closed-set retrieval; and an LLM selector that may only choose among retrieved candidates, must quote verbatim evidence and uses n=3 self-consistency (ADR 0004). The LLM features run only for synthetic tenants (Groq; never production, never real patient data).
- **Confidence:** Combined features (retrieval, self-consistency, OCR), isotonic/logistic calibrators and ECE are implemented. **Outputs are `uncalibrated` until a calibrator is fitted on the gold set (task E2)** with `python -m src.coding.calibration fit gold.jsonl`.
- **Combination Codes & Sequencing:** Data-driven rules (`data/coding/combination_rules.json`, citing OCG I.A.15, I.C.4.a, I.C.9.a.1-3). The code is chosen by the official 'Use additional code' notes: HTN + CKD 1-4 → I12.9, stage 5/ESRD → I12.0; HTN + HF → I11.0; HTN + HF + CKD → I13.0/I13.2; DM + CKD → E11.22/E10.22 plus the paired N18.x. Manifestations ('code first') are sequenced after their etiology, and symptoms are never principal when a definitive diagnosis exists. Section/chapter-level and Z-code 'use additional' notes are advisory.
- **Deterministic Rule Engine:** Excludes1, Use additional code and Code first from the official tabular notes; non-billable codes are flagged.
- **Clinician Queries (BR-012):** Generated only for a documentation gap (diabetes type, CKD stage, laterality, header code, unspecified code with specific alternatives). They are multiple-choice, using options from the code set plus 'Other' and 'Clinically undetermined', and never name codes or payment. ICD-10 → ICD-11 crosswalk from the WHO 2025-01 mapping tables (via the WHO ICD-10 ancestor, so marked approximate). SNOMED CT comes only from the 30 curated overlay maps.
- **Inferred Diagnosis Handling (BR-015, FR-601):** Diagnoses inferred from chronic medications are strictly tagged as `suggested_not_documented` and require explicit clinician confirmation.

### 4. Medication & Deterministic Safety Engine (`src/safety/`)
- **Indication Consistency Checker:** Evaluates whether each prescribed drug is approved or plausible for the patient's documented diagnoses (`supported`, `plausible`, `unsupported`, `unknown`).
- **Drug-Drug Interaction (DDI) Checker:** Uses DDInter (about 59,000 interaction pairs mapped to RxNorm ingredients) plus 15 label-cited curated rules (6 added 2026-11-24, pending pharmacist review) behind one adapter. Per drug pair the highest severity wins and all sources are cited. DDInter has no `contraindicated` level, and its download lacks some well-known severe pairs (see `tests/fixtures/safety_pack/`); curated rules fill part of that. **DDInter licence: CC BY-NC-SA 4.0, non-commercial.** **BRU-4** is enforced on review.
- **Lab-aware rules (ADR 0007, pending pharmacist review):** reads potassium, sodium, creatinine, eGFR, CrCl, glucose, HbA1c, INR, ALT/AST, platelets, haemoglobin and pregnancy tests from text, lists and tables. Rules cover high potassium, high INR, low sodium, raised liver enzymes, renal dosing (eGFR or CrCl as the label does) and pregnancy, each with its label or guideline citation or marked "unsourced". A value without a unit is used only when one unit is plausible, and is shown as "unit inferred" (`CLINICAL_AGENT_LAB_UNIT_INFERENCE=false` turns this off). An abnormal lab adds a neutral clinician query, never a diagnosis or code. There is no QTc rule (no licensed drug list).
- **One alert per issue:** findings on the same issue (for example hyperkalaemia) become one alert with one override. Every finding, source and severity it covers stays listed and is audited.
- **Drug-Allergy & Cross-Reactivity:** Scans patient allergy lists against drug classes and cross-reactive families (e.g. Penicillin $\to$ Cephalosporins).
- **Dose & Renal Contraindications:** Flags maximum daily dose violations and renal contraindications against patient eGFR/creatinine (e.g., Metformin when eGFR < 30 mL/min).
- **Clinical checks:** paediatric weight-based dosing (missing weight is flagged; mg/kg limits for paracetamol only); pregnancy status for RAS blockers/warfarin; eGFR via CKD-EPI 2021 when only creatinine is given; hepatic caution; AGS Beers; same-ingredient and ATC-level-4 duplication; serotonergic combinations; ISMP high-alert/controlled flags; LASA pairs. No QT list is shipped (licensed source required).
- **Treatment-guideline concordance (BR-026):** 4 clinical guideline summaries in JSON, selected by ICD code prefix, with citations. This part is a deterministic lookup table.
- **Coding-guideline retrieval (RAG, ADR 0005):** the FY2027 ICD-10-CM Official Coding Guidelines are parsed into 479 sections (`python -m src.terminology.ingest ocg`) and retrieved with BM25 + embeddings fused by RRF. With `OCG_GUIDELINE_EVIDENCE` on, every rule that cites a guideline section (Excludes1, code first / use additional code, the hypertension and diabetes combination rules, the diabetes-type default, uncertain diagnoses) shows the retrieved passage, section id and page to the reviewer; mappings are verified against the parsed headings (`reports/ocg_citation_map.md`). With `LLM_EXPLANATIONS` on, an LLM writes 1-3 sentence explanations grounded only in the note span, the code and the retrieved passages; every sentence must cite `[note]` (with an exact quote) or a provided `[OCG id]`, otherwise it is dropped. Retrieved text and explanations are display-only: they never change a code, confidence, status or routing. Both flags are off by default; explanations run only for synthetic tenants.

### 5. FHIR R4 Interoperability (`src/schemas/fhir.py`)
Generates HL7 FHIR R4 Bundles containing:
- `Patient` & `Encounter`
- `Condition` (with ICD-10-CM & SNOMED CT codings, tagged with `AI-generated-pending-review`)
- `MedicationRequest` (with RxNorm/ATC codings and dosageInstruction)
- `DetectedIssue` (clinical safety alerts and severity)
- `AllergyIntolerance`
- `CarePlan` (guideline investigations and lifestyle recommendations)
- `Provenance` (authoring agent versions and timestamped audit logs)

### 6. Cryptographic Hash-Chained Audit Trail (`src/audit/`)
Append-only SHA-256 hash chain (`audit_logs/audit_chain.jsonl`). Every stored field is covered by `entry_hash`; verification recomputes all hashes and reports the first bad sequence. Appends are locked across threads and processes. Records input/output SHA-256, versions, alert ids and reviewer decisions (free text stored only as hashes). Audit cannot be disabled. A pre-v2 chain is archived unchanged as `audit_chain.legacy-v1-*.jsonl` and referenced by hash from the new genesis record.

### 7. Interactive Reviewer Web UI (`frontend/`)
Split-view reviewer workspace for physicians, medical coders and pharmacists:
- Sign-in screen (bearer token in `sessionStorage`); the reviewer identity and role come from the token, not from a form field.
- Per-alert BRU-4 override controls (reason code + justification for every contraindicated/major alert).
- Evidence highlighting by character offset; instruction-like text excluded from extraction is shown struck through and listed.
- Missing dose / frequency / route are shown as "not written" (never defaulted). Uncalibrated confidence is labelled as such.
- All document-derived data is rendered with `textContent` (no `innerHTML`); no inline scripts (CSP `script-src 'self'`); no external fonts/CDNs.
- FHIR R4 Bundle viewer and audit-chain inspector (auditor/admin only).

---

## 🚀 Quick Start

### 0. Set up the virtual environment (once)
The project runs from its own virtual environment in `.venv` (Python 3.13), never the system Python. On Windows, `start.bat` creates it on first run. To do it by hand:
```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m spacy download en_core_web_sm
.venv\Scripts\Activate.ps1          # then `python ...` below uses the venv
```
On macOS / Linux: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && source .venv/bin/activate`. Every command below assumes the venv is active.

### 1. Run the Application
No users are shipped. Create one first (the password is prompted, or read from `CLINICAL_AGENT_NEW_PASSWORD`; at least 12 characters):
```bash
python -m src.auth.manage create-user --username dr.anand --roles doctor,coder,pharmacist
python -m src.auth.manage create-user --username audit1 --roles auditor
python -m src.auth.manage create-user --username admin1 --roles admin --mfa   # admin requires TOTP; secret shown once
python run.py
```
Storage defaults to SQLite at `data/runtime/app.db` with a write-once raw document store in `data/runtime/raw/`. Set `CLINICAL_AGENT_DATABASE_URL=postgresql+psycopg://...` for PostgreSQL. `CLINICAL_AGENT_PROCESSING_MODE=async` queues documents (`202`, poll `/status`); run workers with `python -m src.worker`, or set `CLINICAL_AGENT_WORKER_IN_PROCESS=true`. In production, `CLINICAL_AGENT_JWT_SECRET` (at least 32 characters) is required, and wildcard CORS is refused.
Open your browser at:
- **Reviewer Dashboard:** [http://127.0.0.1:8000/ui](http://127.0.0.1:8000/ui)
- **Interactive REST API Docs:** [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs)
- **Health Check:** [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health)

### 2. Build terminology stores (optional, about 1 minute)
Download the sources listed in `data/terminologies/sources.json` into `data/raw/` (CDC ICD-10-CM, NLM RxNorm Prescribable, DDInter), then:
```bash
python -m src.terminology.ingest          # writes data/build/*.sqlite + manifest.json
```
Without built stores the app falls back to the small JSON stub catalogs (`TERMINOLOGY_BACKEND=auto`). A running server picks up new builds with `POST /v1/admin/terminology/reload`.

**Optional embedding channel for ICD retrieval** (off by default; see `docs/adr/0001` and `0002`):
```bash
python -m src.terminology.ingest icd-embeddings      # FY2027; downloads BAAI/bge-small-en-v1.5 once (~67 MB, CPU/ONNX)
CLINICAL_AGENT_ICD_EMBEDDINGS_ENABLED=true python run.py
python scripts/eval_embeddings.py                      # off vs on -> reports/embeddings_eval.md
```
Embedding runs locally; no document text leaves the machine. An edition without an index (for example FY2026) reports "index not built" in `/v1/admin/terminology` and uses the lexical channels. A code found only by embedding scores at most 0.85, so it always needs review.

### 3. Evaluation, load and security testing (Phase E)
```bash
python -m src.evaluation.harness run data/eval/synthetic_fixture.jsonl --split all --out reports/fixture.json
python -m src.evaluation.harness lock gold.jsonl --lock data/eval/test_lock.json      # once the gold set exists
python -m src.evaluation.loadtest --text 50 --scanned 10 --concurrency 4              # P95 vs BO-6 targets
```
**Hard synthetic set and baseline.** `data/eval/synthetic_v1.jsonl` holds 300 hard records, regenerated with `python -m src.evaluation.synthetic --profile hard`. They cover misspellings, abbreviations, lay paraphrases, negated/historical/family mentions, rare codes, combination codes, drug-inferred diagnoses, benign drug pairs and planted severe alerts. All dates fall in ICD-10-CM FY2027.
```bash
python scripts/eval_baseline.py                                       # FY2027 store -> reports/baseline.json (+ .md)
python scripts/eval_baseline.py --backend stub --out reports/baseline_stub.json   # CI baseline
python scripts/alert_fp_analysis.py                                   # -> reports/alert_precision_analysis.md
```
The report shows where each ICD error starts: NER, assertion, retrieval (recall@10), cut-off, or ranking. CI (`eval-gate` job) reruns the stub evaluation and fails if `icd_top1_full` or `severe_alert_recall` drop more than 2 points below `reports/baseline_stub.json`. If you change the dataset, regenerate both baselines in the same commit.

**Results on synthetic_v1** (FY2027 store, 300 synthetic engineer-labelled records; not a gold set and not evidence of clinical performance). Measured 2026-12-11 on `main` after fixes-4; the LLM column is ADR 0004's chosen configuration (`openai/gpt-oss-120b`, rewrite + selector, embeddings on), synthetic tenant only, flags off by default:

| Metric | All off | Embeddings | Embeddings + LLM |
|---|---|---|---|
| ICD top-1 (full code) | 0.845 | 0.845 | 0.948 |
| ICD top-1 (3-char) | 0.868 | 0.868 | 0.972 |
| Candidate recall@10 | 0.818 | 0.829 | 0.868 |
| ECE | 0.042 | 0.042 | 0.015 |
| Severe-alert recall | 1.000 | 1.000 | 1.000 |
| Alert precision | 0.714 | 0.714 | 0.714 |
| Top-1 paraphrase / abbreviation | 0.408 / 0.607 | 0.408 / 0.607 | 0.775 / 0.893 |
| Top-1 misspelling / rare | 0.910 / 0.951 | 0.910 / 0.951 | 1.000 / 0.951 |

LLM latency reference (Groq free tier, 2026-12-08): P95 9.4 s per document excluding rate-limit waits, 13.3 s wall-clock. Details and caveats: `docs/adr/0004-llm-rewrite-selector.md`.
**Robustness harness (ADR 0006).** `python scripts/robustness_run.py` generates 2,000 perturbed synthetic notes (seed 4101; resumable, ~1 h on a CPU laptop), checks 14 safety invariants and writes `reports/robustness_report.md` and `reports/failure_triage.md`. Known gaps live in `data/eval/robustness_known_gaps.json`, each linked to a BACKLOG item; any other violation fails `tests/test_robustness_properties.py` (hypothesis, 200 examples in CI; `HYPOTHESIS_PROFILE=full` for 2,000+).

**Phase 2, lab-aware safety** (2026-12-22, 2,000 synthetic notes per corpus; full table in ADR 0006, "Phase 2 result"):
- **The alert precision target (0.70) is missed:** 0.681 on the new lab corpus (0.402 before) and 0.598 on dev (0.577 before).
- Severe-alert recall is 1.000 on both (0.480 before on the lab corpus). ICD accuracy is unchanged.
- **Flagged lines on dev fell from 2,655 to 417, partly because missing units are inferred.** If units are never inferred, 928 lines are flagged.
- **All lab rules await pharmacist review.** Guideline cut-offs are marked "source not read directly" until checked against the original documents.
- **The lab corpus was written by the same author as the rules**, so it does not show that the rules are clinically right.
- Secondary note: dev precision is 0.706 if its 110 planned lab alerts count as expected, because its expected alerts were written before the lab rules existed. This is not the official figure.

**Results across corpora** (all synthetic and engineer-labelled; not evidence of clinical performance). Dev is the tuning corpus (fixes-9, the same figures as fixes-8). Held-out v2 is a sealed set written after all fixes and run once with frozen code (2026-12-14). It is now spent: its flags-off result (0.710 full-code top-1, 1,500 notes) is the official independent number, and any later run on it with changed code is labelled "post-fix, not independent" (ADR 0006). Its LLM column is **interim**: Groq's free tier stopped the run at 80 of 1,500 notes. It will be replaced by the result on a pre-registered random sample of 300 notes (seed 20261218), run on the same frozen code over the next days. LLM on = ADR 0004's configuration.

| Metric | Dev, flags off | Dev, LLM on | synthetic_v1, flags off | synthetic_v1, LLM on | Held-out v2, flags off | Held-out v2, LLM on (INTERIM 80/1500) |
|---|---:|---:|---:|---:|---:|---:|
| Notes | 2,000 | not run | 300 | 300 | 1,500 | 80 |
| ICD top-1 (full code) | 0.808 | - | 0.852 | 0.948 * | 0.710 | 0.747 |
| ICD top-1 (3-char) | 0.899 | - | 0.868 | 0.972 * | 0.818 | 0.879 |
| Severe-alert recall | 1.000 | - | 1.000 | 1.000 * | 1.000 | 1.000 |
| ECE (raw) | 0.110 | - | 0.050 | 0.021 | 0.147 | 0.163 |
| Notes with an invariant failure | 0 | - | n/a | n/a | 1,500 (265 without RB-47) | 80 (16 without RB-47) |

\* Measured after fixes-4 (2026-12-11); the ECE column is after fixes-8 (RB-45). On the same 80 held-out v2 notes, flags off scores 0.679 full-code and 0.779 3-char top-1. Every held-out v2 note fails I3 on the frozen code because of one exporter bug (RB-47: a document id with an underscore gives an invalid FHIR id). fixes-9 fixes it and the v2 I5 / I9 / I14 failure forms. Re-run on the 265 v2 notes that failed them, all 265 pass every invariant (post-fix, not independent: the fixes were written after seeing these notes). Their ICD top-1 went from 72.0% to 70.9%: 7 diagnoses written on the same line as an injected instruction are now blanked and flagged for review, not coded (ADR 0006, "fixes-9 result"). The held-out v2 columns stay the frozen code's. Documents over 200,000 characters are refused with a clear message (RB-55).
See `docs/ANNOTATION_GUIDELINE.md`, `docs/SECURITY_TESTING.md`, `docs/PILOT_PLAN.md` and `docs/REGULATORY_NOTES.md`.

### 4. Run Test Suites
```bash
pip install -r requirements.txt
python -m pytest tests -q
```
Legacy modules also run individually, e.g. `python -m tests.test_nlp`.

---

### 5. Structured inputs, batch import, retention, deployment (Phase F)
- **HL7 v2 / FHIR / DOCX:** upload them like any file, or paste HL7 / FHIR JSON into the text box. They are turned into a plain note (age and sex only, never names or birth dates); the MRN, encounter and date of service go to the document record.
- **Batch import:** `python -m src.ingest.batch --dir inbox/ --tenant default_tenant --user batch.importer --process`
- **Malware scanning:** set `CLINICAL_AGENT_MALWARE_SCANNER=clamd` and `CLINICAL_AGENT_CLAMD_HOST` / `_PORT`. If the scanner is unreachable, uploads are refused (503). Production will not start without a scanner.
- **Retention:** set `CLINICAL_AGENT_RETENTION_RESULT_DAYS` / `_RAW_DOCUMENT_DAYS` (0 = keep), then run `python -m src.storage.retention --dry-run` and, after checking, without `--dry-run` (schedule it daily). The audit trail is never edited.
- **Docker:** `CLINICAL_AGENT_JWT_SECRET=... docker compose up --build` (agent + ClamAV). Build the terminology stores first. CI (`.github/workflows/ci.yml`) runs the tests, `pip-audit` and a CycloneDX SBOM.

### 6. Client decisions applied (Phase G)
- **No external AI on real data.** `CLINICAL_AGENT_EXTERNAL_APIS_ENABLED` (default off, refused in production) is the single switch for the vision LLM and live RxNav. Even when on, only tenants an admin marks `data_class: "synthetic"` can use them.
- **Self-hosted models:** `CLINICAL_AGENT_LLM_PROVIDER=self_hosted`, `_LLM_SELF_HOSTED_URL` (e.g. `http://llm:8000/v1` for vLLM, `http://localhost:11434/v1` for Ollama; private addresses only) and `_LLM_SELF_HOSTED_MODEL`. Then switch on `_LLM_CODE_SELECTOR` and / or `_LLM_EXTRACTION_ENSEMBLE`.
- **Knowledge base:** results say "development – not for clinical use" until `_KNOWLEDGE_BASE_CLASS=licensed` and `_KNOWLEDGE_BASE_NAME` are set. Production requires both.
- **FHIR push:** `_FHIR_PUSH_ENABLED=true`, `_FHIR_PUSH_BASE_URL`, and `_FHIR_PUSH_AUTH` = `bearer` (`_FHIR_PUSH_TOKEN`) or `client_credentials` (`_TOKEN_URL`, `_CLIENT_ID`, `_CLIENT_SECRET`). Set `_FHIR_PATIENT_IDENTIFIER_SYSTEM` if patients are identified by MRN. Only approved documents are sent; status at `/v1/documents/{id}/fhir-push`.
- **Break-glass:** admins restrict a patient (`POST /v1/admin/restrictions`) or a document (`/v1/admin/documents/{id}/restrict`). Doctors and pharmacists open one record with `POST /v1/break-glass` (reason + justification, 60 minutes). Auditors review and acknowledge at `/v1/break-glass`. Optionally set `_COMPLIANCE_WEBHOOK_URL`.
- **PostgreSQL:** `_DATABASE_URL=postgresql+psycopg://...` and `_AUDIT_BACKEND=database` (one audit chain for all hosts). `docker compose up` starts the agent, PostgreSQL and ClamAV.
- **Synthetic data:** `python -m src.evaluation.synthetic --n 300 --out data/eval/synthetic_generated.jsonl`, then `python -m src.evaluation.harness run data/eval/synthetic_generated.jsonl --split all`.

### 7. PostgreSQL in production (Phase H)
- **Local PostgreSQL:** `docker compose -f docker-compose.dev-db.yml up -d` starts a dev database on `127.0.0.1:15432`. Its passwords and `CLINICAL_AGENT_DATABASE_URL` live in the untracked `.env`, which `run.py` reads (tests never do). After first start, run `python -m src.storage.pg_admin init` with the `.env` values loaded.
- **Restricted database role:** `CLINICAL_AGENT_DB_ADMIN_URL=<owner login> CLINICAL_AGENT_DB_APP_PASSWORD=... python -m src.storage.pg_admin init --app-role cds_app` creates the tables and the `cds_app` login. The app connects as `cds_app`, which can only read and add audit records; a trigger refuses changes and deletes for everyone. Re-run `init` after each upgrade. `python -m src.storage.pg_admin check` tests the app's connection; production will not start if the app could rewrite the audit table.
- **Production settings:** PostgreSQL only, `?sslmode=verify-full` (or `verify-ca`), `_AUDIT_BACKEND=database`, and an anchor destination.
- **Audit anchors:** `_AUDIT_ANCHOR_FILE` (a share on another machine or WORM storage) and/or `_AUDIT_ANCHOR_WEBHOOK_URL` receive the chain head every `_AUDIT_ANCHOR_INTERVAL_MINUTES` (hashes only). `python -m src.audit.anchor verify` and `/v1/audit/logs` check the chain against them; a missed export shows in `/v1/monitoring/alerts`.
- **Backups:** `deploy/postgres/backup.sh` (the `pg-backup` compose service) writes an AES-256-encrypted `pg_dump` every 24 h with a checksum, keeping 35 days. Restore: `backup.sh restore FILE DBNAME`. Copy the backups off-site and keep `BACKUP_PASSPHRASE` somewhere else.

### 8. Pharmacist-reviewed drug knowledge base (Phase I)
- **Build the candidates** (public US sources, no PHI involved):
  1. `python -m src.knowledge rank-meps` picks the top 300 ingredients from AHRQ MEPS 2023. It needs `data/raw/meps/h248adat.zip` and `h248asu.txt` from the MEPS HC-248A page.
  2. `python -m src.knowledge fetch` downloads FDA labels (openFDA) and MED-RT relations (RxClass), cached in `data/raw/knowledge/`. Optionally set `CLINICAL_AGENT_OPENFDA_API_KEY`.
  3. `python -m src.knowledge import` creates pending candidates in the database. `python -m src.knowledge status` shows progress.
- **Register reviewers:** an admin registers each pharmacist with `POST /v1/admin/knowledge/reviewers` (username, full name, US state, licence number). The user needs the `pharmacist` role.
- **Review:** in the UI, use **Knowledge review**. For each candidate, check the quoted source sentence, then approve (value editable) or reject. When the source gave no single value, the pharmacist must enter one.
- **Sign off:** sign off the curated JSON files. A sign-off covers that exact file content.
- **Finish a drug:** mark its review complete.
- **Use it:** `CLINICAL_AGENT_KNOWLEDGE_BASE_CLASS=pharmacist_reviewed` and `_KNOWLEDGE_BASE_NAME=...`. Then only approved rules are used, DDInter is off, and documents with an unreviewed drug or unsigned file go to mandatory review that only a pharmacist can accept.
- **Upgrades:** re-run `python -m src.storage.pg_admin init` after upgrading, so the restricted role gets access to new tables.

## ⚠️ Current Limitations (honest status)
- Contraindication (6 rules), allergy-class (4 groups) and dose/renal knowledge (25 drugs) are still curated stubs; DDInter covers drug-drug interactions only.
- Safety pack recall (store backend): 25/25 severe cases caught (pack v1.2.0).
- OCR: PDF text layers (pdfplumber) and local printed-text OCR (RapidOCR / PP-OCR via ONNX, photos upscaled 2x, form-aware column order). Handwriting reads poorly locally, so it is flagged and held, never guessed. An optional **vision-LLM transcription** (Claude) exists for development on **synthetic data only** (client decision 2026-11-25: no external AI on PHI). It needs `CLINICAL_AGENT_EXTERNAL_APIS_ENABLED=true`, `CLINICAL_AGENT_VISION_LLM_ENABLED=true`, an `ANTHROPIC_API_KEY`, and a tenant an admin has marked `data_class: "synthetic"` in `/v1/admin/config`. Real-data tenants are always blocked, and production refuses the external-API switch.
- PostgreSQL is supported by code but not yet tested against a live server (credentials pending). The audit chain is still file-based (JSONL hash chain), not in the database.
- Extraction is rule/dictionary-based. LLM components can only use a self-hosted model (client decision); none is configured by default. No neural embeddings installed.
- Confidence is not calibrated yet. The E2 tooling (schema, agreement, locked splits, harness) is ready, but the expert gold set (at least 1,000 double-annotated records) does not exist yet. `data/eval/synthetic_fixture.jsonl` only exercises the harness.
- De-identification (Presidio + spaCy `en_core_web_sm` + regex) is NOT validated: biometrics and photos are not covered, and lower-case or unlabelled names can be missed. Do not treat it as HIPAA Safe Harbor compliant.
- Clinical decision support only: every output needs human review.

---

## 📡 REST API Summary

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/v1/auth/login` | Username + password (+ `otp` when MFA is enrolled or required) returns a bearer token. Also `/v1/auth/logout` and `/v1/auth/me` |
| `POST` | `/v1/documents` | Ingest (idempotent by tenant + SHA-256) and process; `202` in async mode |
| `GET` | `/v1/documents/{id}/status` | Processing status, attempts, review state |
| `GET` | `/v1/documents?queue=to_review\|reviewed\|all` | Reviewer worklist for your tenant: hold, then mandatory review, then quick approval, oldest first |
| `GET` | `/v1/documents/{id}/export.csv` | One row per code, medication, alert and allergy, with the review status (pending_review until a human decides). `/v1/exports/results.csv?since=&until=` exports the whole tenant (coder/auditor/admin) |
| `GET` | `/v1/documents/{id}/report` | Printable HTML review report (browser Print / Save as PDF) |
| `GET/POST` | `/v1/audit-samples`, `/v1/audit-samples/{id}/complete` | Random second review of accepted quick-approval documents (tenant `audit_sample_rate`, default 5%); `/v1/audit-samples/stats` gives the disagreement rate |
| `POST` | `/v1/documents/upload` | Upload text, PNG, JPEG, multi-page TIFF, PDF, HL7 v2 (ORU/MDM/ORM/RDE), FHIR R4 JSON (DocumentReference, Composition or a Bundle with one of them) or DOCX (type by content, max 25 MB). Every upload is malware-scanned before it is stored. The original file is stored; text comes from the PDF text layer or local OCR. Low-confidence words are flagged and the document is held. `422` when no text could be obtained |
| `GET` | `/v1/documents/{id}/ocr` | OCR words with confidence, flags, other-engine readings, unconfirmed drug candidates and crop ids |
| `GET` | `/v1/documents/{id}/ocr/crops/{crop_id}` | PNG crop of a flagged word (only crops of that document) |
| `GET` | `/v1/documents/{id}/result` | Retrieve structured canonical output |
| `GET` | `/v1/documents/{id}/fhir` | Export FHIR R4 Bundle |
| `POST` | `/v1/documents/{id}/review` | Submit review decision. `accept` requires `override_reasons[alert_id] = {reason_code, justification}` for every contraindicated/major alert (BRU-4) |
| `POST` | `/v1/deid/mask` | Mask detected PHI; the reversible map is stored encrypted and only a `map_id` is returned. Not validated (see `/v1/deid/coverage`) |
| `POST` | `/v1/deid/restore` | Re-identify with `map_id`: doctor/admin only, same tenant, audited |
| `GET` | `/v1/drugs/rxnav?name=` | Live NLM RxNav concept & ATC resolution |
| `GET` | `/cds-services` | HL7 CDS Hooks discovery endpoint for EHRs |
| `POST` | `/cds-services/medication-prescribe` | HL7 CDS Hooks `order-select` / `order-sign` evaluation |
| `POST` | `/v1/feedback` | Record a reviewer correction (mandatory reason code; context de-identified before storage) |
| `GET` | `/v1/feedback/dashboard` | Override rates, weekly routing mix, hold-rate spike, routing PSI drift |
| `GET` | `/v1/feedback/export` | De-identified fine-tuning export (admin) |
| `GET/PUT` | `/v1/admin/config` | Per-tenant jurisdiction, thresholds and formulary (admin) |
| `GET` | `/metrics` | Prometheus-format counters (route templates only, no PHI) |
| `GET` | `/v1/monitoring/alerts` | Hold-rate (abstention) and override spikes, OCR-confidence drop, routing drift PSI/KL (admin/auditor) |
| `GET` | `/v1/codes/search?q=` | Search ICD-10-CM terminology catalog |
| `POST` | `/v1/drugs/normalize` | Brand to generic & RxNorm/ATC normalization |
| `POST` | `/v1/safety/check` | Ad-hoc safety check on med list and diagnoses |
| `GET` | `/v1/audit/logs` | Inspect immutable audit log and verify chain integrity |
| `GET` | `/health` | Ops health status and active pipeline/terminology versions |
