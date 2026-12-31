import os

import pytest

from tests.helpers import analyze, register_and_login


pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_SLOW") != "1",
    reason="Loads spaCy and sentence-transformer models; run with RUN_SLOW=1.",
)


def test_real_models_end_to_end(client):
    register_and_login(client, "real-pipeline@example.com")
    with open("data/raw/sample_resume_1.txt", encoding="utf-8") as resume_file:
        resume_text = resume_file.read()
    with open("data/raw/job_ml_engineer.txt", encoding="utf-8") as job_file:
        job_text = job_file.read()

    response = analyze(
        client,
        resume_text=resume_text,
        job_text=job_text,
        job_title="ML Engineer",
    )
    assert response.status_code == 201, response.get_json()
    result = response.get_json()
    assert result["resume"]["skills"]
    assert result["job_skills"]
    assert 0 <= result["match_score"] <= 100

    analyze(client, resume_text=resume_text, job_text=job_text)
    assert len(client.get("/api/history").get_json()) == 1
