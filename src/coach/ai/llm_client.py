"""The only module that talks to the LLM provider."""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

import anthropic

from coach.core.config import Settings

logger = logging.getLogger(__name__)

# USD per million tokens: input, output, cache read. Cache writes cost 1.25x input.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
CACHE_WRITE_FACTOR = 1.25
FALLBACK_BETA = "server-side-fallback-2026-07-01"
SUMMARY_MAX_TOKENS = 1024


class LLMError(Exception):
    """The provider failed. Never carries message content."""


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            self.input_tokens + other.input_tokens,
            self.output_tokens + other.output_tokens,
            self.cache_read_tokens + other.cache_read_tokens,
            self.cache_write_tokens + other.cache_write_tokens,
        )


def cost_usd(model: str, usage: Usage) -> float:
    price = PRICES.get(model)
    if price is None:
        logger.warning("no price known for model %s", model)
        return 0.0
    input_price, output_price, cache_read_price = price
    total = (
        usage.input_tokens * input_price
        + usage.output_tokens * output_price
        + usage.cache_read_tokens * cache_read_price
        + usage.cache_write_tokens * input_price * CACHE_WRITE_FACTOR
    )
    return total / 1_000_000


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class FinalTurn:
    content: list[dict[str, Any]]
    stop_reason: str | None
    usage: Usage = field(default_factory=Usage)

    @property
    def tool_uses(self) -> list[dict[str, Any]]:
        return [block for block in self.content if block.get("type") == "tool_use"]

    @property
    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")


class LLMClient(Protocol):
    model: str

    def stream(
        self,
        system: list[str],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[TextDelta | FinalTurn]: ...

    async def complete(self, system: str, prompt: str) -> tuple[str, Usage]: ...


def _usage(raw: Any) -> Usage:
    return Usage(
        input_tokens=raw.input_tokens or 0,
        output_tokens=raw.output_tokens or 0,
        cache_read_tokens=getattr(raw, "cache_read_input_tokens", 0) or 0,
        cache_write_tokens=getattr(raw, "cache_creation_input_tokens", 0) or 0,
    )


class AnthropicLLMClient:
    def __init__(self, settings: Settings) -> None:
        if settings.anthropic_api_key is None:
            raise ValueError("ANTHROPIC_API_KEY is not configured")
        self.model = settings.anthropic_model
        self._max_tokens = settings.llm_max_output_tokens
        self._effort = settings.llm_effort
        self._client = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value()
        )

    async def stream(
        self,
        system: list[str],
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> AsyncIterator[TextDelta | FinalTurn]:
        """`system[0]` is stable and cached; later parts may change per request."""
        blocks: list[dict[str, Any]] = [
            {"type": "text", "text": system[0], "cache_control": {"type": "ephemeral"}},
            *({"type": "text", "text": part} for part in system[1:]),
        ]
        try:
            async with self._client.beta.messages.stream(
                model=self.model,
                max_tokens=self._max_tokens,
                system=blocks,  # type: ignore[arg-type]
                messages=messages,  # type: ignore[arg-type]
                tools=tools,  # type: ignore[arg-type]
                output_config={"effort": self._effort},
                betas=[FALLBACK_BETA],
                extra_body={"fallbacks": "default"},
            ) as stream:
                async for event in stream:
                    if event.type == "text":
                        yield TextDelta(event.text)
                final = await stream.get_final_message()
        except anthropic.APIError as error:
            logger.warning("LLM request failed: %s", type(error).__name__)
            raise LLMError(type(error).__name__) from error
        content = [block.model_dump(mode="json", exclude_none=True) for block in final.content]
        yield FinalTurn(content, final.stop_reason, _usage(final.usage))

    async def complete(self, system: str, prompt: str) -> tuple[str, Usage]:
        try:
            message = await self._client.messages.create(
                model=self.model,
                max_tokens=SUMMARY_MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": "low"},
            )
        except anthropic.APIError as error:
            logger.warning("LLM request failed: %s", type(error).__name__)
            raise LLMError(type(error).__name__) from error
        text = "".join(block.text for block in message.content if block.type == "text")
        return text, _usage(message.usage)
