"""Translation layer. Hebrew is the default; add a locale by adding a .po file."""

from datetime import date
from functools import lru_cache
from pathlib import Path

from babel.dates import format_date
from babel.messages.pofile import read_po

LOCALES_DIR = Path(__file__).parent / "locales"
DEFAULT_LOCALE = "he"


@lru_cache
def load_catalog(locale: str) -> dict[str, str]:
    with (LOCALES_DIR / f"{locale}.po").open("rb") as file:
        catalog = read_po(file, locale=locale)
    return {str(m.id): str(m.string) for m in catalog if m.id}


def t(key: str, locale: str = DEFAULT_LOCALE, **values: str) -> str:
    text = load_catalog(locale).get(key, key)
    return text.format(**values) if values else text


def format_day(day: date, locale: str = DEFAULT_LOCALE) -> str:
    return format_date(day, format="long", locale=locale)
