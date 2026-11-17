"""ARQ worker entry point: `arq coach.workers.main.WorkerSettings`."""

import logging
import uuid
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from arq import cron
from sqlalchemy import select

from coach.core.config import get_settings
from coach.core.encryption import Encryptor
from coach.core.logging import configure_logging
from coach.db.models import Activity, GarminConnection, TrainingPlan, User
from coach.db.session import create_engine, create_sessionmaker
from coach.integrations.garmin.base import GarminError
from coach.services import review, training
from coach.services.garmin_sync import ensure_personal_connection, resolve_provider, sync_user
from coach.workers.queue import redis_settings

logger = logging.getLogger(__name__)

HTTP_TIMEOUT_SECONDS = 30


async def startup(ctx: dict[str, Any]) -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json_lines=settings.app_env == "prod")
    ctx["settings"] = settings
    ctx["engine"] = create_engine(settings)
    ctx["sessionmaker"] = create_sessionmaker(ctx["engine"])
    ctx["encryptor"] = Encryptor(settings.encryption_keys)
    ctx["http"] = httpx.AsyncClient(timeout=HTTP_TIMEOUT_SECONDS)


async def shutdown(ctx: dict[str, Any]) -> None:
    await ctx["http"].aclose()
    await ctx["engine"].dispose()


async def sync_garmin_user(ctx: dict[str, Any], connection_id: uuid.UUID) -> None:
    settings = ctx["settings"]
    async with ctx["sessionmaker"]() as db:
        connection = await db.get(GarminConnection, connection_id)
        if connection is None:
            return
        user = await db.get(User, connection.user_id)
        provider = resolve_provider(settings, user, connection, ctx["http"], ctx["encryptor"])
        if provider is None:
            return
        try:
            today = datetime.now(UTC).date()
            await sync_user(db, provider, connection, settings.fit_storage_dir, today)
        except GarminError:
            logger.warning("sync did not finish for connection %s", connection_id)


async def sync_all_garmin(ctx: dict[str, Any]) -> None:
    async with ctx["sessionmaker"]() as db:
        await ensure_personal_connection(db, ctx["settings"])
        stmt = select(GarminConnection.id).where(GarminConnection.status == "active")
        connection_ids = (await db.scalars(stmt)).all()
    for connection_id in connection_ids:
        await sync_garmin_user(ctx, connection_id)


async def weekly_reviews(ctx: dict[str, Any]) -> None:
    """Reviews last week for every athlete with something to review."""
    async with ctx["sessionmaker"]() as db:
        stmt = select(Activity.user_id).union(select(TrainingPlan.user_id))
        user_ids = (await db.scalars(stmt)).all()
        for user_id in user_ids:
            profile = await training.get_profile(db, user_id)
            today = datetime.now(ZoneInfo(profile.timezone)).date()
            await review.review_last_week(db, user_id, today)
        await db.commit()


class WorkerSettings:
    functions = (sync_garmin_user,)
    # Also at startup: on a home PC the worker is often off, so it must catch up when it starts.
    cron_jobs = (
        # Hourly: a run should show up soon after the watch syncs; each pass reads only recent days.
        cron(sync_all_garmin, minute=15, run_at_startup=True),
        # Sunday 05:30 UTC, after the 00:15 sync: the Israeli week starts on Sunday.
        cron(weekly_reviews, weekday="sun", hour=5, minute=30),
    )
    on_startup = startup
    on_shutdown = shutdown
    redis_settings = redis_settings(get_settings())
