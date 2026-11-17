"""Usage overview for the app owner.

This is the one deliberate cross-user read in the app, so it returns usage counts only:
no health metrics, activity details or chat text.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Executable, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.db.models import (
    Activity,
    AuditLog,
    AuthSession,
    ChatMessage,
    GarminConnection,
    LlmUsage,
    TrainingPlan,
    User,
)
from coach.db.repositories import UserScopedRepository

RECENT_DAYS = 7
COST_DAYS = 30


@dataclass(frozen=True)
class UserUsage:
    display_name: str
    email: str
    joined: datetime
    last_seen: datetime | None
    garmin_status: str | None
    last_sync: datetime | None
    activities: int
    messages: int
    messages_recent: int
    cost_total: float
    cost_recent: float
    has_plan: bool
    is_active_recently: bool


@dataclass(frozen=True)
class Overview:
    users: list[UserUsage]
    total_users: int
    active_recently: int
    messages_recent: int
    cost_recent: float
    cost_total: float


async def _per_user(db: AsyncSession, stmt: Executable) -> dict[uuid.UUID, Any]:
    return {row[0]: row[1] for row in (await db.execute(stmt)).all()}


async def overview(db: AsyncSession, now: datetime | None = None) -> Overview:
    now = now or datetime.now(UTC)
    recent = now - timedelta(days=RECENT_DAYS)
    cost_since = now - timedelta(days=COST_DAYS)

    last_seen = await _per_user(
        db,
        select(AuthSession.user_id, func.max(AuthSession.created_at)).group_by(AuthSession.user_id),
    )
    activities = await _per_user(
        db, select(Activity.user_id, func.count()).group_by(Activity.user_id)
    )
    user_messages = ChatMessage.role == "user"
    messages = await _per_user(
        db,
        select(ChatMessage.user_id, func.count())
        .where(user_messages)
        .group_by(ChatMessage.user_id),
    )
    messages_recent = await _per_user(
        db,
        select(ChatMessage.user_id, func.count())
        .where(user_messages, ChatMessage.created_at >= recent)
        .group_by(ChatMessage.user_id),
    )
    cost_total = await _per_user(
        db, select(LlmUsage.user_id, func.sum(LlmUsage.cost_usd)).group_by(LlmUsage.user_id)
    )
    cost_recent = await _per_user(
        db,
        select(LlmUsage.user_id, func.sum(LlmUsage.cost_usd))
        .where(LlmUsage.created_at >= cost_since)
        .group_by(LlmUsage.user_id),
    )
    plans = await _per_user(
        db,
        select(TrainingPlan.user_id, func.count())
        .where(TrainingPlan.status == "active")
        .group_by(TrainingPlan.user_id),
    )
    connections = {c.user_id: c for c in (await db.scalars(select(GarminConnection))).all()}
    users = (await db.scalars(select(User).order_by(User.created_at))).all()

    rows = []
    for user in users:
        seen = last_seen.get(user.id)
        connection = connections.get(user.id)
        recent_messages = int(messages_recent.get(user.id, 0) or 0)
        rows.append(
            UserUsage(
                display_name=user.display_name,
                email=user.email,
                joined=user.created_at,
                last_seen=seen,
                garmin_status=connection.provider_type + ":" + connection.status
                if connection
                else None,
                last_sync=connection.last_sync_at if connection else None,
                activities=int(activities.get(user.id, 0) or 0),
                messages=int(messages.get(user.id, 0) or 0),
                messages_recent=recent_messages,
                cost_total=float(cost_total.get(user.id, 0) or 0),
                cost_recent=float(cost_recent.get(user.id, 0) or 0),
                has_plan=bool(plans.get(user.id)),
                is_active_recently=recent_messages > 0
                or (seen is not None and _aware(seen) >= recent),
            )
        )
    return Overview(
        users=rows,
        total_users=len(rows),
        active_recently=sum(r.is_active_recently for r in rows),
        messages_recent=sum(r.messages_recent for r in rows),
        cost_recent=round(sum(r.cost_recent for r in rows), 2),
        cost_total=round(sum(r.cost_total for r in rows), 2),
    )


def _aware(moment: datetime) -> datetime:
    """SQLite returns naive datetimes; they are stored in UTC."""
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


async def record_view(db: AsyncSession, admin_id: uuid.UUID) -> None:
    await UserScopedRepository(db, AuditLog, admin_id).add(
        action="admin_view", details={"page": "users"}
    )
