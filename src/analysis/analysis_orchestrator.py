"""
Run and cache the resume-versus-job analysis pipeline.
"""
import hashlib
import json
from collections import Counter

from src.analysis.gap_analyzer import GapAnalyzer
from src.cache.redis_client import cache
from src.recommendations.course_recommender import CourseRecommender


class AnalysisOrchestrator:
    def __init__(self, matcher=None):
        if matcher is None:
            from src.matching.skill_matcher import SkillMatcher

            matcher = SkillMatcher()
        self.matcher = matcher
        self.gap_analyzer = GapAnalyzer()
        self.recommender = CourseRecommender()

    @staticmethod
    def _cache_key(
        resume_skills: list,
        job_skills: list,
        job_skill_frequency: dict,
    ) -> str:
        payload = json.dumps(
            {
                "resume": resume_skills,
                "job": job_skills,
                "frequency": job_skill_frequency,
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(',', ':'),
        )
        digest = hashlib.sha256(payload.encode('utf-8')).hexdigest()
        return f"analysis:{digest}"

    def run(
        self,
        resume_skills: list,
        job_skills: list,
        job_skill_freq: dict = None,
    ) -> dict:
        job_skill_frequency = job_skill_freq or dict(Counter(job_skills))
        cache_key = self._cache_key(
            resume_skills,
            job_skills,
            job_skill_frequency,
        )
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            result = dict(cached_result)
            result['from_cache'] = True
            return result

        matching = self.matcher.match_skills(resume_skills, job_skills)
        gaps = self.gap_analyzer.analyze_gaps(matching, job_skill_frequency)
        report = self.gap_analyzer.generate_report(matching, gaps)
        learning_path = self.recommender.generate_learning_path(gaps)

        result = {
            "report": report,
            "learning_path": learning_path,
            "from_cache": False,
        }
        cache.set(cache_key, result, ttl_seconds=6 * 3600)
        return result
