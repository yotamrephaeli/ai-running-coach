from datetime import UTC, datetime

import httpx
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select

from coach.db.models import AuditLog, ChatConversation, ChatMessage, DailyHealth, LlmUsage, User
from coach.db.repositories import UserScopedRepository
from coach.integrations.intervals import IntervalsClient
from tests.ai.test_chat_web import login
from tests.conftest import ALLOWED_A, ALLOWED_B


def make_admin(app, email: str = ALLOWED_A) -> None:
    app.state.settings = app.state.settings.model_copy(update={"admin_emails": email})


async def seed_usage(db, email: str) -> User:
    user = (await db.scalars(select(User).where(User.email == email))).one()
    conversation = await UserScopedRepository(db, ChatConversation, user.id).add()
    messages = UserScopedRepository(db, ChatMessage, user.id)
    for seq, role in enumerate(["user", "assistant", "user"], start=1):
        await messages.add(
            conversation_id=conversation.id,
            seq=seq,
            role=role,
            content=[{"type": "text", "text": "סוד פרטי"}],
        )
    await UserScopedRepository(db, LlmUsage, user.id).add(model="m", cost_usd=0.125)
    await UserScopedRepository(db, DailyHealth, user.id).add(
        day=datetime.now(UTC).date(), hrv_ms=77.7
    )
    await db.commit()
    return user


async def test_admin_page_is_hidden_from_regular_users(app, client: AsyncClient):
    await login(client, ALLOWED_B)
    make_admin(app)
    assert (await client.get("/admin")).status_code == 404
    assert 'href="/admin"' not in (await client.get("/settings")).text


async def test_admin_sees_usage_but_no_health_or_chat_content(app, client: AsyncClient, db):
    await login(client, ALLOWED_B)
    await seed_usage(db, ALLOWED_B)
    client.cookies.clear()
    await login(client)
    make_admin(app)

    assert 'href="/admin"' in (await client.get("/settings")).text
    html = (await client.get("/admin")).text
    assert ALLOWED_B in html and ALLOWED_A in html
    assert "$0.12" in html or "$0.13" in html
    assert "סוד פרטי" not in html  # chat text never shown
    assert "77.7" not in html  # health data never shown
    log = (await db.scalars(select(AuditLog).where(AuditLog.action == "admin_view"))).all()
    assert len(log) == 1


async def test_owner_is_admin_by_default(app, client: AsyncClient):
    app.state.settings = app.state.settings.model_copy(
        update={"admin_emails": "", "garmin_personal_user_email": ALLOWED_A}
    )
    await login(client)
    assert (await client.get("/admin")).status_code == 200


async def test_admin_requires_login(client: AsyncClient):
    assert (await client.get("/admin")).status_code == 303


async def threshold_check(sport_settings: list[dict]) -> bool:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=sport_settings))
    async with httpx.AsyncClient(transport=transport) as http:
        client = IntervalsClient(SecretStr("k"), "i1", http, "https://icu.test/api/v1")
        return await client.run_threshold_pace_set()


async def test_threshold_pace_check():
    assert await threshold_check([{"types": ["Run", "TrailRun"], "threshold_pace": 4.25}]) is True
    assert await threshold_check([{"types": ["Run"], "threshold_pace": None}]) is False
    assert await threshold_check([{"types": ["Ride"], "threshold_pace": 4.25}]) is False
