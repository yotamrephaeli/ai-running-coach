"""Chat conversations by topic. Facts, goals and the plan are shared across all of them."""

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete as sql_delete
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.db.models import ChatConversation, ChatMessage, ConversationSummary
from coach.db.repositories import UserScopedRepository

TITLE_MAX_CHARS = 48


@dataclass(frozen=True)
class ConversationRow:
    id: uuid.UUID
    title: str
    last_at: datetime
    messages: int


def title_from(text: str) -> str:
    """The first question names the topic; free, so no model call is spent on it."""
    words = " ".join(text.split())
    if len(words) <= TITLE_MAX_CHARS:
        return words
    cut = words[:TITLE_MAX_CHARS].rsplit(" ", 1)[0] or words[:TITLE_MAX_CHARS]
    return cut.rstrip(" ,.;:-") + "…"


async def list_conversations(db: AsyncSession, user_id: uuid.UUID) -> list[ConversationRow]:
    """Newest activity first. Both tables are filtered by the user."""
    last = func.max(ChatMessage.created_at)
    stmt = (
        select(ChatConversation, last, func.count(ChatMessage.id))
        .outerjoin(
            ChatMessage,
            (ChatMessage.conversation_id == ChatConversation.id) & (ChatMessage.user_id == user_id),
        )
        .where(ChatConversation.user_id == user_id)
        .group_by(ChatConversation.id)
    )
    rows = [
        ConversationRow(conv.id, conv.title, last_at or conv.created_at, count)
        for conv, last_at, count in (await db.execute(stmt)).all()
    ]
    return sorted(rows, key=lambda row: row.last_at, reverse=True)


async def get(
    db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID
) -> ChatConversation | None:
    return await UserScopedRepository(db, ChatConversation, user_id).get(conversation_id)


async def open_new(db: AsyncSession, user_id: uuid.UUID) -> ChatConversation:
    """Reuses an untouched conversation, so repeated taps don't pile up empty ones."""
    for row in await list_conversations(db, user_id):
        if row.messages == 0:
            existing = await get(db, user_id, row.id)
            if existing is not None:
                return existing
    return await UserScopedRepository(db, ChatConversation, user_id).add()


async def latest_or_new(db: AsyncSession, user_id: uuid.UUID) -> ChatConversation:
    rows = await list_conversations(db, user_id)
    if rows:
        latest = await get(db, user_id, rows[0].id)
        if latest is not None:
            return latest
    return await UserScopedRepository(db, ChatConversation, user_id).add()


async def delete(db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID) -> bool:
    """Its messages and summary go with it; facts the coach saved stay."""
    if await get(db, user_id, conversation_id) is None:
        return False
    for model in (ChatMessage, ConversationSummary):  # explicit, so SQLite behaves like Postgres
        await db.execute(
            sql_delete(model).where(
                model.user_id == user_id, model.conversation_id == conversation_id
            )
        )
    return await UserScopedRepository(db, ChatConversation, user_id).delete(conversation_id)
