"""Signed-in pages: dashboard, calendar, goals, connections and settings."""

import logging
import uuid
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.config import Settings
from coach.db.models import AthleteProfile, DailyHealth, GarminConnection, Goal, PlannedWorkout
from coach.db.repositories import UserScopedRepository
from coach.domain.physiology import format_duration, format_pace
from coach.domain.planning import week_start
from coach.domain.workouts import Workout
from coach.services import delivery, review, training
from coach.services.garmin_sync import key_expires_soon
from coach.web.deps import Auth, get_db, require_auth, verify_csrf
from coach.web.templating import render
from coach.web.workout_view import summarize

logger = logging.getLogger(__name__)

router = APIRouter()

RACE_TYPES = ("5k", "10k", "half", "marathon", "other")
PRIORITIES = ("A", "B", "C")
WEEKDAYS = range(7)


def _today(profile: AthleteProfile) -> date:
    return datetime.now(ZoneInfo(profile.timezone)).date()


def _workout_card(row: PlannedWorkout) -> dict[str, Any]:
    workout = Workout.model_validate(row.steps)
    return {
        "id": row.id,
        "day": row.day,
        "title": row.title,
        "kind": workout.kind.value,
        "km": round(review.planned_km(row), 1),
        "lines": summarize(workout),
        "status": row.delivery_status,
        "method": row.delivery_method,
    }


async def _owned_workout(db: AsyncSession, auth: Auth, workout_id: uuid.UUID) -> PlannedWorkout:
    row = await UserScopedRepository(db, PlannedWorkout, auth.user.id).get(workout_id)
    if row is None:
        raise HTTPException(404)
    return row


