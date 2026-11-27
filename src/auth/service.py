"""
User / session service and FastAPI dependencies (D2).

Principal = identity from a validated token: username, roles, tenant. Endpoints depend on
`require_roles(...)`; reviewer identity for audit and review records is taken from the
principal, never from the request body.
"""

import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Dict, List, Optional

import jwt
from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from src.auth.security import (ROLES, fernet, hash_password, jwt_secret, new_totp_secret, verify_password,
                               verify_totp)
from src.config import settings
from src.storage.db import SessionRow, User, session, utcnow

_bearer = HTTPBearer(auto_error=False)
_failed: Dict[str, List[float]] = {}
_failed_lock = threading.Lock()
LOCKOUT_ATTEMPTS, LOCKOUT_WINDOW_S = 5, 900


@dataclass
class Principal:
    username: str
    roles: List[str]
    tenant_id: str
    jti: Optional[str] = None
    user_id: Optional[int] = None
    extra: Dict = field(default_factory=dict)

    def has(self, *roles: str) -> bool:
        return bool(set(self.roles) & set(roles))


class AuthError(Exception):
    pass


# ------------------------------------------------------------------ users
def create_user(username: str, password: str, roles: List[str], tenant_id: str = None, mfa: bool = False) -> Optional[str]:
    bad = set(roles) - ROLES
    if bad:
        raise ValueError(f"unknown roles: {sorted(bad)}")
    if not password or len(password) < 12:
        raise ValueError("password must be at least 12 characters")
    secret = new_totp_secret() if mfa else None
    with session() as s:
        if s.scalar(select(User).where(User.username == username)):
            raise ValueError("user exists")
        s.add(User(username=username, password_hash=hash_password(password),
                   roles=",".join(sorted(roles)), tenant_id=tenant_id or settings.DEFAULT_TENANT_ID,
                   mfa_secret_enc=fernet().encrypt(secret.encode()).decode() if secret else None))
        s.commit()
    return secret  # shown once for authenticator enrolment


def _locked(username: str) -> bool:
    now = time.time()
    with _failed_lock:
        attempts = [t for t in _failed.get(username, []) if now - t < LOCKOUT_WINDOW_S]
        _failed[username] = attempts
        return len(attempts) >= LOCKOUT_ATTEMPTS


def _record_failure(username: str):
    with _failed_lock:
        _failed.setdefault(username, []).append(time.time())


def _check_mfa(u: User, otp: Optional[str]) -> None:
    roles = u.roles.split(",")
    if bool(u.mfa_secret_enc) or bool(set(roles) & set(settings.MFA_REQUIRED_ROLES)):
        if not u.mfa_secret_enc:
            raise AuthError("MFA enrolment required for this role")
        if not otp:
            raise AuthError("otp_required")
        secret = fernet().decrypt(u.mfa_secret_enc.encode()).decode()
        if not verify_totp(secret, otp):
            _record_failure(u.username)
            raise AuthError("invalid or missing one-time code")


def issue_session(s, u: User) -> Dict:
    """Creates a server-side session row and the signed access token for user `u`."""
    roles = u.roles.split(",")
    jti = uuid.uuid4().hex
    now = utcnow()
    s.add(SessionRow(jti=jti, user_id=u.id, issued_at=now, last_seen=now))
    s.commit()
    exp = now + timedelta(minutes=settings.SESSION_ABSOLUTE_TIMEOUT_MINUTES)
    token = jwt.encode({"sub": u.username, "roles": roles, "tenant": u.tenant_id, "jti": jti,
                        "iat": int(now.timestamp()), "exp": int(exp.timestamp())},
                       jwt_secret(), algorithm=settings.JWT_ALGORITHM)
    return {"access_token": token, "token_type": "bearer", "expires_at": exp.isoformat(),
            "idle_timeout_minutes": settings.SESSION_IDLE_TIMEOUT_MINUTES, "roles": roles,
            "tenant_id": u.tenant_id, "username": u.username}


def login(username: str, password: str, otp: Optional[str] = None) -> Dict:
    if _locked(username):
        raise AuthError("account temporarily locked")
    with session() as s:
        u = s.scalar(select(User).where(User.username == username, User.active.is_(True)))
        if not u or not verify_password(password, u.password_hash):
            _record_failure(username)
            raise AuthError("invalid credentials")
        try:
            _check_mfa(u, otp)
        except AuthError as e:
            if str(e) == "otp_required":
                _record_failure(username)
                raise AuthError("invalid or missing one-time code")
            raise
        return issue_session(s, u)


def validate(token: str) -> Principal:
    try:
        claims = jwt.decode(token, jwt_secret(), algorithms=[settings.JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise AuthError("session expired")
    except jwt.PyJWTError:
        raise AuthError("invalid token")
    with session() as s:
        row = s.get(SessionRow, claims.get("jti"))
        if row is None or row.revoked:
            raise AuthError("session revoked")
        last = row.last_seen if row.last_seen.tzinfo else row.last_seen.replace(tzinfo=utcnow().tzinfo)
        if utcnow() - last > timedelta(minutes=settings.SESSION_IDLE_TIMEOUT_MINUTES):
            row.revoked = True
            s.commit()
            raise AuthError("session idle timeout")
        row.last_seen = utcnow()
        s.commit()
        return Principal(claims["sub"], list(claims.get("roles", [])), claims.get("tenant"), claims["jti"], row.user_id)


def logout(principal: Principal):
    with session() as s:
        row = s.get(SessionRow, principal.jti)
        if row:
            row.revoked = True
            s.commit()


# ------------------------------------------------------------------ FastAPI dependencies
def current_principal(request: Request, creds: HTTPAuthorizationCredentials = Depends(_bearer)) -> Principal:
    if not settings.AUTH_ENABLED:  # development only (rejected in production by settings validation)
        return Principal("dev-anonymous", sorted(ROLES), settings.DEFAULT_TENANT_ID)
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="authentication required", headers={"WWW-Authenticate": "Bearer"})
    try:
        p = validate(creds.credentials)
    except AuthError as e:
        raise HTTPException(status_code=401, detail=str(e), headers={"WWW-Authenticate": "Bearer"})
    request.state.principal = p
    return p


def require_roles(*roles: str):
    def dep(p: Principal = Depends(current_principal)) -> Principal:
        if not p.has(*roles):
            raise HTTPException(status_code=403, detail=f"requires one of roles: {', '.join(roles)}")
        return p
    return dep


ANY_USER = ("doctor", "coder", "pharmacist", "auditor", "admin", "service")
CLINICAL = ("doctor", "coder", "pharmacist", "admin")
READERS = ("doctor", "coder", "pharmacist", "auditor", "admin")
