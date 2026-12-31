KNOWN_SKILLS = ["Python", "SQL", "Django", "Docker", "AWS", "Kubernetes"]

RESUME_TEXT = (
    "Experienced backend developer skilled in Python, SQL and Django "
    "with several years of professional experience."
)
RESUME_TEXT_V2 = RESUME_TEXT + " Also experienced with Docker and AWS in production."
JOB_TEXT = (
    "We are hiring an engineer who knows Python, Docker, AWS and Kubernetes "
    "to build and run scalable cloud services."
)
PASSWORD = "SecurePass123!"


def _found(text):
    return [skill for skill in KNOWN_SKILLS if skill.casefold() in text.casefold()]


class FakeResumeProcessor:
    def extract_text_from_pdf(self, source):
        return "" if b"EMPTY" in source.getvalue() else RESUME_TEXT

    def process_text(self, raw_text):
        skills = _found(raw_text)
        return {
            "raw_text": raw_text,
            "skills": skills,
            "skill_count": len(skills),
            "text_length": len(raw_text),
        }


class FakeJobProcessor:
    def process_job_description(self, job_text):
        skills = _found(job_text)
        return {
            "raw_text": job_text,
            "sections": {},
            "skills": skills,
            "skill_count": len(skills),
        }


class FakeOrchestrator:
    def run(self, resume_skills, job_skills, job_skill_freq=None):
        have = {skill.casefold() for skill in resume_skills}
        matched = [skill for skill in job_skills if skill.casefold() in have]
        missing = [skill for skill in job_skills if skill.casefold() not in have]
        percentage = len(matched) / len(job_skills) * 100 if job_skills else 0
        gaps = [{
            "skill": skill,
            "priority": "CRITICAL",
            "weight": 1.0,
            "frequency": (job_skill_freq or {}).get(skill, 1),
        } for skill in missing]
        learning_path = [{
            "skill": gap["skill"],
            "priority": gap["priority"],
            "courses": [{
                "name": f"Learn {gap['skill']}",
                "platform": "Coursera",
                "hours": 10,
            }],
            "estimated_hours": 10,
        } for gap in gaps]
        return {
            "report": {
                "summary": {
                    "overall_match": percentage,
                    "total_skills_required": len(job_skills),
                    "skills_matched": len(matched),
                    "skills_missing": len(missing),
                },
                "matched_skills": matched,
                "skill_gaps": gaps,
                "learning_priority_order": missing,
            },
            "learning_path": {
                "learning_path": learning_path,
                "estimated_total_hours": 10 * len(missing),
                "estimated_months": round((10 * len(missing)) / 60, 1),
            },
            "from_cache": False,
        }


def register_and_login(client, email, password=PASSWORD):
    response = client.post(
        "/auth/register",
        json={"email": email, "password": password},
    )
    assert response.status_code == 201, response.get_json()
    response = client.post(
        "/auth/login",
        json={"email": email, "password": password},
    )
    assert response.status_code == 200, response.get_json()


def analyze(client, resume_text=RESUME_TEXT, job_text=JOB_TEXT, **extra):
    return client.post(
        "/api/analyze",
        data={"resume_text": resume_text, "job_text": job_text, **extra},
    )
