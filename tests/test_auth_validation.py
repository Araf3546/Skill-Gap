import pytest

from src.database.models import User
from src.security.two_factor import TwoFactorService
from src.security.user_service import UserService
from tests.helpers import PASSWORD, register_and_login


@pytest.mark.parametrize("payload", [
    {},
    {"email": "nope", "password": PASSWORD},
    {"email": "a@b.co", "password": "short"},
    {"email": "a@b.co", "password": "x" * 73},
    {"email": 123, "password": PASSWORD},
])
def test_registration_rejects_bad_input(client, payload):
    response = client.post("/auth/register", json=payload)
    assert response.status_code == 400
    assert response.get_json()["error"]


def test_non_json_registration_returns_400(client):
    response = client.post("/auth/register", data="hello")
    assert response.status_code == 400


def test_non_object_json_registration_returns_400(client):
    response = client.post("/auth/register", json=["not", "an", "object"])
    assert response.status_code == 400


def test_duplicate_registration_returns_conflict(client):
    payload = {"email": "duplicate@example.com", "password": PASSWORD}
    assert client.post("/auth/register", json=payload).status_code == 201
    assert client.post("/auth/register", json=payload).status_code == 409


def test_login_requires_both_fields(client):
    assert client.post("/auth/login", json={"email": "a@b.co"}).status_code == 400


def test_non_object_json_login_returns_400(client):
    response = client.post("/auth/login", json=["not", "an", "object"])
    assert response.status_code == 400


def test_2fa_verify_requires_pending_login(client):
    response = client.post("/auth/verify-2fa", json={"code": "123456"})
    assert response.status_code == 400


def test_banned_user_loses_active_session(client, app, fake_pipeline):
    register_and_login(client, "ban-api@example.com")
    assert client.get("/api/analyses").status_code == 200
    with app.app_context():
        UserService().ban_user(User.query.one().id)
    assert client.get("/api/analyses").status_code == 401


def test_cannot_overwrite_existing_2fa_secret(client, app):
    register_and_login(client, "2fa-on@example.com")
    with app.app_context():
        user = User.query.one()
        service = TwoFactorService()
        setup = service.setup_2fa(user, "2fa-on@example.com")
        import pyotp
        assert service.confirm_and_enable(user, pyotp.TOTP(setup["secret"]).now())
    assert client.post("/auth/setup-2fa").status_code == 409


def test_pending_2fa_expires(client, app, monkeypatch):
    import src.web.routes.auth_routes as auth_routes

    register_and_login(client, "2fa-expire@example.com")
    with app.app_context():
        user = User.query.one()
        service = TwoFactorService()
        setup = service.setup_2fa(user, "2fa-expire@example.com")
        import pyotp
        assert service.confirm_and_enable(user, pyotp.TOTP(setup["secret"]).now())
    assert client.post(
        "/auth/logout",
    ).status_code == 200

    assert client.post(
        "/auth/login",
        json={"email": "2fa-expire@example.com", "password": PASSWORD},
    ).get_json()["requires_2fa"]
    monkeypatch.setattr(auth_routes.time, "time", lambda: 10_000)
    response = client.post("/auth/verify-2fa", json={"code": "123456"})
    assert response.status_code == 400
    assert "expired" in response.get_json()["error"].lower()
