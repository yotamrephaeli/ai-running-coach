import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from coach.ai import coach_agent
from coach.ai.llm_client import Usage, cost_usd
from coach.core.config import Settings
from coach.db.models import ChatMessage, CoachMemory, ConversationSummary, LlmUsage, User
from coach.db.repositories import AccountRepository
from tests.ai.fakes import FakeLLM, failing, text_turn, tool_turn


@pytest.fixture
async def user(db: AsyncSession) -> User:
    created = await AccountRepository(db).create_user(
        "a@example.com", "נועה", "hash", datetime.now(UTC)
    )
    await db.commit()
    return created


async def run(app, llm, user: User, text: str = "איך האימון?", settings: Settings | None = None):
    used = settings or app.state.settings
    return [e async for e in coach_agent.run_turn(app.state.sessionmaker, llm, used, user.id, text)]


def kinds(events) -> list[str]:
    return [event.kind for event in events]


async def stored(db: AsyncSession) -> list[tuple[str, str]]:
    rows = (await db.scalars(select(ChatMessage).order_by(ChatMessage.seq))).all()
    return [(row.role, row.content[0]["text"]) for row in rows]


async def test_simple_reply_streams_and_is_saved(app, db, user):
    events = await run(app, FakeLLM(text_turn("יופי של אימון")), user)
    assert kinds(events) == ["text", "done"]
    assert await stored(db) == [("user", "איך האימון?"), ("assistant", "יופי של אימון")]


async def test_stable_prompt_comes_first_so_it_can_be_cached(app, user):
    llm = FakeLLM(text_turn("x"))
    await run(app, llm, user)
    system = llm.calls[0]["system"]
    assert "מאמן" in system[0]
    assert "# ספר המאמן" in system[0]  # the playbook is part of the cached prefix
    assert "נועה" not in system[0]
    assert "נועה" in system[1]


async def test_tool_loop_returns_results_to_the_model(app, db, user):
    llm = FakeLLM(tool_turn("remember_fact", {"fact": "אוהב לרוץ בבוקר"}), text_turn("רשמתי"))
    events = await run(app, llm, user)
    assert kinds(events) == ["text", "done"]
    result = llm.calls[1]["messages"][-1]["content"][0]
    assert result["type"] == "tool_result"
    assert json.loads(result["content"]) == {"saved": True}
    assert (await db.scalars(select(CoachMemory))).one().user_id == user.id


async def test_tool_errors_reach_the_model(app, user):
    llm = FakeLLM(tool_turn("get_recent_activities", {"days": 9999}), text_turn("x"))
    await run(app, llm, user)
    assert llm.calls[1]["messages"][-1]["content"][0]["is_error"] is True


async def test_parallel_tools_answer_in_one_message(app, user):
    first = tool_turn("get_goals", {}, "a")
    both = type(first)(
        first.content + tool_turn("get_athlete_profile", {}, "b").content, "tool_use", Usage()
    )
    llm = FakeLLM(both, text_turn("x"))
    await run(app, llm, user)
    assert len(llm.calls[1]["messages"][-1]["content"]) == 2


async def test_tool_rounds_are_capped(app, user):
    settings = app.state.settings.model_copy(update={"llm_max_tool_rounds": 2})
    llm = FakeLLM(tool_turn("get_goals", {}), tool_turn("get_goals", {}), text_turn("never"))
    events = await run(app, llm, user, settings=settings)
    assert len(llm.calls) == 2
    assert events[-1].kind == "done"


async def test_truncated_tool_call_never_runs(app, db, user):
    block = tool_turn("remember_fact", {"fact": "x"})
    turn = type(block)(block.content, "max_tokens", Usage())
    await run(app, FakeLLM(turn), user)
    assert (await db.scalars(select(CoachMemory))).first() is None


async def test_refusal_shows_a_fixed_message(app, db, user):
    events = await run(app, FakeLLM(text_turn("", "refusal")), user)
    assert "לא יכול לעזור" in events[0].text
    assert (await stored(db))[-1][0] == "assistant"


async def test_provider_failure_shows_hebrew_and_keeps_question(app, db, user):
    events = await run(app, FakeLLM(failing()), user)
    assert kinds(events) == ["error"]
    assert "לא זמין" in events[0].text
    assert await stored(db) == [("user", "איך האימון?")]


async def test_red_flag_adds_notice_and_instruction(app, user):
    llm = FakeLLM(text_turn("פנה לרופא"))
    events = await run(app, llm, user, "יש לי כאב בחזה בריצה")
    assert events[0].kind == "notice"
    assert "101" in events[0].text
    assert any("סימן אזהרה" in part for part in llm.calls[0]["system"])


async def test_needs_consent(app, db):
    user = await AccountRepository(db).create_user("c@example.com", "x", "h", None)
    await db.commit()
    llm = FakeLLM()
    events = await run(app, llm, user)
    assert kinds(events) == ["error"]
    assert llm.calls == []


async def test_missing_llm_is_explained(app, user):
    assert kinds(await run(app, None, user)) == ["error"]


