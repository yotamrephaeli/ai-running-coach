"""User A must never reach user B's rows, through any repository operation."""

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from coach.db.models import CoachMemory, Goal, User, UserOwned
from coach.db.repositories import AccountRepository, UserScopedRepository


async def make_user(db: AsyncSession, email: str) -> User:
    return await AccountRepository(db).create_user(email, "x", "hash", datetime.now(UTC))


@pytest.fixture
async def users(db: AsyncSession) -> tuple[User, User]:
    return await make_user(db, "a@example.com"), await make_user(db, "b@example.com")


async def test_get_hides_other_users_rows(db: AsyncSession, users: tuple[User, User]):
    a, b = users
    goal = await UserScopedRepository(db, Goal, b.id).add(race_type="10k")
    assert await UserScopedRepository(db, Goal, a.id).get(goal.id) is None
    assert await UserScopedRepository(db, Goal, b.id).get(goal.id) is not None


async def test_list_returns_only_own_rows(db: AsyncSession, users: tuple[User, User]):
    a, b = users
    await UserScopedRepository(db, Goal, a.id).add(race_type="10k")
    await UserScopedRepository(db, Goal, b.id).add(race_type="marathon")
    rows = await UserScopedRepository(db, Goal, a.id).list()
    assert [row.race_type for row in rows] == ["10k"]


async def test_delete_cannot_touch_other_users_rows(db: AsyncSession, users: tuple[User, User]):
    a, b = users
    memory = await UserScopedRepository(db, CoachMemory, b.id).add(fact="x")
    assert await UserScopedRepository(db, CoachMemory, a.id).delete(memory.id) is False
    assert await UserScopedRepository(db, CoachMemory, b.id).get(memory.id) is not None


async def test_add_ignores_caller_supplied_user_id(db: AsyncSession, users: tuple[User, User]):
    a, b = users
    goal = await UserScopedRepository(db, Goal, a.id).add(race_type="10k", user_id=b.id)
    assert goal.user_id == a.id


def test_every_user_table_is_scoped():
    tables = {cls.__tablename__ for cls in UserOwned.__subclasses__()}
    assert {
        "athlete_profiles",
        "goals",
        "garmin_connections",
        "activities",
        "daily_health",
        "training_plans",
        "planned_workouts",
        "chat_conversations",
        "chat_messages",
        "coach_memory",
        "audit_log",
    } <= tables
