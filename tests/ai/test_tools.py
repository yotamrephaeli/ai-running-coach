import json
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.ai.tools import TOOLS, ToolContext, execute_tool, tool_definitions
from coach.core.config import Settings
from coach.db.models import (
    Activity,
    AuditLog,
    CoachMemory,
    DailyHealth,
    Goal,
    PlannedWorkout,
    TrainingPlan,
    User,
)
from coach.db.repositories import AccountRepository, UserScopedRepository
from coach.domain.physiology import pace_zones
from coach.domain.workouts import easy_run

TODAY = date(2026, 11, 1)
EASY = easy_run(5, pace_zones(45)).model_dump(mode="json")


@pytest.fixture
async def users(db: AsyncSession) -> tuple[User, User]:
    accounts = AccountRepository(db)
    now = datetime.now(UTC)
    return (
        await accounts.create_user("a@example.com", "a", "hash", now),
        await accounts.create_user("b@example.com", "b", "hash", now),
    )


def context(db, settings: Settings, user: User, **overrides) -> ToolContext:
    return ToolContext(db, user.id, settings, TODAY, **overrides)


async def call(ctx: ToolContext, name: str, **data) -> dict:
    outcome = await execute_tool(ctx, name, data)
    return json.loads(outcome.content)


async def add_activity(db, user: User, days_ago: int = 1, km: float = 10) -> Activity:
    return await UserScopedRepository(db, Activity, user.id).add(
        provider="mock",
        provider_activity_id=str(uuid.uuid4()),
        started_at=datetime.combine(TODAY - timedelta(days=days_ago), datetime.min.time(), UTC),
        sport="running",
        duration_seconds=round(km * 300),
        distance_meters=km * 1000,
        avg_hr=150,
        raw={"startLatitude": 32.1, "secret_field": "x"},
    )


async def add_plan(db, user: User) -> TrainingPlan:
    return await UserScopedRepository(db, TrainingPlan, user.id).add(
        start_date=TODAY, end_date=TODAY + timedelta(days=30)
    )


async def add_workout(db, user: User) -> PlannedWorkout:
    plan = await add_plan(db, user)
    return await UserScopedRepository(db, PlannedWorkout, user.id).add(
        plan_id=plan.id, day=TODAY + timedelta(days=1), title="קלה", steps=EASY
    )


def test_all_tools_from_the_brief_exist():
    assert {tool.name for tool in TOOLS} == {
        "get_athlete_profile",
        "update_athlete_profile",
        "get_goals",
        "set_goal",
        "get_recent_activities",
        "get_activity_detail",
        "get_health_trends",
        "get_training_load",
        "calculate_training_zones",
        "get_current_plan",
        "generate_training_plan",
        "modify_planned_workout",
        "create_structured_workout",
        "deliver_workout",
        "remember_fact",
    }


def test_definitions_are_stable_for_caching():
    assert tool_definitions() == tool_definitions()
    assert all(d["input_schema"]["type"] == "object" for d in tool_definitions())


@pytest.mark.parametrize(
    ("tool", "model"),
    [
        ("get_activity_detail", "activity"),
        ("modify_planned_workout", "workout"),
        ("deliver_workout", "workout"),
    ],
)
async def test_model_cannot_reach_another_users_rows(db, settings, users, tool, model):
    a, b = users
    theirs = await add_activity(db, b) if model == "activity" else await add_workout(db, b)
    outcome = await execute_tool(context(db, settings, a), tool, {"id": str(theirs.id)})
    assert outcome.is_error
    assert json.loads(outcome.content)["error"].endswith("_not_found")


async def test_plan_cannot_use_another_users_goal(db, settings, users):
    a, b = users
    goal = await UserScopedRepository(db, Goal, b.id).add(race_type="10k")
    outcome = await execute_tool(
        context(db, settings, a),
        "generate_training_plan",
        {"goal_id": str(goal.id), "recent_race_distance_meters": 5000, "recent_race_seconds": 1500},
    )
    assert json.loads(outcome.content)["error"] == "goal_not_found"


async def test_model_cannot_pass_a_user_id(db, settings, users):
    a, b = users
    outcome = await execute_tool(
        context(db, settings, a), "remember_fact", {"fact": "x", "user_id": str(b.id)}
    )
    assert outcome.is_error
    assert (await db.scalars(select(CoachMemory))).first() is None


