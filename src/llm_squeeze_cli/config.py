from __future__ import annotations

import json
import os
from pathlib import Path

from dotenv import find_dotenv, load_dotenv


DEFAULT_MODEL = "gpt-4.1-mini"
DEFAULT_MAX_INPUT_TOKENS = 120000
DEFAULT_MAX_RECOMPRESS_ATTEMPTS = 3
DEFAULT_ENV_FILE = ".env"
DEFAULT_DISABLE_THINKING = True

ENV_TEMPLATE = """# llm-squeeze-cli configuration
# Fill in the values you want to persist. CLI flags override these values.

OPENAI_API_KEY=
OPENAI_BASE_URL=

LLM_SQUEEZE_MODEL=gpt-4.1-mini
LLM_SQUEEZE_MAX_INPUT_TOKENS=120000
LLM_SQUEEZE_MAX_RECOMPRESS_ATTEMPTS=3

# Optional default compression preferences
LLM_SQUEEZE_TARGET_TOKENS=
LLM_SQUEEZE_PRESERVE_FOCUS=
"""


def load_runtime_env() -> str | None:
    env_path = find_dotenv(filename=DEFAULT_ENV_FILE, usecwd=True)
    if env_path:
        load_dotenv(env_path, override=False)
        return env_path
    return None


def init_env_file(target_dir: Path, *, force: bool = False) -> Path:
    env_path = target_dir / DEFAULT_ENV_FILE
    if env_path.exists() and not force:
        raise FileExistsError(f"{env_path} already exists")
    env_path.write_text(ENV_TEMPLATE, encoding="utf-8")
    return env_path


def _get_int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"environment variable {name} must be an integer") from exc


def get_default_model() -> str:
    return os.getenv("LLM_SQUEEZE_MODEL", DEFAULT_MODEL)


def get_default_max_input_tokens() -> int:
    return _get_int_env("LLM_SQUEEZE_MAX_INPUT_TOKENS", DEFAULT_MAX_INPUT_TOKENS)


def get_default_max_recompress_attempts() -> int:
    return _get_int_env("LLM_SQUEEZE_MAX_RECOMPRESS_ATTEMPTS", DEFAULT_MAX_RECOMPRESS_ATTEMPTS)


def get_default_target_tokens() -> int | None:
    raw = os.getenv("LLM_SQUEEZE_TARGET_TOKENS")
    if raw is None or raw.strip() == "":
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError("environment variable LLM_SQUEEZE_TARGET_TOKENS must be an integer") from exc


def get_default_preserve_focus() -> str | None:
    raw = os.getenv("LLM_SQUEEZE_PRESERVE_FOCUS")
    if raw is None or raw.strip() == "":
        return None
    return raw


def build_missing_config_message() -> str:
    return (
        "OPENAI_API_KEY is required. Configure it in a .env file or pass --api-key. "
        "You can run 'llm-squeeze-cli --init-config' to create a .env template in the current directory."
    )


def get_effective_config() -> dict[str, object]:
    api_key = os.getenv("OPENAI_API_KEY")
    return {
        "model": get_default_model(),
        "max_input_tokens": get_default_max_input_tokens(),
        "max_recompress_attempts": get_default_max_recompress_attempts(),
        "target_tokens": get_default_target_tokens(),
        "preserve_focus": get_default_preserve_focus(),
        "base_url": os.getenv("OPENAI_BASE_URL") or None,
        "openai_api_key_configured": bool(api_key),
    }


def format_effective_config() -> str:
    return json.dumps(get_effective_config(), ensure_ascii=False, indent=2)