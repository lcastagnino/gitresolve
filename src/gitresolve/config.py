"""Configuration management for gitresolve."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:
    try:
        import tomllib
    except ModuleNotFoundError:
        import tomli as tomllib  # type: ignore[no-redef]

import tomli_w

CONFIG_DIR = Path.home() / ".gitresolve"
CONFIG_FILE = CONFIG_DIR / "config.toml"

DEFAULTS: dict[str, Any] = {
    "general": {
        "provider": "claude",
        "context_lines": 10,
        "auto_stage": False,
        "editor": "",
    },
    "providers": {
        "claude": {
            "api_key": "",
            "model": "claude-sonnet-4-20250514",
        },
        "openai": {
            "api_key": "",
            "model": "gpt-4o",
        },
        "ollama": {
            "endpoint": "http://localhost:11434",
            "model": "llama3",
        },
        "gemini": {
            "api_key": "",
            "model": "gemini-2.5-flash",
        },
    },
}

# Environment variable mappings
ENV_MAPPINGS = {
    "GITRESOLVE_PROVIDER": ("general", "provider"),
    "ANTHROPIC_API_KEY": ("providers", "claude", "api_key"),
    "OPENAI_API_KEY": ("providers", "openai", "api_key"),
    "OLLAMA_ENDPOINT": ("providers", "ollama", "endpoint"),
    "GOOGLE_API_KEY": ("providers", "gemini", "api_key"),
    "GEMINI_API_KEY": ("providers", "gemini", "api_key"),
}


class Config:
    """Configuration loaded with precedence: defaults < file < env < CLI."""

    def __init__(self) -> None:
        self._data: dict[str, Any] = _deep_copy(DEFAULTS)
        self._load_file()
        self._apply_env()

    def _load_file(self) -> None:
        if CONFIG_FILE.exists():
            with open(CONFIG_FILE, "rb") as f:
                file_data = tomllib.load(f)
            _deep_merge(self._data, file_data)

    def _apply_env(self) -> None:
        for env_var, path in ENV_MAPPINGS.items():
            value = os.environ.get(env_var)
            if value:
                _set_nested(self._data, path, value)

    def get(self, *keys: str) -> Any:
        """Get a config value by nested keys. e.g. config.get('general', 'provider')"""
        obj = self._data
        for key in keys:
            if isinstance(obj, dict):
                obj = obj.get(key)
            else:
                return None
            if obj is None:
                return None
        return obj

    def set(self, *keys_and_value: Any) -> None:
        """Set a config value. Last arg is the value, rest are keys."""
        *keys, value = keys_and_value
        _set_nested(self._data, tuple(keys), value)

    @property
    def provider_name(self) -> str:
        return self.get("general", "provider") or "claude"

    @property
    def context_lines(self) -> int:
        return int(self.get("general", "context_lines") or 10)

    @property
    def auto_stage(self) -> bool:
        return bool(self.get("general", "auto_stage"))

    def provider_config(self, name: str | None = None) -> dict[str, Any]:
        """Get config dict for a specific provider."""
        name = name or self.provider_name
        return dict(self.get("providers", name) or {})

    def save(self) -> None:
        """Write current config to disk."""
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_FILE, "wb") as f:
            tomli_w.dump(self._data, f)

    @classmethod
    def create_default(cls) -> Config:
        """Create and save a default config file."""
        config = cls()
        config.save()
        return config


def _deep_copy(d: dict) -> dict:
    result = {}
    for k, v in d.items():
        if isinstance(v, dict):
            result[k] = _deep_copy(v)
        else:
            result[k] = v
    return result


def _deep_merge(base: dict, override: dict) -> None:
    """Merge override into base, recursively."""
    for key, value in override.items():
        if key in base and isinstance(base[key], dict) and isinstance(value, dict):
            _deep_merge(base[key], value)
        else:
            base[key] = value


def _set_nested(d: dict, keys: tuple, value: Any) -> None:
    """Set a value in a nested dict by key path."""
    for key in keys[:-1]:
        if key not in d or not isinstance(d[key], dict):
            d[key] = {}
        d = d[key]
    d[keys[-1]] = value
