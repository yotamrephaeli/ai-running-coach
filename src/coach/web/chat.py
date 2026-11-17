"""Chat page and its streaming endpoint."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from coach.ai import coach_agent, conversations, memory
from coach.db.models import Activity
from coach.db.repositories import UserScopedRepository
from coach.services import training
from coach.web.deps import Auth, get_db, require_auth, verify_csrf
from coach.web.i18n import format_day, t
from coach.web.templating import render

router = APIRouter()


def _sse(event: coach_agent.Event) -> str:
    payload = json.dumps({"kind": event.kind, "text": event.text}, ensure_ascii=False)
    return f"data: {payload}\n\n"


async def _list_view(db: AsyncSession, auth: Auth) -> list[dict[str, Any]]:
    profile = await training.get_profile(db, auth.user.id)
    zone = ZoneInfo(profile.timezone)
    rows = await conversations.list_conversations(db, auth.user.id)
    return [
        {
            "id": row.id,
            "title": row.title or t("chat.untitled"),
            "day": row.last_at.astimezone(zone).date(),
            "messages": row.messages,
        }
        for row in rows
        if row.messages  # an untouched conversation is only shown while it's open
    ]


@router.get("/chat")
async def chat_home(
    activity: uuid.UUID | None = None,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """A question about a run is its own topic, so it opens a fresh conversation."""
    if activity is not None:
        conversation = await conversations.open_new(db, auth.user.id)
        target = f"/chat/{conversation.id}?activity={activity}"
    else:
        conversation = await conversations.latest_or_new(db, auth.user.id)
        target = f"/chat/{conversation.id}"
    await db.commit()
    return RedirectResponse(target, status_code=303)


@router.get("/chat/conversations", response_class=HTMLResponse)
async def conversation_list(
    request: Request, auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> Response:
    items = await _list_view(db, auth)
    return render(request, "chat_list.html", auth, {"conversations": items, "current": None})


@router.post("/chat/new", dependencies=[Depends(verify_csrf)])
async def new_conversation(
    auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> RedirectResponse:
    conversation = await conversations.open_new(db, auth.user.id)
    await db.commit()
    return RedirectResponse(f"/chat/{conversation.id}", status_code=303)


@router.post("/chat/{conversation_id}/delete", dependencies=[Depends(verify_csrf)])
async def delete_conversation(
    conversation_id: uuid.UUID,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    if not await conversations.delete(db, auth.user.id, conversation_id):
        raise HTTPException(404)
    await db.commit()
    return RedirectResponse("/chat/conversations", status_code=303)


@router.get("/chat/{conversation_id}", response_class=HTMLResponse)
async def chat_page(
    request: Request,
    conversation_id: uuid.UUID,
    activity: uuid.UUID | None = None,
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> Response:
    conversation = await conversations.get(db, auth.user.id, conversation_id)
    if conversation is None:
        raise HTTPException(404)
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
    context = {
        "messages": messages,
        "draft": draft,
        "conversation": {"id": conversation.id, "title": conversation.title},
        "conversations": await _list_view(db, auth),
        "current": conversation.id,
    }
    return render(request, "chat.html", auth, context)


@router.post("/chat/messages", dependencies=[Depends(verify_csrf)])
async def send_message(
    request: Request,
    text: str = Form(""),
    conversation_id: uuid.UUID | None = Form(None),
    auth: Auth = Depends(require_auth),
) -> StreamingResponse:
    state = request.app.state

    async def events() -> AsyncIterator[str]:
        stream = coach_agent.run_turn(
            state.sessionmaker,
            state.llm,
            state.settings,
            auth.user.id,
            text,
            state.http,
            conversation_id,
        )
        async for event in stream:
            yield _sse(event)

    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    return StreamingResponse(events(), media_type="text/event-stream", headers=headers)
