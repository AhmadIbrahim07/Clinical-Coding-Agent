"""
User administration CLI (D2). No default accounts or passwords are shipped.

    python -m src.auth.manage create-user --username dr.rao --roles doctor [--tenant clinic_a] [--mfa]

The password is read from the CLINICAL_AGENT_NEW_PASSWORD environment variable or prompted.
With --mfa (required for admin), the TOTP secret is printed once for authenticator enrolment.
"""

import argparse
import getpass
import os
import sys

from src.auth.service import create_user


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m src.auth.manage")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-user")
    c.add_argument("--username", required=True)
    c.add_argument("--roles", required=True, help="comma-separated: doctor,coder,pharmacist,auditor,admin,service")
    c.add_argument("--tenant", default=None)
    c.add_argument("--mfa", action="store_true")
    a = ap.parse_args(argv)
    pw = os.environ.get("CLINICAL_AGENT_NEW_PASSWORD") or getpass.getpass("Password (min 12 chars): ")
    try:
        secret = create_user(a.username, pw, [r.strip() for r in a.roles.split(",")], a.tenant, mfa=a.mfa)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    print(f"created {a.username}")
    if secret:
        print(f"TOTP secret (enrol in an authenticator app, shown once): {secret}")


if __name__ == "__main__":
    main()
