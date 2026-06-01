"""Abstract base class for AI providers."""

from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from typing import Any


def _extract_retry_after(err_str: str) -> float | None:
    """Extract retry-after seconds from error message if present."""
    # Look for patterns like "retry after 30s" or "retry-after: 30"
    m = re.search(r"retry[_\s-]?after[:\s]*(\d+(?:\.\d+)?)", err_str, re.IGNORECASE)
    if m:
        return float(m.group(1))
    return None


def _is_rate_limit_error(err: Exception) -> bool:
    """Detect if an exception is a rate limit / 429."""
    err_str = str(err).lower()
    return (
        "429" in err_str
        or "rate_limit" in err_str
        or "rate limit" in err_str
        or "too many requests" in err_str
    )


class AIProvider(ABC):
    """Base class for AI conflict resolution providers."""

    name: str = "base"
    last_input_tokens: int = 0
    last_output_tokens: int = 0

    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config

    def _call_with_retry(self, fn, max_retries: int = 3):
        """Call fn() with automatic retry on rate limits.

        Backoff: 20s, 45s, 90s (or retry-after if specified in error).
        """
        last_err = None
        for attempt in range(max_retries):
            try:
                return fn()
            except Exception as e:
                last_err = e
                if not _is_rate_limit_error(e):
                    raise
                if attempt >= max_retries - 1:
                    break
                # Compute wait time
                retry_after = _extract_retry_after(str(e))
                if retry_after is None:
                    retry_after = (attempt + 1) * 25  # 25, 50, 75s
                time.sleep(retry_after)
        if last_err:
            raise last_err

    @abstractmethod
    def resolve_conflict(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        """Send messages to AI and return parsed resolution.

        Returns:
            dict with keys: resolved_code, explanation, confidence,
            ours_intent, theirs_intent, conflict_reason, risk_areas, recommendation
        """
        ...

    @abstractmethod
    def validate_config(self) -> tuple[bool, str]:
        """Check that required config is present.

        Returns:
            (is_valid, error_message)
        """
        ...

    def _parse_response(self, raw_text: str) -> dict[str, Any]:
        """Parse AI response JSON, with fallback extraction.

        Accepts any dict — doesn't require specific fields, since different
        prompts (analyze vs combine vs summary) have different schemas.
        """
        import json
        import re

        # Strategy 1: strip markdown code fences and parse
        cleaned = raw_text.strip()
        # Remove ```json or ``` prefix
        cleaned = re.sub(r"^```(?:json|JSON)?\s*\n?", "", cleaned)
        # Remove trailing ```
        cleaned = re.sub(r"\n?```\s*$", "", cleaned)
        cleaned = cleaned.strip()

        # Try to parse as JSON
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass

        # Strategy 2: find the outermost { ... } block
        try:
            first_brace = cleaned.index("{")
            # Walk from the end to find matching closing brace
            depth = 0
            last_close = -1
            in_string = False
            escape = False
            for i in range(first_brace, len(cleaned)):
                ch = cleaned[i]
                if escape:
                    escape = False
                    continue
                if ch == "\\":
                    escape = True
                    continue
                if ch == '"':
                    in_string = not in_string
                    continue
                if in_string:
                    continue
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        last_close = i
                        break

            if last_close > first_brace:
                json_str = cleaned[first_brace : last_close + 1]
                parsed = json.loads(json_str)
                if isinstance(parsed, dict):
                    return parsed
        except (ValueError, json.JSONDecodeError):
            pass

        # Strategy 3: naive first { ... last } as fallback
        try:
            first_brace = raw_text.index("{")
            last_brace = raw_text.rindex("}")
            json_str = raw_text[first_brace : last_brace + 1]
            parsed = json.loads(json_str)
            if isinstance(parsed, dict):
                return parsed
        except (ValueError, json.JSONDecodeError):
            pass

        # Strategy 4: regex extraction of key fields (may be incomplete)
        result: dict[str, Any] = {}

        def _extract(key_variants: list[str], pattern_suffix: str = r'"((?:[^"\\]|\\.)*)"') -> str | None:
            for k in key_variants:
                m = re.search(rf'"{k}"\s*:\s*{pattern_suffix}', raw_text, re.DOTALL)
                if m:
                    try:
                        return m.group(1).encode().decode("unicode_escape")
                    except UnicodeDecodeError:
                        return m.group(1)
            return None

        code = _extract(["codigo_mergeado", "resolved_code"])
        if code is not None:
            result["codigo_mergeado"] = code
        expl = _extract(["explicacion", "explanation"])
        if expl is not None:
            result["explicacion"] = expl
        intencion_a = _extract(["intencion_actual", "ours_intent"])
        if intencion_a is not None:
            result["intencion_actual"] = intencion_a
        intencion_e = _extract(["intencion_entrante", "theirs_intent"])
        if intencion_e is not None:
            result["intencion_entrante"] = intencion_e
        razon = _extract(["razon_conflicto", "conflict_reason"])
        if razon is not None:
            result["razon_conflicto"] = razon

        conf_m = re.search(r'"(?:confianza|confidence)"\s*:\s*"(alta|media|baja|high|medium|low)"', raw_text)
        if conf_m:
            result["confianza"] = conf_m.group(1)

        rec_m = re.search(r'"(?:recomendacion|recommendation)"\s*:\s*"(combinar|preferir_actual|preferir_entrante|manual|combine|prefer_ours|prefer_theirs)"', raw_text)
        if rec_m:
            result["recomendacion"] = rec_m.group(1)

        if result:
            return result

        raise ValueError(f"No se pudo parsear la respuesta de la IA:\n{raw_text[:500]}")
