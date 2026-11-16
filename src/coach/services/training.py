"""Training data use cases shared by LLM tools and, later, the dashboard."""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from coach.db.models import Activity, AthleteProfile, Goal, PlannedWorkout, TrainingPlan
from coach.db.repositories import UserScopedRepository
from coach.domain.physiology import (
    Sex,
    acwr,
    banister_trimp,
    is_acwr_high,
    is_increase_high,
    weekly_increase,
)
from coach.domain.planning import TrainingPlanDraft
from coach.web.i18n import t

LOAD_WINDOW_DAYS = 28


async def get_profile(db: AsyncSession, user_id: uuid.UUID) -> AthleteProfile:
    repo = UserScopedRepository(db, AthleteProfile, user_id)
    return await repo.first() or await repo.add()


def is_run(activity: Activity) -> bool:
    return activity.sport.endswith("running")


async def recent_activities(
    db: AsyncSession, user_id: uuid.UUID, today: date, days: int
) -> list[Activity]:
    since = datetime.combine(today - timedelta(days=days), datetime.min.time(), tzinfo=UTC)
    repo = UserScopedRepository(db, Activity, user_id)
    rows = await repo.where(Activity.started_at >= since, order_by=Activity.started_at.desc())
    return list(rows)


def _activity_load(activity: Activity, profile: AthleteProfile) -> tuple[float, bool]:
    """(load, is_trimp). Without HR data, minutes stand in for TRIMP."""
    minutes = (activity.duration_seconds or 0) / 60
    if activity.avg_hr and profile.max_hr and profile.resting_hr and profile.sex:
        sex = Sex.FEMALE if profile.sex == "female" else Sex.MALE
        trimp = banister_trimp(minutes, activity.avg_hr, profile.max_hr, profile.resting_hr, sex)
        return trimp, True
    return minutes, False


@dataclass(frozen=True)
class TrainingLoad:
    acwr: float | None
    acwr_high: bool
    this_week_km: float
    last_week_km: float
    weekly_change: float | None
    weekly_increase_high: bool
    runs_last_28_days: int
    load_unit: str


def training_load(activities: list[Activity], profile: AthleteProfile, today: date) -> TrainingLoad:
    loads = [0.0] * LOAD_WINDOW_DAYS
    first_day = today - timedelta(days=LOAD_WINDOW_DAYS - 1)
    week_km = [0.0, 0.0]
    all_trimp = bool(activities)
    runs = 0
    for activity in activities:
        offset = (activity.started_at.date() - first_day).days
        if not 0 <= offset < LOAD_WINDOW_DAYS:
            continue
        load, is_trimp = _activity_load(activity, profile)
        all_trimp = all_trimp and is_trimp
        loads[offset] += load
        if is_run(activity):
            runs += 1
            age = LOAD_WINDOW_DAYS - 1 - offset
            if age < 14:
                week_km[age // 7] += (activity.distance_meters or 0) / 1000
    ratio = acwr(loads)
    this_week, last_week = week_km
    return TrainingLoad(
        acwr=round(ratio, 2) if ratio is not None else None,
        acwr_high=is_acwr_high(ratio),
        this_week_km=round(this_week, 1),
        last_week_km=round(last_week, 1),
        weekly_change=_rounded(weekly_increase(last_week, this_week)),
        weekly_increase_high=is_increase_high(last_week, this_week),
        runs_last_28_days=runs,
        load_unit="trimp" if all_trimp else "minutes",
    )


def _rounded(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def weekly_km(activities: list[Activity], today: date, weeks: int) -> list[tuple[date, float]]:
    """Running km per Sunday-to-Saturday week, oldest first, ending with this week."""
    current = today - timedelta(days=(today.weekday() + 1) % 7)
    starts = [current - timedelta(weeks=weeks - 1 - i) for i in range(weeks)]
    totals = dict.fromkeys(starts, 0.0)
    for activity in activities:
        if not is_run(activity):
            continue
        day = activity.started_at.date()
        start = day - timedelta(days=(day.weekday() + 1) % 7)
        if start in totals:
            totals[start] += (activity.distance_meters or 0) / 1000
    return [(start, round(km, 1)) for start, km in totals.items()]


def average_weekly_km(activities: list[Activity]) -> float:
    meters = sum(a.distance_meters or 0 for a in activities if is_run(a))
    return meters / 1000 / (LOAD_WINDOW_DAYS / 7)


async def active_plan(db: AsyncSession, user_id: uuid.UUID) -> TrainingPlan | None:
    return await UserScopedRepository(db, TrainingPlan, user_id).first(status="active")


async def plan_workouts(
    db: AsyncSession, user_id: uuid.UUID, plan: TrainingPlan
) -> list[PlannedWorkout]:
    repo = UserScopedRepository(db, PlannedWorkout, user_id)
    rows = await repo.where(PlannedWorkout.plan_id == plan.id, order_by=PlannedWorkout.day)
    return list(rows)


async def save_plan(
    db: AsyncSession, user_id: uuid.UUID, goal: Goal, draft: TrainingPlanDraft
) -> TrainingPlan:
    """Replaces the active plan. Old plans stay, marked `replaced`."""
    plans = UserScopedRepository(db, TrainingPlan, user_id)
    for plan in await plans.where(TrainingPlan.status == "active"):
        plan.status = "replaced"
    structure: dict[str, Any] = {
        "weeks": [
            {
                "start": week.start.isoformat(),
                "phase": week.phase.value,
                "is_recovery": week.is_recovery,
                "target_km": round(week.target_km, 1),
                "hot_season": week.hot_season,
            }
            for week in draft.weeks
        ]
    }
    plan = await plans.add(
        goal_id=goal.id,
        start_date=draft.weeks[0].start,
        end_date=draft.request.race_date,
        structure=structure,
    )
    workouts = UserScopedRepository(db, PlannedWorkout, user_id)
    for week in draft.weeks:
        for planned in week.days:
            await workouts.add(
                plan_id=plan.id,
                day=planned.day,
                title=t(f"workout.{planned.workout.kind.value}"),
                steps=planned.workout.model_dump(mode="json"),
            )
    return plan
