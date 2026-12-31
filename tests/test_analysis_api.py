import io

from tests.helpers import JOB_TEXT, analyze, register_and_login


def _pdf(content=b"%PDF-1.4 fake", name="cv.pdf"):
    return io.BytesIO(content), name


def test_analyze_requires_login(client):
    response = analyze(client)
    assert response.status_code == 401
    assert response.get_json()["error"]


def test_analyze_persists_result_and_returns_summary(client, fake_pipeline):
    register_and_login(client, "analysis@example.com")

    response = analyze(
        client,
        job_title="Backend Engineer",
        company="Acme",
    )

    assert response.status_code == 201
    data = response.get_json()
    assert data["match_score"] == 25.0
    assert data["matched_skills"] == ["Python"]
    assert {gap["skill"] for gap in data["skill_gaps"]} == {
        "Docker", "AWS", "Kubernetes"
    }
    assert data["job"] == {"title": "Backend Engineer", "company": "Acme"}
    assert data["resume"]["version_number"] == 1
    assert data["estimated_total_hours"] == 30


def test_analysis_is_listed_and_owned(client, fake_pipeline):
    register_and_login(client, "listed@example.com")
    analysis_id = analyze(client).get_json()["id"]

    listing = client.get("/api/analyses").get_json()
    assert [row["id"] for row in listing] == [analysis_id]
    assert listing[0]["gap_count"] == 3
    assert client.get(f"/api/analyses/{analysis_id}").status_code == 200


def test_raw_resume_text_is_not_stored(client, app, fake_pipeline):
    from src.database.models import Resume

    register_and_login(client, "private@example.com")
    analyze(client)

    with app.app_context():
        assert Resume.query.one().raw_text is None


def test_user_cannot_read_another_users_analysis(client, app, fake_pipeline):
    register_and_login(client, "owner@example.com")
    analysis_id = analyze(client).get_json()["id"]

    other = app.test_client()
    register_and_login(other, "other@example.com")
    assert other.get(f"/api/analyses/{analysis_id}").status_code == 404
    assert other.get("/api/analyses").get_json() == []


def test_pdf_upload(client, fake_pipeline):
    register_and_login(client, "pdf@example.com")
    response = client.post(
        "/api/analyze",
        data={"resume_file": _pdf(), "job_text": JOB_TEXT},
    )
    assert response.status_code == 201


def test_pdf_with_wrong_magic_bytes_is_rejected(client, fake_pipeline):
    register_and_login(client, "bad-pdf@example.com")
    response = client.post(
        "/api/analyze",
        data={"resume_file": _pdf(b"not a pdf"), "job_text": JOB_TEXT},
    )
    assert response.status_code == 400


def test_wrong_file_extension_is_rejected(client, fake_pipeline):
    register_and_login(client, "bad-extension@example.com")
    response = client.post(
        "/api/analyze",
        data={"resume_file": _pdf(b"MZ", "virus.exe"), "job_text": JOB_TEXT},
    )
    assert response.status_code == 400


def test_empty_file_is_rejected(client, fake_pipeline):
    register_and_login(client, "empty-file@example.com")
    response = client.post(
        "/api/analyze",
        data={"resume_file": _pdf(b""), "job_text": JOB_TEXT},
    )
    assert response.status_code == 400


def test_scanned_pdf_returns_unprocessable_entity(client, fake_pipeline):
    register_and_login(client, "scanned@example.com")
    response = client.post(
        "/api/analyze",
        data={"resume_file": _pdf(b"%PDF-1.4 EMPTY"), "job_text": JOB_TEXT},
    )
    assert response.status_code == 422
    assert "scanned" in response.get_json()["error"].lower()


def test_short_job_text_is_rejected(client, fake_pipeline):
    register_and_login(client, "short-job@example.com")
    assert analyze(client, job_text="Python dev").status_code == 400


def test_missing_resume_is_rejected(client, fake_pipeline):
    register_and_login(client, "missing-resume@example.com")
    response = client.post("/api/analyze", data={"job_text": JOB_TEXT})
    assert response.status_code == 400


def test_resume_without_skills_is_rejected(client, fake_pipeline):
    register_and_login(client, "no-resume-skills@example.com")
    response = analyze(client, resume_text="x " * 40)
    assert response.status_code == 422
    assert "resume" in response.get_json()["error"].lower()


def test_job_without_skills_is_rejected(client, fake_pipeline):
    register_and_login(client, "no-job-skills@example.com")
    response = analyze(client, job_text="y " * 40)
    assert response.status_code == 422
    assert "job" in response.get_json()["error"].lower()
