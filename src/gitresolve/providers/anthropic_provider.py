"""Claude (Anthropic) AI provider."""

from __future__ import annotations

from typing import Any

from .base import AIProvider


class ClaudeProvider(AIProvider):
    name = "claude"

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.api_key = config.get("api_key", "")
        self.model = config.get("model", "claude-sonnet-4-20250514")

    def validate_config(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, (
                "Anthropic API key not configured. "
                "Set ANTHROPIC_API_KEY env var or run: gitresolve config set providers.claude.api_key <key>"
            )
        return True, ""

    def resolve_conflict(self, messages: list[dict[str, str]]) -> dict[str, str]:
        import anthropic

        client = anthropic.Anthropic(api_key=self.api_key)

        # Separate system message from user messages
        system_msg = ""
        user_messages = []
        for msg in messages:
            if msg["role"] == "system":
                system_msg = msg["content"]
            else:
                user_messages.append(msg)

        def _call():
            return client.messages.create(
                model=self.model,
                max_tokens=2048,
                system=system_msg,
                messages=user_messages,
            )

        response = self._call_with_retry(_call)

        self.last_input_tokens = getattr(response.usage, "input_tokens", 0)
        self.last_output_tokens = getattr(response.usage, "output_tokens", 0)

        raw_text = response.content[0].text
        return self._parse_response(raw_text)
