"""Google Gemini AI provider."""

from __future__ import annotations

from typing import Any

from .base import AIProvider


class GeminiProvider(AIProvider):
    name = "gemini"

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.api_key = config.get("api_key", "")
        self.model = config.get("model", "gemini-2.5-flash")

    def validate_config(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, (
                "Google API key no configurada. "
                "Set GOOGLE_API_KEY o GEMINI_API_KEY env var, o ejecuta: "
                "gitresolve config set providers.gemini.api_key <key>"
            )
        return True, ""

    def resolve_conflict(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        from google import genai

        client = genai.Client(api_key=self.api_key)

        # Separate system message from user messages
        system_instruction = ""
        contents = []
        for msg in messages:
            if msg["role"] == "system":
                system_instruction = msg["content"]
            else:
                contents.append(msg["content"])

        user_content = "\n".join(contents)

        def _call():
            return client.models.generate_content(
                model=self.model,
                contents=user_content,
                config=genai.types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=0.2,
                    max_output_tokens=2048,
                ),
            )

        response = self._call_with_retry(_call)

        # Track tokens
        if hasattr(response, "usage_metadata") and response.usage_metadata:
            self.last_input_tokens = getattr(response.usage_metadata, "prompt_token_count", 0) or 0
            self.last_output_tokens = getattr(response.usage_metadata, "candidates_token_count", 0) or 0

        raw_text = response.text or ""
        return self._parse_response(raw_text)
