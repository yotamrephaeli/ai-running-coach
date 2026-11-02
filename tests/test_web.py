import re
from datetime import date
from pathlib import Path

from httpx import AsyncClient

from coach.web import i18n
from coach.web.templating import ltr

TEMPLATES = Path(i18n.__file__).parent / "templates"
HEBREW = re.compile(r"[֐-׿]")
KEY_USE = re.compile(r't\("([a-z_.]+)"')


async def test_pages_are_hebrew_rtl(client: AsyncClient):
    html = (await client.get("/login")).text
    assert '<html lang="he" dir="rtl">' in html
    assert "bootstrap.rtl.min.css" in html
    assert "התחברות" in html


def test_templates_have_no_hard_coded_hebrew():
    for path in TEMPLATES.glob("*.html"):
        assert not HEBREW.search(path.read_text(encoding="utf-8")), path.name


def test_every_template_key_is_translated():
    catalog = i18n.load_catalog("he")
    for path in TEMPLATES.glob("*.html"):
        for key in KEY_USE.findall(path.read_text(encoding="utf-8")):
            assert catalog.get(key), f"{path.name}: {key}"


def test_every_catalog_entry_has_hebrew():
    assert all(HEBREW.search(text) for text in i18n.load_catalog("he").values())


def test_interpolation():
    assert i18n.t("dashboard.greeting", name="נועה") == "שלום, נועה"


def test_hebrew_date():
    assert "בנובמבר" in i18n.format_day(date(2026, 11, 2))


def test_ltr_filter_escapes_and_isolates():
    assert str(ltr("5:10")) == '<bdi dir="ltr">5:10</bdi>'
    assert "<script>" not in str(ltr("<script>"))


async def test_security_headers(client: AsyncClient):
    headers = (await client.get("/login")).headers
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"


async def test_not_found_is_hebrew(client: AsyncClient):
    response = await client.get("/nope")
    assert response.status_code == 404
    assert "הדף לא נמצא" in response.text


async def test_healthz(client: AsyncClient):
    assert (await client.get("/healthz")).json() == {"status": "ok"}
