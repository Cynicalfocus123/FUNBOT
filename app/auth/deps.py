"""FastAPI dependencies for session authentication and role checks."""

from __future__ import annotations

from typing import Awaitable, Callable

from fastapi import Header, HTTPException, Request, status

from ..models import Role, User, UserStatus
from .sessions import SESSION_COOKIE, lookup_session


def extract_token(request: Request) -> str | None:
    """Read the raw token: ``Authorization: Bearer`` first, then the cookie."""
    header = request.headers.get("Authorization")
    if header:
        scheme, _, credentials = header.partition(" ")
        if scheme.lower() == "bearer" and credentials.strip():
            return credentials.strip()
    cookie = request.cookies.get(SESSION_COOKIE)
    return cookie or None


async def _resolve_user(request: Request) -> User | None:
    token = extract_token(request)
    if token is None:
        return None
    db = request.app.state.db
    user_id = await lookup_session(db, token)
    if user_id is None:
        return None
    row = await db.fetchone("SELECT * FROM users WHERE id = ?", (user_id,))
    if row is None:
        return None
    return User.from_row(row)


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="not authenticated",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_user(request: Request) -> User:
    """Require a valid session; 401 when absent/expired, 403 when banned."""
    user = await _resolve_user(request)
    if user is None:
        raise _unauthorized()
    if user.status is UserStatus.BANNED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="account is banned"
        )
    return user


async def get_optional_user(request: Request) -> User | None:
    """Return the session user when present; missing sessions are not an error."""
    user = await _resolve_user(request)
    if user is not None and user.status is UserStatus.BANNED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="account is banned"
        )
    return user


def require_role(*roles: Role) -> Callable[[Request], Awaitable[User]]:
    """Build a dependency that only allows the given roles (403 otherwise)."""
    allowed = frozenset(roles)

    async def _dependency(request: Request) -> User:
        user = await get_current_user(request)
        if user.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="insufficient permissions",
            )
        return user

    return _dependency


async def require_admin(request: Request) -> User:
    """Require an authenticated administrator."""
    user = await get_current_user(request)
    if user.role is not Role.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="admin role required"
        )
    return user


async def require_admin_access(
    request: Request,
    x_admin_key: str | None = Header(default=None),
) -> User | None:
    """Strict admin gate: matching ``X-Admin-Key`` or an admin session.

    Used by ``/admin/*`` and by the cross-customer order listings. Unlike the
    legacy operator guard this never opens up when ``SMM_ADMIN_API_KEY`` is
    unset. Returns ``None`` when the legacy key authenticated the request.
    """
    settings = request.app.state.settings
    if settings.admin_api_key and x_admin_key == settings.admin_api_key:
        return None
    user = await get_optional_user(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="admin authentication required",
        )
    if user.role is not Role.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="admin role required"
        )
    return user
