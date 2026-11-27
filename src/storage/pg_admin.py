"""
PostgreSQL least-privilege setup (Phase H2; HIPAA 45 CFR 164.312(a)(1) access control and
164.312(c)(1) integrity; BR-032 tamper-evident audit trail).

Run once per deployment and again after every upgrade, with the owner / admin login (never the
login the application uses):

    CLINICAL_AGENT_DB_ADMIN_URL=postgresql+psycopg://cds:...@db:5432/cds?sslmode=verify-full \
    CLINICAL_AGENT_DB_APP_PASSWORD=... \
    python -m src.storage.pg_admin init --app-role cds_app

It creates or updates the tables (owned by the admin login), creates the application login role,
and grants it only what the application needs:
- ordinary tables: SELECT, INSERT, UPDATE, DELETE (no TRUNCATE, no DDL, no ownership);
- audit_events: SELECT and INSERT only;
- a trigger refuses UPDATE, DELETE and TRUNCATE on audit_events for every role that does not
  first drop the trigger, so even a mistaken GRANT cannot be used to rewrite the chain.
The application then connects as that role. `check` reports whether the configured application
connection could rewrite the audit table; in production the application refuses to start if so.

A database owner or superuser can still drop the trigger. That is what the audit anchors
(src/audit/anchor.py) are for: they keep the chain head outside the database.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from typing import List, Optional

AUDIT_TABLE = "audit_events"
_ROLE_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_RESERVED = {"public", "postgres", "current_user", "session_user", "current_role", "none"}

_TRIGGER_FN = f"""CREATE OR REPLACE FUNCTION {AUDIT_TABLE}_append_only() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
    RAISE EXCEPTION '{AUDIT_TABLE} is append-only (% refused)', TG_OP USING ERRCODE = '42501';