@pytest.mark.parametrize("text", ["   ", "א" * 5000])
async def test_message_length_is_limited(app, user, text):
    llm = FakeLLM()
    assert kinds(await run(app, llm, user, text)) == ["error"]
    assert llm.calls == []


async def test_daily_limit_blocks_before_the_llm(app, user):
    settings = app.state.settings.model_copy(update={"llm_daily_message_limit": 1})
    await run(app, FakeLLM(text_turn("x")), user, settings=settings)
    llm = FakeLLM()
    events = await run(app, llm, user, settings=settings)
    assert kinds(events) == ["error"]
    assert "מכסת" in events[0].text
    assert llm.calls == []


async def test_usage_and_cost_are_recorded(app, db, user):
    await run(app, FakeLLM(tool_turn("get_goals", {}), text_turn("x")), user)
    row = (await db.scalars(select(LlmUsage))).one()
    assert (row.input_tokens, row.output_tokens) == (200, 40)
    assert row.cost_usd == pytest.approx((200 * 4 + 40 * 20) / 1_000_000)


def test_cost_includes_cache_rates():
    usage = Usage(cache_read_tokens=1_000_000, cache_write_tokens=1_000_000)
    assert cost_usd("claude-opus-5-5", usage) == pytest.approx(0.20 + 5.0)
    assert cost_usd("unknown-model", usage) == 0


async def test_only_recent_messages_are_sent_and_older_ones_are_summarized(app, db, user):
    settings = app.state.settings.model_copy(update={"llm_context_messages": 4})
    llm = FakeLLM(*[text_turn(f"תשובה {i}") for i in range(8)])
    for i in range(8):
        await run(app, llm, user, f"שאלה {i}", settings=settings)
    assert len(llm.calls[-1]["messages"]) <= 4
    assert llm.calls[-1]["messages"][0]["role"] == "user"
    assert llm.summaries >= 1
    assert (await db.scalars(select(ConversationSummary))).one().summary == "סיכום"
    assert any("סיכום" in part for part in llm.calls[-1]["system"][1:])


async def test_saved_facts_reach_the_context(app, user):
    llm = FakeLLM(tool_turn("remember_fact", {"fact": "ברך רגישה"}), text_turn("x"), text_turn("y"))
    await run(app, llm, user)
    await run(app, llm, user)
    assert "ברך רגישה" in llm.calls[-1]["system"][1]


async def test_delivery_cannot_complete_in_one_turn(app, db, user):
    """Even if the athlete says yes first, the model must ask, then get a later yes."""
    from coach.db.models import PlannedWorkout, TrainingPlan
    from coach.db.repositories import UserScopedRepository

    plan = await UserScopedRepository(db, TrainingPlan, user.id).add(
        start_date=datetime.now(UTC).date(), end_date=datetime.now(UTC).date()
    )
    row = await UserScopedRepository(db, PlannedWorkout, user.id).add(
        plan_id=plan.id, day=datetime.now(UTC).date(), title="x"
    )
    await db.commit()
    workout_id = str(row.id)

    llm = FakeLLM(
        tool_turn("deliver_workout", {"id": workout_id}),
        tool_turn("deliver_workout", {"id": workout_id}, "t2"),
        text_turn("לשלוח?"),
    )
    await run(app, llm, user, "כן, שלח את האימון")
    await db.refresh(row)
    assert row.delivery_status == "awaiting_confirmation"

    llm = FakeLLM(tool_turn("deliver_workout", {"id": workout_id}), text_turn("מוכן"))
    await run(app, llm, user, "כן")
    await db.refresh(row)
    assert row.delivery_status == "ready_for_download"


async def test_empty_reply_after_tools_is_never_stored_blank(app, db, user):
    llm = FakeLLM(tool_turn("get_goals", {}), text_turn(""))
    events = await run(app, llm, user)
    assert kinds(events) == ["text", "done"]
    role, text = (await stored(db))[-1]
    assert role == "assistant"
    assert text.strip()


async def test_blank_message_in_history_is_skipped(app, db, user):
    """An empty reply saved before the fix must not break every later request."""
    await run(app, FakeLLM(text_turn("x")), user)
    row = (await db.scalars(select(ChatMessage).where(ChatMessage.role == "assistant"))).one()
    row.content = [{"type": "text", "text": ""}]
    await db.commit()
    llm = FakeLLM(text_turn("y"))
    await run(app, llm, user, "שוב")
    sent = llm.calls[0]["messages"]
    assert all(block["text"] for message in sent for block in message["content"])
    assert [m["role"] for m in sent] == ["user", "user"]


async def test_reply_cut_off_by_the_output_cap_says_so(app, db, user):
    llm = FakeLLM(tool_turn("get_current_plan", {}), text_turn("", "max_tokens"))
    await run(app, llm, user)
    assert "נקטעה" in (await stored(db))[-1][1]


def test_output_cap_leaves_room_for_thinking():
    assert Settings.model_fields["llm_max_output_tokens"].default >= 16000
