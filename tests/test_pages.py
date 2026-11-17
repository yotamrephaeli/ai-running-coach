import re
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from coach.db.models import Goal, PlannedWorkout, TrainingPlan, User
from coach.db.repositories import UserScopedRepository
from coach.domain.physiology import pace_zones
from coach.domain.workouts import interval_session
from tests.ai.test_chat_web import login
from tests.conftest import ALLOWED_A, ALLOWED_B

PAGES = ["/dashboard", "/calendar", "/goals", "/connections", "/settings", "/watch-help"]


async def user_by_email(db, email: str) -> User:
    return (await db.scalars(select(User).where(User.email == email))).one()


async def add_workout(db, user: User, day: date) -> PlannedWorkout:
    plan = await UserScopedRepository(db, TrainingPlan, user.id).add(
        start_date=day, end_date=day + timedelta(days=30)
    )
    workout = interval_session(2, 6, 800, 400, 2, pace_zones(50))
    row = await UserScopedRepository(db, PlannedWorkout, user.id).add(
        plan_id=plan.id, day=day, title="אינטרוולים", steps=workout.model_dump(mode="json")
    )
    await db.commit()
    return row


@pytest.mark.parametrize("path", PAGES)
async def test_pages_need_login(client: AsyncClient, path):
    response = await client.get(path)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


@pytest.mark.parametrize("path", PAGES)
async def test_pages_render_in_the_dark_brand_theme(client: AsyncClient, path):
    await login(client)
    response = await client.get(path)
    assert response.status_code == 200
    assert 'data-bs-theme="dark"' in response.text
    assert 'class="tabbar"' in response.text


async def test_empty_dashboard_offers_the_coach(client: AsyncClient):
    await login(client)
    html = (await client.get("/dashboard")).text
    assert "עדיין אין תוכנית" in html
    assert 'href="/chat"' in html


async def test_dashboard_with_data(client: AsyncClient, db, tmp_path):
    from coach.db.models import GarminConnection
    from coach.integrations.garmin.mock import MockGarminProvider
    from coach.services import review
    from coach.services.garmin_sync import sync_user

    await login(client)
    owner = await user_by_email(db, ALLOWED_A)
    today = datetime.now(UTC).date()
    connection = await UserScopedRepository(db, GarminConnection, owner.id).add(
        provider_type="mock"
    )
    await db.commit()
    await sync_user(db, MockGarminProvider(), connection, tmp_path, today)
    await add_workout(db, owner, today + timedelta(days=1))
    await review.review_last_week(db, owner.id, today)
    connection.status = "needs_reauth"
    await db.commit()

    html = (await client.get("/dashboard")).text
    assert "אינטרוולים" in html  # next workout
    assert "ריצות אחרונות" in html
    assert "סיכום השבוע" in html
    assert "החיבור לגרמין נדחה" in html
    assert "עדיין אין תוכנית" not in html


async def test_activity_page_is_linked_and_scoped(client: AsyncClient, db, tmp_path):
    from coach.db.models import Activity, GarminConnection
    from coach.integrations.garmin.mock import MockGarminProvider
    from coach.services.garmin_sync import sync_user

    await login(client)
    owner = await user_by_email(db, ALLOWED_A)
    connection = await UserScopedRepository(db, GarminConnection, owner.id).add(
        provider_type="mock"
    )
    await db.commit()
    await sync_user(db, MockGarminProvider(), connection, tmp_path, datetime.now(UTC).date())
    newest = (
        select(Activity).where(Activity.user_id == owner.id).order_by(Activity.started_at.desc())
    )
    run = (await db.scalars(newest)).first()

    assert f"/activities/{run.id}" in (await client.get("/dashboard")).text
    html = (await client.get(f"/activities/{run.id}")).text
    assert "ניתוח ריצה" in html
    assert "אין קובץ מפורט" in html  # mock runs have no FIT file
    chat = (await client.get(f"/chat?activity={run.id}", follow_redirects=True)).text
    assert "תנתח לי את הריצה" in chat

    client.cookies.clear()
    await login(client, ALLOWED_B)
    assert (await client.get(f"/activities/{run.id}")).status_code == 404
    assert (
        "תנתח לי את הריצה"
        not in (await client.get(f"/chat?activity={run.id}", follow_redirects=True)).text
    )


