"""Owner-only pages."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from coach.services import admin
from coach.web.deps import Auth, get_db, require_admin
from coach.web.templating import render

router = APIRouter()


@router.get("/admin", response_class=HTMLResponse)
async def admin_page(
    request: Request,
    auth: Auth = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> Response:
    summary = await admin.overview(db)
    await admin.record_view(db, auth.user.id)
    await db.commit()
    return render(request, "admin.html", auth, {"summary": summary})
