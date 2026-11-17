"""One coaching turn: limits, context, the tool loop, and persistence."""

import json
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from coach.ai import conversations, memory
from coach.ai.llm_client import FinalTurn, LLMClient, LLMError, TextDelta, Usage, cost_usd
from coach.ai.safety import SAFETY_INSTRUCTION, has_red_flag, is_confirmation
from coach.ai.tools import AWAITING_CONFIRMATION, ToolContext, execute_tool, tool_definitions
from coach.core.config import Settings
from coach.db.models import (
    AthleteProfile,
    ChatConversation,
    ChatMessage,
    LlmUsage,
    PlannedWorkout,
    User,
    WeeklyReview,
)
from coach.db.repositories import UserScopedRepository
from coach.services import delivery, review, training
from coach.web.i18n import t

logger = logging.getLogger(__name__)

_PROMPTS = Path(__file__).parent / "prompts"
# The persona, then the evidence-graded playbook. Both are stable, so both sit in the cache.
SYSTEM_PROMPT = "\n\n".join(
    (_PROMPTS / name).read_text(encoding="utf-8") for name in ("system_he.md", "playbook_he.md")
)
_ONBOARDING_FIELDS = ("grammatical_gender", "experience")


@dataclass(frozen=True)
class Event:
    """`kind` is text, notice, error or done."""

    kind: str
    text: str = ""


async def get_conversation(
    db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID | None = None
) -> ChatConversation | None:
    """A given id must belong to the user; without one, the most recent conversation."""
    if conversation_id is None:
        return await conversations.latest_or_new(db, user_id)
    return await conversations.get(db, user_id, conversation_id)


async def messages_today(db: AsyncSession, user_id: uuid.UUID, tz: str) -> int:
    start = datetime.now(ZoneInfo(tz)).replace(hour=0, minute=0, second=0, microsecond=0)
    stmt = (
        select(func.count())
        .select_from(ChatMessage)
        .where(
            ChatMessage.user_id == user_id,
            ChatMessage.role == "user",
            ChatMessage.created_at >= start.astimezone(UTC),
        )
    )
    return int(await _scalar(db, stmt))


async def _scalar(db: AsyncSession, stmt: Any) -> int:
    return (await db.scalar(stmt)) or 0


async def _add_message(
    db: AsyncSession, user_id: uuid.UUID, conversation_id: uuid.UUID, role: str, text: str
) -> None:
    stmt = select(func.coalesce(func.max(ChatMessage.seq), 0)).where(
        ChatMessage.user_id == user_id, ChatMessage.conversation_id == conversation_id
    )
    seq = await _scalar(db, stmt) + 1
    await UserScopedRepository(db, ChatMessage, user_id).add(
        conversation_id=conversation_id,
        role=role,
        seq=seq,
        content=[{"type": "text", "text": text}],
        # microseconds, so the newest topic sorts first even on SQLite's second-level clock
        created_at=datetime.now(UTC),
    )


def _review_line(review: WeeklyReview | None) -> str | None:
    if review is None:
        return None
    data = json.dumps(review.metrics, ensure_ascii=False, sort_keys=True)
    return f"סקירת השבוע שהתחיל ב-{review.week_start.isoformat()} (מחושבת בקוד): {data}"


def _context_block(
    user: User,
    profile: AthleteProfile,
    today: date,
    facts: list[str],
    summary: str | None,
    review: WeeklyReview | None = None,
) -> str:
    lines = [
        f"התאריך היום: {today.isoformat()}",
        f"שם הספורטאי: {user.display_name}",
    ]
    if review_line := _review_line(review):
        lines.append(review_line)
    missing = [name for name in _ONBOARDING_FIELDS if getattr(profile, name) is None]
    if missing or not profile.weekly_availability.get("days"):
        lines.append("הפרופיל עדיין לא מלא: המשך/י את שיחת ההיכרות.")
    if facts:
        lines.append("עובדות שמורות:\n" + "\n".join(f"- {fact}" for fact in facts))
    if summary:
        lines.append(f"סיכום שיחות קודמות:\n{summary}")
    return "\n".join(lines)


async def _record_usage(db: AsyncSession, user_id: uuid.UUID, model: str, usage: Usage) -> None:
    await UserScopedRepository(db, LlmUsage, user_id).add(
        model=model,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cost_usd=cost_usd(model, usage),
    )


async def _awaiting_delivery(db: AsyncSession, user_id: uuid.UUID) -> frozenset[uuid.UUID]:
    repo = UserScopedRepository(db, PlannedWorkout, user_id)
    rows = await repo.where(PlannedWorkout.delivery_status == AWAITING_CONFIRMATION)
    return frozenset(row.id for row in rows)


async def _tool_results(ctx: ToolContext, final: FinalTurn) -> list[dict[str, Any]]:
    """All results go back in one message, errors included."""
    results = []
    for block in final.tool_uses:
        outcome = await execute_tool(ctx, block["name"], block.get("input"))
        result: dict[str, Any] = {
            "type": "tool_result",
            "tool_use_id": block["id"],
            "content": outcome.content,
        }
        if outcome.is_error:
            result["is_error"] = True
        results.append(result)
    return results


