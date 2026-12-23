import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.config import Settings
from coach.core.encryption import Encryptor
from coach.db.models import Activity, DailyHealth, GarminConnection, User
from coach.db.repositories import AccountRepository, UserScopedRepository
from coach.integrations.garmin.base import (
    ActivityData,
    GarminAuthError,
    GarminUnavailableError,
)
from coach.integrations.garmin.mock import MockGarminProvider
from coach.integrations.garmin.personal import PersonalGarminProvider, StoredToken
from coach.services import garmin_sync as sync

TODAY = date(2026, 11, 1)
OWNER = "owner@example.com"


def encryptor() -> Encryptor:
    return Encryptor(SecretStr(Fernet.generate_key().decode()))


async def make_user(db: AsyncSession, email: str) -> User:
    return await AccountRepository(db).create_user(email, "x", "hash", datetime.now(UTC))


async def connect(db: AsyncSession, user: User, kind: str = "mock") -> GarminConnection:
    connection = await UserScopedRepository(db, GarminConnection, user.id).add(provider_type=kind)
    await db.commit()
    return connection


def owner_settings(settings: Settings, **overrides) -> Settings:
    values = {
        "garmin_personal_api_key": SecretStr("key"),
        "garmin_personal_user_email": OWNER,
        **overrides,
    }
    return settings.model_copy(update=values)


async def count(db: AsyncSession, model, user: User) -> int:
    stmt = select(func.count()).select_from(model).where(model.user_id == user.id)
    return await db.scalar(stmt)


async def test_first_sync_stores_eight_weeks(db: AsyncSession, tmp_path: Path):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    await sync.sync_user(db, MockGarminProvider(), connection, tmp_path, TODAY)
    assert await count(db, DailyHealth, user) == sync.INITIAL_SYNC_DAYS + 1
    assert await count(db, Activity, user) > 20
    assert connection.last_sync_at is not None


async def test_repeating_sync_creates_no_duplicates(db: AsyncSession, tmp_path: Path):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    provider = MockGarminProvider()
    await sync.sync_user(db, provider, connection, tmp_path, TODAY)
    activities = await count(db, Activity, user)
    connection.last_sync_at = None
    await sync.sync_user(db, provider, connection, tmp_path, TODAY)
    assert await count(db, Activity, user) == activities
    assert await count(db, DailyHealth, user) == sync.INITIAL_SYNC_DAYS + 1


async def test_sync_keeps_users_apart(db: AsyncSession, tmp_path: Path):
    a = await make_user(db, "a@example.com")
    b = await make_user(db, "b@example.com")
    provider = MockGarminProvider()
    await sync.sync_user(db, provider, await connect(db, a), tmp_path, TODAY)
    assert await count(db, Activity, b) == 0
    await sync.sync_user(db, provider, await connect(db, b), tmp_path, TODAY)
    assert await count(db, Activity, b) == await count(db, Activity, a)


async def test_later_sync_only_asks_for_recent_days(db: AsyncSession):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    connection.last_sync_at = datetime(2026, 10, 30, 6, tzinfo=UTC)
    assert sync.sync_window(connection, TODAY) == (date(2026, 10, 28), TODAY)


class FitProvider(MockGarminProvider):
    def __init__(self, sport: str = "running") -> None:
        super().__init__()
        self.sport = sport
        self.downloads = 0

    async def fetch_activities(self, start, end):
        return [
            ActivityData("99", datetime(2026, 10, 30, tzinfo=UTC), self.sport, 1800, 5000.0),
        ]

    async def fetch_daily_health(self, start, end):
        return []

    async def download_activity_fit(self, activity_id):
        self.downloads += 1
        return b"FIT"


async def test_running_fit_is_stored_once_in_the_users_folder(db: AsyncSession, tmp_path: Path):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    provider = FitProvider()
    await sync.sync_user(db, provider, connection, tmp_path, TODAY)
    await sync.sync_user(db, provider, connection, tmp_path, TODAY)
    activity = (await db.scalars(select(Activity))).one()
    assert provider.downloads == 1
    assert Path(activity.fit_path).parent == tmp_path / str(user.id)
    assert Path(activity.fit_path).read_bytes() == b"FIT"


async def test_non_running_activity_has_no_fit_download(db: AsyncSession, tmp_path: Path):
    user = await make_user(db, "a@example.com")
    provider = FitProvider("cycling")
    await sync.sync_user(db, provider, await connect(db, user), tmp_path, TODAY)
    assert provider.downloads == 0


class FailingProvider(MockGarminProvider):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error

    async def fetch_activities(self, start, end):
        raise self.error


async def test_rejected_key_marks_connection_for_reconnect(db: AsyncSession, tmp_path: Path):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    with pytest.raises(GarminAuthError):
        await sync.sync_user(
            db, FailingProvider(GarminAuthError("no")), connection, tmp_path, TODAY
        )
    assert connection.status == "needs_reauth"
    assert connection.last_sync_at is None


async def test_outage_leaves_connection_retryable(db: AsyncSession, tmp_path: Path):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    failing = FailingProvider(GarminUnavailableError("down"))
    with pytest.raises(GarminUnavailableError):
        await sync.sync_user(db, failing, connection, tmp_path, TODAY)
    assert connection.status == "active"
    assert connection.last_sync_at is None


