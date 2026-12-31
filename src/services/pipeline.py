"""Lazily construct and share the process-wide NLP and analysis pipeline."""
import threading

_lock = threading.RLock()
_instances = {}
ml_lock = threading.Lock()


def _get(name, factory):
    with _lock:
        if name not in _instances:
            _instances[name] = factory()
        return _instances[name]


def get_skill_extractor():
    def build():
        from src.extraction.skill_extractor import SkillExtractorPipeline

        return SkillExtractorPipeline()

    return _get('extractor', build)


def get_resume_processor():
    def build():
        from src.preprocessing.resume_processor import ResumeProcessor

        return ResumeProcessor(get_skill_extractor())

    return _get('resume', build)


def get_job_processor():
    def build():
        from src.preprocessing.job_processor import JobProcessor

        return JobProcessor(get_skill_extractor())

    return _get('job', build)


def get_orchestrator():
    def build():
        from src.analysis.analysis_orchestrator import AnalysisOrchestrator

        return AnalysisOrchestrator()

    return _get('orchestrator', build)