async def run_turn(
    sessionmaker: async_sessionmaker[AsyncSession],
    llm: LLMClient | None,
    settings: Settings,
    user_id: uuid.UUID,
    text: str,
    http: httpx.AsyncClient | None = None,
    conversation_id: uuid.UUID | None = None,
) -> AsyncIterator[Event]:
    """Opens its own session, because it outlives the request that started it."""
    async with sessionmaker() as db:
        turn = _turn(db, llm, settings, user_id, text.strip(), http, conversation_id)
        async for event in turn:
            yield event


async def _turn(
    db: AsyncSession,
    llm: LLMClient | None,
    settings: Settings,
    user_id: uuid.UUID,
    text: str,
    http: httpx.AsyncClient | None,
    conversation_id: uuid.UUID | None = None,
) -> AsyncIterator[Event]:
    user = await db.get(User, user_id)
    if user is None or user.ai_data_consent_at is None:
        yield Event("error", t("chat.error.consent"))
        return
    if llm is None:
        yield Event("error", t("chat.error.not_configured"))
        return
    if not text or len(text) > settings.chat_max_message_chars:
        yield Event("error", t("chat.error.length"))
        return
    profile = await training.get_profile(db, user_id)
    if await messages_today(db, user_id, profile.timezone) >= settings.llm_daily_message_limit:
        yield Event("error", t("chat.error.limit"))
        return

    conversation = await get_conversation(db, user_id, conversation_id)
    if conversation is None:
        yield Event("error", t("chat.error.no_conversation"))
        return
    conversation_id = conversation.id
    if not conversation.title:
        conversation.title = conversations.title_from(text)
    today = datetime.now(ZoneInfo(profile.timezone)).date()
    awaiting = await _awaiting_delivery(db, user_id)
    deliverer = partial(delivery.deliver, settings, http, user) if http is not None else None
    withdrawer = partial(delivery.withdraw, settings, http, user) if http is not None else None
    ctx = ToolContext(
        db, user_id, settings, today, awaiting, is_confirmation(text), deliverer, withdrawer
    )

    await _add_message(db, user_id, conversation_id, "user", text)
    await db.commit()

    history = await memory.conversation_messages(db, user_id, conversation_id)
    messages = memory.to_api_messages(history[-settings.llm_context_messages :])
    facts = await memory.memory_facts(db, user_id)
    summary = await memory.get_summary(db, user_id, conversation_id)
    latest = await review.latest_review(db, user_id)
    block = _context_block(
        user, profile, today, facts, summary.summary if summary else None, latest
    )
    system = [SYSTEM_PROMPT, block]
    if has_red_flag(text):
        system.append(SAFETY_INSTRUCTION)
        yield Event("notice", t("chat.safety_notice"))

    tools = tool_definitions()
    total = Usage()
    reply = ""
    final: FinalTurn | None = None
    try:
        for _ in range(settings.llm_max_tool_rounds):
            final = None
            async for item in llm.stream(system, messages, tools):
                if isinstance(item, TextDelta):
                    yield Event("text", item.text)
                else:
                    final = item
            if final is None:
                raise LLMError("stream ended without a final message")
            total = total + final.usage
            reply += final.text
            if final.stop_reason == "refusal":
                reply = t("chat.error.refusal")
                yield Event("text", reply)
                break
            if final.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": final.content})
                continue
            if final.stop_reason == "max_tokens" or not final.tool_uses:
                break  # a truncated tool input must never run
            results = await _tool_results(ctx, final)
            await db.commit()
            messages.append({"role": "assistant", "content": final.content})
            messages.append({"role": "user", "content": results})
        else:
            logger.warning("tool round limit reached for user %s", user_id)
            if not reply:
                reply = t("chat.error.too_long")
                yield Event("text", reply)
    except LLMError:
        await db.rollback()
        await _record_usage(db, user_id, llm.model, total)
        await db.commit()
        yield Event("error", t("chat.error.llm"))
        return

    if not reply.strip():  # e.g. thinking used the whole output cap before any text
        stop = final.stop_reason if final else None
        logger.warning("empty coach reply, stop_reason=%s", stop)
        reply = t("chat.error.cut_off" if stop == "max_tokens" else "chat.error.empty")
        yield Event("text", reply)
    await _add_message(db, user_id, conversation_id, "assistant", reply)
    await _record_usage(db, user_id, llm.model, total)
    await db.commit()
    yield Event("done")

    try:
        usage = await memory.refresh_summary(
            db, user_id, conversation_id, llm, settings.llm_context_messages
        )
    except LLMError:
        return  # the old summary still works; the next turn retries
    if usage != Usage():
        await _record_usage(db, user_id, llm.model, usage)
    await db.commit()
