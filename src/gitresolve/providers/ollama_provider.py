"""Ollama (local) AI provider."""

from __future__ import annotations

from typing import Any

from .base import AIProvider


class OllamaProvider(AIProvider):
    name = "ollama"

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        self.endpoint = config.get("endpoint", "http://localhost:11434")
        self.model = config.get("model", "llama3")

    def validate_config(self) -> tuple[bool, str]:
        import httpx

        try:
            r = httpx.get(f"{self.endpoint}/api/tags", timeout=5)
            if r.status_code != 200:
                return False, f"Ollama not responding at {self.endpoint}"
        except httpx.ConnectError:
            return False, (
                f"Cannot connect to Ollama at {self.endpoint}. "
                "Make sure Ollama is running: ollama serve"
            )
        return True, ""

    def resolve_conflict(self, messages: list[dict[str, str]]) -> dict[str, str]:
        import httpx

        # Convert to Ollama format
        ollama_messages = []
        for msg in messages:
            ollama_messages.append({
                "role": msg["role"],
                "content": msg["content"],
            })

        response = httpx.post(
            f"{self.endpoint}/api/chat",
            json={
                "model": self.model,
                "messages": ollama_messages,
                "stream": False,
                "options": {
                    "temperature": 0.2,
                },
            },
            timeout=120,
        )
        response.raise_for_status()

        data = response.json()
        self.last_input_tokens = data.get("prompt_eval_count", 0)
        self.last_output_tokens = data.get("eval_count", 0)

        raw_text = data.get("message", {}).get("content", "")
        return self._parse_response(raw_text)
