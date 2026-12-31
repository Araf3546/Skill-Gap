from src.services.analysis_service import _dedupe, job_skill_frequency

JOB = """Senior Engineer

REQUIREMENTS
- Python (Django) experience
- Strong Python skills

PREFERRED QUALIFICATIONS
- Kubernetes
"""


def test_required_skill_gets_priority_boost():
    frequency = job_skill_frequency(JOB, ["Python", "Kubernetes"])
    assert frequency["Python"] == 4
    assert frequency["Kubernetes"] == 1


def test_skill_not_found_verbatim_defaults_to_one():
    assert job_skill_frequency(
        "some unrelated text",
        ["Machine Learning"],
    ) == {"Machine Learning": 1}


def test_skill_frequency_respects_word_boundaries():
    assert job_skill_frequency(
        "We use JavaScript daily",
        ["Java"],
    )["Java"] == 1


def test_dedupe_is_case_insensitive_and_preserves_order():
    assert _dedupe(["Python", "python", " SQL ", ""]) == ["Python", "SQL"]
