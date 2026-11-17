"""Server-rendered pages: authentication and the dashboard shell."""

import uuid
from datetime import UTC, date, datetime, timedelta

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.ratelimit import Limits
from coach.core.security import (
    burn_password_check,
    hash_password,
    hash_token,
    new_token,
    verify_password,
)
from coach.db.repositories import AccountRepository
from coach.web.deps import (
    ANON_CSRF_COOKIE,
    SESSION_COOKIE,
    Auth,
    get_auth,
    get_db,
    verify_csrf,
)
from coach.web.templating import render

MIN_PASSWORD_LENGTH = 10

router = APIRouter()


async def start_session(request: Request, db: AsyncSession, user_id: uuid.UUID) -> RedirectResponse:
    settings = request.app.state.settings
    ttl = timedelta(days=settings.session_ttl_days)
    token = new_token()
    await AccountRepository(db).create_session(
        user_id, hash_token(token), new_token(), datetime.now(UTC) + ttl
    )
    await db.commit()
    response = RedirectResponse("/dashboard", status_code=303)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=int(ttl.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    response.delete_cookie(ANON_CSRF_COOKIE)
    return response


PRIVACY_UPDATED = date(2026, 11, 17)
PRIVACY_SECTIONS = [  # (section, number of items); text lives in he.po
    ("collect", 7),
    ("use", 3),
    ("share", 5),
    ("security", 4),
    ("cookies", 2),
    ("rights", 3),
    ("retention", 2),
    ("health", 1),
]


@router.get("/privacy", response_class=HTMLResponse)
async def privacy(request: Request, auth: Auth | None = Depends(get_auth)) -> Response:
    context = {
        "sections": PRIVACY_SECTIONS,
        "updated": PRIVACY_UPDATED,
        "contact": request.app.state.settings.privacy_contact_email,
    }
    return render(request, "privacy.html", auth, context)


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/")
async def home(auth: Auth | None = Depends(get_auth)) -> RedirectResponse:
    return RedirectResponse("/dashboard" if auth else "/login", status_code=303)


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, auth: Auth | None = Depends(get_auth)) -> Response:
    if auth:
        return RedirectResponse("/dashboard", status_code=303)
    deleted = request.query_params.get("deleted") == "1"
    return render(
        request, "login.html", None, {"notice": "auth.account_deleted" if deleted else None}
    )


def client_ip(request: Request) -> str:
    """Behind the reverse proxy, uvicorn's proxy headers make this the real address."""
    return request.client.host if request.client else "unknown"


@router.post("/login", dependencies=[Depends(verify_csrf)])
async def login(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    db: AsyncSession = Depends(get_db),
) -> Response:
    limits: Limits = request.app.state.limits
    email_key, ip = email.strip().lower(), client_ip(request)
    if limits.login_email.blocked(email_key) or limits.login_ip.blocked(ip):
        context = {"error": "error.too_many_attempts", "email": email}
        return render(request, "login.html", None, context, 429)
    identity = await AccountRepository(db).find_password_identity(email_key)
    if identity is None or identity.password_hash is None:
        burn_password_check(password)
    elif verify_password(identity.password_hash, password):
        limits.login_email.reset(email_key)
        return await start_session(request, db, identity.user_id)
    limits.login_email.hit(email_key)
    limits.login_ip.hit(ip)
    context = {"error": "error.invalid_login", "email": email}
    return render(request, "login.html", None, context, 400)


@router.get("/signup", response_class=HTMLResponse)
async def signup_page(request: Request, auth: Auth | None = Depends(get_auth)) -> Response:
    if auth:
        return RedirectResponse("/dashboard", status_code=303)
    return render(request, "signup.html", None)


def _signup_error(
    email: str, password: str, display_name: str, consent: bool
) -> tuple[str | None, str]:
    try:
        normalized = validate_email(email, check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        return "error.invalid_email", ""
    if not display_name.strip():
        return "error.name_required", normalized
    if len(password) < MIN_PASSWORD_LENGTH:
        return "error.weak_password", normalized
    if not consent:
        return "error.consent_required", normalized
    return None, normalized


@router.post("/signup", dependencies=[Depends(verify_csrf)])
async def signup(
    request: Request,
    email: str = Form(""),
    password: str = Form(""),
    display_name: str = Form(""),
    consent: bool = Form(False),
    db: AsyncSession = Depends(get_db),
) -> Response:
    entered = {"email": email, "display_name": display_name}
    limits: Limits = request.app.state.limits
    ip = client_ip(request)
    if limits.signup_ip.blocked(ip):
        return render(
            request, "signup.html", None, {"error": "error.too_many_attempts", **entered}, 429
        )
    limits.signup_ip.hit(ip)
    error, normalized = _signup_error(email, password, display_name, consent)
    if error:
        return render(request, "signup.html", None, {"error": error, **entered}, 400)
    accounts = AccountRepository(db)
    allowed = normalized in request.app.state.settings.allowed_signup_emails
    if not allowed or await accounts.email_exists(normalized):
        context = {"error": "error.signup_not_allowed", **entered}
        return render(request, "signup.html", None, context, 403)
    user = await accounts.create_user(
        normalized, display_name.strip(), hash_password(password), datetime.now(UTC)
    )
    return await start_session(request, db, user.id)


@router.post("/logout", dependencies=[Depends(verify_csrf)])
async def logout(request: Request, db: AsyncSession = Depends(get_db)) -> RedirectResponse:
    token = request.cookies.get(SESSION_COOKIE)
    if token:
        await AccountRepository(db).delete_session(hash_token(token))
        await db.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response
