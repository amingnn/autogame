"""Pure-stdlib .env loader and ${VAR} config placeholder expansion."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-(.*?))?\}")


def _strip_quotes(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        inner = value[1:-1]
        if value[0] == '"':
            inner = (
                inner.replace(r"\n", "\n")
                .replace(r"\r", "\r")
                .replace(r"\t", "\t")
                .replace(r"\"", '"')
            )
        return inner
    return value


def parse_dotenv_text(text: str) -> dict[str, str]:
    """Parse KEY=VALUE pairs from .env content."""
    result: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = raw_val.strip()
        # Strip trailing unquoted inline comment
        if val and val[0] not in ("'", '"') and " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        result[key] = _strip_quotes(val)
    return result


def load_dotenv(path: Path | str | None = None, *, override: bool = False) -> dict[str, str]:
    """Load environment variables from a .env file into os.environ.

    Existing process environment variables take precedence unless override=True
    (important so Docker -e overrides .env).
    """
    if path is None:
        env_override = os.environ.get("AUTOGAME_ENV_FILE")
        if env_override:
            target = Path(env_override)
        else:
            target = Path(__file__).resolve().parent.parent / ".env"
    else:
        target = Path(path)

    if not target.is_file():
        return {}

    parsed = parse_dotenv_text(target.read_text(encoding="utf-8"))
    for key, val in parsed.items():
        if override or key not in os.environ:
            os.environ[key] = val
    return parsed


def expand_env_vars(value: Any, env: Mapping[str, str] | None = None) -> Any:
    """Recursively expand ${VAR} and ${VAR:-default} in strings, lists, and dicts."""
    source = os.environ if env is None else env

    if isinstance(value, str):
        def _replace(match: re.Match[str]) -> str:
            var_name = match.group(1)
            default = match.group(2)
            env_val = source.get(var_name)
            if env_val is not None and env_val != "":
                return env_val
            if default is not None:
                return default
            return ""

        return _ENV_PATTERN.sub(_replace, value)

    if isinstance(value, list):
        return [expand_env_vars(item, source) for item in value]

    if isinstance(value, dict):
        return {k: expand_env_vars(v, source) for k, v in value.items()}

    return value
