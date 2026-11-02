"""Keeps numbers, paces and times readable inside Hebrew text."""

import re

_NUMBERS = re.compile(r"\d+(?:[:.,/-]\d+)*")  # same pattern as static/chat.js
_LRI = "⁦"
_PDI = "⁩"


def isolate_numbers(text: str) -> str:
    return _NUMBERS.sub(lambda m: f"{_LRI}{m.group()}{_PDI}", text)
