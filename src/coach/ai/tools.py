"""LLM tools. Input is validated here and the user comes only from `ToolContext`."""

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.config import Settings
from coach.db.models import (
    Activity,
    AuditLog,
    CoachMemory,
    DailyHealth,
    Goal,
    PlannedWorkout,
)
from coach.db.repositories import UserScopedRepository
from coach.domain.physiology import (
    format_duration,
    format_pace,
    hr_zones_karvonen,
    hr_zones_lthr,
    pace_zones,
    predict_race_seconds,
    vdot_from_race,
)
from coach.domain.planning import (
    RACE_SPECS,
    PlanError,
    PlanRequest,
    RaceDistance,
    generate_plan,
    progression_warnings,
)
from coach.domain.workouts import Workout
from coach.integrations.garmin.base import DeliveryMethod
from coach.services import run_analysis, training
from coach.services.delivery import DeliveryResult

logger = logging.getLogger(__name__)

MAX_DAYS = 90
AWAITING_CONFIRMATION = "awaiting_confirmation"
READY_FOR_DOWNLOAD = "ready_for_download"


class ToolError(Exception):
    """An expected failure the model can explain. `code` is safe to show it."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class ToolContext:
    db: AsyncSession
    user_id: uuid.UUID
    settings: Settings
    today: date
    awaiting_delivery: frozenset[uuid.UUID] = frozenset()
    user_confirmed: bool = False
    deliver: Callable[[PlannedWorkout], Awaitable[DeliveryResult]] | None = None
    withdraw: Callable[[PlannedWorkout], Awaitable[None]] | None = None


async def _withdraw_from_watch(ctx: ToolContext, rows: list[PlannedWorkout]) -> int:
    """Past days stay in intervals.icu as history; only coming workouts are removed."""
    if ctx.withdraw is None:
        return 0
    removed = 0
    for row in rows:
        if row.remote_event_id is not None and row.day >= ctx.today:
            await ctx.withdraw(row)
            removed += row.remote_event_id is None
    return removed


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoInput(_Input):
    pass


class UpdateProfile(_Input):
    birth_date: date | None = None
    sex: Literal["male", "female"] | None = None
    grammatical_gender: Literal["male", "female"] | None = None
    weight_kg: float | None = Field(default=None, gt=20, lt=300)
    max_hr: int | None = Field(default=None, gt=80, lt=250)
    resting_hr: int | None = Field(default=None, gt=20, lt=120)
    lthr: int | None = Field(default=None, gt=60, lt=240)
    experience: str | None = Field(default=None, max_length=32)
    available_days: list[int] | None = Field(
        default=None, description="Weekdays: 0 is Sunday and 6 is Saturday"
    )
    long_run_day: int | None = Field(default=None, ge=0, le=6)
    injury_history: list[str] | None = None


class SetGoal(_Input):
    race_type: Literal["5k", "10k", "half", "marathon", "other"]
    description: str = Field(default="", max_length=500)
    race_date: date | None = None
    target_time_seconds: int | None = Field(default=None, gt=0)
    priority: Literal["A", "B", "C"] = "A"


class Days(_Input):
    days: int = Field(default=14, ge=1, le=MAX_DAYS)


class ItemId(_Input):
    id: uuid.UUID


class Zones(_Input):
    race_distance_meters: float | None = Field(default=None, gt=0)
    race_seconds: int | None = Field(default=None, gt=0)


class GeneratePlan(_Input):
    goal_id: uuid.UUID
    recent_race_distance_meters: float = Field(gt=0)
    recent_race_seconds: int = Field(gt=0)
    current_weekly_km: float | None = Field(default=None, ge=0)


class ModifyWorkout(_Input):
    id: uuid.UUID
    new_date: date | None = None
    title: str | None = Field(default=None, max_length=200)
    workout: Workout | None = None


class CreateWorkout(_Input):
    day: date
    title: str = Field(max_length=200)
    workout: Workout


class RememberFact(_Input):
    fact: str = Field(min_length=1, max_length=500)
    category: Literal["general", "preference", "injury", "life"] = "general"


async def _get_profile(ctx: ToolContext, _: NoInput) -> dict[str, Any]:
    p = await training.get_profile(ctx.db, ctx.user_id)
    return {
        "birth_date": p.birth_date,
        "sex": p.sex,
        "grammatical_gender": p.grammatical_gender,
        "weight_kg": p.weight_kg,
        "max_hr": p.max_hr,
        "resting_hr": p.resting_hr,
        "lthr": p.lthr,
        "experience": p.experience,
        "availability": p.weekly_availability,
        "injury_history": p.injury_history,
        "timezone": p.timezone,
    }


async def _update_profile(ctx: ToolContext, data: UpdateProfile) -> dict[str, Any]:
    profile = await training.get_profile(ctx.db, ctx.user_id)
    values = data.model_dump(exclude_unset=True, exclude_none=True)
    availability = dict(profile.weekly_availability)
    for key, name in (("available_days", "days"), ("long_run_day", "long_run_day")):
        if key in values:
            availability[name] = values.pop(key)
    profile.weekly_availability = availability
    for name, value in values.items():
        setattr(profile, name, value)
    return {"saved": True}


def _goal_view(goal: Goal) -> dict[str, Any]:
    return {
        "id": goal.id,
        "race_type": goal.race_type,
        "description": goal.description,
        "race_date": goal.race_date,
        "target_time": format_duration(goal.target_time_seconds)
        if goal.target_time_seconds
        else None,
        "priority": goal.priority,
        "status": goal.status,
    }


async def _get_goals(ctx: ToolContext, _: NoInput) -> dict[str, Any]:
    goals = await UserScopedRepository(ctx.db, Goal, ctx.user_id).list()
    return {"goals": [_goal_view(g) for g in goals]}


async def _set_goal(ctx: ToolContext, data: SetGoal) -> dict[str, Any]:
    goal = await UserScopedRepository(ctx.db, Goal, ctx.user_id).add(**data.model_dump())
    return _goal_view(goal)


def _activity_view(activity: Activity) -> dict[str, Any]:
    """A fixed field list: raw Garmin data, like GPS positions, never reaches the LLM."""
    km = (activity.distance_meters or 0) / 1000
    seconds = activity.duration_seconds
    return {
        "id": activity.id,
        "date": activity.started_at.date(),
        "sport": activity.sport,
        "distance_km": round(km, 2),
        "duration": format_duration(seconds) if seconds else None,
        "pace_min_per_km": format_pace(seconds / km) if seconds and km else None,
        "avg_hr": activity.avg_hr,
        "max_hr": activity.max_hr,
    }


async def _recent_activities(ctx: ToolContext, data: Days) -> dict[str, Any]:
    rows = await training.recent_activities(ctx.db, ctx.user_id, ctx.today, data.days)
    return {"activities": [_activity_view(a) for a in rows]}


async def _activity_detail(ctx: ToolContext, data: ItemId) -> dict[str, Any]:
    activity = await UserScopedRepository(ctx.db, Activity, ctx.user_id).get(data.id)
    if activity is None:
        raise ToolError("activity_not_found")
    profile = await training.get_profile(ctx.db, ctx.user_id)
    detail = run_analysis.for_coach(run_analysis.analyze(activity, profile))
    return {**_activity_view(activity), **detail}


async def _health_trends(ctx: ToolContext, data: Days) -> dict[str, Any]:
    since = ctx.today - timedelta(days=data.days)
    repo = UserScopedRepository(ctx.db, DailyHealth, ctx.user_id)
    rows = await repo.where(DailyHealth.day >= since, order_by=DailyHealth.day)
    return {
        "days": [
            {
                "date": row.day,
                "sleep_hours": round(row.sleep_seconds / 3600, 1) if row.sleep_seconds else None,
                "hrv_ms": row.hrv_ms,
                "resting_hr": row.resting_hr,
                "stress": row.stress,
                "body_battery": row.body_battery,
            }
            for row in rows
        ]
    }


async def _training_load(ctx: ToolContext, _: NoInput) -> dict[str, Any]:
    profile = await training.get_profile(ctx.db, ctx.user_id)
    rows = await training.recent_activities(
        ctx.db, ctx.user_id, ctx.today, training.LOAD_WINDOW_DAYS
    )
    return vars(training.training_load(rows, profile, ctx.today))


def _pace_view(vdot: float) -> dict[str, Any]:
    zones = pace_zones(vdot)
    return {
        name: f"{format_pace(getattr(zones, name).fast)}-{format_pace(getattr(zones, name).slow)}"
        for name in ("easy", "marathon", "threshold", "interval", "repetition")
    }


async def _zones(ctx: ToolContext, data: Zones) -> dict[str, Any]:
    profile = await training.get_profile(ctx.db, ctx.user_id)
    result: dict[str, Any] = {}
    if data.race_distance_meters and data.race_seconds:
        vdot = vdot_from_race(data.race_distance_meters, data.race_seconds)
        result["vdot"] = round(vdot, 1)
        result["pace_min_per_km"] = _pace_view(vdot)
        result["race_predictions"] = {
            distance.value: format_duration(predict_race_seconds(vdot, spec.meters))
            for distance, spec in RACE_SPECS.items()
        }
    if profile.max_hr and profile.resting_hr:
        result["hr_zones_karvonen"] = [
            vars(z) for z in hr_zones_karvonen(profile.max_hr, profile.resting_hr)
        ]
    if profile.lthr:
        result["hr_zones_lthr"] = [vars(z) for z in hr_zones_lthr(profile.lthr)]
    if not result:
        raise ToolError("need_race_result_or_hr_data")
    return result


def _workout_view(row: PlannedWorkout) -> dict[str, Any]:
    return {
        "id": row.id,
        "date": row.day,
        "title": row.title,
        "steps": row.steps,
        "delivery_status": row.delivery_status,
    }


async def _current_plan(ctx: ToolContext, _: NoInput) -> dict[str, Any]:
    plan = await training.active_plan(ctx.db, ctx.user_id)
    if plan is None:
        return {"plan": None}
    rows = await training.plan_workouts(ctx.db, ctx.user_id, plan)
    return {
        "plan": {"id": plan.id, "start": plan.start_date, "end": plan.end_date},
        "weeks": plan.structure.get("weeks", []),
        "next_workouts": [_workout_view(r) for r in rows if r.day >= ctx.today][:14],
    }


async def _generate_plan(ctx: ToolContext, data: GeneratePlan) -> dict[str, Any]:
    goal = await UserScopedRepository(ctx.db, Goal, ctx.user_id).get(data.goal_id)
    if goal is None:
        raise ToolError("goal_not_found")
    if goal.race_date is None:
        raise ToolError("goal_needs_race_date")
    try:
        distance = RaceDistance(goal.race_type)
    except ValueError as error:
        raise ToolError("goal_has_no_race_distance") from error
    profile = await training.get_profile(ctx.db, ctx.user_id)
    days = profile.weekly_availability.get("days")
    if not days:
        raise ToolError("profile_needs_available_days")
    weekly_km = data.current_weekly_km
    if weekly_km is None:
        rows = await training.recent_activities(
            ctx.db, ctx.user_id, ctx.today, training.LOAD_WINDOW_DAYS
        )
        weekly_km = training.average_weekly_km(rows)
    request = PlanRequest(
        start_date=ctx.today,
        race_date=goal.race_date,
        distance=distance,
        vdot=vdot_from_race(data.recent_race_distance_meters, data.recent_race_seconds),
        current_weekly_km=weekly_km,
        available_days=frozenset(days),
        long_run_day=profile.weekly_availability.get("long_run_day"),
    )
    try:
        draft = generate_plan(request)
    except PlanError as error:
        raise ToolError(error.code) from error
    old_plan = await training.active_plan(ctx.db, ctx.user_id)
    old_rows = await training.plan_workouts(ctx.db, ctx.user_id, old_plan) if old_plan else []
    plan = await training.save_plan(ctx.db, ctx.user_id, goal, draft)
    removed = await _withdraw_from_watch(ctx, old_rows)
    return {
        "removed_from_watch": removed,
        "plan_id": plan.id,
        "weeks": len(draft.weeks),
        "start": plan.start_date,
        "end": plan.end_date,
        "starting_weekly_km": round(weekly_km, 1),
        "peak_weekly_km": round(max(w.target_km for w in draft.weeks), 1),
        "progression_warnings": len(progression_warnings(draft)),
        "pace_min_per_km": _pace_view(request.vdot),
    }


async def _require_workout(ctx: ToolContext, workout_id: uuid.UUID) -> PlannedWorkout:
    row = await UserScopedRepository(ctx.db, PlannedWorkout, ctx.user_id).get(workout_id)
    if row is None:
        raise ToolError("workout_not_found")
    return row


async def _modify_workout(ctx: ToolContext, data: ModifyWorkout) -> dict[str, Any]:
    row = await _require_workout(ctx, data.id)
    # The watch must not keep the old version; sending the new one needs the athlete's OK.
    removed = await _withdraw_from_watch(ctx, [row])
    if data.new_date is not None:
        row.day = data.new_date
    if data.title is not None:
        row.title = data.title
    if data.workout is not None:
        row.steps = data.workout.model_dump(mode="json")
    row.delivery_status = "pending"  # a delivered file no longer matches this workout
    return {**_workout_view(row), "removed_from_watch": bool(removed)}


async def _create_workout(ctx: ToolContext, data: CreateWorkout) -> dict[str, Any]:
    plan = await training.active_plan(ctx.db, ctx.user_id)
    if plan is None:
        raise ToolError("no_active_plan")
    row = await UserScopedRepository(ctx.db, PlannedWorkout, ctx.user_id).add(
        plan_id=plan.id,
        day=data.day,
        title=data.title,
        steps=data.workout.model_dump(mode="json"),
    )
    return _workout_view(row)


async def _deliver_workout(ctx: ToolContext, data: ItemId) -> dict[str, Any]:
    """Two steps across two athlete messages, so the model can't confirm for the athlete."""
    row = await _require_workout(ctx, data.id)
    if row.id not in ctx.awaiting_delivery or not ctx.user_confirmed:
        row.delivery_status = AWAITING_CONFIRMATION
        return {"status": "needs_athlete_confirmation", "title": row.title, "date": row.day}
    if ctx.deliver is not None:
        result = await ctx.deliver(row)
        return {"status": result.status, "method": result.method.value, "note": result.note}
    row.delivery_method = DeliveryMethod.FIT_DOWNLOAD.value
    row.delivery_status = READY_FOR_DOWNLOAD
    return {"status": row.delivery_status, "method": row.delivery_method}


