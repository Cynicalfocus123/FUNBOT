"""Authentication routes: sign up, log in, log out and the current user.

Mounted by :func:`app.api.create_app` under ``/auth``.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from ..audit import record as audit_record
from ..config import Settings
from ..db import Database
from ..models import AuthResponse, LoginRequest, SignupRequest, User, UserView
from ..referrals import signup_referral_allowed
from ..util import iso
from .accounts import create_user
from .deps import extract_token, get_current_user, get_optional_user
from .passwords import hash_password, verify_password
from .sessions import SESSION_COOKIE, create_session, delete_session
from .throttle import LoginThrottle

router = APIRouter(prefix="/auth", tags=["auth"])

#: Deliberately identical for "unknown user" and "wrong password".
_INVALID_CREDENTIALS = "invalid username/email or password"


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=settings.session_ttl_hours * 3600,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


@router.post("/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def signup(
    payload: SignupRequest, request: Request, response: Response
) -> AuthResponse:
    """Create a customer account, open a session and set the cookie."""
    db: Database = request.app.state.db
    settings: Settings = request.app.state.settings

    # Hash before taking the write lock: scrypt is intentionally slow.
    password_hash = hash_password(payload.password)
    referral_code = payload.referral_code.upper() if payload.referral_code else None

    try:
        async with db.transaction() as conn:
            async with conn.execute(
                "SELECT 1 FROM users WHERE username = ?", (payload.username,)
            ) as cur:
                if await cur.fetchone() is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="username is already taken",
                    )

            async with conn.execute(
                "SELECT 1 FROM users WHERE email = ?", (payload.email,)
            ) as cur:
                if await cur.fetchone() is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="email is already registered",
                    )

            referred_by: int | None = None
            ignored_referral_id: int | None = None
            if referral_code is not None:
                async with conn.execute(
                    "SELECT id FROM users WHERE referral_code = ?", (referral_code,)
                ) as cur:
                    referrer = await cur.fetchone()
                if referrer is not None:
                    if await signup_referral_allowed(
                        conn, int(referrer["id"]), _client_ip(request)
                    ):
                        referred_by = int(referrer["id"])
                    else:
                        ignored_referral_id = int(referrer["id"])

            user_id = await create_user(
                conn,
                username=payload.username,
                email=payload.email,
                password_hash=password_hash,
                referred_by=referred_by,
            )
            async with conn.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ) as cur:
                row = await cur.fetchone()
            user = User.from_row(row)
            await audit_record(
                conn,
                actor=user,
                action="user.signup",
                entity_type="user",
                entity_id=user.public_id,
                after={
                    "username": user.username,
                    "email": user.email,
                    "role": user.role.value,
                },
                ip=_client_ip(request),
            )
            if ignored_referral_id is not None:
                # Same IP as the referrer's last login within 24h: dropped, but
                # recorded so the operator can see why the referral did not apply.
                await audit_record(
                    conn,
                    actor=user,
                    action="referral.ignored",
                    entity_type="user",
                    entity_id=user.public_id,
                    after={
                        "referrer_id": ignored_referral_id,
                        "reason": "same_ip_recent_login",
                        "ip": _client_ip(request),
                    },
                    ip=_client_ip(request),
                )
    except sqlite3.IntegrityError as exc:
        # Safety net for a concurrent signup that wins the unique constraint.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="username or email is already taken",
        ) from exc

    token = await create_session(
        db,
        user.id,
        settings=settings,
        ip=_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_session_cookie(response, token, settings)
    return AuthResponse(user=UserView.from_user(user), token=token)


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest, request: Request, response: Response
) -> AuthResponse:
    """Exchange an identifier (username or email) and password for a session."""
    db: Database = request.app.state.db
    settings: Settings = request.app.state.settings
    throttle: LoginThrottle = request.app.state.login_throttle

    identity = payload.identity.strip()
    throttle_key = identity.lower()

    retry_after = throttle.retry_after(throttle_key)
    if retry_after is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many failed login attempts; try again later",
            headers={"Retry-After": str(retry_after)},
        )

    row = await db.fetchone(
        "SELECT * FROM users WHERE username = ? OR email = ?", (identity, identity)
    )
    if row is None or not verify_password(payload.password, row["password_hash"]):
        throttle.record_failure(throttle_key)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_INVALID_CREDENTIALS,
            headers={"WWW-Authenticate": "Bearer"},
        )

    throttle.reset(throttle_key)
    now = iso()
    user_before = User.from_row(row)
    async with db.transaction() as conn:
        await conn.execute(
            "UPDATE users SET last_login_at = ?, updated_at = ? WHERE id = ?",
            (now, now, row["id"]),
        )
        await audit_record(
            conn,
            actor=user_before,
            action="user.login",
            entity_type="user",
            entity_id=user_before.public_id,
            before={"last_login_at": user_before.last_login_at},
            after={"last_login_at": now},
            ip=_client_ip(request),
        )
    refreshed = await db.fetchone("SELECT * FROM users WHERE id = ?", (row["id"],))
    user = User.from_row(refreshed)

    token = await create_session(
        db,
        user.id,
        settings=settings,
        ip=_client_ip(request),
        user_agent=request.headers.get("user-agent"),
    )
    _set_session_cookie(response, token, settings)
    return AuthResponse(user=UserView.from_user(user), token=token)


@router.post("/logout")
async def logout(request: Request, response: Response) -> dict[str, str]:
    """Delete the presented session and expire the cookie."""
    db: Database = request.app.state.db
    settings: Settings = request.app.state.settings

    token = extract_token(request)
    user = await get_optional_user(request)
    if token is not None:
        await delete_session(
            db, token, actor=user, ip=_client_ip(request)
        )
    response.delete_cookie(
        key=SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return {"status": "ok"}


@router.get("/me", response_model=UserView)
async def me(user: User = Depends(get_current_user)) -> UserView:
    """Return the authenticated user."""
    return UserView.from_user(user)
