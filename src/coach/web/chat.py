"""Chat page and its streaming endpoint."""

import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from coach.ai import coach_agent, memory
from coach.web.deps import Auth, get_db, require_auth, verify_csrf
from coach.web.templating import render

router = APIRouter()


def _sse(event: coach_agent.Event) -> str:
    payload = json.dumps({"kind": event.kind, "text": event.text}, ensure_ascii=False)
    return f"data: {payload}\n\n"


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(
    request: Request,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    conversation = await coach_agent.get_conversation(db, auth.user.id)
    await db.commit()
    rows = await memory.conversation_messages(db, auth.user.id, conversation.id)
    messages = [{"role": row.role, "text": memory.message_text(row)} for row in rows]
    return render(request, "chat.html", auth, {"messages": messages})


@router.post("/chat/messages", dependencies=[Depends(verify_csrf)])
async def send_message(
    request: Request,
    text: str = Form(""),
    auth: Auth = Depends(require_auth),
) -> StreamingResponse:
    state = request.app.state

    async def events() -> AsyncIterator[str]:
        stream = coach_agent.run_turn(
            state.sessionmaker, state.llm, state.settings, auth.user.id, text, state.http
        )
        async for event in stream:
            yield _sse(event)

    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    return StreamingResponse(events(), media_type="text/event-stream", headers=headers)
