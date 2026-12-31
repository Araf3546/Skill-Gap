"""
Shared pytest fixtures using a per-test in-memory SQLite database.
"""
import pytest

from app import create_app
from src.database.models import db as _db
from tests import helpers


@pytest.fixture
def app():
    flask_app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SECRET_KEY": "test-session-secret-with-at-least-32-bytes",
            "JWT_SECRET_KEY": "test-jwt-secret-with-at-least-32-bytes-long",
            "WTF_CSRF_ENABLED": False,
            "SESSION_COOKIE_SECURE": False,
        },
        create_tables=False,
    )

    with flask_app.app_context():
        _db.create_all()

    yield flask_app

    with flask_app.app_context():
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def fake_pipeline(monkeypatch):
    from src.services import pipeline

    monkeypatch.setattr(
        pipeline,
        "get_resume_processor",
        lambda: helpers.FakeResumeProcessor(),
    )
    monkeypatch.setattr(
        pipeline,
        "get_job_processor",
        lambda: helpers.FakeJobProcessor(),
    )
    monkeypatch.setattr(
        pipeline,
        "get_orchestrator",
        lambda: helpers.FakeOrchestrator(),
    )