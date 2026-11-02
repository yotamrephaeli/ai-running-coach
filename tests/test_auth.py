import re

from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.db.models import AuthSession, User, UserIdentity
from tests.conftest import ALLOWED_A, PASSWORD


async def csrf_from(client: AsyncClient, path: str) -> str:
    response = await client.get(path)
    return re.search(r'name="csrf_token" value="([^"]+)"', response.text).group(1)


async def signup(client: AsyncClient, email: str = ALLOWED_A, **overrides: str):
    data = {
        "csrf_token": await csrf_from(client, "/signup"),
        "email": email,
        "password": PASSWORD,
        "display_name": "נועה",
        "consent": "true",
        **overrides,
    }
    return await client.post("/signup", data=data)


async def test_signup_creates_session_and_records_consent(client: AsyncClient, db: AsyncSession):
    response = await signup(client)
    assert response.status_code == 303
    assert response.headers["location"] == "/dashboard"
    user = (await db.scalars(select(User))).one()
    assert user.ai_data_consent_at is not None
    assert "נועה" in (await client.get("/dashboard")).text


async def test_password_is_hashed_and_session_token_not_stored(
    client: AsyncClient, db: AsyncSession
):
    response = await signup(client)
    token = response.cookies["coach_session"]
    identity = (await db.scalars(select(UserIdentity))).one()
    session = (await db.scalars(select(AuthSession))).one()
    assert identity.password_hash.startswith("$argon2")
    assert session.token_hash != token


async def test_session_cookie_flags(client: AsyncClient):
    cookie = (await signup(client)).headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=lax" in cookie


async def test_signup_rejects_email_outside_allowlist(client: AsyncClient, db: AsyncSession):
    response = await signup(client, "stranger@example.com")
    assert response.status_code == 403
    assert (await db.scalars(select(User))).first() is None


async def test_signup_requires_consent(client: AsyncClient):
    assert (await signup(client, consent="")).status_code == 400


async def test_signup_rejects_short_password(client: AsyncClient):
    assert (await signup(client, password="short")).status_code == 400


async def test_failed_signup_keeps_entries_but_not_password(client: AsyncClient):
    response = await signup(client, password="short-pw")
    assert f'value="{ALLOWED_A}"' in response.text
    assert 'value="נועה"' in response.text
    assert "short-pw" not in response.text


async def test_duplicate_signup_is_rejected(client: AsyncClient):
    await signup(client)
    await client.post("/logout", data={"csrf_token": await dashboard_csrf(client)})
    client.cookies.clear()
    assert (await signup(client)).status_code == 403


async def dashboard_csrf(client: AsyncClient) -> str:
    return await csrf_from(client, "/dashboard")


async def test_login_and_logout(client: AsyncClient):
    await signup(client)
    await client.post("/logout", data={"csrf_token": await dashboard_csrf(client)})
    client.cookies.clear()

    token = await csrf_from(client, "/login")
    bad = await client.post(
        "/login", data={"csrf_token": token, "email": ALLOWED_A, "password": "wrong-password"}
    )
    assert bad.status_code == 400

    token = await csrf_from(client, "/login")
    good = await client.post(
        "/login", data={"csrf_token": token, "email": ALLOWED_A, "password": PASSWORD}
    )
    assert good.status_code == 303

    await client.post("/logout", data={"csrf_token": await dashboard_csrf(client)})
    assert (await client.get("/dashboard")).status_code == 303


async def test_logout_revokes_session_server_side(client: AsyncClient):
    response = await signup(client)
    stolen = response.cookies["coach_session"]
    await client.post("/logout", data={"csrf_token": await dashboard_csrf(client)})
    client.cookies.clear()
    client.cookies.set("coach_session", stolen)
    assert (await client.get("/dashboard")).status_code == 303


async def test_post_without_csrf_is_forbidden(client: AsyncClient):
    await client.get("/login")
    response = await client.post("/login", data={"email": ALLOWED_A, "password": PASSWORD})
    assert response.status_code == 403


async def test_logged_in_post_rejects_wrong_csrf(client: AsyncClient):
    await signup(client)
    response = await client.post("/logout", data={"csrf_token": "wrong"})
    assert response.status_code == 403


async def test_htmx_header_is_accepted_for_csrf(client: AsyncClient):
    await signup(client)
    token = await dashboard_csrf(client)
    response = await client.post("/logout", headers={"X-CSRF-Token": token})
    assert response.status_code == 303


async def test_dashboard_requires_login(client: AsyncClient):
    response = await client.get("/dashboard")
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
