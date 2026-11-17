"""Weekly plan review: plan against reality, computed in code, no LLM cost."""

import uuid
from datetime import date, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from coach.db.models import DailyHealth, PlannedWorkout, WeeklyReview
from coach.db.repositories import UserScopedRepository
from coach.domain.planning import week_start
from coach.domain.workouts import Workout, WorkoutKind
from coach.services import training

DEFAULT_PACE_SEC_PER_KM = 360.0
LOW_ADHERENCE = 0.7
SHORT_SLEEP_HOURS = 7.0


def planned_km(row: PlannedWorkout) -> float:
    workout = Workout.model_validate(row.steps)
    if workout.kind is WorkoutKind.RACE:
        return 0.0
    return workout.total_meters(DEFAULT_PACE_SEC_PER_KM) / 1000


async def build_review(db: AsyncSession, user_id: uuid.UUID, start: date) -> dict[str, Any]:
    end = start + timedelta(days=6)
    planned_rows = await UserScopedRepository(db, PlannedWorkout, user_id).where(
        PlannedWorkout.day >= start, PlannedWorkout.day <= end
    )
    plan = await training.active_plan(db, user_id)
    planned = [r for r in planned_rows if plan is None or r.plan_id == plan.id]
    activities = await training.recent_activities(db, user_id, end, 34)
    week_runs = [
        a for a in activities if training.is_run(a) and start <= a.started_at.date() <= end
    ]
    profile = await training.get_profile(db, user_id)
    load = training.training_load(activities, profile, end)
    health = await UserScopedRepository(db, DailyHealth, user_id).where(
        DailyHealth.day >= start, DailyHealth.day <= end
    )
    sleep = [h.sleep_seconds / 3600 for h in health if h.sleep_seconds]

    planned_total = round(sum(planned_km(r) for r in planned), 1)
    done_total = round(sum((a.distance_meters or 0) for a in week_runs) / 1000, 1)
    adherence = round(done_total / planned_total, 2) if planned_total else None
    avg_sleep = round(sum(sleep) / len(sleep), 1) if sleep else None
    flags = []
    if load.acwr_high:
        flags.append("acwr_high")
    if load.weekly_increase_high:
        flags.append("volume_spike")
    if adherence is not None and adherence < LOW_ADHERENCE:
        flags.append("low_adherence")
    if avg_sleep is not None and avg_sleep < SHORT_SLEEP_HOURS:
        flags.append("short_sleep")
    return {
        "planned_km": planned_total,
        "done_km": done_total,
        "planned_sessions": len(planned),
        "done_runs": len(week_runs),
        "adherence": adherence,
        "acwr": load.acwr,
        "avg_sleep_hours": avg_sleep,
        "flags": flags,
    }


async def review_last_week(db: AsyncSession, user_id: uuid.UUID, today: date) -> WeeklyReview:
    """Reviews the most recent finished Sunday-to-Saturday week. Safe to repeat."""
    start = week_start(today) - timedelta(days=7)
    metrics = await build_review(db, user_id, start)
    repo = UserScopedRepository(db, WeeklyReview, user_id)
    review = await repo.first(week_start=start)
    if review is None:
        return await repo.add(week_start=start, metrics=metrics)
    review.metrics = metrics
    return review


async def latest_review(db: AsyncSession, user_id: uuid.UUID) -> WeeklyReview | None:
    rows = await UserScopedRepository(db, WeeklyReview, user_id).where(
        order_by=WeeklyReview.week_start.desc()
    )
    return rows[0] if rows else None
