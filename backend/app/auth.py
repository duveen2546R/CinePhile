"""Accounts: password hashing, session cookies and the `current_user` dependency.

* Passwords: scrypt (Python standard library) with a random 16-byte salt per user.
* Sessions: a random token in an httpOnly, SameSite=Lax cookie. The database only keeps
  a SHA-256 of the token, so a leaked database can't be used to sign in.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from datetime import timedelta

from fastapi import Depends, HTTPException, Request, Response
from sqlmodel import Session, select

from .config import settings
from .db import get_session
from .models import AuthSession, User
from .timeutil import now_ist

COOKIE_NAME = "cinephile_session"

_N, _R, _P = 2**14, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_N}${_R}${_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, digest_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(digest_b64)
        digest = hashlib.scrypt(password.encode(), salt=salt, n=int(n), r=int(r), p=int(p),
                                dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# Used to spend the same time on unknown emails as on wrong passwords.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def start_session(s: Session, user: User, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    s.add(AuthSession(token_hash=_token_hash(token), user_id=user.id,
                      expires_at=now_ist() + timedelta(days=settings.session_days)))
    s.commit()
    response.set_cookie(
        COOKIE_NAME, token, max_age=settings.session_days * 86400, httponly=True,
        samesite="lax", secure=settings.cookie_secure, path="/",
    )


def end_session(s: Session, request: Request, response: Response) -> None:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        row = s.exec(select(AuthSession).where(AuthSession.token_hash == _token_hash(token))).first()
        if row:
            s.delete(row)
            s.commit()
    response.delete_cookie(COOKIE_NAME, path="/")


def user_from_request(s: Session, request: Request) -> User | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    row = s.exec(select(AuthSession).where(AuthSession.token_hash == _token_hash(token))).first()
    if row is None:
        return None
    if row.expires_at < now_ist():
        s.delete(row)
        s.commit()
        return None
    return s.get(User, row.user_id)


def current_user(request: Request, s: Session = Depends(get_session)) -> User:
    user = user_from_request(s, request)
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


# ---- simple in-memory brake on password guessing

_FAILS: dict[str, deque[float]] = defaultdict(deque)
MAX_FAILS = 8
WINDOW_SECONDS = 15 * 60


def too_many_failures(key: str) -> bool:
    q = _FAILS[key]
    cutoff = time.monotonic() - WINDOW_SECONDS
    while q and q[0] < cutoff:
        q.popleft()
    return len(q) >= MAX_FAILS


def record_failure(key: str) -> None:
    _FAILS[key].append(time.monotonic())


def clear_failures(key: str) -> None:
    _FAILS.pop(key, None)
