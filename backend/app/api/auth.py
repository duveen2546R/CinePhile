import re
import secrets
from datetime import timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..auth import (
    _DUMMY_HASH,
    _token_hash,
    clear_failures,
    current_user,
    end_session,
    hash_password,
    record_failure,
    start_session,
    too_many_failures,
    verify_password,
)
from ..config import settings
from ..db import get_session
from ..models import AuthSession, PasswordReset, User
from ..notify.email import render_password_reset, render_welcome
from ..timeutil import now_ist
from ..notify.service import send_and_log

router = APIRouter(prefix="/auth", tags=["auth"])


# Same rule as the users_email_shape check in the Supabase schema.
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _clean_email(v: str) -> str:
    v = v.strip().lower()
    if len(v) > 254 or not EMAIL_RE.match(v):
        raise ValueError("Enter a valid email address.")
    return v


class RegisterBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str
    password: str = Field(min_length=8, max_length=200)

    _email = field_validator("email")(_clean_email)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("Enter your name.")
        return v


class LoginBody(BaseModel):
    email: str
    password: str

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        return v.strip().lower()


def public(user: User) -> dict:
    from ..payments import is_premium
    return {"id": user.id, "email": user.email, "name": user.name, "premium": is_premium(user),
            "premium_until": user.premium_until.isoformat() if user.premium_until else None,
            "created_at": user.created_at.isoformat()}


async def _send_welcome(user_id: int, name: str, email: str) -> None:
    await send_and_log("welcome", render_welcome(name, email, settings.app_url), user_id=user_id)


@router.post("/register", status_code=201)
def register(body: RegisterBody, response: Response, tasks: BackgroundTasks,
             s: Session = Depends(get_session)):
    if s.exec(select(User.id).where(User.email == body.email)).first():
        raise HTTPException(409, "An account with this email already exists. Sign in instead.")
    user = User(email=body.email, name=body.name, password_hash=hash_password(body.password))
    s.add(user)
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "An account with this email already exists. Sign in instead.")
    s.refresh(user)
    start_session(s, user, response)
    tasks.add_task(_send_welcome, user.id, user.name, user.email)
    return public(user)


@router.post("/login")
def login(body: LoginBody, request: Request, response: Response,
          s: Session = Depends(get_session)):
    key = body.email
    if too_many_failures(key):
        raise HTTPException(429, "Too many wrong passwords. Try again in 15 minutes.")
    user = s.exec(select(User).where(User.email == body.email)).first()
    ok = verify_password(body.password, user.password_hash if user else _DUMMY_HASH)
    if not user or not ok:
        record_failure(key)
        raise HTTPException(401, "That email and password don't match an account.")
    clear_failures(key)
    start_session(s, user, response)
    return public(user)


# ---- forgot password

RESET_MINUTES = 60
RESET_COOLDOWN_SECONDS = 60  # at most one reset email a minute per account
FORGOT_MESSAGE = ("If an account uses that email, we've sent it a link to choose a new password. "
                  "Check your inbox (and spam folder).")


class ForgotBody(BaseModel):
    email: str

    _email = field_validator("email")(_clean_email)


class ResetBody(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=8, max_length=200)


async def _send_reset(user_id: int, name: str, email: str, link: str) -> None:
    await send_and_log("password_reset", render_password_reset(name, email, link, RESET_MINUTES),
                       user_id=user_id)


def reset_link(token: str) -> str:
    # The token sits after '#', so it never reaches a server log or a Referer header.
    return f"{settings.app_url.rstrip('/')}/#reset={token}"


@router.post("/forgot")
def forgot_password(body: ForgotBody, tasks: BackgroundTasks, s: Session = Depends(get_session)):
    """Email a reset link. The answer is the same whether or not the email has an account,
    so this can't be used to find out who has signed up."""
    key = f"forgot:{body.email}"
    if too_many_failures(key):
        raise HTTPException(429, "Too many reset requests. Try again in 15 minutes.")
    record_failure(key)  # counts requests, not failures: at most 8 per 15 minutes
    user = s.exec(select(User).where(User.email == body.email)).first()
    if user is None:
        return {"message": FORGOT_MESSAGE}
    recent = s.exec(select(PasswordReset).where(
        PasswordReset.user_id == user.id,
        PasswordReset.created_at > now_ist() - timedelta(seconds=RESET_COOLDOWN_SECONDS))).first()
    if recent is None:
        token = secrets.token_urlsafe(32)
        s.add(PasswordReset(token_hash=_token_hash(token), user_id=user.id,
                            expires_at=now_ist() + timedelta(minutes=RESET_MINUTES)))
        s.commit()
        tasks.add_task(_send_reset, user.id, user.name, user.email, reset_link(token))
    return {"message": FORGOT_MESSAGE}


@router.post("/reset")
def reset_password(body: ResetBody, response: Response, s: Session = Depends(get_session)):
    """Set a new password from an emailed link, sign out everywhere else, and sign in here."""
    row = s.exec(select(PasswordReset).where(PasswordReset.token_hash == _token_hash(body.token))).first()
    if row is None or row.used_at is not None or row.expires_at < now_ist():
        raise HTTPException(400, "This reset link has expired or was already used. Ask for a new one.")
    user = s.get(User, row.user_id)
    if user is None:
        raise HTTPException(400, "This reset link has expired or was already used. Ask for a new one.")
    user.password_hash = hash_password(body.password)
    row.used_at = now_ist()
    s.add(user)
    s.add(row)
    # Every other unused link and every signed-in browser stops working.
    for other in s.exec(select(PasswordReset).where(PasswordReset.user_id == user.id,
                                                    PasswordReset.id != row.id)).all():
        s.delete(other)
    for sess in s.exec(select(AuthSession).where(AuthSession.user_id == user.id)).all():
        s.delete(sess)
    s.commit()
    clear_failures(user.email)
    start_session(s, user, response)
    return public(user)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, s: Session = Depends(get_session)):
    end_session(s, request, response)


@router.get("/me")
def me(user: User = Depends(current_user)):
    return public(user)
