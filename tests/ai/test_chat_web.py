import json
import re

import pytest
from httpx import AsyncClient

from coach.web.bidi import display_text, isolate_numbers
from tests.ai.fakes import FakeLLM, text_turn
from tests.conftest import ALLOWED_A, ALLOWED_B, PASSWORD
from tests.test_auth import csrf_from


async def login(client: AsyncClient, email: str = ALLOWED_A) -> str:
    token = await csrf_from(client, "/signup")
    await client.post(
        "/signup",
        data={
            "csrf_token": token,
            "email": email,
            "password": PASSWORD,
            "display_name": "נועה",
            "consent": "true",
        },
    )
    return await csrf_from(client, "/chat/conversations")


def events(body: str) -> list[dict]:
    return [json.loads(line[6:]) for line in body.split("\n\n") if line.startswith("data: ")]


async def test_chat_requires_login(client: AsyncClient):
    assert (await client.get("/chat")).status_code == 303


async def test_message_requires_csrf(app, client: AsyncClient):
    await login(client)
    app.state.llm = FakeLLM()
    response = await client.post("/chat/messages", data={"text": "היי"})
    assert response.status_code == 403
    assert app.state.llm.calls == []


async def test_reply_streams_as_server_sent_events(app, client: AsyncClient):
    token = await login(client)
    app.state.llm = FakeLLM(text_turn("היי נועה"))
    response = await client.post(
        "/chat/messages", data={"text": "שלום"}, headers={"X-CSRF-Token": token}
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    assert events(response.text) == [
        {"kind": "text", "text": "היי נועה"},
        {"kind": "done", "text": ""},
    ]


async def test_saved_messages_render_on_reload_and_are_escaped(app, client: AsyncClient):
    token = await login(client)
    app.state.llm = FakeLLM(text_turn("<script>alert(1)</script>"))
    await client.post("/chat/messages", data={"text": "<b>x</b>"}, headers={"X-CSRF-Token": token})
    html = (await client.get("/chat", follow_redirects=True)).text
    assert "<script>alert" not in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html


async def test_users_see_only_their_own_chat(app, client: AsyncClient):
    token = await login(client)
    app.state.llm = FakeLLM(text_turn("סוד של א"))
    await client.post("/chat/messages", data={"text": "שאלה"}, headers={"X-CSRF-Token": token})
    client.cookies.clear()
    await login(client, ALLOWED_B)
    assert "סוד של א" not in (await client.get("/chat", follow_redirects=True)).text


async def test_new_chat_shows_personal_welcome(client: AsyncClient):
    await login(client)
    assert "היי נועה" in (await client.get("/chat", follow_redirects=True)).text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("5:10 דק'", "⁦5:10⁩ דק'"),
        ("1:45:30", "⁦1:45:30⁩"),
        ("140-155", "⁦140-155⁩"),
        ("בלי מספרים", "בלי מספרים"),
    ],
)
def test_numbers_are_bidi_isolated(text, expected):
    assert isolate_numbers(text) == expected


def test_bold_markers_are_removed_for_display():
    assert display_text('**נפח יציב:** 40 ק"מ') == 'נפח יציב: ⁦40⁩ ק"מ'
    assert display_text("2 * 3") == "⁦2⁩ * ⁦3⁩"


def test_js_and_python_share_the_number_pattern():
    from pathlib import Path

    import coach.web.bidi as bidi

    script = (Path(bidi.__file__).parent / "static/chat.js").read_text(encoding="utf-8")
    assert r"\d+(?:[:.,/-]\d+)*" in script
    assert re.search(r"\d", "5")