@router.get("/dashboard", response_class=HTMLResponse)
async def dashboard(
    request: Request, auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> Response:
    user_id = auth.user.id
    profile = await training.get_profile(db, user_id)
    today = _today(profile)
    activities = await training.recent_activities(db, user_id, today, training.LOAD_WINDOW_DAYS)
    load = training.training_load(activities, profile, today)
    plan = await training.active_plan(db, user_id)
    upcoming: list[dict[str, Any]] = []
    if plan is not None:
        rows = await training.plan_workouts(db, user_id, plan)
        upcoming = [_workout_card(r) for r in rows if r.day >= today][:3]
    health = await UserScopedRepository(db, DailyHealth, user_id).where(
        DailyHealth.day >= today - timedelta(days=6), order_by=DailyHealth.day.desc()
    )
    latest_health = health[0] if health else None
    runs = [a for a in activities if training.is_run(a)][:5]
    connection = await UserScopedRepository(db, GarminConnection, user_id).first()
    await db.commit()  # get_profile may have created the profile
    settings: Settings = request.app.state.settings
    context = {
        "load": load,
        "upcoming": upcoming,
        "health": latest_health,
        "recent_runs": [
            {
                "date": a.started_at.date(),
                "km": round((a.distance_meters or 0) / 1000, 1),
                "pace": format_pace(a.duration_seconds / (a.distance_meters / 1000))
                if a.duration_seconds and a.distance_meters
                else None,
                "hr": a.avg_hr,
            }
            for a in runs
        ],
        "review": await review.latest_review(db, user_id),
        "needs_reconnect": connection is not None and connection.status == "needs_reauth",
        "key_expiring": connection is not None
        and connection.provider_type == "personal"
        and key_expires_soon(settings, today),
    }
    return render(request, "dashboard.html", auth, context)


@router.get("/calendar", response_class=HTMLResponse)
async def calendar(
    request: Request,
    week: date | None = None,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    user_id = auth.user.id
    profile = await training.get_profile(db, user_id)
    today = _today(profile)
    start = week_start(week or today)
    end = start + timedelta(days=6)
    rows = await UserScopedRepository(db, PlannedWorkout, user_id).where(
        PlannedWorkout.day >= start, PlannedWorkout.day <= end, order_by=PlannedWorkout.day
    )
    plan = await training.active_plan(db, user_id)
    planned = [r for r in rows if plan is not None and r.plan_id == plan.id]
    activities = await training.recent_activities(db, user_id, end, (end - start).days + 1)
    days = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        days.append(
            {
                "date": day,
                "weekday": offset,
                "is_today": day == today,
                "workouts": [_workout_card(r) for r in planned if r.day == day],
                "done": [
                    {
                        "sport": a.sport,
                        "km": round((a.distance_meters or 0) / 1000, 1),
                        "duration": format_duration(a.duration_seconds)
                        if a.duration_seconds
                        else None,
                    }
                    for a in activities
                    if a.started_at.date() == day
                ],
            }
        )
    await db.commit()
    context = {
        "days": days,
        "week_start": start,
        "previous_week": start - timedelta(days=7),
        "next_week": start + timedelta(days=7),
        "can_send": delivery.intervals_client(
            request.app.state.settings, auth.user, request.app.state.http
        )
        is not None,
        "flash": request.query_params.get("sent"),
    }
    return render(request, "calendar.html", auth, context)


@router.post("/workouts/{workout_id}/send", dependencies=[Depends(verify_csrf)])
async def send_workout(
    request: Request,
    workout_id: uuid.UUID,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Pressing the button is the athlete's explicit confirmation."""
    row = await _owned_workout(db, auth, workout_id)
    result = await delivery.deliver(
        request.app.state.settings, request.app.state.http, auth.user, row
    )
    await db.commit()
    flash = result.note or result.status
    return RedirectResponse(f"/calendar?week={row.day.isoformat()}&sent={flash}", 303)


@router.get("/workouts/{workout_id}.fit")
async def download_workout(
    workout_id: uuid.UUID,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    row = await _owned_workout(db, auth, workout_id)
    filename, data = delivery.fit_file(row)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return Response(data, media_type="application/vnd.ant.fit", headers=headers)


@router.get("/watch-help", response_class=HTMLResponse)
async def watch_help(request: Request, auth: Auth = Depends(require_auth)) -> Response:
    return render(request, "watch_help.html", auth)


@router.get("/goals", response_class=HTMLResponse)
async def goals_page(
    request: Request, auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> Response:
    goals = await UserScopedRepository(db, Goal, auth.user.id).where(order_by=Goal.race_date)
    context = {
        "goals": [
            {
                "id": g.id,
                "race_type": g.race_type,
                "description": g.description,
                "race_date": g.race_date,
                "target": format_duration(g.target_time_seconds) if g.target_time_seconds else None,
                "priority": g.priority,
                "status": g.status,
            }
            for g in goals
        ],
        "race_types": RACE_TYPES,
        "priorities": PRIORITIES,
    }
    return render(request, "goals.html", auth, context)


def _parse_time(text: str) -> int | None:
    """`h:mm:ss` or `mm:ss` into seconds."""
    parts = text.strip().split(":")
    if not text.strip():
        return None
    if not all(p.isdigit() for p in parts) or len(parts) not in (2, 3):
        raise ValueError(text)
    seconds = 0
    for part in parts:
        seconds = seconds * 60 + int(part)
    return seconds


@router.post("/goals", dependencies=[Depends(verify_csrf)])
async def add_goal(
    request: Request,
    race_type: str = Form(""),
    race_date: str = Form(""),
    target_time: str = Form(""),
    priority: str = Form("A"),
    description: str = Form(""),
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    try:
        if race_type not in RACE_TYPES or priority not in PRIORITIES:
            raise ValueError(race_type)
        target = _parse_time(target_time)
        day = date.fromisoformat(race_date) if race_date else None
    except ValueError:
        return RedirectResponse("/goals?error=1", 303)
    await UserScopedRepository(db, Goal, auth.user.id).add(
        race_type=race_type,
        race_date=day,
        target_time_seconds=target,
        priority=priority,
        description=description.strip()[:500],
    )
    await db.commit()
    return RedirectResponse("/goals", 303)


@router.post("/goals/{goal_id}/archive", dependencies=[Depends(verify_csrf)])
async def archive_goal(
    goal_id: uuid.UUID, auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    goal = await UserScopedRepository(db, Goal, auth.user.id).get(goal_id)
    if goal is None:
        raise HTTPException(404)
    goal.status = "archived"
    await db.commit()
    return RedirectResponse("/goals", 303)


@router.get("/connections", response_class=HTMLResponse)
async def connections(
    request: Request, auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> Response:
    settings: Settings = request.app.state.settings
    connection = await UserScopedRepository(db, GarminConnection, auth.user.id).first()
    profile = await training.get_profile(db, auth.user.id)
    await db.commit()
    context = {
        "garmin": connection,
        "key_expiring": key_expires_soon(settings, _today(profile)),
        "intervals_ready": delivery.intervals_client(settings, auth.user, request.app.state.http)
        is not None,
        "flash": request.query_params.get("sync"),
    }
    return render(request, "connections.html", auth, context)


@router.post("/connections/sync", dependencies=[Depends(verify_csrf)])
async def sync_now(
    request: Request, auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    connection = await UserScopedRepository(db, GarminConnection, auth.user.id).first()
    if connection is None:
        return RedirectResponse("/connections?sync=none", 303)
    try:
        await request.app.state.enqueue("sync_garmin_user", connection.id)
    except Exception:  # Redis down: tell the athlete instead of failing the page
        logger.warning("could not queue a Garmin sync")
        return RedirectResponse("/connections?sync=failed", 303)
    return RedirectResponse("/connections?sync=queued", 303)


@router.get("/settings", response_class=HTMLResponse)
async def settings_page(
    request: Request, auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> Response:
    profile = await training.get_profile(db, auth.user.id)
    await db.commit()
    context = {
        "profile": profile,
        "days": profile.weekly_availability.get("days", []),
        "long_run_day": profile.weekly_availability.get("long_run_day"),
        "weekdays": WEEKDAYS,
        "saved": request.query_params.get("saved"),
    }
    return render(request, "settings.html", auth, context)


def _int_or_none(text: str, low: int, high: int) -> int | None:
    if not text.strip():
        return None
    value = int(text)
    if not low <= value <= high:
        raise ValueError(text)
    return value


@router.post("/settings", dependencies=[Depends(verify_csrf)])
async def save_settings(
    request: Request,
    display_name: str = Form(""),
    grammatical_gender: str = Form(""),
    max_hr: str = Form(""),
    resting_hr: str = Form(""),
    lthr: str = Form(""),
    long_run_day: str = Form(""),
    timezone: str = Form("Asia/Jerusalem"),
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    form = await request.form()
    try:
        days = sorted({int(d) for d in form.getlist("days") if isinstance(d, str)})
        if not set(days) <= set(WEEKDAYS) or grammatical_gender not in ("", "male", "female"):
            raise ValueError(days)
        values = {
            "max_hr": _int_or_none(max_hr, 81, 249),
            "resting_hr": _int_or_none(resting_hr, 21, 119),
            "lthr": _int_or_none(lthr, 61, 239),
        }
        long_day = _int_or_none(long_run_day, 0, 6)
        ZoneInfo(timezone)
    except (ValueError, ZoneInfoNotFoundError):
        return RedirectResponse("/settings?saved=error", 303)
    profile = await training.get_profile(db, auth.user.id)
    for name, value in values.items():
        setattr(profile, name, value)
    profile.grammatical_gender = grammatical_gender or None
    profile.timezone = timezone
    profile.weekly_availability = {**profile.weekly_availability, "days": days}
    if long_day is not None:
        profile.weekly_availability = {**profile.weekly_availability, "long_run_day": long_day}
    if display_name.strip():
        auth.user.display_name = display_name.strip()[:100]
        db.add(auth.user)
    await db.commit()
    return RedirectResponse("/settings?saved=ok", 303)
