"""A user's own data: export everything, or delete everything.

Both walk every user-owned table, so a new table is covered without changing this file.
A test fails if a table is added that this module doesn't know how to treat.
"""

import io
import json
import logging
import shutil
import uuid
import zipfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import Table, delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.core.config import Settings
from coach.db.models import Activity, Base, PlannedWorkout, User
from coach.services import delivery
from coach.web.i18n import t

logger = logging.getLogger(__name__)

# Never exported: secrets, or values only meaningful on our server.
SKIPPED_TABLES = frozenset({"sessions"})
SKIPPED_COLUMNS = {
    "user_identities": frozenset({"password_hash"}),
    "garmin_connections": frozenset({"encrypted_tokens"}),
    "activities": frozenset({"fit_path"}),  # the file itself goes in the zip instead
}
USER_FIELDS = ("id", "email", "display_name", "created_at", "ai_data_consent_at")


def user_tables() -> list[Table]:
    """Every table with a user_id, children before parents."""
    return [table for table in reversed(Base.metadata.sorted_tables) if "user_id" in table.c]


def _json(value: Any) -> Any:
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return float(value)
    return value


def _stored_file(settings: Settings, path: str | None) -> Path | None:
    """Only files inside our FIT storage, so a bad path can never reach other files."""
    if not path:
        return None
    root = settings.fit_storage_dir.resolve()
    candidate = Path(path).resolve()
    if candidate.is_relative_to(root) and candidate.is_file():
        return candidate
    return None


async def export_zip(db: AsyncSession, settings: Settings, user: User) -> bytes:
    data: dict[str, Any] = {"user": {f: _json(getattr(user, f)) for f in USER_FIELDS}}
    for table in sorted(user_tables(), key=lambda table: table.name):
        if table.name in SKIPPED_TABLES:
            continue
        skipped = SKIPPED_COLUMNS.get(table.name, frozenset())
        rows = (await db.execute(select(table).where(table.c.user_id == user.id))).mappings()
        data[table.name] = [
            {key: _json(value) for key, value in row.items() if key not in skipped} for row in rows
        ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("README.txt", t("export.readme"))
        archive.writestr("data.json", json.dumps(data, ensure_ascii=False, indent=2))
        activities = await db.scalars(select(Activity).where(Activity.user_id == user.id))
        for activity in activities:
            stored = _stored_file(settings, activity.fit_path)
            if stored is not None:
                archive.write(stored, f"fit/{activity.id}.fit")
    return buffer.getvalue()


async def delete_account(
    db: AsyncSession, settings: Settings, http: httpx.AsyncClient | None, user: User, today: date
) -> None:
    """Removes the user and all their rows and files. Coming workouts leave the watch too."""
    if http is not None:
        sent = await db.scalars(
            select(PlannedWorkout).where(
                PlannedWorkout.user_id == user.id,
                PlannedWorkout.remote_event_id.is_not(None),
                PlannedWorkout.day >= today,
            )
        )
        for row in sent:
            await delivery.withdraw(settings, http, user, row)  # best effort; logs failures
    activities = await db.scalars(select(Activity).where(Activity.user_id == user.id))
    files = [_stored_file(settings, a.fit_path) for a in activities]
    folder = settings.fit_storage_dir / str(user.id)
    # Explicit, child tables first, so SQLite and Postgres behave the same.
    for table in user_tables():
        await db.execute(delete(table).where(table.c.user_id == user.id))
    await db.execute(delete(User).where(User.id == user.id))
    await db.commit()
    removed = 0
    for path in files:
        if path is not None:
            path.unlink(missing_ok=True)
            removed += 1
    # The whole folder, so a file left by an interrupted sync goes too.
    if folder.is_dir():
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():
            logger.error("could not remove the stored files of a deleted account")
    logger.info("account deleted with %d stored files", removed)
