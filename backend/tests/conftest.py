import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

TEST_DB = Path(__file__).parent / "test_super_todo.db"
os.environ["SUPER_TODO_DATABASE_URL"] = f"sqlite:///{TEST_DB}"
os.environ["SUPER_TODO_REMINDER_POLL_SECONDS"] = "3600"
os.environ["SUPER_TODO_AGENT_ENABLED"] = "false"
os.environ["SUPER_TODO_CONNECTOR_POLL_SECONDS"] = "3600"

from app.database import SessionLocal, initialize_database  # noqa: E402
from app.main import app  # noqa: E402
from app.models import (  # noqa: E402
    AppSetting,
    IntegrationConfig,
    SessionEvent,
    Task,
    TaskSession,
    TaskSource,
)
from app.services import seed_initial_state  # noqa: E402


@pytest.fixture(autouse=True)
def reset_database():
    initialize_database()
    with SessionLocal() as db:
        db.execute(delete(SessionEvent))
        db.execute(delete(TaskSession))
        db.execute(delete(TaskSource))
        db.execute(delete(Task))
        db.execute(delete(IntegrationConfig))
        db.execute(delete(AppSetting))
        db.commit()
        seed_initial_state(db)
    yield


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture(scope="session", autouse=True)
def cleanup_database():
    yield
    for suffix in ("", "-wal", "-shm"):
        path = Path(f"{TEST_DB}{suffix}")
        if path.exists():
            path.unlink()
