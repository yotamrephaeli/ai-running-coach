"""Chat page and its streaming endpoint."""

import json
import uuid
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from coach.ai import coach_agent, memory
from coach.db.models import Activity
from coach.db.repositories import UserScopedRepository
from coach.web.deps import Auth, get_db, require_auth, verify_csrf
from coach.web.i18n import format_day, t
from coach.web.templating import render

router = APIRouter()


def _sse(event: coach_agent.Event) -> str:
    payload = json.dumps({"kind": event.kind, "text": event.text}, ensure_ascii=False)
    return f"data: {payload}\n\n"


@router.get("/chat", response_class=HTMLResponse)
async def chat_page(
    request: Request,
    activity: uuid.UUID | None = None,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    conversation = await coach_agent.get_conversation(db, auth.user.id)
    await db.commit()
    rows = await memory.conversation_messages(db, auth.user.id, conversation.id)
    texts = [(row.role, memory.message_text(row)) for row in rows]
    messages = [{"role": role, "text": text} for role, text in texts if text.strip()]
    draft = ""
    if activity is not None:
        run = await UserScopedRepository(db, Activity, auth.user.id).get(activity)
        if run is not None:
            draft = t(
                "chat.ask_run",
                date=format_day(run.started_at.date()),
                km=f"{(run.distance_meters or 0) / 1000:.1f}",
            )
    return render(request, "chat.html", auth, {"messages": messages, "draft": draft})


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
