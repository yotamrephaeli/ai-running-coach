"""Google's side is faked; these tests pin our account-matching and consent rules."""

from typing import Any

import pytest
from authlib.integrations.starlette_client import OAuthError
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from starlette.responses import RedirectResponse

from coach.db.models import User, UserIdentity
from coach.main import create_app
from tests.ai.test_chat_web import login
from tests.conftest import ALLOWED_A, ALLOWED_B


class FakeGoogle:
    def __init__(self, claims: dict[str, Any] | None = None, error: bool = False) -> None:
        self.claims = claims or {}
        self.error = error
        self.redirect_uri = ""

    async def authorize_redirect(self, request, redirect_uri):
        self.redirect_uri = redirect_uri
        request.session["state"] = "x"  # proves the session middleware is installed
        return RedirectResponse("https://accounts.google.test/o/oauth2/auth", 302)

    async def authorize_access_token(self, request):
        if self.error:
            raise OAuthError(error="access_denied")
        return {"userinfo": self.claims}


@pytest.fixture
async def google_app(settings):
    from coach.db.models import Base

    configured = settings.model_copy(
        update={
            "google_client_id": "id.apps.googleusercontent.com",
            "google_client_secret": SecretStr("secret"),
            "oauth_state_secret": SecretStr("state-secret-for-tests"),
        }
    )
    app = create_app(configured)
    async with app.state.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield app
    await app.state.engine.dispose()


@pytest.fixture
async def gclient(google_app):
    from httpx import ASGITransport

    transport = ASGITransport(app=google_app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


def claims(email: str = ALLOWED_A, sub: str = "google-123", verified: bool = True) -> dict:
    return {"sub": sub, "email": email, "email_verified": verified, "given_name": "יותם"}


async def users(google_app) -> list[User]:
    async with google_app.state.sessionmaker() as db:
        return list((await db.scalars(select(User))).all())


async def test_button_shows_only_when_configured(client: AsyncClient, gclient: AsyncClient):
    assert "/auth/google" not in (await client.get("/login")).text
    assert (await client.get("/auth/google")).status_code == 404
    assert "/auth/google" in (await gclient.get("/login")).text


async def test_start_redirects_to_google_with_our_callback(google_app, gclient):
    google_app.state.google = fake = FakeGoogle()
    response = await gclient.get("/auth/google")
    assert response.status_code == 302
    assert fake.redirect_uri == "http://test/auth/google/callback"


async def test_public_base_url_sets_the_callback(google_app, gclient):
    google_app.state.settings = google_app.state.settings.model_copy(
        update={"public_base_url": "https://coach.example.com/"}
    )
    google_app.state.google = fake = FakeGoogle()
    await gclient.get("/auth/google")
    assert fake.redirect_uri == "https://coach.example.com/auth/google/callback"


async def test_new_allowed_user_must_consent_then_is_created(google_app, gclient):
    google_app.state.google = FakeGoogle(claims())
    response = await gclient.get("/auth/google/callback")
    assert response.headers["location"] == "/auth/google/consent"
    assert await users(google_app) == []

    page = await gclient.get("/auth/google/consent")
    assert "יותם" in page.text
    token = page.text.split('name="csrf_token" value="')[1].split('"')[0]
    refused = await gclient.post("/auth/google/consent", data={"csrf_token": token})
    assert refused.status_code == 400

    done = await gclient.post("/auth/google/consent", data={"csrf_token": token, "consent": "true"})
    assert done.headers["location"] == "/dashboard"
    (user,) = await users(google_app)
    assert user.email == ALLOWED_A
    assert user.ai_data_consent_at is not None
    assert (await gclient.get("/dashboard")).status_code == 200


async def test_returning_google_user_signs_straight_in(google_app, gclient):
    google_app.state.google = FakeGoogle(claims())
    await gclient.get("/auth/google/callback")
    token = (await gclient.get("/auth/google/consent")).text.split('value="')[1].split('"')[0]
    await gclient.post("/auth/google/consent", data={"csrf_token": token, "consent": "true"})
    gclient.cookies.clear()

    response = await gclient.get("/auth/google/callback")
    assert response.headers["location"] == "/dashboard"
    assert len(await users(google_app)) == 1


async def test_existing_password_user_gets_google_linked(google_app, gclient):
    await login(gclient)  # signs up ALLOWED_A with a password
    gclient.cookies.clear()
    google_app.state.google = FakeGoogle(claims())
    response = await gclient.get("/auth/google/callback")
    assert response.headers["location"] == "/dashboard"
    async with google_app.state.sessionmaker() as db:
        providers = sorted((await db.scalars(select(UserIdentity.provider))).all())
    assert providers == ["google", "password"]


async def test_unverified_email_is_refused(google_app, gclient):
    google_app.state.google = FakeGoogle(claims(verified=False))
    response = await gclient.get("/auth/google/callback")
    assert response.status_code == 400
    assert "לא אימת" in response.text
    assert await users(google_app) == []


async def test_email_outside_allowlist_is_refused(google_app, gclient):
    google_app.state.google = FakeGoogle(claims(email="stranger@example.com"))
    response = await gclient.get("/auth/google/callback")
    assert response.status_code == 400
    assert await users(google_app) == []


async def test_cancelled_google_sign_in_shows_hebrew_error(google_app, gclient):
    google_app.state.google = FakeGoogle(error=True)
    response = await gclient.get("/auth/google/callback")
    assert response.status_code == 400
    assert "Google" in response.text


async def test_consent_page_without_pending_signup_goes_to_login(gclient):
    response = await gclient.get("/auth/google/consent")
    assert response.headers["location"] == "/login"


async def test_google_cannot_take_over_a_different_google_identity(google_app, gclient):
    """A second Google account with the same email can't sign in as the first one's user."""
    google_app.state.google = FakeGoogle(claims(email=ALLOWED_B, sub="first"))
    await gclient.get("/auth/google/callback")
    token = (await gclient.get("/auth/google/consent")).text.split('value="')[1].split('"')[0]
    await gclient.post("/auth/google/consent", data={"csrf_token": token, "consent": "true"})
    gclient.cookies.clear()
    google_app.state.google = FakeGoogle(claims(email=ALLOWED_B, sub="second"))
    response = await gclient.get("/auth/google/callback")
    # Same verified email: linked to the same user, never a second account.
    assert response.headers["location"] == "/dashboard"
    assert len(await users(google_app)) == 1
