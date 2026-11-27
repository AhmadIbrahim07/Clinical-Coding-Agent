# Phase H summary: PostgreSQL production hardening

Status: approved by the product owner on 2026-11-26.

Phase H finishes the PostgreSQL work from the client decision of 25 Nov 2026 ("PostgreSQL in
production"). It covers the items left open after Phase G: least-privilege access to the audit
table, keeping the audit chain head outside the database, encrypted backups, and moving the local
server to PostgreSQL.

## H1 Production settings
In production the app refuses to start unless:
- the database is PostgreSQL;
- the connection verifies the server certificate (`sslmode=verify-full` or `verify-ca`, HIPAA
  45 CFR 164.312(e)(1)). `sslmode=require` is refused because it doesn't check whom it talks to.
  `DATABASE_REQUIRE_TLS=false` is the explicit opt-out for a database on the same host or a
  private container network;
- the audit chain is in the database (`AUDIT_BACKEND=database`);
- at least one anchor destination is set (H3).

## H2 Least-privilege database role
- `python -m src.storage.pg_admin init` runs with the owner login. It creates or updates the tables
  and creates the `cds_app` login that the application uses.
- **Ordinary tables:** `cds_app` can read, insert, update and delete. It cannot truncate, change
  the schema or own anything.
- **`audit_events`:** `cds_app` can only read and insert.
- **Trigger:** refuses UPDATE, DELETE and TRUNCATE on `audit_events` for every role, the owner
  included, unless someone drops the trigger first.
- **Startup check:** in production the app refuses to start if its role could rewrite the audit
  table: superuser, owner, UPDATE/DELETE/TRUNCATE rights, or a missing or disabled trigger.
- **Re-runs:** `init` is idempotent. Re-run it after every upgrade so new tables get their grants.

## H3 Audit anchors
- **What an anchor holds:** the chain id (the genesis hash), the latest sequence and its hash, and
  a time. No PHI and no user names.
- **Where it goes:** `AUDIT_ANCHOR_FILE` (append-only, meant to sit on another machine or WORM
  storage) and/or `AUDIT_ANCHOR_WEBHOOK_URL`.
- **When:** every `AUDIT_ANCHOR_INTERVAL_MINUTES` (default 60), from the API process or the
  standalone worker. Every export is itself audited.
- **Why:** the hash chain alone can't detect someone with full database rights replacing the whole
  chain with a new, internally consistent one, or cutting off its end. Checking against the
  anchors detects both (tested).
- **Checks:** `python -m src.audit.anchor verify`; `/v1/audit/logs` now includes `anchor_check`.
- **Alert:** if no anchor has been delivered for two intervals, an `audit_anchor_overdue` alert
  appears in `/v1/monitoring/alerts`.

## H4 Encrypted backups
- `deploy/postgres/backup.sh` (the `pg-backup` compose service) runs `pg_dump` every 24 hours,
  streams it through AES-256 gpg encryption (nothing unencrypted touches the disk) and writes a
  SHA-256 checksum. It keeps 35 days.
- `backup.sh restore FILE DB` checks the checksum, decrypts and restores.
- **Compose:** a one-shot `db-init` service sets up the role before the agent starts. The agent
  connects as `cds_app`. Four secrets are required: `CLINICAL_AGENT_JWT_SECRET`,
  `POSTGRES_PASSWORD`, `CLINICAL_AGENT_DB_APP_PASSWORD` and `BACKUP_PASSPHRASE`.
- **CI:** the PostgreSQL job also runs the live least-privilege test.

## H5 Local server on PostgreSQL
- **Database:** `docker-compose.dev-db.yml` runs PostgreSQL 17 on `127.0.0.1:15432`, with
  persistent data in volume `cds-dev-pg`.
- **Secrets:** they are in the untracked `.env`, which `run.py` reads. Tests and containers never
  read it.
- **What moved:** user accounts were copied from SQLite, so the same logins work. Old documents,
  sessions and the file audit chain stay in `data/runtime/app.db` and `audit_logs/`. The database
  audit chain started fresh.
- **Anchors (local):** written to `data/runtime/audit_anchors/cds.jsonl`. That is fine for
  development but not for production.

## Tests
- **Results:**
  - SQLite: 555 passed, 5 skipped (the live-service tests, which need configured services).
  - PostgreSQL 17 with the database audit chain: 555 passed and the live least-privilege test ran.
    A SQLite-only test failed there and was marked to skip on PostgreSQL.
- **New:** `tests/test_phase_h_postgres.py` has 29 tests, plus one live PostgreSQL test in
  `tests/test_live_services.py`.
- **Changed tests**, each now starting from settings production accepts (`PRODUCTION_BASE` in
  `tests/helpers.py`) and adding the one setting it probes:
  - The changed tests are in `test_phase_d`, `test_phase_e_vision`, `test_phase_f_malware`,
    `test_phase_f_retention`, `test_phase_g_external_policy`, `test_phase_g_fhir_push` and
    `test_phase_g_knowledge_class`.
  - **Why:** under H1 their old SQLite-based settings would be refused anyway, so a test expecting
    an error would pass even if its own rule broke.
  - **What changed:** their expectations are unchanged. Several now also check that the valid
    case is accepted.
- **`test_phase_f_deploy` G7 compose test:** the agent's database URL must now use the restricted
  `cds_app` login instead of the owner password.

## Verified on real services (26 Nov 2026, Docker on this laptop)
- **Least privilege:** as `cds_app`, UPDATE, DELETE and TRUNCATE on `audit_events`, CREATE TABLE
  and DROP TRIGGER were all refused. Normal tables stayed writable.
  - The trigger also stopped the owner.
  - Production startup refused the owner login and accepted `cds_app`.
- **Backup and restore:** a backup of the dev database was encrypted (no readable data in the
  file) and passed its checksum. It restored into a new database, whose audit chain then verified
  against the anchors. A wrong passphrase was refused.
- **Compose:** `db-init`, the role check from the agent image, an anchor export and the
  `pg-backup` service all worked in a throw-away stack.
- **Local server:** login worked, and a document and its audit events went to PostgreSQL. The
  chain and the anchor check both verified.

## Not done: needs infrastructure or a decision
- **Encryption at rest of the database disk:** this belongs to the host or managed service (for
  example LUKS or BitLocker, or the provider's storage encryption). The backups are encrypted.
- **Off-site copies:** someone must copy the backups and anchors to another site or WORM storage,
  and keep the backup passphrase in a secrets manager.
- **Point-in-time recovery:** WAL archiving (for example pgBackRest, or a managed service) is
  needed to restore to a moment between nightly backups. Recovery-point and recovery-time targets
  are a client decision.
- **Schema migrations:** they are still additive `create_all` plus `init`. Alembic is recommended
  before the first production upgrade that changes existing columns.
