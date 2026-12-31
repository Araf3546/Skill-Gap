from src.database.models import Role
from src.security.user_service import UserService
from tests.helpers import PASSWORD, register_and_login


PUBLIC_PAGES = ["/", "/login", "/register"]
PRIVATE_PAGES = ["/analyze", "/history", "/profile", "/results/1"]


def test_public_pages_render(client):
    for path in PUBLIC_PAGES:
        assert client.get(path).status_code == 200


def test_private_pages_redirect_when_logged_out(client):
    for path in PRIVATE_PAGES + ["/admin"]:
        response = client.get(path)
        assert response.status_code == 302
        assert response.headers["Location"].startswith("/login")


def test_private_pages_render_when_logged_in(client):
    register_and_login(client, "private-pages@example.com")
    for path in PRIVATE_PAGES:
        assert client.get(path).status_code == 200


def test_login_page_redirects_for_authenticated_user(client):
    register_and_login(client, "already-logged-in@example.com")
    response = client.get("/login")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/analyze")


def test_admin_page_forbidden_for_regular_user(client):
    register_and_login(client, "regular-page-user@example.com")
    response = client.get("/admin")
    assert response.status_code == 403
    assert b"permission" in response.data.lower()


def test_admin_page_renders_for_admin(client, app):
    with app.app_context():
        UserService().register(
            email="admin-page@example.com",
            password=PASSWORD,
            role=Role.ADMIN,
        )
    response = client.post(
        "/auth/login",
        json={"email": "admin-page@example.com", "password": PASSWORD},
    )
    assert response.status_code == 200
    assert client.get("/admin").status_code == 200


def test_unknown_browser_page_returns_html_404(client):
    response = client.get("/unknown")
    assert response.status_code == 404
    assert "text/html" in response.content_type


def test_unknown_api_route_returns_json_404(client):
    response = client.get("/api/unknown")
    assert response.status_code == 404
    assert response.get_json()["error"]
