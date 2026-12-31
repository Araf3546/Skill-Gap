from src.analysis import analysis_orchestrator


class MemoryCache:
    def __init__(self, available=True):
        self.available = available
        self.values = {}

    def get(self, key):
        if not self.available:
            return None
        return self.values.get(key)

    def set(self, key, value, ttl_seconds):
        if self.available:
            self.values[key] = value
            return True
        return False


class FixedMatcher:
    def __init__(self):
        self.calls = 0

    def match_skills(self, resume_skills, job_skills):
        self.calls += 1
        matched = [
            {"job_skill": "Python", "resume_skill": "Python", "similarity": 1.0}
        ] if "Python" in resume_skills and "Python" in job_skills else []
        missing = [skill for skill in job_skills if skill not in resume_skills]
        matched_count = len(matched)
        return {
            "matched": matched,
            "missing": missing,
            "match_percentage": (
                matched_count / len(job_skills) * 100 if job_skills else 0
            ),
            "total_required": len(job_skills),
            "matched_count": matched_count,
            "missing_count": len(missing),
        }


def build_orchestrator(monkeypatch, cache):
    matcher = FixedMatcher()
    monkeypatch.setattr(analysis_orchestrator, 'cache', cache)
    return analysis_orchestrator.AnalysisOrchestrator(matcher=matcher), matcher


def test_orchestrator_builds_report_and_learning_path(monkeypatch):
    orchestrator, _ = build_orchestrator(monkeypatch, MemoryCache())

    result = orchestrator.run(
        resume_skills=['Python'],
        job_skills=['Python', 'Docker'],
    )

    assert result['from_cache'] is False
    assert result['report']['summary']['skills_missing'] == 1
    assert result['learning_path']['learning_path'][0]['skill'] == 'Docker'


def test_orchestrator_returns_cached_result_on_repeat(monkeypatch):
    orchestrator, matcher = build_orchestrator(monkeypatch, MemoryCache())
    resume_skills = ['Python', 'SQL']
    job_skills = ['Python', 'Docker']

    first = orchestrator.run(resume_skills, job_skills)
    second = orchestrator.run(resume_skills, job_skills)

    assert first['from_cache'] is False
    assert second['from_cache'] is True
    assert second['report'] == first['report']
    assert matcher.calls == 1


def test_orchestrator_recomputes_when_cache_is_unavailable(monkeypatch):
    orchestrator, matcher = build_orchestrator(
        monkeypatch,
        MemoryCache(available=False),
    )
    resume_skills = ['Python']
    job_skills = ['Python', 'Docker']

    first = orchestrator.run(resume_skills, job_skills)
    second = orchestrator.run(resume_skills, job_skills)

    assert first['from_cache'] is False
    assert second['from_cache'] is False
    assert matcher.calls == 2