async def test_lists_show_only_own_data(db, settings, users):
    a, b = users
    await add_activity(db, b)
    await UserScopedRepository(db, DailyHealth, b.id).add(day=TODAY)
    await UserScopedRepository(db, Goal, b.id).add(race_type="10k")
    ctx = context(db, settings, a)
    assert (await call(ctx, "get_recent_activities"))["activities"] == []
    assert (await call(ctx, "get_health_trends"))["days"] == []
    assert (await call(ctx, "get_goals"))["goals"] == []


async def test_activity_view_hides_raw_garmin_data(db, settings, users):
    a, _ = users
    activity = await add_activity(db, a)
    outcome = await execute_tool(
        context(db, settings, a), "get_activity_detail", {"id": str(activity.id)}
    )
    assert "startLatitude" not in outcome.content
    data = json.loads(outcome.content)
    assert data["pace_min_per_km"] == "5:00"
    assert data["distance_km"] == 10


async def test_invalid_input_names_fields_without_echoing_values(db, settings, users):
    a, _ = users
    outcome = await execute_tool(context(db, settings, a), "get_recent_activities", {"days": 9999})
    assert outcome.is_error
    assert json.loads(outcome.content) == {"error": "invalid_input", "fields": ["days"]}


async def test_unknown_tool_is_rejected(db, settings, users):
    a, _ = users
    assert (await execute_tool(context(db, settings, a), "drop_tables", {})).is_error


async def test_every_call_is_audited_without_arguments(db, settings, users):
    a, _ = users
    await execute_tool(context(db, settings, a), "remember_fact", {"fact": "ברך רגישה"})
    log = (await db.scalars(select(AuditLog))).one()
    assert log.details == {"tool": "remember_fact", "outcome": "ok"}


async def test_profile_round_trip(db, settings, users):
    a, _ = users
    ctx = context(db, settings, a)
    await execute_tool(
        ctx,
        "update_athlete_profile",
        {"grammatical_gender": "female", "max_hr": 190, "available_days": [0, 2, 5]},
    )
    profile = await call(ctx, "get_athlete_profile")
    assert profile["grammatical_gender"] == "female"
    assert profile["availability"] == {"days": [0, 2, 5]}


async def test_zones_come_from_the_domain_layer(db, settings, users):
    a, _ = users
    data = await call(
        context(db, settings, a),
        "calculate_training_zones",
        race_distance_meters=10000,
        race_seconds=2481,
    )
    assert data["vdot"] == pytest.approx(50, abs=0.3)
    assert data["pace_min_per_km"]["threshold"].startswith("4:1")


async def test_zones_need_some_input(db, settings, users):
    a, _ = users
    outcome = await execute_tool(context(db, settings, a), "calculate_training_zones", {})
    assert json.loads(outcome.content)["error"] == "need_race_result_or_hr_data"


async def test_training_load_flags_a_spike(db, settings, users):
    a, _ = users
    for days_ago in range(1, 7):
        await add_activity(db, a, days_ago, km=15)
    await add_activity(db, a, 8, km=5)
    data = await call(context(db, settings, a), "get_training_load")
    assert data["this_week_km"] == 90
    assert data["last_week_km"] == 5
    assert data["weekly_increase_high"] is True
    assert data["acwr_high"] is True
    assert data["load_unit"] == "minutes"


async def make_goal(ctx: ToolContext, weeks: int = 14) -> str:
    await execute_tool(ctx, "update_athlete_profile", {"available_days": [0, 2, 4, 5]})
    race_day = (TODAY + timedelta(weeks=weeks)).isoformat()
    return (await call(ctx, "set_goal", race_type="10k", race_date=race_day))["id"]


async def test_generates_and_saves_a_plan(db, settings, users):
    a, _ = users
    ctx = context(db, settings, a)
    goal_id = await make_goal(ctx)
    data = await call(
        ctx,
        "generate_training_plan",
        goal_id=goal_id,
        recent_race_distance_meters=5000,
        recent_race_seconds=1500,
        current_weekly_km=30,
    )
    assert data["progression_warnings"] == 0
    plan = await call(ctx, "get_current_plan")
    assert plan["next_workouts"]
    assert plan["weeks"][0]["target_km"] == 30


async def test_new_plan_replaces_the_active_one(db, settings, users):
    a, _ = users
    ctx = context(db, settings, a)
    goal_id = await make_goal(ctx)
    args = {
        "goal_id": goal_id,
        "recent_race_distance_meters": 5000,
        "recent_race_seconds": 1500,
        "current_weekly_km": 30,
    }
    await execute_tool(ctx, "generate_training_plan", args)
    await execute_tool(ctx, "generate_training_plan", args)
    plans = (await db.scalars(select(TrainingPlan))).all()
    assert sorted(p.status for p in plans) == ["active", "replaced"]


