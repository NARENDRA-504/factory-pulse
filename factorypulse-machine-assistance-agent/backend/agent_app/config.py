import json
import os
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def _database_url() -> str:
    value = os.getenv("DATABASE_URL", "sqlite:///./data/machine_assistance.db")
    if value.startswith("sqlite:///") and not value.startswith("sqlite:////"):
        relative = value.removeprefix("sqlite:///")
        if relative and relative != ":memory:":
            path = (PROJECT_ROOT / relative).resolve()
            path.parent.mkdir(parents=True, exist_ok=True)
            return "sqlite:///" + path.as_posix()
    return value


DATABASE_URL = _database_url()
CORS_ORIGINS = [item.strip() for item in os.getenv(
    "CORS_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:5175,http://localhost:5175"
).split(",") if item.strip()]
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").strip().rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "").strip()
LLM_MODEL = os.getenv("LLM_MODEL", "").strip()


def api_keys() -> dict[str, str]:
    raw = os.getenv("AGENT_API_KEYS_JSON", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise RuntimeError("AGENT_API_KEYS_JSON must be a JSON object mapping tokens to roles.") from exc
    if not isinstance(parsed, dict) or any(
        not isinstance(token, str) or not token or role not in {"operator", "maintenance", "supervisor", "admin"}
        for token, role in parsed.items()
    ):
        raise RuntimeError("AGENT_API_KEYS_JSON must map non-empty tokens to supported roles.")
    return parsed
