"""
Credentials, tokens, MFA and encryption keys (D2).

- Passwords: scrypt (n=2^14, r=8, p=1) with a per-user random salt (stdlib hashlib).
- Tokens: JWT (HS256) with jti; the session row enforces the absolute and idle timeouts and
  allows revocation (logout). Identity and roles always come from the token, never the body.
- MFA hook: TOTP (RFC 6238, 30 s, 6 digits, +/-1 step). Required for roles in
  MFA_REQUIRED_ROLES, and for any user who has enrolled.
- Keys: JWT secret and a Fernet key (encrypts TOTP secrets and de-identification maps).
  Production must provide CLINICAL_AGENT_JWT_SECRET / CLINICAL_AGENT_FERNET_KEY; development
  generates them once into RUNTIME_DIR/secrets.json (owner-only file, never committed).
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import struct
import time
from typing import Optional

from cryptography.fernet import Fernet

from src.config import settings

ROLES = {"doctor", "coder", "pharmacist", "auditor", "admin", "service"}
REVIEWER_ROLES = {"doctor", "coder", "pharmacist"}


def _secrets_file():
    return settings.RUNTIME_DIR / "secrets.json"


def _load_secrets() -> dict:
    p = _secrets_file()
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    if settings.ENVIRONMENT == "production":
        raise RuntimeError("Secrets must be provided via environment in production")
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"jwt_secret": secrets.token_urlsafe(48), "fernet_key": Fernet.generate_key().decode()}
    p.write_text(json.dumps(data), encoding="utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return data


def jwt_secret() -> str:
    return settings.JWT_SECRET or _load_secrets()["jwt_secret"]


def fernet() -> Fernet:
    key = os.environ.get("CLINICAL_AGENT_FERNET_KEY") or _load_secrets()["fernet_key"]
    return Fernet(key.encode() if isinstance(key, str) else key)


# ------------------------------------------------------------------ passwords
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, dk_b64 = stored.split("$")
        dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), n=2 ** 14, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


# ------------------------------------------------------------------ TOTP (RFC 6238)
def new_totp_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode().rstrip("=")


def totp(secret_b32: str, at: Optional[float] = None, step: int = 30, digits: int = 6) -> str:
    key = base64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8))
    counter = int((at if at is not None else time.time()) // step)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    code = (struct.unpack(">I", h[o:o + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def verify_totp(secret_b32: str, code: str, window: int = 1) -> bool:
    now = time.time()
    return any(hmac.compare_digest(totp(secret_b32, now + d * 30), str(code or "").strip())
               for d in range(-window, window + 1))