async def test_calendar_shows_the_week_with_workout_steps(client: AsyncClient, db):
    await login(client)
    user = await user_by_email(db, ALLOWED_A)
    today = datetime.now(UTC).date()
    await add_workout(db, user, today)
    html = (await client.get(f"/calendar?day={today.isoformat()}")).text
    assert "אינטרוולים" in html
    assert "⁦6⁩ × (" in html  # the repeat count is bidi-isolated
    # Columns run Sunday to Saturday; the apostrophe is HTML-escaped.
    assert html.index("א&#39;") < html.index("ש&#39;")
    assert html.count('class="cal-cell') in (35, 42)  # 5 or 6 full weeks
    assert 'class="chip kind-intervals' in html
    assert "/workouts/" in html and ".fit" in html


def test_calendar_rounds_distances():
    from coach.domain.workouts import easy_run
    from coach.web.workout_view import summarize

    assert summarize(easy_run(10.055, pace_zones(50)))[0].startswith("10.1 ")


async def test_fit_download_works_and_is_scoped(client: AsyncClient, db):
    await login(client)
    owner = await user_by_email(db, ALLOWED_A)
    row = await add_workout(db, owner, date(2026, 11, 20))
    response = await client.get(f"/workouts/{row.id}.fit")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/vnd.ant.fit"
    assert response.content[8:12] == b".FIT"

    client.cookies.clear()
    await login(client, ALLOWED_B)
    assert (await client.get(f"/workouts/{row.id}.fit")).status_code == 404


async def test_send_is_scoped_and_needs_csrf(client: AsyncClient, db):
    await login(client)
    owner = await user_by_email(db, ALLOWED_A)
    row = await add_workout(db, owner, date(2026, 11, 20))
    client.cookies.clear()
    token = await login(client, ALLOWED_B)
    assert (await client.post(f"/workouts/{row.id}/send")).status_code == 403
    response = await client.post(f"/workouts/{row.id}/send", headers={"X-CSRF-Token": token})
    assert response.status_code == 404


async def test_send_without_intervals_prepares_a_file(client: AsyncClient, db):
    token = await login(client)
    owner = await user_by_email(db, ALLOWED_A)
    row = await add_workout(db, owner, date(2026, 11, 20))
    response = await client.post(f"/workouts/{row.id}/send", headers={"X-CSRF-Token": token})
    assert response.status_code == 303
    assert "sent=ready_for_download" in response.headers["location"]
    await db.refresh(row)
    assert row.delivery_status == "ready_for_download"


async def test_goals_add_list_and_archive(client: AsyncClient, db):
    token = await login(client)
    data = {
        "csrf_token": token,
        "race_type": "10k",
        "race_date": "2027-03-05",
        "target_time": "49:30",
        "priority": "A",
        "description": "מרוץ תל אביב",
    }
    assert (await client.post("/goals", data=data)).status_code == 303
    goal = (await db.scalars(select(Goal))).one()
    assert goal.target_time_seconds == 49 * 60 + 30
    html = (await client.get("/goals")).text
    assert "מרוץ תל אביב" in html
    await client.post(f"/goals/{goal.id}/archive", data={"csrf_token": token})
    await db.refresh(goal)
    assert goal.status == "archived"


@pytest.mark.parametrize(
    "overrides", [{"race_type": "ultra"}, {"target_time": "abc"}, {"race_date": "05/03/2027"}]
)
async def test_invalid_goals_are_rejected(client: AsyncClient, db, overrides):
    token = await login(client)
    data = {"csrf_token": token, "race_type": "10k", "priority": "A", **overrides}
    response = await client.post("/goals", data=data)
    assert "error=1" in response.headers["location"]
    assert (await db.scalars(select(Goal))).first() is None