async def _remember(ctx: ToolContext, data: RememberFact) -> dict[str, Any]:
    await UserScopedRepository(ctx.db, CoachMemory, ctx.user_id).add(
        fact=data.fact, category=data.category
    )
    return {"saved": True}


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_model: type[BaseModel]
    handler: Callable[[ToolContext, Any], Awaitable[dict[str, Any]]]


TOOLS = (
    Tool("get_athlete_profile", "Read the athlete's profile.", NoInput, _get_profile),
    Tool("update_athlete_profile", "Save profile details.", UpdateProfile, _update_profile),
    Tool("get_goals", "List the athlete's goals.", NoInput, _get_goals),
    Tool("set_goal", "Add a goal.", SetGoal, _set_goal),
    Tool("get_recent_activities", "List recent activities.", Days, _recent_activities),
    Tool(
        "get_activity_detail",
        "Read one activity by id, with km splits, HR zone minutes, elevation and cadence "
        "when the watch file is available.",
        ItemId,
        _activity_detail,
    ),
    Tool(
        "get_health_trends",
        "Daily sleep, HRV, resting HR, stress and Body Battery. Values may be missing.",
        Days,
        _health_trends,
    ),
    Tool(
        "get_training_load",
        "ACWR, weekly km and warning flags, computed from synced activities.",
        NoInput,
        _training_load,
    ),
    Tool(
        "calculate_training_zones",
        "Pace zones and race predictions from a race result, and HR zones from the profile.",
        Zones,
        _zones,
    ),
    Tool("get_current_plan", "Read the active plan and next workouts.", NoInput, _current_plan),
    Tool(
        "generate_training_plan",
        "Build and save a plan for a race goal, replacing the active plan.",
        GeneratePlan,
        _generate_plan,
    ),
    Tool("modify_planned_workout", "Change a planned workout.", ModifyWorkout, _modify_workout),
    Tool(
        "create_structured_workout",
        "Add a structured workout to the active plan.",
        CreateWorkout,
        _create_workout,
    ),
    Tool(
        "deliver_workout",
        "Send a workout to the athlete's watch, or prepare a FIT file for USB when sending "
        "isn't available. Needs the athlete's confirmation in a later message.",
        ItemId,
        _deliver_workout,
    ),
    Tool("remember_fact", "Save a lasting fact about the athlete.", RememberFact, _remember),
)
_BY_NAME = {tool.name: tool for tool in TOOLS}


