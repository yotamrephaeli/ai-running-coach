"""Sign in with Google (OpenID Connect) through Authlib.

Rules: Google must say the email is verified. A known Google account signs in; an
existing user with the same email gets Google linked; a new person must be on the
signup allowlist and give the same AI-data consent as the password signup.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.config import Settings
from coach.db.repositories import AccountRepository
from coach.web.deps import get_db, verify_csrf
from coach.web.routes import start_session
from coach.web.templating import render

logger = logging.getLogger(__name__)

PROVIDER = "google"
DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"
PENDING_KEY = "google_pending"

router = APIRouter()


def build_client(settings: Settings) -> Any | None:
    if not settings.google_enabled:
        return None
    assert settings.google_client_secret is not None  # noqa: S101  # google_enabled checks it
    oauth = OAuth()
    oauth.register(
        name=PROVIDER,
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret.get_secret_value(),
        server_metadata_url=DISCOVERY_URL,
        client_kwargs={"scope": "openid email profile"},
    )
    return oauth.create_client(PROVIDER)


def _client(request: Request) -> Any:
    client = request.app.state.google
    if client is None:
        raise HTTPException(404)
    return client


def _callback_url(request: Request) -> str:
    base = request.app.state.settings.public_base_url.rstrip("/")
    path = request.app.url_path_for("google_callback")
    return f"{base}{path}" if base else str(request.url_for("google_callback"))


def _login_error(request: Request, key: str) -> Response:
    return render(request, "login.html", None, {"error": key}, 400)


@router.get("/auth/google")
async def google_start(request: Request) -> Response:
    response: Response = await _client(request).authorize_redirect(request, _callback_url(request))
    return response


@router.get("/auth/google/callback", name="google_callback")
async def google_callback(request: Request, db: AsyncSession = Depends(get_db)) -> Response:
    client = _client(request)
    try:
        token = await client.authorize_access_token(request)
    except OAuthError as error:
        logger.warning("Google sign-in failed: %s", error.error)
        return _login_error(request, "error.google_failed")
    claims = token.get("userinfo") or {}
    subject, email = claims.get("sub"), str(claims.get("email") or "").strip().lower()
    if not subject or not email or claims.get("email_verified") is not True:
        return _login_error(request, "error.google_unverified")

    accounts = AccountRepository(db)
    identity = await accounts.find_identity(PROVIDER, subject)
    if identity is not None:
        return await start_session(request, db, identity.user_id)
    existing = await accounts.find_user_by_email(email)
    if existing is not None:
        # Google verified the address, so it is the same person.
        await accounts.link_identity(existing.id, PROVIDER, subject)
        return await start_session(request, db, existing.id)
    if email not in request.app.state.settings.allowed_signup_emails:
        return _login_error(request, "error.signup_not_allowed")
    name = str(claims.get("given_name") or claims.get("name") or email.split("@")[0])[:100]
    request.session[PENDING_KEY] = {"sub": subject, "email": email, "name": name}
    return RedirectResponse("/auth/google/consent", 303)


@router.get("/auth/google/consent", response_class=HTMLResponse)
async def google_consent(request: Request) -> Response:
    pending = request.session.get(PENDING_KEY)
    if not pending:
        return RedirectResponse("/login", 303)
    return render(request, "google_consent.html", None, {"pending": pending})


@router.post("/auth/google/consent", dependencies=[Depends(verify_csrf)])
async def google_consent_accept(
    request: Request,
    consent: bool = Form(False),
    db: AsyncSession = Depends(get_db),
) -> Response:
    pending = request.session.get(PENDING_KEY)
    if not pending:
        return RedirectResponse("/login", 303)
    if not consent:
        context = {"pending": pending, "error": "error.consent_required"}
        return render(request, "google_consent.html", None, context, 400)
    accounts = AccountRepository(db)
    # Re-check: the state cookie may be replayed after another tab created the account.
    if await accounts.find_identity(PROVIDER, pending["sub"]) or await accounts.find_user_by_email(
        pending["email"]
    ):
        request.session.pop(PENDING_KEY, None)
        return RedirectResponse("/login", 303)
    user = await accounts.create_external_user(
        pending["email"], pending["name"], PROVIDER, pending["sub"], datetime.now(UTC)
    )
    request.session.pop(PENDING_KEY, None)
    return await start_session(request, db, user.id)
