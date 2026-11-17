"""Conversations by topic: separate histories, shared memory, strict per-user scope."""

import re

from httpx import AsyncClient
from sqlalchemy import select

from coach.ai.conversations import title_from
from coach.db.models import ChatConversation, ChatMessage, CoachMemory
from tests.ai.fakes import FakeLLM, text_turn, tool_turn
from tests.ai.test_chat_web import login
from tests.conftest import ALLOWED_B

UUID = r"[0-9a-f-]{36}"


async def open_chat(client: AsyncClient, path: str = "/chat") -> str:
    response = await client.get(path)
    assert response.status_code == 303
    location = response.headers["location"]
    assert re.fullmatch(rf"/chat/{UUID}(\?.*)?", location)
    return location.split("?")[0].removeprefix("/chat/")


async def new_chat(client: AsyncClient, token: str) -> str:
    response = await client.post("/chat/new", data={"csrf_token": token})
    assert response.status_code == 303
    return response.headers["location"].removeprefix("/chat/")


async def say(client: AsyncClient, token: str, conversation: str, text: str):
    return await client.post(
        "/chat/messages",
        data={"text": text, "conversation_id": conversation},
        headers={"X-CSRF-Token": token},
    )


def test_title_comes_from_the_first_question():
    assert title_from("  איך   להתכונן\nלמרתון?  ") == "איך להתכונן למרתון?"
    long = "אני רוצה לדעת איך לבנות נפח לקראת חצי מרתון בלי להיפצע בברכיים שוב"
    title = title_from(long)
    assert title.endswith("…")
    assert len(title) <= 49
    assert long.startswith(title[:-1])


async def test_each_topic_keeps_its_own_history(app, client: AsyncClient, db):
    token = await login(client)
    first = await open_chat(client)
    app.state.llm = FakeLLM(text_turn("על נעליים"), text_turn("על תזונה"))
    await say(client, token, first, "איזה נעליים לקנות?")
    second = await new_chat(client, token)
    assert second != first
    await say(client, token, second, "מה לאכול לפני ריצה?")

    # the model saw only this topic's history in the second conversation
    sent = app.state.llm.calls[1]["messages"]
    assert [m["content"][0]["text"] for m in sent] == ["מה לאכול לפני ריצה?"]

    page = (await client.get(f"/chat/{second}")).text
    assert "על תזונה" in page
    assert "על נעליים" not in page.split('id="chat-log"')[1]
    assert "איזה נעליים לקנות?" in page  # listed by title in the side list

    titles = sorted((await db.scalars(select(ChatConversation.title))).all())
    assert titles == ["איזה נעליים לקנות?", "מה לאכול לפני ריצה?"]


async def test_facts_are_shared_across_conversations(app, client: AsyncClient):
    token = await login(client)
    first = await open_chat(client)
    app.state.llm = FakeLLM(
        tool_turn("remember_fact", {"fact": "ברך שמאל רגישה"}), text_turn("רשמתי"), text_turn("ok")
    )
    await say(client, token, first, "הברך כואבת לי")
    second = await new_chat(client, token)
    await say(client, token, second, "נושא אחר")
    context = app.state.llm.calls[2]["system"][1]
    assert "ברך שמאל רגישה" in context


async def test_new_reuses_an_untouched_conversation(client: AsyncClient, db):
    token = await login(client)
    first = await new_chat(client, token)
    again = await new_chat(client, token)
    assert first == again
    assert len((await db.scalars(select(ChatConversation))).all()) == 1


async def test_home_opens_the_most_recent_topic(app, client: AsyncClient):
    token = await login(client)
    first = await open_chat(client)
    app.state.llm = FakeLLM(text_turn("א"), text_turn("ב"), text_turn("ג"))
    await say(client, token, first, "ראשון")
    second = await new_chat(client, token)
    await say(client, token, second, "שני")
    assert await open_chat(client) == second
    await say(client, token, first, "חזרה לראשון")
    assert await open_chat(client) == first


async def test_run_question_opens_its_own_conversation(app, client: AsyncClient):
    token = await login(client)
    first = await open_chat(client)
    app.state.llm = FakeLLM(text_turn("א"))
    await say(client, token, first, "שאלה כללית")
    response = await client.get("/chat?activity=00000000-0000-0000-0000-000000000000")
    assert response.headers["location"].split("?")[0] != f"/chat/{first}"


async def test_delete_removes_messages_but_keeps_facts(app, client: AsyncClient, db):
    token = await login(client)
    first = await open_chat(client)
    app.state.llm = FakeLLM(tool_turn("remember_fact", {"fact": "רץ בבקרים"}), text_turn("ok"))
    await say(client, token, first, "אני רץ בבקרים")
    response = await client.post(f"/chat/{first}/delete", data={"csrf_token": token})
    assert response.headers["location"] == "/chat/conversations"
    assert (await db.scalars(select(ChatMessage))).all() == []
    assert (await db.scalars(select(ChatConversation))).all() == []
    assert len((await db.scalars(select(CoachMemory))).all()) == 1


async def test_list_page_shows_topics_newest_first(app, client: AsyncClient):
    token = await login(client)
    assert "עוד אין שיחות" in (await client.get("/chat/conversations")).text
    app.state.llm = FakeLLM(text_turn("א"), text_turn("ב"))
    await say(client, token, await open_chat(client), "נושא ראשון")
    await say(client, token, await new_chat(client, token), "נושא שני")
    page = (await client.get("/chat/conversations")).text
    assert page.index("נושא שני") < page.index("נושא ראשון")


async def test_conversations_are_private(app, client: AsyncClient, db):
    token = await login(client)
    mine = await open_chat(client)
    app.state.llm = FakeLLM(text_turn("סוד"))
    await say(client, token, mine, "שאלה פרטית")
    client.cookies.clear()

    other_token = await login(client, ALLOWED_B)
    assert (await client.get(f"/chat/{mine}")).status_code == 404
    deleted = await client.post(f"/chat/{mine}/delete", data={"csrf_token": other_token})
    assert deleted.status_code == 404
    app.state.llm = FakeLLM(text_turn("לא אמור לקרות"))
    response = await say(client, other_token, mine, "תכתוב לשיחה של א")
    assert "השיחה לא נמצאה" in response.text
    assert app.state.llm.calls == []
    assert "שאלה פרטית" not in (await client.get("/chat/conversations")).text
    assert len((await db.scalars(select(ChatMessage))).all()) == 2  # only A's two messages
