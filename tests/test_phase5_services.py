import uuid
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from garmin_fit_sdk import Decoder, Stream
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.config import Settings
from coach.db.models import Activity, DailyHealth, PlannedWorkout, TrainingPlan, User
from coach.db.repositories import AccountRepository, UserScopedRepository
from coach.domain.physiology import pace_zones
from coach.domain.workouts import Step, StepKind, Workout, WorkoutKind, easy_run
from coach.services import delivery, review

OWNER = "owner@example.com"
ZONES = pace_zones(45)
MONDAY = date(2026, 11, 9)


def intervals_settings(settings: Settings, **overrides) -> Settings:
    values = {
        "intervals_api_key": SecretStr("k"),
        "intervals_athlete_id": "i1",
        "garmin_personal_user_email": OWNER,
        **overrides,
    }
    return settings.model_copy(update=values)


async def make_user(db: AsyncSession, email: str) -> User:
    return await AccountRepository(db).create_user(email, "x", "h", datetime.now(UTC))


async def make_workout(db: AsyncSession, user: User, workout: Workout, day: date = MONDAY):
    plan = await UserScopedRepository(db, TrainingPlan, user.id).add(
        start_date=day, end_date=day + timedelta(days=30)
    )
    return await UserScopedRepository(db, PlannedWorkout, user.id).add(
        plan_id=plan.id, day=day, title="ריצה קלה", steps=workout.model_dump(mode="json")
    )


def fake_http(status: int = 200, event_id: int = 55) -> tuple[httpx.AsyncClient, list]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json={"id": event_id})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler)), seen


async def test_intervals_key_is_only_for_its_owner(db, settings):
    owner, other = await make_user(db, OWNER), await make_user(db, "b@example.com")
    configured = intervals_settings(settings)
    http, _ = fake_http()
    assert delivery.intervals_client(configured, owner, http) is not None
    assert delivery.intervals_client(configured, other, http) is None
    assert delivery.intervals_client(settings, owner, http) is None
    separate = intervals_settings(settings, intervals_user_email="b@example.com")
    assert delivery.intervals_client(separate, other, http) is not None


async def test_deliver_sends_and_remembers_the_event(db, settings):
    owner = await make_user(db, OWNER)
    row = await make_workout(db, owner, easy_run(8, ZONES))
    http, seen = fake_http()
    result = await delivery.deliver(intervals_settings(settings), http, owner, row)
    assert result.status == "sent"
    assert (row.delivery_status, row.delivery_method, row.remote_event_id) == (
        "sent",
        "intervals",
        "55",
    )
    await delivery.deliver(intervals_settings(settings), http, owner, row)
    assert [r.method for r in seen] == ["POST", "PUT"]


async def test_without_intervals_the_athlete_gets_a_file(db, settings):
    user = await make_user(db, "b@example.com")
    row = await make_workout(db, user, easy_run(8, ZONES))
    http, seen = fake_http()
    result = await delivery.deliver(intervals_settings(settings), http, user, row)
    assert (result.status, result.note) == ("ready_for_download", None)
    assert seen == []


async def test_unsupported_workout_falls_back_to_a_file(db, settings):
    owner = await make_user(db, OWNER)
    open_step = Workout(kind=WorkoutKind.EASY, items=(Step(kind=StepKind.RUN, meters=5000),))
    row = await make_workout(db, owner, open_step)
    http, seen = fake_http()
    result = await delivery.deliver(intervals_settings(settings), http, owner, row)
    assert result.note == "workout_not_supported_by_intervals"
    assert row.delivery_status == "ready_for_download"
    assert seen == []


@pytest.mark.parametrize(
    ("status", "note"), [(401, "intervals_auth_failed"), (503, "intervals_unavailable")]
)
async def test_intervals_failures_fall_back_to_a_file(db, settings, status, note, monkeypatch):
    monkeypatch.setattr("coach.integrations.intervals.BASE_BACKOFF_SECONDS", 0)
    owner = await make_user(db, OWNER)
    row = await make_workout(db, owner, easy_run(8, ZONES))
    http, _ = fake_http(status)
    result = await delivery.deliver(intervals_settings(settings), http, owner, row)
    assert result.note == note
    assert row.delivery_status == "ready_for_download"


async def test_fit_file_is_a_valid_workout(db):
    user = await make_user(db, "b@example.com")
    row = await make_workout(db, user, easy_run(8, ZONES))
    name, data = delivery.fit_file(row)
    assert name == "2026-11-09-EasyRun.fit"
    assert Decoder(Stream.from_byte_array(bytearray(data))).check_integrity()


async def add_run(db, user: User, day: date, km: float) -> None:
    await UserScopedRepository(db, Activity, user.id).add(
        provider="mock",
        provider_activity_id=str(uuid.uuid4()),
        started_at=datetime.combine(day, datetime.min.time(), UTC),
        sport="running",
        duration_seconds=round(km * 330),
        distance_meters=km * 1000,
    )


async def test_weekly_review_compares_plan_and_reality(db):
    user = await make_user(db, "b@example.com")
    sunday = date(2026, 11, 8)
    await make_workout(db, user, easy_run(10, ZONES), sunday)
    for offset in range(3):
        await UserScopedRepository(db, PlannedWorkout, user.id).add(
            plan_id=(await review.training.active_plan(db, user.id)).id,
            day=sunday + timedelta(days=offset + 1),
            title="x",
            steps=easy_run(10, ZONES).model_dump(mode="json"),
        )
    await add_run(db, user, sunday, 10)
    for day in range(7):
        await UserScopedRepository(db, DailyHealth, user.id).add(
            day=sunday + timedelta(days=day), sleep_seconds=6 * 3600
        )
    result = await review.review_last_week(db, user.id, sunday + timedelta(days=8))
    assert result.week_start == sunday
    assert result.metrics["planned_km"] == 40
    assert result.metrics["done_km"] == 10
    assert result.metrics["adherence"] == 0.25
    assert {"low_adherence", "short_sleep"} <= set(result.metrics["flags"])


async def test_weekly_review_is_idempotent_and_scoped(db):
    a, b = await make_user(db, "a@example.com"), await make_user(db, "b@example.com")
    today = date(2026, 11, 16)
    await add_run(db, b, date(2026, 11, 10), 12)
    first = await review.review_last_week(db, a.id, today)
    again = await review.review_last_week(db, a.id, today)
    assert first.id == again.id
    assert first.metrics["done_km"] == 0
    assert (await review.latest_review(db, b.id)) is None


async def test_withdraw_deletes_the_event_and_resets_the_workout(db, settings):
    owner = await make_user(db, OWNER)
    row = await make_workout(db, owner, easy_run(8, ZONES))
    row.remote_event_id, row.delivery_status = "55", "sent"
    http, seen = fake_http()
    await delivery.withdraw(intervals_settings(settings), http, owner, row)
    assert [(r.method, r.url.path) for r in seen] == [("DELETE", "/api/v1/athlete/i1/events/55")]
    assert (row.remote_event_id, row.delivery_status) == (None, "pending")


async def test_failed_withdraw_keeps_the_event_id_for_a_retry(db, settings):
    owner = await make_user(db, OWNER)
    row = await make_workout(db, owner, easy_run(8, ZONES))
    row.remote_event_id, row.delivery_status = "55", "sent"
    http, _ = fake_http(status=400)
    await delivery.withdraw(intervals_settings(settings), http, owner, row)
    assert (row.remote_event_id, row.delivery_status) == ("55", "sent")
