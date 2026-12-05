import re

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from ..auth import (
    _DUMMY_HASH,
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
from ..models import User
from ..notify.email import render_welcome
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
    return {"id": user.id, "email": user.email, "name": user.name,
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


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, s: Session = Depends(get_session)):
    end_session(s, request, response)


@router.get("/me")
def me(user: User = Depends(current_user)):
    return public(user)