async def test_plan_errors_become_stable_codes(db, settings, users):
    a, _ = users
    ctx = context(db, settings, a)
    goal_id = await make_goal(ctx, weeks=1)
    outcome = await execute_tool(
        ctx,
        "generate_training_plan",
        {"goal_id": goal_id, "recent_race_distance_meters": 5000, "recent_race_seconds": 1500},
    )
    assert json.loads(outcome.content)["error"] == "too_little_time"


async def test_non_race_goal_has_no_generated_plan(db, settings, users):
    a, _ = users
    ctx = context(db, settings, a)
    goal = await call(ctx, "set_goal", race_type="other", race_date=TODAY.isoformat())
    outcome = await execute_tool(
        ctx,
        "generate_training_plan",
        {"goal_id": goal["id"], "recent_race_distance_meters": 5000, "recent_race_seconds": 1500},
    )
    assert json.loads(outcome.content)["error"] == "goal_has_no_race_distance"


async def test_modify_resets_delivery_and_validates_steps(db, settings, users):
    a, _ = users
    row = await add_workout(db, a)
    row.delivery_status = "ready_for_download"
    ctx = context(db, settings, a)
    await execute_tool(ctx, "modify_planned_workout", {"id": str(row.id), "workout": EASY})
    assert row.delivery_status == "pending"
    bad = await execute_tool(
        ctx, "modify_planned_workout", {"id": str(row.id), "workout": {"kind": "easy", "items": []}}
    )
    assert bad.is_error


async def test_create_workout_needs_a_plan(db, settings, users):
    a, _ = users
    args = {"day": TODAY.isoformat(), "title": "x", "workout": EASY}
    ctx = context(db, settings, a)
    assert (await execute_tool(ctx, "create_structured_workout", args)).is_error
    await add_plan(db, a)
    assert not (await execute_tool(ctx, "create_structured_workout", args)).is_error


async def test_first_delivery_call_only_asks_for_confirmation(db, settings, users):
    a, _ = users
    row = await add_workout(db, a)
    ctx = context(db, settings, a, user_confirmed=True)
    data = await call(ctx, "deliver_workout", id=str(row.id))
    assert data["status"] == "needs_athlete_confirmation"
    assert row.delivery_status == "awaiting_confirmation"


async def test_delivery_needs_a_clear_yes_in_a_later_message(db, settings, users):
    a, _ = users
    row = await add_workout(db, a)
    awaiting = frozenset({row.id})
    no = context(db, settings, a, awaiting_delivery=awaiting, user_confirmed=False)
    assert (await call(no, "deliver_workout", id=str(row.id)))["status"] == (
        "needs_athlete_confirmation"
    )
    yes = context(db, settings, a, awaiting_delivery=awaiting, user_confirmed=True)
    assert (await call(yes, "deliver_workout", id=str(row.id)))["status"] == "ready_for_download"
    assert row.delivery_method == "fit_download"


def fake_withdraw(removed: list[PlannedWorkout]):
    async def withdraw(row: PlannedWorkout) -> None:
        removed.append(row)
        row.remote_event_id = None

    return withdraw


async def test_new_plan_takes_coming_sent_workouts_off_the_watch(db, settings, users):
    a, _ = users
    removed: list[PlannedWorkout] = []
    ctx = context(db, settings, a, withdraw=fake_withdraw(removed))
    goal_id = await make_goal(ctx)
    args = {
        "goal_id": goal_id,
        "recent_race_distance_meters": 5000,
        "recent_race_seconds": 1500,
        "current_weekly_km": 30,
    }
    await execute_tool(ctx, "generate_training_plan", args)
    rows = list((await db.scalars(select(PlannedWorkout).order_by(PlannedWorkout.day))).all())
    coming, other = rows[0], rows[1]
    coming.remote_event_id = "e1"
    other.remote_event_id = "e2"
    other.day = TODAY - timedelta(days=1)  # already past: stays as history
    data = await call(ctx, "generate_training_plan", **args)
    assert data["removed_from_watch"] == 1
    assert removed == [coming]
    assert other.remote_event_id == "e2"


async def test_changed_workout_leaves_the_watch_until_resent(db, settings, users):
    a, _ = users
    row = await add_workout(db, a)
    row.remote_event_id, row.delivery_status = "e1", "sent"
    removed: list[PlannedWorkout] = []
    ctx = context(db, settings, a, withdraw=fake_withdraw(removed))
    data = await call(ctx, "modify_planned_workout", id=str(row.id), workout=EASY)
    assert data["removed_from_watch"] is True
    assert removed == [row]
    assert row.delivery_status == "pending"
