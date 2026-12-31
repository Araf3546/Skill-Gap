from src.database.models import Role, SkillFeedback
from src.security.user_service import UserService
from tests.helpers import PASSWORD, analyze, register_and_login


def _start(client, email="feedback@example.com"):
    register_and_login(client, email)
    result = analyze(client).get_json()
    return result["id"], result["resume"]["version_id"]


def test_feedback_requires_login(client):
    response = client.post(
        "/api/feedback",
        json={"version_id": 1, "skill": "Python", "is_correct": True},
    )
    assert response.status_code == 401


def test_feedback_upserts_canonical_skill_and_appears_in_analysis(client, app, fake_pipeline):
    analysis_id, version_id = _start(client)
    response = client.post(
        "/api/feedback",
        json={"version_id": version_id, "skill": "Python", "is_correct": False},
    )
    assert response.status_code == 200
    response = client.post(
        "/api/feedback",
        json={"version_id": version_id, "skill": "python", "is_correct": True},
    )
    assert response.status_code == 200

    with app.app_context():
        rows = SkillFeedback.query.all()
    assert len(rows) == 1
    assert rows[0].is_correct is True
    assert rows[0].skill_name == "Python"
    detail = client.get(f"/api/analyses/{analysis_id}").get_json()
    assert detail["feedback"] == {"Python": True}


def test_feedback_rejects_unknown_skill(client, fake_pipeline):
    _, version_id = _start(client)
    response = client.post(
        "/api/feedback",
        json={"version_id": version_id, "skill": "Rust", "is_correct": True},
    )
    assert response.status_code == 400


def test_feedback_rejects_another_users_resume_version(client, app, fake_pipeline):
    _, version_id = _start(client, "feedback-owner@example.com")
    other = app.test_client()
    register_and_login(other, "feedback-other@example.com")

    response = other.post(
        "/api/feedback",
        json={"version_id": version_id, "skill": "Python", "is_correct": True},
    )
    assert response.status_code == 404


def test_feedback_requires_boolean(client, fake_pipeline):
    _, version_id = _start(client, "feedback-bool@example.com")
    response = client.post(
        "/api/feedback",
        json={"version_id": version_id, "skill": "Python", "is_correct": "yes"},
    )
    assert response.status_code == 400


def test_feedback_rejects_non_object_json(client):
    register_and_login(client, "feedback-bad-json@example.com")
    response = client.post("/api/feedback", json=["not", "an", "object"])
    assert response.status_code == 400


def test_feedback_report_is_admin_only(client, app, fake_pipeline):
    _, version_id = _start(client, "feedback-report@example.com")
    client.post(
        "/api/feedback",
        json={"version_id": version_id, "skill": "Python", "is_correct": False},
    )
    assert client.get("/api/admin/feedback-report").status_code == 403

    with app.app_context():
        UserService().register(
            email="root@example.com",
            password=PASSWORD,
            role=Role.ADMIN,
        )
    admin = app.test_client()
    response = admin.post(
        "/auth/login",
        json={"email": "root@example.com", "password": PASSWORD},
    )
    assert response.status_code == 200

    report_response = admin.get("/api/admin/feedback-report")
    assert report_response.status_code == 200
    assert report_response.get_json()[0]["skill"] == "Python"
    assert report_response.get_json()[0]["accuracy_pct"] == 0.0
