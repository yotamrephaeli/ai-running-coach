"""A scripted LLM. Each script entry is one model response."""

from typing import Any

from coach.ai.llm_client import FinalTurn, LLMError, TextDelta, Usage


def text_turn(text: str, stop_reason: str = "end_turn") -> FinalTurn:
    return FinalTurn(
        [{"type": "text", "text": text}],
        stop_reason,
        Usage(input_tokens=100, output_tokens=20),
    )


def tool_turn(name: str, tool_input: dict[str, Any], tool_id: str = "t1") -> FinalTurn:
    block = {"type": "tool_use", "id": tool_id, "name": name, "input": tool_input}
    return FinalTurn([block], "tool_use", Usage(input_tokens=100, output_tokens=20))


class FakeLLM:
    model = "claude-opus-5-5"

    def __init__(self, *script: FinalTurn | Exception) -> None:
        self.script = list(script)
        self.calls: list[dict[str, Any]] = []
        self.summaries = 0

    async def stream(self, system, messages, tools):
        self.calls.append({"system": system, "messages": list(messages), "tools": tools})
        turn = self.script.pop(0)
        if isinstance(turn, Exception):
            raise turn
        if turn.text:
            yield TextDelta(turn.text)
        yield turn

    async def complete(self, system: str, prompt: str):
        self.summaries += 1
        return "סיכום", Usage(input_tokens=10, output_tokens=5)


def failing() -> LLMError:
    return LLMError("APIConnectionError")