END
$fn$"""


def _role(name: str) -> str:
    if not name or not _ROLE_RE.fullmatch(name) or name in _RESERVED or name.startswith("pg_"):
        raise ValueError(f"invalid role name {name!r}: use lower-case letters, digits and _ (max 63)")
    return name


def _app_tables() -> List[str]:
    from src.storage.db import Base
    return [t.name for t in Base.metadata.sorted_tables if t.name != AUDIT_TABLE]


def hardening_sql(app_role: str) -> List[str]:
    """Statements run by `init` after the tables exist. Identifiers are validated, never quoted user text."""
    role = _role(app_role)
    tables = ", ".join(_app_tables())
    return [
        _TRIGGER_FN,
        f"DROP TRIGGER IF EXISTS {AUDIT_TABLE}_no_change ON {AUDIT_TABLE}",
        f"CREATE TRIGGER {AUDIT_TABLE}_no_change BEFORE UPDATE OR DELETE ON {AUDIT_TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {AUDIT_TABLE}_append_only()",
        f"DROP TRIGGER IF EXISTS {AUDIT_TABLE}_no_truncate ON {AUDIT_TABLE}",
        f"CREATE TRIGGER {AUDIT_TABLE}_no_truncate BEFORE TRUNCATE ON {AUDIT_TABLE} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {AUDIT_TABLE}_append_only()",
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
        f"GRANT USAGE ON SCHEMA public TO {role}",
        f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {role}",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON {tables} TO {role}",
        f"REVOKE ALL ON {AUDIT_TABLE} FROM {role}",
        f"GRANT SELECT, INSERT ON {AUDIT_TABLE} TO {role}",
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}",
    ]


def app_privilege_problems(engine) -> Optional[List[str]]:
    """None on non-PostgreSQL databases; otherwise what lets the connected role rewrite the audit chain."""
    if engine.dialect.name != "postgresql":
        return None
    from sqlalchemy import text
    q = text(f"""
        SELECT r.rolsuper,
               has_table_privilege(current_user, '{AUDIT_TABLE}', 'UPDATE'),
               has_table_privilege(current_user, '{AUDIT_TABLE}', 'DELETE'),
               has_table_privilege(current_user, '{AUDIT_TABLE}', 'TRUNCATE'),
               pg_has_role(current_user, c.relowner, 'USAGE'),
               EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgrelid = c.oid
                       AND t.tgname = '{AUDIT_TABLE}_no_change' AND t.tgenabled <> 'D'),
               EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgrelid = c.oid
                       AND t.tgname = '{AUDIT_TABLE}_no_truncate' AND t.tgenabled <> 'D')
        FROM pg_roles r, pg_class c
        WHERE r.rolname = current_user AND c.oid = to_regclass('{AUDIT_TABLE}')""")
    with engine.connect() as conn:
        row = conn.execute(q).first()
    if row is None:
        return [f"{AUDIT_TABLE} table not found"]
    superuser, upd, dele, trunc, owner, trg_change, trg_trunc = row
    problems = []
    if superuser:
        problems.append("application role is a superuser")
    if owner:
        problems.append(f"application role owns {AUDIT_TABLE} (it could drop the trigger)")
    for flag, priv in ((upd, "UPDATE"), (dele, "DELETE"), (trunc, "TRUNCATE")):
        if flag:
            problems.append(f"{priv} on {AUDIT_TABLE}")
    if not trg_change:
        problems.append(f"append-only trigger missing on {AUDIT_TABLE} (UPDATE/DELETE)")
    if not trg_trunc:
        problems.append(f"append-only trigger missing on {AUDIT_TABLE} (TRUNCATE)")
    return problems


def init(admin_url: str, app_role: str, app_password: Optional[str]) -> None:
    from sqlalchemy import create_engine, text

    from src.storage.db import Base, _add_missing_columns
    role = _role(app_role)
    engine = create_engine(admin_url, future=True)
    if engine.dialect.name != "postgresql":
        raise ValueError("pg_admin init needs a PostgreSQL admin URL")
    try:
        Base.metadata.create_all(engine)
        _add_missing_columns(engine)
        with engine.begin() as conn:
            exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).first()
            if not exists and not app_password:
                raise ValueError(f"role {role} does not exist: set CLINICAL_AGENT_DB_APP_PASSWORD to create it")
            if app_password:
                from psycopg import sql
                stmt = "ALTER ROLE {} WITH LOGIN PASSWORD {}" if exists else \
                    "CREATE ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT PASSWORD {}"
                raw = conn.connection.dbapi_connection
                with raw.cursor() as cur:            # password as a literal, never in logs
                    cur.execute(sql.SQL(stmt).format(sql.Identifier(role), sql.Literal(app_password)))
            for stmt in hardening_sql(role):
                conn.execute(text(stmt))
    finally:
        engine.dispose()


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.storage.pg_admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init", help="create tables, the app role and the append-only audit table")
    i.add_argument("--app-role", default="cds_app")
    sub.add_parser("check", help="check the configured application connection (CLINICAL_AGENT_DATABASE_URL)")
    a = ap.parse_args(argv)
    if a.cmd == "init":
        admin = os.environ.get("CLINICAL_AGENT_DB_ADMIN_URL")
        if not admin:
            print("error: set CLINICAL_AGENT_DB_ADMIN_URL to the owner / admin connection", file=sys.stderr)
            sys.exit(2)
        try:
            init(admin, a.app_role, os.environ.get("CLINICAL_AGENT_DB_APP_PASSWORD"))
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr)
            sys.exit(2)
        print(f"ok: schema ready, role {a.app_role} limited to SELECT/INSERT on {AUDIT_TABLE}")
        return
    from src.storage.db import get_engine
    problems = app_privilege_problems(get_engine())
    if problems is None:
        print("not PostgreSQL: nothing to check")
    elif problems:
        print("NOT OK: " + "; ".join(problems))
        sys.exit(1)
    else:
        print(f"ok: the application role cannot rewrite {AUDIT_TABLE}")


if __name__ == "__main__":
    main()