async def test_cannot_archive_another_users_goal(client: AsyncClient, db):
    await login(client)
    owner = await user_by_email(db, ALLOWED_A)
    goal = await UserScopedRepository(db, Goal, owner.id).add(race_type="10k")
    await db.commit()
    client.cookies.clear()
    token = await login(client, ALLOWED_B)
    response = await client.post(f"/goals/{goal.id}/archive", data={"csrf_token": token})
    assert response.status_code == 404


async def test_settings_save_and_validate(client: AsyncClient, db):
    token = await login(client)
    ok = {
        "csrf_token": token,
        "display_name": "יותם",
        "grammatical_gender": "male",
        "max_hr": "188",
        "resting_hr": "48",
        "lthr": "",
        "days": ["0", "2", "5"],
        "long_run_day": "5",
        "timezone": "Asia/Jerusalem",
    }
    response = await client.post("/settings", data=ok)
    assert "saved=ok" in response.headers["location"]
    html = (await client.get("/settings")).text
    assert 'value="188"' in html
    assert "יותם" in html

    bad = {**ok, "max_hr": "400"}
    assert "saved=error" in (await client.post("/settings", data=bad)).headers["location"]
    bad = {**ok, "timezone": "Mars/Base"}
    assert "saved=error" in (await client.post("/settings", data=bad)).headers["location"]


async def test_sync_now_queues_a_job(app, client: AsyncClient, db):
    from coach.db.models import GarminConnection

    token = await login(client)
    owner = await user_by_email(db, ALLOWED_A)
    await UserScopedRepository(db, GarminConnection, owner.id).add(provider_type="mock")
    await db.commit()
    jobs = []

    async def fake_enqueue(job, *args):
        jobs.append((job, args))

    app.state.enqueue = fake_enqueue
    response = await client.post("/connections/sync", data={"csrf_token": token})
    assert "sync=queued" in response.headers["location"]
    assert jobs[0][0] == "sync_garmin_user"


async def test_sync_now_survives_redis_being_down(app, client: AsyncClient, db):
    from coach.db.models import GarminConnection

    token = await login(client)
    owner = await user_by_email(db, ALLOWED_A)
    await UserScopedRepository(db, GarminConnection, owner.id).add(provider_type="mock")
    await db.commit()

    async def broken(job, *args):
        raise ConnectionError("redis down")

    app.state.enqueue = broken
    response = await client.post("/connections/sync", data={"csrf_token": token})
    assert "sync=failed" in response.headers["location"]


async def test_logo_and_favicon(client: AsyncClient):
    login_page = (await client.get("/login")).text
    assert 'class="logo logo-lg"' in login_page
    assert 'aria-label="YouRun"' in login_page
    assert login_page.count('aria-label="YouRun"') == 1  # the top bar hides its copy on sign-in
    await login(client)
    assert 'class="logo"' in (await client.get("/dashboard")).text
    favicon = await client.get("/static/favicon.svg")
    assert favicon.status_code == 200


async def test_site_can_be_installed_on_a_phone(client: AsyncClient):
    page = (await client.get("/login")).text
    assert 'rel="manifest" href="/static/manifest.webmanifest"' in page
    assert 'rel="apple-touch-icon"' in page
    manifest = (await client.get("/static/manifest.webmanifest")).json()
    assert (manifest["name"], manifest["display"], manifest["dir"]) == (
        "YouRun",
        "standalone",
        "rtl",
    )
    for icon in manifest["icons"]:
        assert (await client.get(icon["src"])).status_code == 200
    assert any(icon["purpose"] == "maskable" for icon in manifest["icons"])


async def test_static_urls_carry_a_content_version(client: AsyncClient):
    """A changed stylesheet gets a new URL, so phones never keep the old design."""
    page = (await client.get("/login")).text
    assert re.search(r'href="/static/app\.css\?v=[0-9a-f]{10}"', page)
    assert re.search(r'src="/static/vendor/htmx\.min\.js\?v=[0-9a-f]{10}"', page)
