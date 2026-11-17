"""Request dependencies: DB session, current user, CSRF."""

import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.security import hash_token
from coach.db.models import AuthSession, User
from coach.db.repositories import AccountRepository

SESSION_COOKIE = "coach_session"
ANON_CSRF_COOKIE = "coach_csrf"


@dataclass(frozen=True)
class Auth:
    session: AuthSession
    user: User


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as db:
        yield db


async def get_auth(request: Request, db: AsyncSession = Depends(get_db)) -> Auth | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    resolved = await AccountRepository(db).resolve_session(hash_token(token))
    return Auth(*resolved) if resolved else None


async def require_auth(auth: Auth | None = Depends(get_auth)) -> Auth:
    if auth is None:
        raise HTTPException(status.HTTP_303_SEE_OTHER, headers={"Location": "/login"})
    return auth


def is_admin(request: Request, auth: Auth) -> bool:
    return auth.user.email in request.app.state.settings.admins


async def require_admin(request: Request, auth: Auth = Depends(require_auth)) -> Auth:
    """Not found, rather than forbidden, so the page's existence isn't revealed."""
    if not is_admin(request, auth):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return auth


async def verify_csrf(request: Request, auth: Auth | None = Depends(get_auth)) -> None:
    form = await request.form()
    submitted = request.headers.get("X-CSRF-Token") or form.get("csrf_token")
    expected = auth.session.csrf_token if auth else request.cookies.get(ANON_CSRF_COOKIE)
    if (
        not isinstance(submitted, str)
        or not expected
        or not secrets.compare_digest(submitted, expected)
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN)
