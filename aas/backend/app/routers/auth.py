"""Auth endpoints. The very first registered user is auto-promoted to admin so
the system is usable out of the box; after that, creating users requires admin."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import (create_access_token, get_current_user, hash_password,
                    require_role, verify_password)
from ..db import get_session
from .. import ratelimit
from ..models import User
from ..schemas import RegisterIn, Token, UserOut

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/register", response_model=UserOut)
async def register(request: Request, body: RegisterIn,
                   session: AsyncSession = Depends(get_session)):
    # Unauthenticated by design (bootstrap), so it gets the same throttle —
    # otherwise it is an unmetered way to probe whether the farm has been set
    # up yet, and to hammer the DB.
    ratelimit.check(request, body.username)
    count = (await session.execute(select(func.count()).select_from(User))).scalar_one()

    # bootstrap: first user becomes admin, no auth required; afterwards admin-only
    if count > 0:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Users already exist; ask an admin to create accounts at "
            "/api/auth/admin-register",
        )

    exists = (await session.execute(
        select(User).where(User.username == body.username)
    )).scalar_one_or_none()
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Username taken")

    user = User(username=body.username, password_hash=hash_password(body.password),
                role="admin")  # first user
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


@router.post("/admin-register", response_model=UserOut)
async def admin_register(body: RegisterIn,
                         _: User = Depends(require_role("admin")),
                         session: AsyncSession = Depends(get_session)):
    exists = (await session.execute(
        select(User).where(User.username == body.username)
    )).scalar_one_or_none()
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "Username taken")
    user = User(username=body.username, password_hash=hash_password(body.password),
                role=body.role)
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user


@router.post("/login", response_model=Token)
async def login(request: Request,
                form: OAuth2PasswordRequestForm = Depends(),
                session: AsyncSession = Depends(get_session)):
    # Checked BEFORE the password is verified: a caller who is already over
    # budget should cost us no bcrypt round, which is otherwise a free way to
    # burn the Pi's CPU.
    ratelimit.check(request, form.username)

    user = (await session.execute(
        select(User).where(User.username == form.username)
    )).scalar_one_or_none()
    if user is None or not verify_password(form.password, user.password_hash):
        ratelimit.record_failure(request, form.username)
        # Same message for "no such user" and "wrong password" — distinguishing
        # them tells an attacker which usernames are worth attacking.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bad username or password")

    ratelimit.record_success(request, form.username)
    return Token(access_token=create_access_token(user))


@router.get("/me", response_model=UserOut)
async def me(user: User = Depends(get_current_user)):
    return user
