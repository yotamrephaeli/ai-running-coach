"""Prepares coach text for display: readable numbers inside Hebrew, no stray Markdown."""

import re

_NUMBERS = re.compile(r"\d+(?:[:.,/-]\d+)*")  # same pattern as static/chat.js
_BOLD = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)  # same pattern as static/chat.js
_LRI = "⁦"
_PDI = "⁩"


def isolate_numbers(text: str) -> str:
    return _NUMBERS.sub(lambda m: f"{_LRI}{m.group()}{_PDI}", text)


def display_text(text: str) -> str:
    """The chat shows plain text, so bold markers the model may still add are dropped."""
    return isolate_numbers(_BOLD.sub(r"\1", text))
