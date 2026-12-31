import json
import os
from pathlib import Path
import tempfile
import uuid
import sys

import pytest
from fastapi.testclient import TestClient

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "backend"))
_test_db = Path(tempfile.gettempdir()) / f"machine-agent-tests-{uuid.uuid4().hex}.db"
os.environ["DATABASE_URL"] = "sqlite:///" + _test_db.as_posix()
os.environ["AGENT_API_KEYS_JSON"] = json.dumps({
    "operator-test-token": "operator",
    "maintenance-test-token": "maintenance",
    "supervisor-test-token": "supervisor",
    "admin-test-token": "admin",
})
os.environ["LLM_BASE_URL"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["LLM_MODEL"] = ""

from agent_app.db import SessionLocal  # noqa: E402
from agent_app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def operator_headers():
    return {"Authorization": "Bearer operator-test-token"}


@pytest.fixture
def maintenance_headers():
    return {"Authorization": "Bearer maintenance-test-token"}


@pytest.fixture
def supervisor_headers():
    return {"Authorization": "Bearer supervisor-test-token"}


@pytest.fixture
def admin_headers():
    return {"Authorization": "Bearer admin-test-token"}


@pytest.fixture
def db_session():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
