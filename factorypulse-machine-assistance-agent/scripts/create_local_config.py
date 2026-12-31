import json
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"
TOKENS_PATH = ROOT / ".local" / "local-dev-tokens.json"
ROLES = ("operator", "maintenance", "supervisor", "admin")


def main() -> None:
    if ENV_PATH.exists():
        raise SystemExit(".env already exists. Back it up and remove it manually before rotating credentials.")
    TOKENS_PATH.parent.mkdir(parents=True, exist_ok=True)
    role_tokens = {role: secrets.token_urlsafe(32) for role in ROLES}
    token_roles = {token: role for role, token in role_tokens.items()}
    database_password = secrets.token_urlsafe(32)
    ENV_PATH.write_text(
        "DATABASE_URL=sqlite:///./data/machine_assistance.db\n"
        f"AGENT_API_KEYS_JSON={json.dumps(token_roles, separators=(',', ':'))}\n"
        "POSTGRES_USER=machine_agent\n"
        f"POSTGRES_PASSWORD={database_password}\n"
        "CORS_ORIGINS=http://127.0.0.1:5173,http://localhost:5173,http://127.0.0.1:5175,http://localhost:5175\n",
        encoding="utf-8",
    )
    TOKENS_PATH.write_text(json.dumps(role_tokens, indent=2) + "\n", encoding="utf-8")
    print("Created local-only .env and .local/local-dev-tokens.json.")
    print("Select a role in the UI and copy its token from the ignored local token file.")
    print("Do not commit either file or use these development tokens in a deployed environment.")


if __name__ == "__main__":
    main()
