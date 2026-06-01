"""OpenAI AI provider."""

from __future__ import annotations

from typing import Any

from .base import AIProvider


class OpenAIProvider(AIProvider):
    name = "openai"

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.api_key = config.get("api_key", "")
        self.model = config.get("model", "gpt-4o")

    def validate_config(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, (
                "OpenAI API key not configured. "
                "Set OPENAI_API_KEY env var or run: gitresolve config set providers.openai.api_key <key>"
            )
        return True, ""

    def resolve_conflict(self, messages: list[dict[str, str]]) -> dict[str, str]:
        from openai import OpenAI

        client = OpenAI(api_key=self.api_key)

        def _call():
            return client.chat.completions.create(
                model=self.model,
                messages=messages,  # type: ignore[arg-type]
                max_tokens=2048,
                temperature=0.2,
            )

        response = self._call_with_retry(_call)

        if response.usage:
            self.last_input_tokens = response.usage.prompt_tokens or 0
            self.last_output_tokens = response.usage.completion_tokens or 0

        raw_text = response.choices[0].message.content or ""
        return self._parse_response(raw_text)
