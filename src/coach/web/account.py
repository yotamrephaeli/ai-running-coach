"""The athlete's own data: download all of it, or delete the account."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from coach.db.models import AuditLog
from coach.db.repositories import UserScopedRepository
from coach.services import account, training
from coach.web.deps import SESSION_COOKIE, Auth, get_db, require_auth, verify_csrf

router = APIRouter()


@router.get("/settings/export")
async def export_data(
    request: Request, auth: Auth = Depends(require_auth), db: AsyncSession = Depends(get_db)
) -> Response:
    await UserScopedRepository(db, AuditLog, auth.user.id).add(action="data_export", details={})
    await db.commit()
    data = await account.export_zip(db, request.app.state.settings, auth.user)
    name = f"yourun-export-{datetime.now(UTC).date().isoformat()}.zip"
    headers = {
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-store",
    }
    return Response(data, media_type="application/zip", headers=headers)


@router.post("/settings/delete", dependencies=[Depends(verify_csrf)])
async def delete_account(
    request: Request,
    confirm_email: str = Form(""),
    auth: Auth = Depends(require_auth),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    """Typing the email is the confirmation; it works for password and Google accounts."""
    if confirm_email.strip().lower() != auth.user.email.lower():
        return RedirectResponse("/settings?saved=delete_mismatch#delete", 303)
    profile = await training.get_profile(db, auth.user.id)
    today = datetime.now(ZoneInfo(profile.timezone)).date()
    state = request.app.state
    await account.delete_account(db, state.settings, state.http, auth.user, today)
    response = RedirectResponse("/login?deleted=1", 303)
    response.delete_cookie(SESSION_COOKIE)
    return response
