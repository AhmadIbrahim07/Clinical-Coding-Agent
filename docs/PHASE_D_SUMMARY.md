# Phase D summary: production readiness

Status: complete, awaiting approval. Tests: 282 passed (store backend); 238 passed, 38 skipped (stub backend); all legacy `python -m tests.x` modules pass.

## D1: Persistence and job queue
- SQLAlchemy 2 models (`src/storage/db.py`): documents (unique by tenant + SHA-256), jobs, reviews, feedback, users, sessions, tenant config and encrypted de-id maps. The default is SQLite (WAL, foreign keys). PostgreSQL is used via `CLINICAL_AGENT_DATABASE_URL`.
- The raw store (`src/storage/raw_store.py`) is write-once and content-addressed. Files are read-only, and the checksum is verified on every read (`RawStoreIntegrityError`).
- Ingest is idempotent: resubmitting the same bytes returns the existing document with `duplicate: true`. Reusing a `document_id` with different content returns 409.
- Job queue: claims use `SKIP LOCKED` on PostgreSQL and a conditional UPDATE on SQLite. Failed jobs retry with exponential backoff and go to a dead letter after `JOB_MAX_ATTEMPTS`. Admins can requeue them. Only the error class name is stored, never message text that might contain PHI.
- Modes: sync (default) processes the document inline. Async returns 202, and workers run via `python -m src.worker` or in-process.

## D2: Authentication and authorisation
- Passwords are hashed with scrypt; there is a 12-character minimum and lockout after 5 failures in 15 minutes.
- JWTs carry a `jti` and are backed by server-side sessions with an absolute timeout (8 h), an idle timeout (30 min) and revocation on logout.
- TOTP MFA is required for admin; the secret is stored Fernet-encrypted.
- Roles are doctor, coder, pharmacist, auditor, admin and service. Each endpoint has a role check, and data is isolated by tenant.
- Review identity comes from the token. `reviewer_role` must be one of the user's roles (otherwise 403). Body `reviewer_id` values are ignored.
- No default users are shipped: create them with `python -m src.auth.manage create-user`.
- CORS uses explicit origins with credentials off. Security headers include a CSP. Production refuses to start without `JWT_SECRET` (32+ chars), and with auth disabled or a wildcard CORS origin.

## D3: De-identification
- Presidio with spaCy `en_core_web_sm`, plus regex patterns for labelled identifiers: MRN/UHID, DOB, phone (including Indian mobile numbers), SSN, Aadhaar/PAN, account, licence, device, vehicle, address, ZIP/PIN, age over 89, email, URL, IP, and patient and provider names.
- A clinical do-not-mask list (the NER lexicon plus eponyms) stops diseases such as "Parkinson" from being masked as names. Durations are not masked as dates.
- The reversible map is stored encrypted and only a `map_id` is returned. Restore is limited to doctor/admin in the same tenant and is audited.
- **Honest status: not validated.** `/v1/deid/coverage` lists coverage per HIPAA Safe Harbor identifier; biometrics and full-face photos are not covered. Lower-case or unlabelled names can be missed. A regression fixed this phase: a case-insensitive flag had made the name pattern swallow following clinical words ("has hypertensive").

## D4: Reviewer UI
- Sign-in screen: the token is kept in `sessionStorage`, the role selector is filled from `/v1/auth/me`, and an expired session returns to sign-in.
- All document-derived data is rendered with DOM nodes and `textContent` (no `innerHTML`).
- No inline handlers or scripts. The previous UI's `onclick=` attributes were silently blocked by the CSP. External Google Fonts were removed.
- BRU-4 controls appear per alert: every contraindicated or major alert gets its own reason code and justification. Approval is blocked client-side until all are filled, and the server enforces the same rule.
- Excluded instruction-like spans are listed and struck through in the source view. Evidence is highlighted by character offset, used only when the offset text matches exactly.
- Missing dose, frequency and route are shown as "not written". The old UI defaulted frequency to "Daily", which broke the abstain-over-guess rule.
- Async results are polled through `/status`. An `ocr_unavailable` upload says plainly that the file was stored but not processed.
- OCR crop previews are not applicable because there is no OCR engine yet (E1).
- Static tests: `tests/test_phase_d_frontend.py`.

## D5: Configuration and observability
- Paths derive from `BASE_DIR`; every setting can be overridden with an env var (`CLINICAL_AGENT_*`). `public_view()` hides secrets.
- Per-tenant settings: jurisdiction (validated), language, confidence thresholds per code and a formulary (a `non_formulary` review flag).
- `/metrics` exposes Prometheus counters and histograms: documents, failures, duration and queue depth. Logs are JSON and contain only route templates, never paths with ids, text or PHI (tested).

## D6: Feedback governance
- Reason codes are mandatory (enum). Reviewer identity comes from the token. Feedback on another tenant's document returns 404.
- Context is de-identified before storage. The export is de-identified and carries no reviewer identity.
- Dashboard: override rates, weekly routing mix, hold-rate spike (more than 3 SD and more than 5 percentage points) and routing PSI drift.

## Known limitations
- PostgreSQL code paths are not yet run against a live server; credentials are needed.
- The audit chain is still a file-based JSONL hash chain, not in the database.
- De-identification is unvalidated (see D3). The LLM stays disabled (open question 5).

## Changed tests (with justification)
- `test_api`, `test_cds_hooks`, `test_phase_a_extra` and the Phase B admin reload test now authenticate through `tests/helpers.auth_client`. Their old expectation, unauthenticated access to clinical endpoints, violates D2.
