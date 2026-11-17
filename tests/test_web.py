import re
from datetime import date
from pathlib import Path

from httpx import AsyncClient

from coach.web import i18n
from coach.web.routes import PRIVACY_SECTIONS
from coach.web.templating import ltr

TEMPLATES = Path(i18n.__file__).parent / "templates"
HEBREW = re.compile(r"[֐-׿]")
KEY_USE = re.compile(r"""\bt\(["']([a-z0-9_.]+)["']""")
# Keys built in templates from a prefix and a value; each family must be complete.
DYNAMIC_KEYS = {
    "weekday.": [str(d) for d in range(7)],
    "weekday.short.": [str(d) for d in range(7)],
    "status.": ["pending", "awaiting_confirmation", "sent", "ready_for_download"],
    "race.": ["5k", "10k", "half", "marathon", "other"],
    "review.flag.": ["acwr_high", "volume_spike", "low_adherence", "short_sleep"],
    "calendar.flash.": [
        "sent",
        "ready_for_download",
        "workout_not_supported_by_intervals",
        "intervals_auth_failed",
        "intervals_unavailable",
    ],
    "connections.sync.": ["queued", "failed", "none", "wait"],
    "connections.state.": ["active", "needs_reauth"],
    "workout.": ["easy", "long", "tempo", "intervals", "race"],
    "month.": [str(m) for m in range(1, 13)],
    "admin.garmin.": ["active", "needs_reauth"],
    "privacy.": [
        f"{section}.{part}"
        for section, count in PRIVACY_SECTIONS
        for part in ["title", *map(str, range(1, count + 1))]
    ],
}
NOT_HEBREW = {"step.repeat", "app.name"}  # a count and symbols; the Latin brand name


async def test_pages_are_hebrew_rtl(client: AsyncClient):
    html = (await client.get("/login")).text
    assert '<html lang="he" dir="rtl"' in html
    assert "bootstrap.rtl.min.css" in html
    assert "התחברות" in html


def test_templates_have_no_hard_coded_hebrew():
    for path in TEMPLATES.glob("*.html"):
        assert not HEBREW.search(path.read_text(encoding="utf-8")), path.name


def test_every_template_key_is_translated():
    catalog = i18n.load_catalog("he")
    for path in TEMPLATES.glob("*.html"):
        for key in KEY_USE.findall(path.read_text(encoding="utf-8")):
            if key.endswith("."):
                assert key in DYNAMIC_KEYS, f"{path.name}: unlisted dynamic key {key}"
                continue
            assert catalog.get(key), f"{path.name}: {key}"


def test_dynamic_key_families_are_complete():
    catalog = i18n.load_catalog("he")
    for prefix, values in DYNAMIC_KEYS.items():
        for value in values:
            assert catalog.get(prefix + value), prefix + value


def test_every_catalog_entry_has_hebrew():
    catalog = i18n.load_catalog("he")
    assert all(HEBREW.search(text) for key, text in catalog.items() if key not in NOT_HEBREW)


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
