# Security testing (E3)

Audience: the client's security reviewer and the engineering team. This document maps automated
tests to OWASP ASVS 4.0.3 (Level 2 subset) and the OWASP Top 10 for LLM Applications (2025).
It is an engineering self-assessment, not a penetration test. An independent test is still
required before production.

## OWASP ASVS (subset)

| ASVS | Requirement (short) | Status | Evidence |
|---|---|---|---|
| V2.1.1 | Passwords at least 12 characters | Met | `create_user` rejects shorter passwords (test_phase_d) |
| V2.2.1 | Anti-automation on login | Met | Lockout after 5 failures in 15 min (`test_lockout_after_failed_logins`) |
| V2.4.1 | Passwords stored with an approved KDF | Met | scrypt, per-user salt (`src/auth/security.py`) |
| V2.8 | MFA for privileged accounts | Met | TOTP required for admin (test_phase_d) |
| V3.3.1 / V3.3.2 | Logout and idle / absolute timeout invalidate the session | Met | `test_logout_revokes_and_idle_timeout` |
| V3.5.3 | Tokens are signed and verified; `alg=none`, tampered and expired tokens rejected | Met | `test_tampered_alg_none_and_foreign_key_tokens_rejected`, `test_expired_token_rejected` |
| V4.1.1 / V4.1.3 | Access control enforced server-side on every route (deny by default) | Met | `test_every_non_public_route_requires_authentication` enumerates all routes |
| V4.1.2 | Role-based authorisation | Met | `test_role_matrix` |
| V4.2.1 | No access to other tenants' records (IDOR) | Met | `test_tenant_isolation_on_every_document_endpoint`, `test_feedback_for_other_tenant_document_rejected` |
| V5.1.4 / V5.3.4 | Typed input validation; parameterised queries | Met | Pydantic models, SQLAlchemy bound parameters; `test_injection_like_inputs_are_data` |
| V5.3.3 | Output encoding in the UI | Met | No `innerHTML` (`test_phase_d_frontend.py`) |
| V7.4.1 | Generic error messages with an id; no stack traces | Met | `test_unhandled_errors_do_not_leak_internals` |
| V8.3.4 / V7.1.1 | No sensitive data in logs | Met | `test_metrics_and_logs_contain_no_phi`; job errors store the class name only |
| V9.1.1 | TLS for all connections | **Not covered** | TLS terminates at the deployment's reverse proxy (to be configured) |
| V12.1.1 | Request size limits | Met | 413 above 5 MB JSON or 25 MB upload (`test_oversized_json_body_is_rejected`) |
| V12.1.2 | File type checked by content | Met | Magic-byte sniffing; 415 otherwise (test_phase_a_extra) |
| V12.5.1 | Uploaded files not served or executed | Met | Raw store is write-once and read-only; only OCR crops referenced by the document are served |
| V14.4 | Security headers (CSP, X-Frame-Options, nosniff, no-referrer) | Met | `test_security_headers_on_api_and_error_responses` |
| V14.5.3 | CORS: explicit origins, no credentials | Met | `test_cors_rejects_unknown_origin` |
| V1.14 / V14.2 | Dependency inventory and vulnerability scanning | **Partial** | `requirements.txt` is pinned; no automated CVE scan in CI yet |

Known limitations:
- The body-size check uses `Content-Length`. Chunked requests without it are limited only by the
  upload route's own capped read.
- `/metrics` is public unless `METRICS_PUBLIC=false`; restrict it at the proxy in production.
- No rate limiting beyond login lockout (to be done at the gateway).

## OWASP Top 10 for LLM Applications

The LLM components are disabled by default (open question 5). These controls apply when they are
enabled.

| ID | Risk | Control | Evidence |
|---|---|---|---|
| LLM01 | Prompt injection | Document text is treated as data. Instruction-like lines are excluded from extraction and shown to reviewers. The LLM may only choose among retrieved candidates | `test_phase_c_injection.py` |
| LLM02 | Sensitive information disclosure | No PHI in logs. External LLM use is gated by config and approval. De-identification before export | `test_metrics_and_logs_contain_no_phi`, D3 tests |
| LLM05 | Improper output handling | LLM output is validated against the closed candidate set. The UI renders as text only | `test_phase_c_coding.py`, `test_phase_d_frontend.py` |
| LLM06 | Excessive agency | Decision support only: no autonomous writes; every output needs a human decision (BRU-4 per-alert override) | Review endpoint tests |
| LLM09 | Misinformation | Abstain over guess; confidence routing; evidence spans; OCR gating | Phase A to E tests |
| LLM10 | Unbounded consumption | Request size limits; job retries with backoff and dead letter | E3 / D1 tests |
