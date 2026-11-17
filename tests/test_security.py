"""Phase 6 hardening: sign-in limits, headers, safe errors and production settings."""

import logging

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError

from coach.core.config import Settings
from coach.core.ratelimit import RateLimiter
from coach.main import create_app
from tests.ai.test_chat_web import login
from tests.conftest import ALLOWED_A, PASSWORD
from tests.test_auth import csrf_from


async def try_login(client: AsyncClient, email: str, password: str):
    client.cookies.clear()
    token = await csrf_from(client, "/login")
    return await client.post(
        "/login", data={"csrf_token": token, "email": email, "password": password}
    )


def test_limiter_forgets_old_hits():
    now = [0.0]
    limiter = RateLimiter(2, 60, clock=lambda: now[0])
    limiter.hit("k")
    limiter.hit("k")
    assert limiter.blocked("k")
    now[0] = 61
    assert not limiter.blocked("k")


async def test_account_locks_after_five_wrong_passwords(client: AsyncClient):
    await login(client)
    for _ in range(5):
        assert (await try_login(client, ALLOWED_A, "wrong-password-1")).status_code == 400
    locked = await try_login(client, ALLOWED_A, PASSWORD)  # even the right password waits
    assert locked.status_code == 429
    assert "יותר מדי ניסיונות" in locked.text


async def test_lock_is_per_account(client: AsyncClient):
    await login(client)
    for _ in range(5):
        await try_login(client, "someone-else@example.com", "x")
    assert (await try_login(client, ALLOWED_A, PASSWORD)).status_code == 303


async def test_success_clears_earlier_failures(client: AsyncClient):
    await login(client)
    for _ in range(4):
        await try_login(client, ALLOWED_A, "wrong")
    assert (await try_login(client, ALLOWED_A, PASSWORD)).status_code == 303
    for _ in range(4):
        await try_login(client, ALLOWED_A, "wrong")
    assert (await try_login(client, ALLOWED_A, PASSWORD)).status_code == 303


async def test_signup_attempts_are_limited(client: AsyncClient):
    for _ in range(10):
        token = await csrf_from(client, "/signup")
        await client.post("/signup", data={"csrf_token": token, "email": "x@example.com"})
    token = await csrf_from(client, "/signup")
    response = await client.post("/signup", data={"csrf_token": token, "email": "x@example.com"})
    assert response.status_code == 429


async def test_security_headers(client: AsyncClient):
    response = await client.get("/login")
    assert "form-action 'self'" in response.headers["content-security-policy"]
    assert "camera=()" in response.headers["permissions-policy"]
    assert "strict-transport-security" not in response.headers  # plain HTTP in tests


async def test_hsts_when_cookies_are_secure(settings: Settings):
    app = create_app(settings.model_copy(update={"cookie_secure": True}))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as http:
        response = await http.get("/healthz")
    assert response.headers["strict-transport-security"] == "max-age=31536000"
    await app.state.engine.dispose()


async def test_crash_shows_hebrew_page_and_logs_no_message(app, client, caplog):
    @app.get("/boom")
    async def boom() -> None:
        user_text = "-".join(["secret", "user", "text"])  # a runtime value, not source code
        raise RuntimeError(user_text)

    with caplog.at_level(logging.ERROR):
        response = await client.get("/boom")
    assert response.status_code == 500
    assert 'lang="he"' in response.text
    assert "secret-user-text" not in response.text
    assert "RuntimeError" in caplog.text
    assert "secret-user-text" not in caplog.text


@pytest.mark.parametrize(
    ("update", "problem"),
    [
        ({"cookie_secure": False, "public_base_url": "https://x.example"}, "COOKIE_SECURE"),
        ({"public_base_url": "http://x.example"}, "PUBLIC_BASE_URL"),
        ({"public_base_url": ""}, "PUBLIC_BASE_URL"),
    ],
)
def test_production_refuses_unsafe_settings(settings: Settings, update, problem):
    values = {
        **settings.model_dump(),
        "app_env": "prod",
        "cookie_secure": True,
        "public_base_url": "https://x.example",
        **update,
    }
    with pytest.raises(ValidationError, match=problem):
        Settings(_env_file=None, **values)


def test_safe_production_settings_start(settings: Settings):
    values = {**settings.model_dump(), "app_env": "prod", "cookie_secure": True}
    values["public_base_url"] = "https://coach.example.com"
    assert Settings(_env_file=None, **values).app_env == "prod"
    assert isinstance(values["database_url"], SecretStr)


async def test_sync_now_waits_a_minute_between_presses(app, client: AsyncClient, db):
    from sqlalchemy import select

    from coach.db.models import GarminConnection, User
    from coach.db.repositories import UserScopedRepository

    token = await login(client)
    user = (await db.scalars(select(User))).one()
    await UserScopedRepository(db, GarminConnection, user.id).add(provider_type="mock")
    await db.commit()
    queued: list[str] = []

    async def enqueue(job: str, *args) -> None:
        queued.append(job)

    app.state.enqueue = enqueue
    first = await client.post("/connections/sync", data={"csrf_token": token})
    second = await client.post("/connections/sync", data={"csrf_token": token})
    assert first.headers["location"].endswith("sync=queued")
    assert second.headers["location"].endswith("sync=wait")
    assert queued == ["sync_garmin_user"]


def test_production_logs_are_json_without_exception_messages():
    import json as jsonlib
    import sys

    from coach.core.logging import JsonFormatter

    try:
        raise ValueError("private-text")
    except ValueError:
        record = logging.LogRecord(
            "coach.x", logging.ERROR, __file__, 1, "failed %s", ("job",), sys.exc_info()
        )
    line = JsonFormatter().format(record)
    entry = jsonlib.loads(line)
    assert entry["message"] == "failed job"
    assert entry["exception"] == "ValueError"
    assert "private-text" not in line


def test_production_compose_exposes_only_caddy():
    from pathlib import Path

    text = (Path(__file__).parents[1] / "docker-compose.prod.yml").read_text(encoding="utf-8")
    app_block = text.split("  app:")[1].split("\n  worker:")[0]
    assert "ports: !reset []" in app_block
    assert 'FORWARDED_ALLOW_IPS: "*"' in app_block  # safe only because app has no ports
    caddy = (Path(__file__).parents[1] / "deploy/Caddyfile").read_text(encoding="utf-8")
    assert "reverse_proxy app:8000" in caddy
    assert "flush_interval -1" in caddy  # the chat streams
