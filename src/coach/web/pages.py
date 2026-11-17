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
from coach.db.models import (
    Activity,
    AthleteProfile,
    DailyHealth,
    GarminConnection,
    Goal,
    PlannedWorkout,
)
from coach.db.repositories import UserScopedRepository
from coach.domain.physiology import format_duration, format_pace
from coach.domain.planning import week_start
from coach.domain.workouts import Workout
from coach.integrations.intervals import IntervalsError
from coach.services import delivery, review, run_analysis, training
from coach.services.garmin_sync import key_expires_soon
from coach.web.charts import line_chart, weekly_chart
from coach.web.deps import Auth, get_db, is_admin, require_auth, verify_csrf
from coach.web.templating import render
from coach.web.workout_view import summarize

logger = logging.getLogger(__name__)

router = APIRouter()

CHART_WEEKS = 12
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
    history = await training.recent_activities(db, user_id, today, CHART_WEEKS * 7)
    load_since = today - timedelta(days=training.LOAD_WINDOW_DAYS)
    activities = [a for a in history if a.started_at.date() >= load_since]
    load = training.training_load(activities, profile, today)
    weeks = training.weekly_km(history, today, CHART_WEEKS)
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
        "chart": weekly_chart(weeks),
        # The tiles use the same Sunday-to-Saturday weeks as the chart.
        "this_week_km": weeks[-1][1],
        "last_week_km": weeks[-2][1],
        "upcoming": upcoming,
        "health": latest_health,
        "recent_runs": [
            {
                "id": a.id,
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


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _add_months(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def _done_view(activity: Activity) -> dict[str, Any]:
    return {
        "id": activity.id,
        "sport": activity.sport,
        "km": round((activity.distance_meters or 0) / 1000, 1),
        "duration": format_duration(activity.duration_seconds)
        if activity.duration_seconds
        else None,
    }


@router.get("/calendar", response_class=HTMLResponse)
async def calendar(
    request: Request,
    day: date | None = None,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """A month grid from Sunday to Saturday; the selected day's workouts show below it."""
    user_id = auth.user.id
    profile = await training.get_profile(db, user_id)
    today = _today(profile)
    selected = day or today
    first = _month_start(selected)
    grid_start = week_start(first)
    grid_end = week_start(_add_months(first, 1) - timedelta(days=1)) + timedelta(days=6)
    rows = await UserScopedRepository(db, PlannedWorkout, user_id).where(
        PlannedWorkout.day >= grid_start,
        PlannedWorkout.day <= grid_end,
        order_by=PlannedWorkout.day,
    )
    plan = await training.active_plan(db, user_id)
    cards = [_workout_card(r) for r in rows if plan is not None and r.plan_id == plan.id]
    activities = await training.recent_activities(
        db, user_id, grid_end, (grid_end - grid_start).days + 1
    )
    weeks = []
    cursor = grid_start
    while cursor <= grid_end:
        week = []
        for _ in range(7):
            week.append(
                {
                    "date": cursor,
                    "in_month": cursor.month == first.month,
                    "is_today": cursor == today,
                    "is_selected": cursor == selected,
                    "workouts": [c for c in cards if c["day"] == cursor],
                    "done": [_done_view(a) for a in activities if a.started_at.date() == cursor],
                }
            )
            cursor += timedelta(days=1)
        weeks.append(week)
    chosen = next(cell for week in weeks for cell in week if cell["date"] == selected)
    await db.commit()
    context = {
        "weeks": weeks,
        "month": first,
        "selected": chosen,
        "previous_month": _add_months(first, -1),
        "next_month": _add_months(first, 1),
        "today": today,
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
    return RedirectResponse(f"/calendar?day={row.day.isoformat()}&sent={flash}", 303)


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


@router.get("/activities/{activity_id}", response_class=HTMLResponse)
async def activity_page(
    request: Request,
    activity_id: uuid.UUID,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    activity = await UserScopedRepository(db, Activity, auth.user.id).get(activity_id)
    if activity is None:
        raise HTTPException(404)
    profile = await training.get_profile(db, auth.user.id)
    await db.commit()
    analysis = run_analysis.analyze(activity, profile)
    km = (activity.distance_meters or 0) / 1000
    seconds = activity.duration_seconds
    paces = [s.pace for s in analysis.splits if s.meters >= run_analysis.SPLIT_METERS]
    fastest = min(paces) if paces else None
    slowest = max(paces) if paces else None
    splits = [
        {
            "number": s.number,
            "km": round(s.meters / 1000, 2),
            "pace": format_pace(s.pace),
            "hr": s.avg_hr,
            "gain": round(s.elevation_gain),
            # Bar length shows speed: the fastest full km fills the track.
            "bar": round(100 * fastest / s.pace) if fastest else 0,
            "is_fastest": s.pace == fastest and fastest != slowest,
        }
        for s in analysis.splits
    ]
    context = {
        "activity": activity,
        "km": round(km, 2),
        "duration": format_duration(seconds) if seconds else None,
        "pace": format_pace(seconds / km) if seconds and km else None,
        "analysis": analysis,
        "splits": splits,
        "hr_chart": line_chart(analysis.hr_series),
        "zones": [
            {
                "number": z.zone.number,
                "range": f"{z.zone.low_bpm}-{z.zone.high_bpm}",
                "minutes": round(z.seconds / 60),
                "share": round(z.share * 100),
            }
            for z in analysis.zones
        ],
    }
    return render(request, "activity.html", auth, context)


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
    client = delivery.intervals_client(settings, auth.user, request.app.state.http)
    threshold_missing = False
    if client is not None:
        try:
            threshold_missing = not await client.run_threshold_pace_set()
        except IntervalsError:
            logger.warning("could not read intervals.icu sport settings")
    context = {
        "garmin": connection,
        "key_expiring": key_expires_soon(settings, _today(profile)),
        "intervals_ready": client is not None,
        "threshold_missing": threshold_missing,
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
    limiter = request.app.state.limits.sync_user
    if limiter.blocked(str(auth.user.id)):
        return RedirectResponse("/connections?sync=wait", 303)
    limiter.hit(str(auth.user.id))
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
        "is_admin": is_admin(request, auth),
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
