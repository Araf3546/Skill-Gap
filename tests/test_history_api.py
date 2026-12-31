from tests.helpers import RESUME_TEXT_V2, analyze, register_and_login


def test_history_requires_login(client):
    assert client.get("/api/history").status_code == 401


def test_unchanged_resume_does_not_create_version(client, fake_pipeline):
    register_and_login(client, "unchanged@example.com")
    analyze(client)
    analyze(client)

    history = client.get("/api/history").get_json()
    assert [entry["version"] for entry in history] == [1]


def test_changed_resume_creates_new_version(client, fake_pipeline):
    register_and_login(client, "changed@example.com")
    analyze(client)
    analyze(client, resume_text=RESUME_TEXT_V2)

    history = client.get("/api/history").get_json()
    assert [entry["version"] for entry in history] == [2, 1]
    assert [entry["skill_count"] for entry in history] == [5, 3]


def test_compare_resume_versions(client, fake_pipeline):
    register_and_login(client, "compare@example.com")
    analyze(client)
    analyze(client, resume_text=RESUME_TEXT_V2)

    result = client.get("/api/history/compare?from=1&to=2").get_json()
    assert set(result["gained_skills"]) == {"Docker", "AWS"}
    assert result["lost_skills"] == []
    assert set(result["common_skills"]) == {"Python", "SQL", "Django"}


def test_compare_requires_both_version_numbers(client, fake_pipeline):
    register_and_login(client, "compare-missing@example.com")
    response = client.get("/api/history/compare?from=1")
    assert response.status_code == 400


def test_compare_unknown_version_returns_404(client, fake_pipeline):
    register_and_login(client, "compare-unknown@example.com")
    analyze(client)
    assert client.get("/api/history/compare?from=1&to=9").status_code == 404


def test_history_is_user_scoped(client, app, fake_pipeline):
    register_and_login(client, "history-owner@example.com")
    analyze(client)

    other = app.test_client()
    register_and_login(other, "history-other@example.com")
    assert other.get("/api/history").get_json() == []