class InterruptedProvider(FitProvider):
    """Stops like a job timeout does, either on a FIT download or on the third chunk."""

    def __init__(self, on_download: bool = False) -> None:
        super().__init__()
        self.on_download = on_download
        self.interrupt = True
        self.ranges: list[tuple[date, date]] = []

    async def fetch_activities(self, start, end):
        self.ranges.append((start, end))
        if self.on_download:
            return await super().fetch_activities(start, end)
        return []

    async def fetch_daily_health(self, start, end):
        if self.interrupt and len(self.ranges) == 3:
            raise asyncio.CancelledError
        return await MockGarminProvider.fetch_daily_health(self, start, end)

    async def download_activity_fit(self, activity_id):
        if self.interrupt:
            raise asyncio.CancelledError
        return await super().download_activity_fit(activity_id)


async def test_interrupted_first_sync_continues_where_it_stopped(db: AsyncSession, tmp_path: Path):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    provider = InterruptedProvider()
    with pytest.raises(asyncio.CancelledError):
        await sync.sync_user(db, provider, connection, tmp_path, TODAY)
    await db.rollback()  # what closing the worker's session does
    await db.refresh(connection)
    assert await count(db, DailyHealth, user) == 2 * sync.CHUNK_DAYS
    done_until = provider.ranges[1][1]
    assert connection.last_sync_at.date() == done_until

    provider.interrupt = False
    provider.ranges.clear()
    await sync.sync_user(db, provider, connection, tmp_path, TODAY)
    assert provider.ranges[0][0] == done_until - timedelta(days=sync.OVERLAP_DAYS)
    assert provider.ranges[-1][1] == TODAY
    assert await count(db, DailyHealth, user) == sync.INITIAL_SYNC_DAYS + 1


async def test_interrupted_download_keeps_the_run_and_leaves_one_file(
    db: AsyncSession, tmp_path: Path
):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    provider = InterruptedProvider(on_download=True)
    with pytest.raises(asyncio.CancelledError):
        await sync.sync_user(db, provider, connection, tmp_path, TODAY)
    await db.rollback()
    await db.refresh(connection)
    kept = (await db.scalars(select(Activity))).one().id
    provider.interrupt = False
    await sync.sync_user(db, provider, connection, tmp_path, TODAY)
    files = list((tmp_path / str(user.id)).iterdir())
    assert [f.name for f in files] == [f"{kept}.fit"]


async def test_file_is_removed_when_its_row_cannot_be_saved(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    real_commit = db.commit

    async def commit():
        if any(tmp_path.rglob("*.fit")):
            raise RuntimeError("row is gone")
        await real_commit()

    monkeypatch.setattr(db, "commit", commit)
    with pytest.raises(RuntimeError):
        await sync.sync_user(db, FitProvider(), connection, tmp_path, TODAY)
    assert not list(tmp_path.rglob("*.fit"))


async def test_token_is_encrypted_at_rest(db: AsyncSession):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user, "personal")
    cache = sync.EncryptedTokenCache(connection, encryptor())
    token = StoredToken("secret.jwt.value", datetime(2027, 1, 1, tzinfo=UTC))
    await cache.save(token)
    assert "secret" not in connection.encrypted_tokens
    assert await cache.load() == token
    await cache.save(None)
    assert await cache.load() is None


async def test_personal_key_is_only_for_its_owner(db: AsyncSession, settings: Settings):
    owner = await make_user(db, OWNER)
    other = await make_user(db, "other@example.com")
    configured = owner_settings(settings)
    async with httpx.AsyncClient() as client:
        owner_connection = await connect(db, owner, "personal")
        other_connection = await connect(db, other, "personal")
        provider = sync.resolve_provider(configured, owner, owner_connection, client, encryptor())
        assert isinstance(provider, PersonalGarminProvider)
        assert (
            sync.resolve_provider(configured, other, other_connection, client, encryptor()) is None
        )


async def test_personal_provider_needs_a_key(db: AsyncSession, settings: Settings):
    owner = await make_user(db, OWNER)
    configured = owner_settings(settings, garmin_personal_api_key=None)
    async with httpx.AsyncClient() as client:
        connection = await connect(db, owner, "personal")
        assert sync.resolve_provider(configured, owner, connection, client, encryptor()) is None


async def test_mock_provider_is_blocked_in_production(db: AsyncSession, settings: Settings):
    user = await make_user(db, "a@example.com")
    connection = await connect(db, user)
    async with httpx.AsyncClient() as client:
        dev = sync.resolve_provider(settings, user, connection, client, encryptor())
        assert isinstance(dev, MockGarminProvider)
        prod = settings.model_copy(update={"app_env": "prod"})
        assert sync.resolve_provider(prod, user, connection, client, encryptor()) is None


async def test_owner_connection_is_created_once(db: AsyncSession, settings: Settings):
    owner = await make_user(db, OWNER)
    await db.commit()
    configured = owner_settings(settings, garmin_personal_key_expires_at=date(2027, 3, 1))
    await sync.ensure_personal_connection(db, configured)
    await sync.ensure_personal_connection(db, configured)
    connection = (await db.scalars(select(GarminConnection))).one()
    assert connection.user_id == owner.id
    assert connection.provider_type == "personal"
    assert connection.key_expires_at is not None


async def test_no_connection_before_owner_signs_up(db: AsyncSession, settings: Settings):
    await sync.ensure_personal_connection(db, owner_settings(settings))
    assert (await db.scalars(select(GarminConnection))).first() is None


def test_key_expiry_warning(settings: Settings):
    soon = owner_settings(settings, garmin_personal_key_expires_at=TODAY + timedelta(days=7))
    later = owner_settings(settings, garmin_personal_key_expires_at=TODAY + timedelta(days=8))
    assert sync.key_expires_soon(soon, TODAY)
    assert not sync.key_expires_soon(later, TODAY)
    assert not sync.key_expires_soon(settings, TODAY)