def tool_definitions() -> list[dict[str, Any]]:
    """Stable order and schema, since tools sit in the cached prompt prefix."""
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "input_schema": tool.input_model.model_json_schema(),
        }
        for tool in TOOLS
    ]


@dataclass(frozen=True)
class ToolOutcome:
    content: str
    is_error: bool


async def _audit(ctx: ToolContext, name: str, outcome: str) -> None:
    # Only the name and outcome: arguments can hold health data.
    logger.info("tool call %s: %s", name, outcome)
    await UserScopedRepository(ctx.db, AuditLog, ctx.user_id).add(
        action="tool_call", details={"tool": name, "outcome": outcome}
    )


def _error(code: str) -> ToolOutcome:
    return ToolOutcome(json.dumps({"error": code}), True)


async def execute_tool(ctx: ToolContext, name: str, raw_input: Any) -> ToolOutcome:
    tool = _BY_NAME.get(name)
    if tool is None:
        await _audit(ctx, name[:64], "unknown_tool")
        return _error("unknown_tool")
    try:
        data = tool.input_model.model_validate(raw_input)
    except ValidationError as error:
        await _audit(ctx, name, "invalid_input")
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in error.errors()})
        return ToolOutcome(json.dumps({"error": "invalid_input", "fields": fields}), True)
    try:
        result = await tool.handler(ctx, data)
    except ToolError as error:
        await _audit(ctx, name, error.code)
        return _error(error.code)
    await _audit(ctx, name, "ok")
    return ToolOutcome(json.dumps(result, ensure_ascii=False, default=str), False)
