"""Jinja environment and the page render helper."""

import hashlib
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from coach.core.security import new_token
from coach.web.bidi import display_text
from coach.web.deps import ANON_CSRF_COOKIE, Auth
from coach.web.i18n import format_day, t

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
STATIC_DIR = Path(__file__).parent / "static"


@lru_cache
def asset(path: str) -> str:
    """A static URL that changes with the file, so browsers never keep an old style or script."""
    digest = hashlib.sha256((STATIC_DIR / path).read_bytes()).hexdigest()[:10]
    return f"/static/{path}?v={digest}"


templates.env.globals["asset"] = asset
templates.env.globals["t"] = t
templates.env.filters["hebrew_date"] = format_day


def ltr(value: object) -> Markup:
    """Isolate a left-to-right value (pace, time, number) inside Hebrew text."""
    return Markup('<bdi dir="ltr">{}</bdi>').format(value)


templates.env.filters["ltr"] = ltr
templates.env.filters["bidi"] = display_text


def render(
    request: Request,
    name: str,
    auth: Auth | None,
    context: dict[str, Any] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    anon_token = None
    if auth:
        csrf_token = auth.session.csrf_token
    else:
        csrf_token = request.cookies.get(ANON_CSRF_COOKIE) or new_token()
        anon_token = csrf_token
    response = templates.TemplateResponse(
        request,
        name,
        {**(context or {}), "csrf_token": csrf_token, "user": auth.user if auth else None},
        status_code=status_code,
    )
    if anon_token:
        response.set_cookie(
            ANON_CSRF_COOKIE,
            anon_token,
            httponly=True,
            samesite="lax",
            secure=request.app.state.settings.cookie_secure,
        )
    return response
