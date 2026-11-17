"""Data access. User-owned rows are reachable only through a repository bound to a user."""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.db.models import AuthSession, User, UserIdentity, UserOwned


class UserScopedRepository[T: UserOwned]:
    def __init__(self, db: AsyncSession, model: type[T], user_id: uuid.UUID) -> None:
        self._db = db
        self._model = model
        self._user_id = user_id

    async def get(self, item_id: uuid.UUID) -> T | None:
        stmt = select(self._model).where(
            self._model.id == item_id, self._model.user_id == self._user_id
        )
        return (await self._db.scalars(stmt)).one_or_none()

    async def list(self) -> Sequence[T]:
        stmt = select(self._model).where(self._model.user_id == self._user_id)
        return (await self._db.scalars(stmt)).all()

    async def first(self, **filters: Any) -> T | None:
        stmt = select(self._model).filter_by(**filters).filter_by(user_id=self._user_id)
        return (await self._db.scalars(stmt)).first()

    async def where(self, *conditions: Any, order_by: Any = None) -> Sequence[T]:
        stmt = select(self._model).where(self._model.user_id == self._user_id, *conditions)
        if order_by is not None:
            stmt = stmt.order_by(order_by)
        return (await self._db.scalars(stmt)).all()

    async def add(self, **values: Any) -> T:
        # the bound user always wins over caller input
        item = self._model(**{**values, "user_id": self._user_id})
        self._db.add(item)
        await self._db.flush()
        return item

    async def delete(self, item_id: uuid.UUID) -> bool:
        item = await self.get(item_id)
        if item is None:
            return False
        await self._db.delete(item)
        await self._db.flush()
        return True


class AccountRepository:
    """Lookups that happen before a user is known (login, signup, session resolution)."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def find_password_identity(self, email: str) -> UserIdentity | None:
        stmt = select(UserIdentity).where(
            UserIdentity.provider == "password", UserIdentity.subject == email
        )
        return (await self._db.scalars(stmt)).one_or_none()

    async def email_exists(self, email: str) -> bool:
        stmt = select(User.id).where(User.email == email)
        return (await self._db.scalars(stmt)).first() is not None

    async def create_user(
        self, email: str, display_name: str, password_hash: str, consent_at: datetime
    ) -> User:
        user = User(email=email, display_name=display_name, ai_data_consent_at=consent_at)
        self._db.add(user)
        await self._db.flush()
        self._db.add(
            UserIdentity(
                user_id=user.id, provider="password", subject=email, password_hash=password_hash
            )
        )
        await self._db.flush()
        return user

    async def find_identity(self, provider: str, subject: str) -> UserIdentity | None:
        stmt = select(UserIdentity).where(
            UserIdentity.provider == provider, UserIdentity.subject == subject
        )
        return (await self._db.scalars(stmt)).one_or_none()

    async def find_user_by_email(self, email: str) -> User | None:
        return (await self._db.scalars(select(User).where(User.email == email))).one_or_none()

    async def link_identity(self, user_id: uuid.UUID, provider: str, subject: str) -> None:
        self._db.add(UserIdentity(user_id=user_id, provider=provider, subject=subject))
        await self._db.flush()

    async def create_external_user(
        self, email: str, display_name: str, provider: str, subject: str, consent_at: datetime
    ) -> User:
        """A user who signs in only through an outside provider; there is no password."""
        user = User(email=email, display_name=display_name, ai_data_consent_at=consent_at)
        self._db.add(user)
        await self._db.flush()
        await self.link_identity(user.id, provider, subject)
        return user

    async def create_session(
        self, user_id: uuid.UUID, token_hash: str, csrf_token: str, expires_at: datetime
    ) -> AuthSession:
        session = AuthSession(
            user_id=user_id, token_hash=token_hash, csrf_token=csrf_token, expires_at=expires_at
        )
        self._db.add(session)
        await self._db.flush()
        return session

    async def resolve_session(self, token_hash: str) -> tuple[AuthSession, User] | None:
        stmt = (
            select(AuthSession, User)
            .join(User, User.id == AuthSession.user_id)
            .where(
                AuthSession.token_hash == token_hash,
                AuthSession.expires_at > datetime.now(UTC),
                User.is_active.is_(True),
            )
        )
        row = (await self._db.execute(stmt)).one_or_none()
        return (row[0], row[1]) if row else None

    async def delete_session(self, token_hash: str) -> None:
        await self._db.execute(delete(AuthSession).where(AuthSession.token_hash == token_hash))
