"""Connects users to a Garmin provider and stores what it returns."""

import json
import logging
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.config import Settings
from coach.core.encryption import Encryptor
from coach.db.models import Activity, DailyHealth, GarminConnection, User
from coach.db.repositories import UserScopedRepository
from coach.integrations.garmin.base import (
    ActivityData,
    DailyHealthData,
    GarminAuthError,
    GarminError,
    GarminProvider,
)
from coach.integrations.garmin.mock import MockGarminProvider
from coach.integrations.garmin.personal import PersonalGarminProvider, StoredToken

logger = logging.getLogger(__name__)

INITIAL_SYNC_DAYS = 56
OVERLAP_DAYS = 2  # Garmin can update recent days after they end
CHUNK_DAYS = 7  # progress is saved after each chunk; must stay above OVERLAP_DAYS
KEY_WARNING_DAYS = 7


class EncryptedTokenCache:
    """Keeps the access token encrypted in `garmin_connections`."""

    def __init__(self, connection: GarminConnection, encryptor: Encryptor) -> None:
        self._connection = connection
        self._encryptor = encryptor

    async def load(self) -> StoredToken | None:
        if not self._connection.encrypted_tokens:
            return None
        data = json.loads(self._encryptor.decrypt(self._connection.encrypted_tokens))
        return StoredToken(data["access_token"], datetime.fromisoformat(data["expires_at"]))

    async def save(self, token: StoredToken | None) -> None:
        if token is None:
            self._connection.encrypted_tokens = None
            return
        payload = {"access_token": token.access_token, "expires_at": token.expires_at.isoformat()}
        self._connection.encrypted_tokens = self._encryptor.encrypt(json.dumps(payload))


def is_personal_owner(settings: Settings, user: User) -> bool:
    """The Personal API may serve one person only: its key's owner."""
    owner = settings.garmin_personal_user_email.strip().lower()
    return bool(owner) and bool(settings.garmin_personal_api_key) and user.email == owner


def resolve_provider(
    settings: Settings,
    user: User,
    connection: GarminConnection,
    client: httpx.AsyncClient,
    encryptor: Encryptor,
) -> GarminProvider | None:
    if connection.provider_type == "personal":
        if not is_personal_owner(settings, user):
            return None
        assert settings.garmin_personal_api_key is not None  # noqa: S101  # checked above
        return PersonalGarminProvider(
            settings.garmin_personal_api_key,
            client,
            EncryptedTokenCache(connection, encryptor),
            settings.garmin_personal_base_url,
        )
    if connection.provider_type == "mock" and settings.app_env != "prod":
        return MockGarminProvider(seed=user.id.int % 1000)
    return None


async def ensure_personal_connection(db: AsyncSession, settings: Settings) -> None:
    """Creates the owner's connection once the owner has an account."""
    owner = settings.garmin_personal_user_email.strip().lower()
    user = (await db.scalars(select(User).where(User.email == owner))).one_or_none()
    if user is None or not is_personal_owner(settings, user):
        return
    connections = UserScopedRepository(db, GarminConnection, user.id)
    connection = await connections.first()
    expires = settings.garmin_personal_key_expires_at
    expires_at = datetime(expires.year, expires.month, expires.day, tzinfo=UTC) if expires else None
    if connection is None:
        await connections.add(provider_type="personal", key_expires_at=expires_at)
    else:
        connection.key_expires_at = expires_at
    await db.commit()


def key_expires_soon(settings: Settings, today: date) -> bool:
    expires = settings.garmin_personal_key_expires_at
    return expires is not None and (expires - today).days <= KEY_WARNING_DAYS


def sync_window(connection: GarminConnection, today: date) -> tuple[date, date]:
    if connection.last_sync_at is None:
        return today - timedelta(days=INITIAL_SYNC_DAYS), today
    return connection.last_sync_at.date() - timedelta(days=OVERLAP_DAYS), today


def _chunks(start: date, end: date) -> Iterator[tuple[date, date]]:
    first = start
    while first <= end:
        last = min(first + timedelta(days=CHUNK_DAYS - 1), end)
        yield first, last
        first = last + timedelta(days=1)


async def _store_activity(
    repo: UserScopedRepository[Activity], provider_name: str, item: ActivityData
) -> Activity:
    values = {
        "started_at": item.started_at,
        "sport": item.sport,
        "duration_seconds": item.duration_seconds,
        "distance_meters": item.distance_meters,
        "avg_hr": item.avg_hr,
        "max_hr": item.max_hr,
        "raw": item.raw,
    }
    existing = await repo.first(
        provider=provider_name, provider_activity_id=item.provider_activity_id
    )
    if existing is None:
        return await repo.add(
            provider=provider_name, provider_activity_id=item.provider_activity_id, **values
        )
    for name, value in values.items():
        setattr(existing, name, value)
    return existing


async def _store_health(repo: UserScopedRepository[DailyHealth], item: DailyHealthData) -> None:
    values = {
        "sleep_seconds": item.sleep_seconds,
        "hrv_ms": item.hrv_ms,
        "resting_hr": item.resting_hr,
        "stress": item.stress,
        "body_battery": item.body_battery,
        "raw": item.raw,
    }
    existing = await repo.first(day=item.day)
    if existing is None:
        await repo.add(day=item.day, **values)
        return
    for name, value in values.items():
        setattr(existing, name, value)


async def _store_fit(
    db: AsyncSession,
    provider: GarminProvider,
    activity: Activity,
    user_id: uuid.UUID,
    storage: Path,
) -> None:
    """The activity must already be committed: a retry then reuses its id and file name."""
    if activity.fit_path or not activity.sport.endswith("running"):
        return
    data = await provider.download_activity_fit(activity.provider_activity_id)
    if data is None:
        return
    folder = storage / str(user_id)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{activity.id}.fit"  # our own UUID, never Garmin's text
    path.write_bytes(data)
    activity.fit_path = str(path)
    try:
        await db.commit()
    except Exception:
        path.unlink(missing_ok=True)  # e.g. the account was deleted during the download
        raise


async def sync_user(
    db: AsyncSession,
    provider: GarminProvider,
    connection: GarminConnection,
    fit_storage: Path,
    today: date,
) -> None:
    """Safe to repeat and to interrupt.

    Rows are matched on their natural keys, so nothing is duplicated. Days are read oldest
    first in chunks, and `last_sync_at` moves forward after each one, so a run that is cut
    off continues from there instead of starting over.
    """
    user_id = connection.user_id
    start, end = sync_window(connection, today)
    activities = UserScopedRepository(db, Activity, user_id)
    health = UserScopedRepository(db, DailyHealth, user_id)
    try:
        for first, last in _chunks(start, end):
            for activity_data in await provider.fetch_activities(first, last):
                activity = await _store_activity(activities, provider.name, activity_data)
                await db.commit()
                await _store_fit(db, provider, activity, user_id, fit_storage)
            for health_data in await provider.fetch_daily_health(first, last):
                await _store_health(health, health_data)
            if last < end:
                connection.last_sync_at = datetime.combine(last, time.min, tzinfo=UTC)
            await db.commit()
    except GarminAuthError:
        logger.warning("Garmin auth failed for user %s", user_id)
        connection.status = "needs_reauth"
        await db.commit()
        raise
    except GarminError:
        logger.warning("Garmin sync failed for user %s", user_id)
        await db.commit()  # token changes and finished rows are worth keeping
        raise
    connection.status = "active"
    connection.last_sync_at = datetime.now(UTC)
    await db.commit()
