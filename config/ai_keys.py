import os
from pathlib import Path

from openai import OpenAI


def _load_dotenv() -> None:
    """Load key-value pairs from .env into process env if not already set."""
    env_path = Path(__file__).resolve().parents[1] / ".env"
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _build_ai_keys() -> list[dict]:
    keys = []

    openai_key = os.getenv("OPENAI_API_KEY")
    if openai_key:
        keys.append(
            {
                "provider": "openai",
                "key": openai_key,
                "base_url": os.getenv("OPENAI_BASE_URL") or None,
                "model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
            }
        )

    gemini_key = os.getenv("GEMINI_API_KEY")
    if gemini_key:
        keys.append(
            {
                "provider": "gemini",
                "key": gemini_key,
                "base_url": os.getenv(
                    "GEMINI_BASE_URL",
                    "https://generativelanguage.googleapis.com/v1beta/openai/",
                ),
                "model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash"),
            }
        )

    return keys


_load_dotenv()
AI_KEYS = _build_ai_keys()


def get_ai_client() -> tuple:
    """
    Select a configured provider and return an
    (OpenAI-compatible client, model_name) tuple.
    """
    if not AI_KEYS:
        raise RuntimeError(
            "No AI keys found. Add OPENAI_API_KEY or GEMINI_API_KEY to .env"
        )

    # Prefer Gemini when configured, otherwise use first available provider.
    key_data = next((k for k in AI_KEYS if k["provider"] == "gemini"), AI_KEYS[0])

    client = OpenAI(
        api_key=key_data["key"],
        base_url=key_data["base_url"],  # None keeps the default OpenAI URL
    )

    return client, key_data["model"]
