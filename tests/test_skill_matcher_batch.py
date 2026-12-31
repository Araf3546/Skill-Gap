import numpy as np

from src.matching import skill_matcher


class MemoryCache:
    def __init__(self):
        self.values = {}

    def get(self, key):
        return self.values.get(key)

    def set(self, key, value, ttl_seconds):
        self.values[key] = value
        return True


class FakeModel:
    def __init__(self):
        self.calls = []

    def encode(self, skills, convert_to_tensor=False):
        self.calls.append(skills)
        if isinstance(skills, str):
            skills = [skills]
        return np.asarray([[len(skill), sum(map(ord, skill))] for skill in skills])


def build_matcher(monkeypatch):
    matcher = skill_matcher.SkillMatcher.__new__(skill_matcher.SkillMatcher)
    matcher.model = FakeModel()
    matcher.fallback_mode = False
    monkeypatch.setattr(skill_matcher, 'cache', MemoryCache())
    return matcher


def test_missing_embeddings_are_encoded_as_one_batch(monkeypatch):
    matcher = build_matcher(monkeypatch)

    vectors = matcher.get_embeddings(["Python", "SQL", "Django"])

    assert vectors.shape == (3, 2)
    assert matcher.model.calls == [["Python", "SQL", "Django"]]


def test_second_embedding_request_uses_cached_vectors(monkeypatch):
    matcher = build_matcher(monkeypatch)
    matcher.get_embeddings(["Python", "SQL"])

    matcher.get_embeddings(["Python", "SQL"])

    assert matcher.model.calls == [["Python", "SQL"]]


def test_matching_uses_batch_similarity(monkeypatch):
    matcher = build_matcher(monkeypatch)

    result = matcher.match_skills(["Python", "SQL"], ["Python"])

    assert result["total_required"] == 1
    assert result["matched_count"] == 1
    assert result["matched"][0]["resume_skill"] == "Python"
