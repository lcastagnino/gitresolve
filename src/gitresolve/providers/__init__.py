"""AI provider registry."""

from __future__ import annotations

from typing import Any

from .base import AIProvider


_PROVIDERS: dict[str, str] = {
    "claude": "gitresolve.providers.anthropic_provider.ClaudeProvider",
    "openai": "gitresolve.providers.openai_provider.OpenAIProvider",
    "ollama": "gitresolve.providers.ollama_provider.OllamaProvider",
    "gemini": "gitresolve.providers.gemini_provider.GeminiProvider",
}


def get_provider(name: str, config: dict[str, Any]) -> AIProvider:
    """Get an AI provider instance by name."""
    if name not in _PROVIDERS:
        available = ", ".join(_PROVIDERS.keys())
        raise ValueError(f"Unknown provider '{name}'. Available: {available}")

    module_path, class_name = _PROVIDERS[name].rsplit(".", 1)

    import importlib
    module = importlib.import_module(module_path)
    provider_class = getattr(module, class_name)
    return provider_class(config)


def list_providers() -> list[str]:
    """List available provider names."""
    return list(_PROVIDERS.keys())


__all__ = ["AIProvider", "get_provider", "list_providers"]
