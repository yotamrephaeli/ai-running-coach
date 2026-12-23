"""Export everything and delete everything, for the signed-in user only."""

import io
import json
import zipfile
from datetime import UTC, date, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import func, select

from coach.db.models import (
    Activity,
    Base,
    ChatConversation,
    ChatMessage,
    CoachMemory,
    PlannedWorkout,
    TrainingPlan,
    User,
)
from coach.db.repositories import UserScopedRepository
from coach.services import account
from tests.ai.test_chat_web import login
from tests.conftest import ALLOWED_A, ALLOWED_B


async def user_by(db, email: str) -> User:
    return (await db.scalars(select(User).where(User.email == email))).one()


async def seed(db, settings, user: User) -> Activity:
    settings.fit_storage_dir.mkdir(parents=True, exist_ok=True)
    fit = settings.fit_storage_dir / f"{user.id}.fit"
    fit.write_bytes(b"FIT-BYTES")
    run = await UserScopedRepository(db, Activity, user.id).add(
        provider="mock",
        provider_activity_id="r1",
        started_at=datetime.now(UTC),
        sport="running",
        distance_meters=8000,
        fit_path=str(fit),
    )
    conv = await UserScopedRepository(db, ChatConversation, user.id).add(title="נושא")
    await UserScopedRepository(db, ChatMessage, user.id).add(
        conversation_id=conv.id, seq=1, role="user", content=[{"type": "text", "text": "שלום"}]
    )
    await UserScopedRepository(db, CoachMemory, user.id).add(fact="רץ בבקרים", category="x")
    await db.commit()
    return run


def test_every_user_table_is_known():
    """A new table with personal data must be exported and deleted; this keeps that honest."""
    names = {table.name for table in account.user_tables()}
    assert names == {
        "user_identities",
        "sessions",
        "athlete_profiles",
        "goals",
        "garmin_connections",
        "activities",
        "daily_health",
        "training_plans",
        "planned_workouts",
        "chat_conversations",
        "chat_messages",
        "conversation_summaries",
        "coach_memory",
        "weekly_reviews",
        "llm_usage",
        "audit_log",
    }
    others = {table.name for table in Base.metadata.sorted_tables} - names
    assert others == {"users", "garmin_webhook_events"}  # no personal rows to walk


async def test_export_has_my_data_and_files_but_no_secrets(app, client: AsyncClient, db):
    await login(client)
    await login(AsyncClient(transport=client._transport, base_url="http://test"), ALLOWED_B)
    me, other = await user_by(db, ALLOWED_A), await user_by(db, ALLOWED_B)
    run = await seed(db, app.state.settings, me)
    await UserScopedRepository(db, CoachMemory, other.id).add(fact="של מישהו אחר", category="x")
    await db.commit()

    response = await client.get("/settings/export")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "yourun-export-" in response.headers["content-disposition"]
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    data = json.loads(archive.read("data.json"))
    assert data["user"]["email"] == ALLOWED_A
    assert [m["fact"] for m in data["coach_memory"]] == ["רץ בבקרים"]
    assert data["chat_messages"][0]["content"][0]["text"] == "שלום"
    assert archive.read(f"fit/{run.id}.fit") == b"FIT-BYTES"
    assert "sessions" not in data
    assert all("password_hash" not in row for row in data["user_identities"])
    assert all("fit_path" not in row for row in data["activities"])
    text = archive.read("data.json").decode()
    assert "של מישהו אחר" not in text
    assert "README.txt" in archive.namelist()
    actions = [row["action"] for row in data["audit_log"]]
    assert actions == ["data_export"]


async def test_files_outside_storage_are_never_exported(app, db, tmp_path):
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("not yours")
    assert account._stored_file(app.state.settings, str(outside)) is None
    assert account._stored_file(app.state.settings, None) is None


async def test_delete_needs_the_exact_email(client: AsyncClient, db):
    token = await login(client)
    response = await client.post(
        "/settings/delete", data={"csrf_token": token, "confirm_email": "wrong@example.com"}
    )
    assert "delete_mismatch" in response.headers["location"]
    assert (await db.scalar(select(func.count()).select_from(User))) == 1


async def test_delete_removes_everything_and_signs_out(app, client: AsyncClient, db):
    other_client = AsyncClient(transport=client._transport, base_url="http://test")
    await login(other_client, ALLOWED_B)
    token = await login(client)
    me = await user_by(db, ALLOWED_A)
    run = await seed(db, app.state.settings, me)
    fit = run.fit_path
    folder = app.state.settings.fit_storage_dir / str(me.id)
    folder.mkdir()
    (folder / "orphan.fit").write_bytes(b"FIT")  # left by a sync that was cut off
    plan = await UserScopedRepository(db, TrainingPlan, me.id).add(
        start_date=date.today(), end_date=date.today() + timedelta(days=30)
    )
    await UserScopedRepository(db, PlannedWorkout, me.id).add(
        plan_id=plan.id, day=date.today(), title="x", steps={}
    )
    await db.commit()
    my_id = me.id
    db.expunge_all()

    response = await client.post(
        "/settings/delete", data={"csrf_token": token, "confirm_email": ALLOWED_A.upper()}
    )
    assert response.headers["location"] == "/login?deleted=1"
    for table in account.user_tables():
        count = await db.scalar(
            select(func.count()).select_from(table).where(table.c.user_id == my_id)
        )
        assert count == 0, table.name
    assert await db.get(User, my_id) is None
    assert not __import__("pathlib").Path(fit).exists()
    assert not folder.exists()
    assert (await db.scalar(select(func.count()).select_from(User))) == 1  # B is untouched

    page = await client.get("/login?deleted=1")
    assert "נמחקו" in page.text
    assert (await client.get("/dashboard")).status_code == 303  # the session is gone


async def test_privacy_page_is_public_and_complete(client: AsyncClient):
    from coach.web.routes import PRIVACY_SECTIONS

    page = await client.get("/privacy")
    assert page.status_code == 200
    assert "Anthropic" in page.text
    assert "פנו למנהל האתר" in page.text  # no contact address configured
    for section, count in PRIVACY_SECTIONS:
        for i in range(1, count + 1):
            assert f"privacy.{section}.{i}" not in page.text  # every key has Hebrew text
    assert 'href="/privacy"' in (await client.get("/signup")).text
    assert 'href="/privacy"' in (await client.get("/login")).text


async def test_privacy_contact_comes_from_settings(app, client: AsyncClient):
    app.state.settings = app.state.settings.model_copy(
        update={"privacy_contact_email": "privacy@example.com"}
    )
    page = (await client.get("/privacy")).text
    assert 'href="mailto:privacy@example.com"' in page


async def test_settings_offers_export_and_delete(client: AsyncClient):
    await login(client)
    page = (await client.get("/settings")).text
    assert 'href="/settings/export"' in page
    assert 'action="/settings/delete"' in page
