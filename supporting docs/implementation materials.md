Step 0: Corrections
0.1 Dockerfile (full replacement)
dockerfile
FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# CPU-only PyTorch: the default wheel bundles ~2 GB of CUDA libraries Render can't use
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Bake models into the image so nothing downloads at runtime
RUN python -m spacy download en_core_web_lg
RUN python -m nltk.downloader -d /usr/share/nltk_data punkt punkt_tab stopwords wordnet
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2')"

COPY . .

ENV PYTHONUNBUFFERED=1
ENV PORT=5000
ENV NLTK_DATA=/usr/share/nltk_data
EXPOSE 5000

# ONE worker + threads: every worker process would load its own copy of the models
CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT} --workers 1 --threads 4 --timeout 180 'app:create_app()'"]

Deploy risk (check before Day 19 matters):

torch + MiniLM + en_core_web_lg + skillNER will likely exceed 512 MB of RAM. Render's free and entry instance types are 512 MB, so check the current plan specs.
Measure locally: run one analysis, then docker stats.
If it's over, you need a larger instance type. A smaller spaCy model is the other option, but skillNER is built around en_core_web_lg, so test accuracy before switching.
Free instances spin down when idle, so the first analysis after each wake-up pays the full model-load time.
0.2 pytest.ini (project root) and tests/__init__.py
ini
[pytest]
pythonpath = .
testpaths = tests

Create an empty tests/__init__.py if it doesn't exist.

0.3 app.py (full replacement)
python
import os
from flask import Flask, jsonify, redirect, render_template, request, url_for
from flask_login import LoginManager
from flask_jwt_extended import JWTManager
from werkzeug.exceptions import HTTPException
from config import Config, validate_production_config
from src.database.models import db

login_manager = LoginManager()
jwt = JWTManager()

ERROR_MESSAGES = {
    401: "Please log in.",
    403: "You don't have permission to do that.",
    404: "Not found.",
    405: "Method not allowed.",
    413: "File too large (max 5 MB).",
}


def _wants_json() -> bool:
    return request.path.startswith(('/api/', '/auth/'))


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        # Must be applied BEFORE db.init_app(): Flask-SQLAlchemy builds its engine there.
        app.config.update(test_config)

    validate_production_config(app)

    db.init_app(app)
    login_manager.init_app(app)
    jwt.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        from src.database.models import User
        user = User.query.get(int(user_id))
        if user is None or user.is_banned:
            return None  # a banned user loses their active session immediately
        return user

    @login_manager.unauthorized_handler
    def unauthorized():
        if _wants_json():
            return jsonify({"error": "Authentication required"}), 401
        return redirect(url_for('main.login_page'))

    from src.web.routes.auth_routes import auth_bp
    from src.web.routes.main_routes import main_bp
    from src.web.routes.analysis_routes import analysis_bp

    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(main_bp)
    app.register_blueprint(analysis_bp, url_prefix='/api')

    @app.errorhandler(HTTPException)
    def handle_http_error(e):
        # Handles HTTP exceptions; unexpected Python exceptions use Flask's normal 500 handling.
        message = ERROR_MESSAGES.get(e.code, e.name)
        if _wants_json():
            return jsonify({"error": message}), e.code
        return render_template('error.html', code=e.code, message=message), e.code

    @app.route('/health')
    def health():
        from src.cache.redis_client import cache
        return jsonify({
            "status": "ok",
            "redis": "connected" if cache.is_available else "unavailable (degraded mode)"
        }), 200

    with app.app_context():
        db.create_all()

    from src.cli import register_cli
    register_cli(app)

    return app


if __name__ == '__main__':
    app = create_app()
    app.run(debug=(app.config['ENV'] != 'production'), port=int(os.environ.get('PORT', 5000)))
0.4 src/matching/skill_matcher.py (full replacement: batch embeddings)
python
import hashlib
import numpy as np
from sentence_transformers import SentenceTransformer
from sklearn.metrics.pairwise import cosine_similarity
from src.cache.redis_client import cache

EMBEDDING_TTL = 30 * 24 * 3600  # an embedding for a given string never changes


class SkillMatcher:
    def __init__(self):
        self.model = SentenceTransformer('all-MiniLM-L6-v2')

    @staticmethod
    def _cache_key(skill: str) -> str:
        return f"embedding:{hashlib.sha256(skill.lower().strip().encode()).hexdigest()}"

    def get_skill_embedding(self, skill: str) -> np.ndarray:
        cached = cache.get(self._cache_key(skill))
        if cached is not None:
            return np.array(cached)
        embedding = self.model.encode(skill, convert_to_tensor=False)
        cache.set(self._cache_key(skill), embedding.tolist(), ttl_seconds=EMBEDDING_TTL)
        return embedding

    def get_embeddings(self, skills: list) -> np.ndarray:
        """Cache hits come from Redis; every miss is encoded together in ONE batch."""
        vectors = [None] * len(skills)
        missing = []
        for i, skill in enumerate(skills):
            cached = cache.get(self._cache_key(skill))
            if cached is not None:
                vectors[i] = np.array(cached)
            else:
                missing.append(i)
        if missing:
            encoded = self.model.encode([skills[i] for i in missing], convert_to_tensor=False)
            for i, vector in zip(missing, encoded):
                vectors[i] = vector
                cache.set(self._cache_key(skills[i]), vector.tolist(), ttl_seconds=EMBEDDING_TTL)
        return np.vstack(vectors)

    def calculate_similarity(self, skill1: str, skill2: str) -> float:
        emb1 = self.get_skill_embedding(skill1)
        emb2 = self.get_skill_embedding(skill2)
        return float(cosine_similarity([emb1], [emb2])[0][0])

    def match_skills(self, resume_skills: list, job_skills: list,
                     threshold: float = 0.6) -> dict:
        matched, missing = [], []
        similarities = None
        if resume_skills and job_skills:
            similarities = cosine_similarity(
                self.get_embeddings(job_skills), self.get_embeddings(resume_skills)
            )

        for i, job_skill in enumerate(job_skills):
            best_score, best_match = 0.0, None
            if similarities is not None:
                j = int(np.argmax(similarities[i]))
                best_score, best_match = float(similarities[i][j]), resume_skills[j]

            if best_score >= threshold:
                matched.append({
                    "job_skill": job_skill,
                    "resume_skill": best_match,
                    "similarity": best_score
                })
            else:
                missing.append(job_skill)

        match_percentage = (len(matched) / len(job_skills) * 100) if job_skills else 0
        return {
            "matched": matched,
            "missing": missing,
            "match_percentage": match_percentage,
            "total_required": len(job_skills),
            "matched_count": len(matched),
            "missing_count": len(missing)
        }
0.5 Processors

src/preprocessing/resume_processor.py (full replacement):

python
import pdfplumber
from src.extraction.skill_extractor import SkillExtractorPipeline

MAX_PDF_PAGES = 15


class ResumeProcessor:
    def __init__(self, skill_extractor=None):
        # Accept a shared extractor so spaCy's large model is loaded once per process
        self.skill_extractor = skill_extractor or SkillExtractorPipeline()

    def extract_text_from_pdf(self, source) -> str:
        """`source` is a file path or a file-like object (e.g. io.BytesIO)."""
        parts = []
        try:
            with pdfplumber.open(source) as pdf:
                for page in pdf.pages[:MAX_PDF_PAGES]:
                    parts.append(page.extract_text() or "")
        except Exception as e:
            raise ValueError(f"PDF extraction failed: {e}")
        return "\n".join(parts)

    def process_text(self, raw_text: str) -> dict:
        result = self.skill_extractor.extract_skills(raw_text)
        skills = [s["skill"] for s in result["skills"]]
        return {
            "raw_text": raw_text,
            "skills": skills,
            "skill_count": len(skills),
            "text_length": len(raw_text)
        }

    def process_resume(self, file_path: str) -> dict:
        """Path-based entry point (kept for the Phase 2 scripts/tests)."""
        if file_path.lower().endswith(".pdf"):
            raw_text = self.extract_text_from_pdf(file_path)
        else:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                raw_text = f.read()
        return self.process_text(raw_text)

src/preprocessing/job_processor.py: change only __init__:

python
    def __init__(self, skill_extractor=None):
        self.skill_extractor = skill_extractor or SkillExtractorPipeline()
0.6 Test fixtures

tests/conftest.py (full replacement):

python
import pytest
from app import create_app
from src.database.models import db as _db
from tests import helpers

TEST_CONFIG = {
    "TESTING": True,
    "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
    "SESSION_COOKIE_SECURE": False,
}


@pytest.fixture
def app():
    flask_app = create_app(TEST_CONFIG)  # config applied before the engine is built
    with flask_app.app_context():
        yield flask_app
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def fake_pipeline(monkeypatch):
    """Replaces the heavy ML objects (spaCy, torch) with deterministic fakes."""
    from src.services import pipeline
    monkeypatch.setattr(pipeline, "get_resume_processor", lambda: helpers.FakeResumeProcessor())
    monkeypatch.setattr(pipeline, "get_job_processor", lambda: helpers.FakeJobProcessor())
    monkeypatch.setattr(pipeline, "get_orchestrator", lambda: helpers.FakeOrchestrator())

tests/helpers.py:

python
KNOWN_SKILLS = ["Python", "SQL", "Django", "Docker", "AWS", "Kubernetes"]

RESUME_TEXT = ("Experienced backend developer skilled in Python, SQL and Django "
               "with several years of professional experience.")
RESUME_TEXT_V2 = RESUME_TEXT + " Also experienced with Docker and AWS in production."
JOB_TEXT = ("We are hiring an engineer who knows Python, Docker, AWS and Kubernetes "
            "to build and run scalable cloud services.")
PASSWORD = "SecurePass123!"


def _found(text: str) -> list:
    return [s for s in KNOWN_SKILLS if s.lower() in text.lower()]


class FakeResumeProcessor:
    def extract_text_from_pdf(self, source):
        # b"EMPTY" in the bytes simulates a scanned PDF with no text layer
        return "" if b"EMPTY" in source.getvalue() else RESUME_TEXT

    def process_text(self, raw_text):
        skills = _found(raw_text)
        return {"raw_text": raw_text, "skills": skills,
                "skill_count": len(skills), "text_length": len(raw_text)}


class FakeJobProcessor:
    def process_job_description(self, job_text):
        skills = _found(job_text)
        return {"raw_text": job_text, "sections": {}, "skills": skills, "skill_count": len(skills)}


class FakeOrchestrator:
    """Same output shape as the real AnalysisOrchestrator."""
    def run(self, resume_skills, job_skills, job_skill_freq=None):
        have = {s.lower() for s in resume_skills}
        matched = [s for s in job_skills if s.lower() in have]
        missing = [s for s in job_skills if s.lower() not in have]
        pct = (len(matched) / len(job_skills) * 100) if job_skills else 0
        return {
            "report": {
                "summary": {"overall_match": pct, "total_skills_required": len(job_skills),
                            "skills_matched": len(matched), "skills_missing": len(missing)},
                "matched_skills": matched,
                "skill_gaps": [{"skill": s, "priority": "CRITICAL", "weight": 1.0, "frequency": 1}
                               for s in missing],
                "learning_priority_order": missing,
            },
            "learning_path": {
                "learning_path": [{"skill": s, "priority": "CRITICAL",
                                   "courses": [{"name": f"Learn {s}", "platform": "Coursera", "hours": 10}],
                                   "estimated_hours": 10} for s in missing],
                "estimated_total_hours": 10 * len(missing),
                "estimated_months": 0.2,
            },
            "from_cache": False,
        }


def register_and_login(client, email, password=PASSWORD):
    r = client.post("/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.get_json()
    r = client.post("/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.get_json()


def analyze(client, resume_text=RESUME_TEXT, job_text=JOB_TEXT, **extra):
    return client.post("/api/analyze",
                       data={"resume_text": resume_text, "job_text": job_text, **extra})

Checkpoint 0

bash
pytest -q

Your existing tests should still pass. This is also the first time the suite is truly isolated from your dev Postgres.

Step 1: Analysis routes

Steps 1 to 3 must all be in place before analysis_routes.py imports cleanly. Run the tests at the end of Step 3. If your current main_routes.py is a stub, leave it until Step 6.

src/limits.py
python
MIN_TEXT_CHARS = 50
MAX_TEXT_CHARS = 50_000
MAX_FILE_BYTES = 5 * 1024 * 1024
src/services/pipeline.py

Models load on first use, not at import, so the app boots fast and /health answers immediately.

python
"""
Process-wide, lazily created pipeline objects. spaCy / torch are imported inside the
factories so importing this module (and booting the app) stays cheap.
"""
import threading

_lock = threading.RLock()  # re-entrant: factories call other getters
_instances = {}

# skillNER's matcher isn't documented as thread-safe, and with a small CPU budget there is
# no parallel speed-up anyway. All model inference runs under this lock.
ml_lock = threading.Lock()


def _get(name, factory):
    if name not in _instances:
        with _lock:
            if name not in _instances:
                _instances[name] = factory()
    return _instances[name]


def get_skill_extractor():
    def build():
        from src.extraction.skill_extractor import SkillExtractorPipeline
        return SkillExtractorPipeline()
    return _get("extractor", build)


def get_resume_processor():
    def build():
        from src.preprocessing.resume_processor import ResumeProcessor
        return ResumeProcessor(get_skill_extractor())
    return _get("resume", build)


def get_job_processor():
    def build():
        from src.preprocessing.job_processor import JobProcessor
        return JobProcessor(get_skill_extractor())
    return _get("job", build)


def get_orchestrator():
    def build():
        from src.analysis.analysis_orchestrator import AnalysisOrchestrator
        return AnalysisOrchestrator()
    return _get("orchestrator", build)
src/web/routes/analysis_routes.py

Steps 4 and 5 append to this file.

python
from flask import Blueprint, jsonify, request
from flask_login import login_required, current_user
from src.services import analysis_service as svc
from src.services.analysis_service import AnalysisError
from src.web.validators import ValidationError, parse_analysis_request

analysis_bp = Blueprint('analysis', __name__)


@analysis_bp.errorhandler(ValidationError)
def handle_validation_error(e):
    return jsonify({"error": e.message}), e.status


@analysis_bp.errorhandler(AnalysisError)
def handle_analysis_error(e):
    return jsonify({"error": e.message}), e.status


@analysis_bp.route('/analyze', methods=['POST'])
@login_required
def analyze():
    data = parse_analysis_request(request)
    analysis, from_cache = svc.run_analysis(current_user.id, **data)
    payload = svc.serialize_analysis(analysis)
    payload["from_cache"] = from_cache
    return jsonify(payload), 201


@analysis_bp.route('/analyses', methods=['GET'])
@login_required
def list_analyses():
    return jsonify(svc.list_analyses(current_user.id)), 200


@analysis_bp.route('/analyses/<int:analysis_id>', methods=['GET'])
@login_required
def get_analysis(analysis_id):
    analysis = svc.get_owned_analysis(analysis_id, current_user.id)
    if analysis is None:
        return jsonify({"error": "Analysis not found"}), 404  # 404, not 403: don't reveal existence
    return jsonify(svc.serialize_analysis(analysis)), 200
Step 2: Persist results

Design decisions

Raw resume text is not stored (raw_text=None, file_path=None). It's PII and nothing reads it back.
Resume is one record per upload, and analyses link to it. ResumeVersion is the de-duplicated skill timeline, so re-analysing an unchanged resume doesn't create a new version.
Job-skill priority now comes from real signals: how often a skill is mentioned, plus a boost if it appears before a "Preferred / Nice to have / Bonus" heading. Before this, every gap was NICE_TO_HAVE.
src/services/resume_history_service.py (full replacement)
python
from sqlalchemy import func
from src.database.models import db, ResumeVersion


class ResumeHistoryService:
    def save_version(self, user_id: int, file_name: str, skills: list) -> ResumeVersion:
        latest = db.session.query(func.max(ResumeVersion.version_number)) \
            .filter_by(user_id=user_id).scalar() or 0

        version = ResumeVersion(
            user_id=user_id,
            version_number=latest + 1,
            file_name=file_name,
            extracted_skills=skills
        )
        db.session.add(version)
        db.session.commit()
        return version

    def save_version_if_changed(self, user_id: int, file_name: str, skills: list,
                                commit: bool = True):
        """Returns (version, created). Reuses the latest version if the skill set is unchanged."""
        latest = (ResumeVersion.query.filter_by(user_id=user_id)
                  .order_by(ResumeVersion.version_number.desc()).first())
        if latest and sorted(latest.extracted_skills) == sorted(skills):
            return latest, False

        version = ResumeVersion(
            user_id=user_id,
            version_number=(latest.version_number if latest else 0) + 1,
            file_name=file_name,
            extracted_skills=skills
        )
        db.session.add(version)
        if commit:
            db.session.commit()
        else:
            db.session.flush()
        return version, True

    def get_history(self, user_id: int) -> list:
        versions = ResumeVersion.query.filter_by(user_id=user_id) \
            .order_by(ResumeVersion.version_number.desc()).all()
        return [{
            "id": v.id,
            "version": v.version_number,
            "file_name": v.file_name,
            "skill_count": len(v.extracted_skills),
            "created_at": v.created_at.isoformat() + "Z"  # stored as UTC; "Z" stops browsers reading it as local time
        } for v in versions]

    def compare_versions(self, user_id: int, v1: int, v2: int) -> dict:
        version1 = ResumeVersion.query.filter_by(user_id=user_id, version_number=v1).first()
        version2 = ResumeVersion.query.filter_by(user_id=user_id, version_number=v2).first()

        if not version1 or not version2:
            raise ValueError("One or both versions not found")

        skills1, skills2 = set(version1.extracted_skills), set(version2.extracted_skills)
        return {
            "gained_skills": sorted(skills2 - skills1),
            "lost_skills": sorted(skills1 - skills2),
            "common_skills": sorted(skills1 & skills2)
        }
src/services/feedback_service.py (full replacement; includes your case fix)
python
from sqlalchemy import func, case
from src.database.models import db, SkillFeedback


class FeedbackService:
    def record_feedback(self, user_id: int, resume_version_id: int,
                        skill_name: str, is_correct: bool) -> SkillFeedback:
        feedback = SkillFeedback(
            user_id=user_id,
            resume_version_id=resume_version_id,
            skill_name=skill_name,
            is_correct=is_correct
        )
        db.session.add(feedback)
        db.session.commit()
        return feedback

    def upsert_feedback(self, user_id: int, resume_version_id: int,
                        skill_name: str, is_correct: bool) -> SkillFeedback:
        """One answer per (user, resume version, skill): repeated clicks update instead of inflating counts."""
        feedback = SkillFeedback.query.filter_by(
            user_id=user_id, resume_version_id=resume_version_id, skill_name=skill_name
        ).first()
        if feedback is None:
            feedback = SkillFeedback(user_id=user_id, resume_version_id=resume_version_id,
                                     skill_name=skill_name, is_correct=is_correct)
            db.session.add(feedback)
        else:
            feedback.is_correct = is_correct
        db.session.commit()
        return feedback

    def get_user_feedback(self, user_id: int, resume_version_id: int) -> dict:
        rows = SkillFeedback.query.filter_by(
            user_id=user_id, resume_version_id=resume_version_id).all()
        return {row.skill_name: row.is_correct for row in rows}

    def get_skill_accuracy_report(self) -> list:
        """Aggregate across ALL users: which skills does the extractor get wrong most often?"""
        results = db.session.query(
            SkillFeedback.skill_name,
            func.count(SkillFeedback.id).label('total'),
            func.sum(case((SkillFeedback.is_correct.is_(False), 1), else_=0)).label('incorrect')
        ).group_by(SkillFeedback.skill_name).all()

        report = []
        for skill, total, incorrect in results:
            incorrect = int(incorrect or 0)
            accuracy = ((total - incorrect) / total * 100) if total > 0 else 0
            report.append({
                "skill": skill,
                "total_feedback": total,
                "incorrect_count": incorrect,
                "accuracy_pct": round(accuracy, 1)
            })
        return sorted(report, key=lambda x: x['accuracy_pct'])
src/analysis/analysis_orchestrator.py (full replacement)
python
"""
Orchestrates the full resume-vs-job analysis and caches the final report.
"""
import hashlib
import json
from src.matching.skill_matcher import SkillMatcher
from src.analysis.gap_analyzer import GapAnalyzer
from src.recommendations.course_recommender import CourseRecommender
from src.cache.redis_client import cache


class AnalysisOrchestrator:
    def __init__(self):
        self.matcher = SkillMatcher()
        self.gap_analyzer = GapAnalyzer()
        self.recommender = CourseRecommender()

    @staticmethod
    def _cache_key(resume_skills: list, job_skills: list, job_skill_freq: dict) -> str:
        payload = json.dumps({
            "resume": sorted(resume_skills),
            "job": sorted(job_skills),
            "freq": job_skill_freq,
        }, sort_keys=True)
        return f"analysis:{hashlib.sha256(payload.encode()).hexdigest()}"

    def run(self, resume_skills: list, job_skills: list, job_skill_freq: dict = None) -> dict:
        freq = job_skill_freq or {skill: 1 for skill in job_skills}

        cache_key = self._cache_key(resume_skills, job_skills, freq)
        cached_result = cache.get(cache_key)
        if cached_result is not None:
            cached_result["from_cache"] = True
            return cached_result

        matching = self.matcher.match_skills(resume_skills, job_skills)
        gaps = self.gap_analyzer.analyze_gaps(matching, freq)
        report = self.gap_analyzer.generate_report(matching, gaps)
        learning_path = self.recommender.generate_learning_path(gaps)

        result = {"report": report, "learning_path": learning_path, "from_cache": False}
        cache.set(cache_key, result, ttl_seconds=6 * 3600)
        return result
src/services/analysis_service.py
python
"""Application service: runs the ML pipeline and persists everything it produces."""
import io
import re

from sqlalchemy.orm import joinedload

from src.database.models import (
    db, Analysis, JobDescription, Resume, ResumeVersion, SkillGap,
)
from src.limits import MIN_TEXT_CHARS
from src.services import pipeline
from src.services.feedback_service import FeedbackService
from src.services.resume_history_service import ResumeHistoryService

PRIORITY_RANK = {"CRITICAL": 0, "IMPORTANT": 1, "NICE_TO_HAVE": 2}

# A line like "PREFERRED QUALIFICATIONS", "Nice to have:" or "BONUS POINTS" starts the optional part.
_OPTIONAL_HEADER = re.compile(
    r"^\W*(preferred|nice[\s-]to[\s-]have|bonus|desirable|good[\s-]to[\s-]have)\b[^\n]{0,50}$",
    re.IGNORECASE | re.MULTILINE,
)


class AnalysisError(Exception):
    """A request the pipeline can't satisfy (unusable content, not found, ...)."""

    def __init__(self, message, status=422):
        super().__init__(message)
        self.message = message
        self.status = status


def _iso(dt):
    return dt.isoformat() + "Z"  # stored as naive UTC


def _dedupe(skills):
    seen, unique = set(), []
    for skill in skills:
        cleaned = skill.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            unique.append(cleaned)
    return unique


def _skill_pattern(skill):
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(skill) + r"(?![A-Za-z0-9])", re.IGNORECASE)


def job_skill_frequency(job_text, skills):
    """
    Priority signal for GapAnalyzer (>=3 critical, 2 important, 1 nice-to-have).
    count = verbatim mentions (min 1), +2 if the skill is first mentioned before any
    'Preferred / Nice to have / Bonus' heading. Skills the extractor normalised to a name that
    never appears verbatim (e.g. 'ML' -> 'machine learning') default to 1.
    """
    marker = _OPTIONAL_HEADER.search(job_text)
    optional_starts_at = marker.start() if marker else len(job_text)
    frequency = {}
    for skill in skills:
        positions = [m.start() for m in _skill_pattern(skill).finditer(job_text)]
        count = max(len(positions), 1)
        if positions and positions[0] < optional_starts_at:
            count += 2
        frequency[skill] = count
    return frequency


def _parse_hours(text):
    match = re.match(r"\s*(\d+)", text or "")
    return int(match.group(1)) if match else 0


def run_analysis(user_id, resume_text=None, resume_pdf=None, file_name="resume",
                 job_text="", job_title="Untitled role", company=None):
    resume_processor = pipeline.get_resume_processor()
    job_processor = pipeline.get_job_processor()
    orchestrator = pipeline.get_orchestrator()

    if resume_pdf is not None:
        try:
            resume_text = resume_processor.extract_text_from_pdf(io.BytesIO(resume_pdf))
        except ValueError:
            raise AnalysisError("We couldn't read that PDF. It may be corrupted or password-protected.")
    resume_text = (resume_text or "").replace("\x00", "").strip()
    if len(resume_text) < MIN_TEXT_CHARS:
        raise AnalysisError(
            "No readable text found in the resume. Scanned or image-only PDFs aren't supported: "
            "upload a text-based PDF or paste the text.")

    with pipeline.ml_lock:
        resume_skills = _dedupe(resume_processor.process_text(resume_text)["skills"])
        job_skills = _dedupe(job_processor.process_job_description(job_text)["skills"])
    if not resume_skills:
        raise AnalysisError("No skills were detected in the resume.")
    if not job_skills:
        raise AnalysisError("No skills were detected in the job description.")

    frequency = job_skill_frequency(job_text, job_skills)
    with pipeline.ml_lock:
        result = orchestrator.run(resume_skills, job_skills, job_skill_freq=frequency)

    report = result["report"]
    path_by_skill = {entry["skill"]: entry for entry in result["learning_path"]["learning_path"]}

    try:
        version, _ = ResumeHistoryService().save_version_if_changed(
            user_id, file_name, resume_skills, commit=False)
        resume = Resume(user_id=user_id, file_name=file_name, raw_text=None, file_path=None,
                        extracted_skills=resume_skills, resume_version_id=version.id)
        job = JobDescription(title=job_title, company=company, description_text=job_text,
                             extracted_skills=job_skills)
        db.session.add_all([resume, job])
        db.session.flush()

        analysis = Analysis(
            resume_id=resume.id,
            job_description_id=job.id,
            match_score=report["summary"]["overall_match"],
            matched_skills=report["matched_skills"],
            missing_skills=report["learning_priority_order"],
        )
        db.session.add(analysis)
        db.session.flush()

        for gap in report["skill_gaps"]:
            entry = path_by_skill.get(gap["skill"])
            db.session.add(SkillGap(
                analysis_id=analysis.id,
                skill_name=gap["skill"][:255],
                priority=gap["priority"],
                recommended_courses=entry["courses"] if entry else [],
                estimated_learning_time=f"{entry['estimated_hours']} hours" if entry else None,
            ))
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return analysis, result["from_cache"]


def serialize_analysis(analysis):
    gaps = sorted(analysis.skill_gaps,
                  key=lambda g: (PRIORITY_RANK.get(g.priority, 9), g.skill_name))
    resume, job = analysis.resume, analysis.job_description
    feedback = {}
    if resume.resume_version_id:
        feedback = FeedbackService().get_user_feedback(resume.user_id, resume.resume_version_id)
    return {
        "id": analysis.id,
        "created_at": _iso(analysis.created_at),
        "match_score": round(analysis.match_score or 0, 1),
        "job": {"title": job.title, "company": job.company},
        "job_skills": job.extracted_skills or [],
        "resume": {
            "file_name": resume.file_name,
            "version_id": resume.resume_version_id,
            "version_number": resume.version.version_number if resume.version else None,
            "skills": resume.extracted_skills or [],
        },
        "matched_skills": analysis.matched_skills or [],
        "skill_gaps": [{
            "skill": g.skill_name,
            "priority": g.priority,
            "courses": g.recommended_courses or [],
            "estimated_learning_time": g.estimated_learning_time,
        } for g in gaps],
        "estimated_total_hours": sum(_parse_hours(g.estimated_learning_time) for g in gaps),
        "feedback": feedback,
    }


def list_analyses(user_id, limit=50):
    rows = (Analysis.query
            .join(Resume, Analysis.resume_id == Resume.id)
            .filter(Resume.user_id == user_id)
            .options(joinedload(Analysis.job_description))
            .order_by(Analysis.created_at.desc(), Analysis.id.desc())
            .limit(limit).all())
    return [{
        "id": a.id,
        "created_at": _iso(a.created_at),
        "match_score": round(a.match_score or 0, 1),
        "job_title": a.job_description.title,
        "company": a.job_description.company,
        "gap_count": len(a.missing_skills or []),
    } for a in rows]


def get_owned_analysis(analysis_id, user_id):
    return (Analysis.query
            .join(Resume, Analysis.resume_id == Resume.id)
            .filter(Analysis.id == analysis_id, Resume.user_id == user_id)
            .first())


def save_skill_feedback(user_id, version_id, skill, is_correct):
    version = ResumeVersion.query.filter_by(id=version_id, user_id=user_id).first()
    if version is None:
        raise AnalysisError("Resume version not found.", 404)
    canonical = next((s for s in version.extracted_skills
                      if s.lower() == skill.strip().lower()), None)
    if canonical is None:  # stops junk feedback from skewing the aggregated accuracy report
        raise AnalysisError("That skill isn't part of this resume version.", 400)
    FeedbackService().upsert_feedback(user_id, version_id, canonical, is_correct)
tests/test_analysis_service.py
python
from src.services.analysis_service import _dedupe, job_skill_frequency

JOB = """Senior Engineer

REQUIREMENTS
- Python (Django) experience
- Strong Python skills

PREFERRED QUALIFICATIONS
- Kubernetes
"""


def test_required_skill_gets_priority_boost():
    freq = job_skill_frequency(JOB, ["Python", "Kubernetes"])
    assert freq["Python"] == 4       # two mentions + required boost
    assert freq["Kubernetes"] == 1   # only in the optional section: no boost


def test_skill_not_found_verbatim_defaults_to_one():
    assert job_skill_frequency("some unrelated text", ["Machine Learning"]) == {"Machine Learning": 1}


def test_word_boundaries_are_respected():
    assert job_skill_frequency("We use JavaScript daily", ["Java"])["Java"] == 1


def test_dedupe_is_case_insensitive_and_keeps_order():
    assert _dedupe(["Python", "python", " SQL ", ""]) == ["Python", "SQL"]

Checkpoint 2

bash
pytest tests/test_analysis_service.py -v
Step 3: Input validation
src/web/validators.py
python
import os
import re

from werkzeug.utils import secure_filename

from src.limits import MAX_FILE_BYTES, MAX_TEXT_CHARS, MIN_TEXT_CHARS

ALLOWED_EXTENSIONS = {".pdf", ".txt"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ValidationError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _clean_text(value, label, max_chars=MAX_TEXT_CHARS):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be text.")
    value = value.replace("\x00", "").strip()  # PostgreSQL rejects NUL characters
    if len(value) > max_chars:
        raise ValidationError(f"{label} is too long (max {max_chars:,} characters).")
    return value


def _short(value, label):
    """Optional short text. 200 bytes keeps the Fernet ciphertext inside the String(500) columns."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValidationError(f"{label} must be text.")
    value = value.replace("\x00", "").strip()
    if len(value.encode("utf-8")) > 200:
        raise ValidationError(f"{label} is too long.")
    return value


def parse_analysis_request(req):
    """Validates the multipart/form POST for /api/analyze and returns kwargs for run_analysis()."""
    form = req.form
    job_text = _clean_text(form.get("job_text"), "Job description")
    if len(job_text) < MIN_TEXT_CHARS:
        raise ValidationError(f"Job description is too short (min {MIN_TEXT_CHARS} characters).")
    job_title = _clean_text(form.get("job_title"), "Job title", max_chars=255) or "Untitled role"
    company = _clean_text(form.get("company"), "Company", max_chars=255) or None

    resume_text, resume_pdf, file_name = None, None, "pasted-resume.txt"
    upload = req.files.get("resume_file")

    if upload is not None and upload.filename:
        extension = os.path.splitext(upload.filename)[1].lower()
        if extension not in ALLOWED_EXTENSIONS:
            raise ValidationError("Only .pdf and .txt files are supported.")
        file_name = (secure_filename(upload.filename) or f"resume{extension}")[:255]

        data = upload.read(MAX_FILE_BYTES + 1)
        if not data:
            raise ValidationError("The uploaded file is empty.")
        if len(data) > MAX_FILE_BYTES:
            raise ValidationError("File too large (max 5 MB).", 413)

        if extension == ".pdf":
            if not data.startswith(b"%PDF-"):
                raise ValidationError("That file doesn't look like a valid PDF.")
            resume_pdf = data
        else:
            resume_text = _clean_text(data.decode("utf-8", errors="ignore"), "Resume")
    else:
        resume_text = _clean_text(form.get("resume_text"), "Resume")
        if not resume_text:
            raise ValidationError("Upload a resume (PDF or TXT) or paste its text.")

    if resume_text is not None and len(resume_text) < MIN_TEXT_CHARS:
        raise ValidationError(f"Resume text is too short (min {MIN_TEXT_CHARS} characters).")

    return {
        "resume_text": resume_text,
        "resume_pdf": resume_pdf,
        "file_name": file_name,
        "job_text": job_text,
        "job_title": job_title,
        "company": company,
    }


def validate_registration(data):
    email, password = data.get("email"), data.get("password")
    if not isinstance(email, str) or not isinstance(password, str):
        raise ValidationError("Email and password are required.")
    email = email.strip()
    if len(email.encode("utf-8")) > 254 or not EMAIL_RE.match(email):
        raise ValidationError("Enter a valid email address.")
    if len(password) < 8:
        raise ValidationError("Password must be at least 8 characters.")
    if len(password.encode("utf-8")) > 72:  # bcrypt only uses the first 72 bytes
        raise ValidationError("Password is too long (max 72 bytes).")
    return {
        "email": email,
        "password": password,
        "name": _short(data.get("name"), "Name"),
        "contact": _short(data.get("contact"), "Contact"),
    }


def validate_profile_update(data):
    return {"name": _short(data.get("name"), "Name"),
            "contact": _short(data.get("contact"), "Contact")}


def clean_code(value):
    code = str(value or "").replace(" ", "").strip()
    if not (code.isdigit() and len(code) == 6):
        raise ValidationError("Enter the 6-digit code from your authenticator app.")
    return code
src/web/routes/auth_routes.py: patches

Keep logout, get_profile, _finalize_login, and the admin list/ban/unban routes as they are. Add these imports and replace the functions below.

Imports and handler (top of file):

python
import time
from flask import Blueprint, request, jsonify, session, abort
# keep your existing flask_login / flask_jwt_extended / functools / service imports
from src.web.validators import ValidationError, validate_registration, validate_profile_update, clean_code

PENDING_2FA_SECONDS = 300


@auth_bp.errorhandler(ValidationError)
def handle_validation_error(e):
    return jsonify({"error": e.message}), e.status

Put the @auth_bp.errorhandler block after the line that creates auth_bp.

Replace roles_required: it now aborts, so the app-level handler returns JSON for API routes and an HTML page for browser routes.

python
def roles_required(*roles):
    """RBAC decorator: restricts a route to the given roles."""
    def decorator(f):
        @wraps(f)
        @login_required
        def wrapped(*args, **kwargs):
            if current_user.role not in roles:
                abort(403)
            return f(*args, **kwargs)
        return wrapped
    return decorator

Replace these route functions:

python
@auth_bp.route('/register', methods=['POST'])
def register():
    data = request.get_json(silent=True) or {}
    clean = validate_registration(data)
    try:
        user = user_service.register(email=clean['email'], password=clean['password'],
                                     name=clean['name'], contact=clean['contact'])
    except ValueError as e:
        return jsonify({"error": str(e)}), 409
    return jsonify({"message": "Registered successfully", "user_id": user.id}), 201


@auth_bp.route('/login', methods=['POST'])
def login():
    data = request.get_json(silent=True) or {}
    email, password = data.get('email'), data.get('password')
    if not isinstance(email, str) or not isinstance(password, str) or not email or not password:
        return jsonify({"error": "Email and password are required"}), 400

    user = user_service.authenticate(email, password)
    if not user:
        return jsonify({"error": "Invalid credentials"}), 401

    if user.is_2fa_enabled:
        session['pending_2fa_user_id'] = user.id
        session['pending_2fa_at'] = time.time()
        session.permanent = False
        return jsonify({"message": "2FA code required", "requires_2fa": True}), 200

    return _finalize_login(user)


@auth_bp.route('/verify-2fa', methods=['POST'])
def verify_2fa():
    pending_id = session.get('pending_2fa_user_id')
    started = session.get('pending_2fa_at', 0)
    if not pending_id or time.time() - started > PENDING_2FA_SECONDS:
        session.pop('pending_2fa_user_id', None)
        session.pop('pending_2fa_at', None)
        return jsonify({"error": "2FA session expired. Please log in again."}), 400

    from src.database.models import User
    user = User.query.get(pending_id)
    if user is None or user.is_banned:
        session.clear()
        return jsonify({"error": "Invalid credentials"}), 401

    code = clean_code((request.get_json(silent=True) or {}).get('code'))
    if not tfa_service.verify_code(user, code):
        return jsonify({"error": "Invalid 2FA code"}), 401

    session.pop('pending_2fa_user_id', None)
    session.pop('pending_2fa_at', None)
    return _finalize_login(user)


@auth_bp.route('/setup-2fa', methods=['POST'])
@login_required
def setup_2fa():
    # Re-running setup would overwrite the secret: lock-out risk, and a stolen session could swap the factor.
    if current_user.is_2fa_enabled:
        return jsonify({"error": "2FA is already enabled"}), 409
    profile = user_service.get_decrypted_profile(current_user)
    return jsonify(tfa_service.setup_2fa(current_user, profile['email'])), 200


@auth_bp.route('/confirm-2fa', methods=['POST'])
@login_required
def confirm_2fa():
    code = clean_code((request.get_json(silent=True) or {}).get('code'))
    if tfa_service.confirm_and_enable(current_user, code):
        return jsonify({"message": "2FA enabled"}), 200
    return jsonify({"error": "Invalid code"}), 400


@auth_bp.route('/profile', methods=['PUT'])
@login_required
def update_profile():
    clean = validate_profile_update(request.get_json(silent=True) or {})
    user_service.update_profile(current_user, name=clean['name'], contact=clean['contact'])
    return jsonify({"message": "Profile updated"}), 200
tests/test_analysis_api.py
python
import io

from tests.helpers import JOB_TEXT, analyze, register_and_login


def _pdf(content=b"%PDF-1.4 fake", name="cv.pdf"):
    return (io.BytesIO(content), name)


def test_analyze_requires_login(client):
    r = analyze(client)
    assert r.status_code == 401
    assert r.get_json()["error"]


def test_analyze_text_happy_path(client, fake_pipeline):
    register_and_login(client, "a@example.com")
    r = analyze(client, job_title="Backend Engineer", company="Acme")
    assert r.status_code == 201
    data = r.get_json()
    assert data["match_score"] == 25.0
    assert data["matched_skills"] == ["Python"]
    assert {g["skill"] for g in data["skill_gaps"]} == {"Docker", "AWS", "Kubernetes"}
    assert data["job"] == {"title": "Backend Engineer", "company": "Acme"}
    assert data["resume"]["version_number"] == 1
    assert data["estimated_total_hours"] == 30


def test_analysis_is_persisted_and_listed(client, fake_pipeline):
    register_and_login(client, "b@example.com")
    analysis_id = analyze(client).get_json()["id"]
    listing = client.get("/api/analyses").get_json()
    assert [a["id"] for a in listing] == [analysis_id]
    assert listing[0]["gap_count"] == 3
    assert client.get(f"/api/analyses/{analysis_id}").status_code == 200


def test_raw_resume_text_is_not_stored(client, fake_pipeline):
    from src.database.models import Resume
    register_and_login(client, "c@example.com")
    analyze(client)
    assert Resume.query.one().raw_text is None


def test_cannot_read_other_users_analysis(client, app, fake_pipeline):
    register_and_login(client, "owner@example.com")
    analysis_id = analyze(client).get_json()["id"]
    other = app.test_client()
    register_and_login(other, "intruder@example.com")
    assert other.get(f"/api/analyses/{analysis_id}").status_code == 404
    assert other.get("/api/analyses").get_json() == []


def test_pdf_upload(client, fake_pipeline):
    register_and_login(client, "d@example.com")
    r = client.post("/api/analyze", data={"resume_file": _pdf(), "job_text": JOB_TEXT})
    assert r.status_code == 201


def test_pdf_with_wrong_magic_bytes_rejected(client, fake_pipeline):
    register_and_login(client, "e@example.com")
    r = client.post("/api/analyze", data={"resume_file": _pdf(b"not a pdf"), "job_text": JOB_TEXT})
    assert r.status_code == 400


def test_wrong_extension_rejected(client, fake_pipeline):
    register_and_login(client, "f@example.com")
    r = client.post("/api/analyze",
                    data={"resume_file": _pdf(b"MZ", "virus.exe"), "job_text": JOB_TEXT})
    assert r.status_code == 400


def test_empty_file_rejected(client, fake_pipeline):
    register_and_login(client, "g@example.com")
    r = client.post("/api/analyze", data={"resume_file": _pdf(b""), "job_text": JOB_TEXT})
    assert r.status_code == 400


def test_scanned_pdf_returns_422(client, fake_pipeline):
    register_and_login(client, "h@example.com")
    r = client.post("/api/analyze",
                    data={"resume_file": _pdf(b"%PDF-1.4 EMPTY"), "job_text": JOB_TEXT})
    assert r.status_code == 422
    assert "scanned" in r.get_json()["error"].lower()


def test_job_text_too_short(client, fake_pipeline):
    register_and_login(client, "i@example.com")
    assert analyze(client, job_text="Python dev").status_code == 400


def test_resume_required(client, fake_pipeline):
    register_and_login(client, "j@example.com")
    r = client.post("/api/analyze", data={"job_text": JOB_TEXT})
    assert r.status_code == 400


def test_resume_without_skills_returns_422(client, fake_pipeline):
    register_and_login(client, "k@example.com")
    r = analyze(client, resume_text="x " * 40)
    assert r.status_code == 422
    assert "resume" in r.get_json()["error"].lower()


def test_job_without_skills_returns_422(client, fake_pipeline):
    register_and_login(client, "l@example.com")
    r = analyze(client, job_text="y " * 40)
    assert r.status_code == 422
    assert "job" in r.get_json()["error"].lower()
tests/test_auth_validation.py
python
import pyotp
import pytest

from src.database.models import User
from src.security.two_factor import TwoFactorService
from src.security.user_service import UserService
from tests.helpers import PASSWORD, register_and_login


@pytest.mark.parametrize("payload", [
    {},
    {"email": "nope", "password": PASSWORD},
    {"email": "a@b.co", "password": "short"},
    {"email": "a@b.co", "password": "x" * 73},
    {"email": 123, "password": PASSWORD},
])
def test_register_rejects_bad_input(client, payload):
    r = client.post("/auth/register", json=payload)
    assert r.status_code == 400
    assert r.get_json()["error"]


def test_register_with_non_json_body_returns_400(client):
    assert client.post("/auth/register", data="hello").status_code == 400


def test_duplicate_email_returns_409(client):
    client.post("/auth/register", json={"email": "dup@example.com", "password": PASSWORD})
    r = client.post("/auth/register", json={"email": "dup@example.com", "password": PASSWORD})
    assert r.status_code == 409


def test_login_requires_both_fields(client):
    assert client.post("/auth/login", json={"email": "a@b.co"}).status_code == 400


def test_verify_2fa_without_pending_login_returns_400(client):
    assert client.post("/auth/verify-2fa", json={"code": "123456"}).status_code == 400


def test_banned_user_loses_active_session(client, fake_pipeline):
    register_and_login(client, "ban@example.com")
    assert client.get("/api/analyses").status_code == 200
    UserService().ban_user(User.query.one().id)
    assert client.get("/api/analyses").status_code == 401


def test_cannot_overwrite_existing_2fa_secret(client):
    register_and_login(client, "tfa@example.com")
    user = User.query.one()
    tfa = TwoFactorService()
    setup = tfa.setup_2fa(user, "tfa@example.com")
    assert tfa.confirm_and_enable(user, pyotp.TOTP(setup["secret"]).now())
    assert client.post("/auth/setup-2fa").status_code == 409

Checkpoint 3

bash
pytest tests/test_analysis_api.py tests/test_auth_validation.py tests/test_auth_security.py -v
Step 4: History routes

Append to analysis_routes.py, with this import added at the top:

python
from src.services.resume_history_service import ResumeHistoryService
python
@analysis_bp.route('/history', methods=['GET'])
@login_required
def history():
    return jsonify(ResumeHistoryService().get_history(current_user.id)), 200


@analysis_bp.route('/history/compare', methods=['GET'])
@login_required
def compare_history():
    v_from = request.args.get('from', type=int)
    v_to = request.args.get('to', type=int)
    if v_from is None or v_to is None:
        raise ValidationError("Both 'from' and 'to' version numbers are required.")
    try:
        diff = ResumeHistoryService().compare_versions(current_user.id, v_from, v_to)
    except ValueError:
        return jsonify({"error": "One or both versions were not found."}), 404
    return jsonify({"from": v_from, "to": v_to, **diff}), 200
tests/test_history_api.py
python
from tests.helpers import RESUME_TEXT_V2, analyze, register_and_login


def test_history_requires_login(client):
    assert client.get("/api/history").status_code == 401


def test_unchanged_resume_does_not_create_new_version(client, fake_pipeline):
    register_and_login(client, "h1@example.com")
    analyze(client)
    analyze(client)
    history = client.get("/api/history").get_json()
    assert [v["version"] for v in history] == [1]


def test_changed_resume_creates_new_version(client, fake_pipeline):
    register_and_login(client, "h2@example.com")
    analyze(client)
    analyze(client, resume_text=RESUME_TEXT_V2)
    history = client.get("/api/history").get_json()
    assert [v["version"] for v in history] == [2, 1]
    assert [v["skill_count"] for v in history] == [5, 3]


def test_compare_versions(client, fake_pipeline):
    register_and_login(client, "h3@example.com")
    analyze(client)
    analyze(client, resume_text=RESUME_TEXT_V2)
    body = client.get("/api/history/compare?from=1&to=2").get_json()
    assert set(body["gained_skills"]) == {"Docker", "AWS"}
    assert body["lost_skills"] == []
    assert set(body["common_skills"]) == {"Python", "SQL", "Django"}


def test_compare_requires_both_params(client, fake_pipeline):
    register_and_login(client, "h4@example.com")
    assert client.get("/api/history/compare?from=1").status_code == 400


def test_compare_unknown_version_returns_404(client, fake_pipeline):
    register_and_login(client, "h5@example.com")
    analyze(client)
    assert client.get("/api/history/compare?from=1&to=9").status_code == 404


def test_history_is_per_user(client, app, fake_pipeline):
    register_and_login(client, "h6@example.com")
    analyze(client)
    other = app.test_client()
    register_and_login(other, "h7@example.com")
    assert other.get("/api/history").get_json() == []

Checkpoint 4: pytest tests/test_history_api.py -v

Step 5: Feedback routes

Append to analysis_routes.py, with these imports added at the top:

python
from src.database.models import Role
from src.services.feedback_service import FeedbackService
from src.web.routes.auth_routes import roles_required
python
@analysis_bp.route('/feedback', methods=['POST'])
@login_required
def submit_feedback():
    data = request.get_json(silent=True) or {}
    version_id, skill, is_correct = data.get('version_id'), data.get('skill'), data.get('is_correct')
    valid_id = isinstance(version_id, int) and not isinstance(version_id, bool)
    if not valid_id or not isinstance(skill, str) or not isinstance(is_correct, bool):
        raise ValidationError("version_id (integer), skill (string) and is_correct (boolean) are required.")
    svc.save_skill_feedback(current_user.id, version_id, skill, is_correct)
    return jsonify({"message": "Thanks, feedback saved."}), 200


@analysis_bp.route('/admin/feedback-report', methods=['GET'])
@roles_required(Role.ADMIN)
def feedback_report():
    return jsonify(FeedbackService().get_skill_accuracy_report()), 200
tests/test_feedback_api.py
python
from src.database.models import Role, SkillFeedback
from src.security.user_service import UserService
from tests.helpers import PASSWORD, analyze, register_and_login


def _start(client, email="fb@example.com"):
    register_and_login(client, email)
    data = analyze(client).get_json()
    return data["id"], data["resume"]["version_id"]


def test_feedback_requires_login(client):
    r = client.post("/api/feedback", json={"version_id": 1, "skill": "Python", "is_correct": True})
    assert r.status_code == 401


def test_feedback_is_upserted_not_duplicated(client, fake_pipeline):
    analysis_id, version_id = _start(client)
    r = client.post("/api/feedback",
                    json={"version_id": version_id, "skill": "Python", "is_correct": False})
    assert r.status_code == 200
    client.post("/api/feedback",
                json={"version_id": version_id, "skill": "python", "is_correct": True})
    rows = SkillFeedback.query.all()
    assert len(rows) == 1
    assert rows[0].is_correct is True and rows[0].skill_name == "Python"
    detail = client.get(f"/api/analyses/{analysis_id}").get_json()
    assert detail["feedback"] == {"Python": True}


def test_feedback_rejects_skill_not_in_resume(client, fake_pipeline):
    _, version_id = _start(client)
    r = client.post("/api/feedback",
                    json={"version_id": version_id, "skill": "Rust", "is_correct": True})
    assert r.status_code == 400


def test_feedback_rejects_other_users_version(client, app, fake_pipeline):
    _, version_id = _start(client)
    other = app.test_client()
    register_and_login(other, "fb2@example.com")
    r = other.post("/api/feedback",
                   json={"version_id": version_id, "skill": "Python", "is_correct": True})
    assert r.status_code == 404


def test_feedback_requires_boolean(client, fake_pipeline):
    _, version_id = _start(client)
    r = client.post("/api/feedback",
                    json={"version_id": version_id, "skill": "Python", "is_correct": "yes"})
    assert r.status_code == 400


def test_feedback_report_is_admin_only(client, app, fake_pipeline):
    _, version_id = _start(client)
    client.post("/api/feedback",
                json={"version_id": version_id, "skill": "Python", "is_correct": False})
    assert client.get("/api/admin/feedback-report").status_code == 403

    UserService().register(email="root@example.com", password=PASSWORD, role=Role.ADMIN)
    admin = app.test_client()
    assert admin.post("/auth/login", json={"email": "root@example.com",
                                           "password": PASSWORD}).status_code == 200
    r = admin.get("/api/admin/feedback-report")
    assert r.status_code == 200
    assert r.get_json()[0]["skill"] == "Python"
    assert r.get_json()[0]["accuracy_pct"] == 0.0

Checkpoint 5: pytest tests/test_feedback_api.py -v

Step 6: Main routes
src/web/routes/main_routes.py
python
from flask import Blueprint, redirect, render_template, url_for
from flask_login import current_user, login_required

from src.database.models import Role
from src.web.routes.auth_routes import roles_required

main_bp = Blueprint('main', __name__)


@main_bp.route('/')
def index():
    return render_template('index.html')


@main_bp.route('/login')
def login_page():
    if current_user.is_authenticated:
        return redirect(url_for('main.analyze_page'))
    return render_template('login.html')


@main_bp.route('/register')
def register_page():
    if current_user.is_authenticated:
        return redirect(url_for('main.analyze_page'))
    return render_template('register.html')


@main_bp.route('/analyze')
@login_required
def analyze_page():
    return render_template('analyze.html')


@main_bp.route('/results/<int:analysis_id>')
@login_required
def results_page(analysis_id):
    return render_template('results.html', analysis_id=analysis_id)


@main_bp.route('/history')
@login_required
def history_page():
    return render_template('history.html')


@main_bp.route('/profile')
@login_required
def profile_page():
    return render_template('profile.html')


@main_bp.route('/admin')
@roles_required(Role.ADMIN)
def admin_page():
    return render_template('admin.html')
Step 7: Frontend

Create templates/ and static/js/ in the project root, next to app.py.

Rules the code follows:

Every user-supplied string is inserted with textContent via the h() helper, never innerHTML. This prevents XSS from job titles, company names and file names.
Mobile-friendly: Bootstrap grid plus a viewport meta tag.
In production, pin the Bootstrap CDN links with SRI hashes from getbootstrap.com.
static/js/app.js
javascript
/* Shared helpers. Every page loads this first. */

function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value == null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat()) {
    if (child == null || child === false) continue;
    node.append(child); // strings become text nodes, so user data is never parsed as HTML
  }
  return node;
}

async function api(path, { method = 'GET', json, form } = {}) {
  const options = { method, credentials: 'same-origin', headers: {} };
  if (json !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(json);
  } else if (form) {
    options.body = form; // the browser sets the multipart boundary itself
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch (_) {
    throw new Error('Network error. Check your connection and try again.');
  }
  let data = null;
  try { data = await response.json(); } catch (_) { /* non-JSON body */ }

  const isLoginCall = path.startsWith('/auth/login') || path.startsWith('/auth/verify-2fa');
  if (response.status === 401 && !isLoginCall) {
    window.location.href = '/login';
    throw new Error('Please log in.');
  }
  if (!response.ok) throw new Error((data && data.error) || `Request failed (${response.status}).`);
  return data;
}

function showAlert(container, message, type = 'danger') {
  container.replaceChildren(h('div', { class: `alert alert-${type} mb-3`, role: 'alert' }, message));
}

function clearAlert(container) {
  container.replaceChildren();
}

function setBusy(button, busy, busyLabel = 'Working…') {
  if (busy) {
    button.dataset.label = button.textContent;
    button.textContent = busyLabel;
  } else if (button.dataset.label) {
    button.textContent = button.dataset.label;
  }
  button.disabled = busy;
}

function formatDate(iso) {
  return new Date(iso).toLocaleString();
}

document.addEventListener('DOMContentLoaded', () => {
  const logout = document.getElementById('logout-btn');
  if (logout) {
    logout.addEventListener('click', async () => {
      try { await api('/auth/logout', { method: 'POST' }); } catch (_) { /* already logged out */ }
      window.location.href = '/';
    });
  }
});
templates/base.html
html
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{% block title %}SkillGap{% endblock %}</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
</head>
<body class="bg-light">
<nav class="navbar navbar-expand-md navbar-dark bg-dark mb-4">
  <div class="container">
    <a class="navbar-brand" href="{{ url_for('main.index') }}">SkillGap</a>
    <button class="navbar-toggler" type="button" data-bs-toggle="collapse" data-bs-target="#nav"
            aria-controls="nav" aria-expanded="false" aria-label="Toggle navigation">
      <span class="navbar-toggler-icon"></span>
    </button>
    <div class="collapse navbar-collapse" id="nav">
      <ul class="navbar-nav me-auto">
        {% if current_user.is_authenticated %}
        <li class="nav-item"><a class="nav-link" href="{{ url_for('main.analyze_page') }}">Analyze</a></li>
        <li class="nav-item"><a class="nav-link" href="{{ url_for('main.history_page') }}">History</a></li>
        <li class="nav-item"><a class="nav-link" href="{{ url_for('main.profile_page') }}">Profile</a></li>
        {% if current_user.is_admin() %}
        <li class="nav-item"><a class="nav-link" href="{{ url_for('main.admin_page') }}">Admin</a></li>
        {% endif %}
        {% endif %}
      </ul>
      <ul class="navbar-nav align-items-md-center">
        {% if current_user.is_authenticated %}
        <li class="nav-item"><button id="logout-btn" class="btn btn-outline-light btn-sm">Log out</button></li>
        {% else %}
        <li class="nav-item"><a class="nav-link" href="{{ url_for('main.login_page') }}">Log in</a></li>
        <li class="nav-item"><a class="btn btn-primary btn-sm" href="{{ url_for('main.register_page') }}">Sign up</a></li>
        {% endif %}
      </ul>
    </div>
  </div>
</nav>

<main class="container pb-5">
  {% block content %}{% endblock %}
</main>

<script src="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/js/bootstrap.bundle.min.js"></script>
<script src="{{ url_for('static', filename='js/app.js') }}"></script>
{% block scripts %}{% endblock %}
</body>
</html>
templates/error.html

Standalone on purpose: if the database is down, an error page that extends base.html would fail too.

html
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{{ code }}: SkillGap</title>
  <link href="https://cdn.jsdelivr.net/npm/bootstrap@5.3.3/dist/css/bootstrap.min.css" rel="stylesheet">
</head>
<body class="bg-light">
  <div class="container text-center py-5">
    <h1 class="display-3 fw-bold">{{ code }}</h1>
    <p class="lead text-muted">{{ message }}</p>
    <a class="btn btn-primary" href="/">Back to home</a>
  </div>
</body>
</html>
templates/index.html
html
{% extends "base.html" %}
{% block content %}
<div class="text-center py-5">
  <h1 class="display-5 fw-bold">Know what's missing before you apply.</h1>
  <p class="lead text-muted mx-auto" style="max-width: 40rem">
    Paste a job description, add your resume, and SkillGap shows which skills you're missing,
    ranked by priority, with courses to close each gap.
  </p>
  {% if current_user.is_authenticated %}
  <a class="btn btn-primary btn-lg" href="{{ url_for('main.analyze_page') }}">Analyze a job</a>
  {% else %}
  <a class="btn btn-primary btn-lg me-2" href="{{ url_for('main.register_page') }}">Get started</a>
  <a class="btn btn-outline-secondary btn-lg" href="{{ url_for('main.login_page') }}">Log in</a>
  {% endif %}
</div>
<div class="row g-3 text-center">
  <div class="col-md-4"><div class="card h-100"><div class="card-body">
    <h2 class="h5">1. Add your resume</h2><p class="text-muted mb-0">Upload a text-based PDF or TXT, or paste the text.</p>
  </div></div></div>
  <div class="col-md-4"><div class="card h-100"><div class="card-body">
    <h2 class="h5">2. Paste the job</h2><p class="text-muted mb-0">We extract the skills the role asks for.</p>
  </div></div></div>
  <div class="col-md-4"><div class="card h-100"><div class="card-body">
    <h2 class="h5">3. Close the gaps</h2><p class="text-muted mb-0">See a match score, prioritized gaps and a learning path.</p>
  </div></div></div>
</div>
{% endblock %}
templates/login.html
html
{% extends "base.html" %}
{% block title %}Log in: SkillGap{% endblock %}
{% block content %}
<div class="mx-auto" style="max-width: 24rem">
  <h1 class="h3 mb-3">Log in</h1>
  <div id="alert"></div>

  <form id="login-form">
    <div class="mb-3"><label class="form-label" for="email">Email</label>
      <input class="form-control" id="email" name="email" type="email" autocomplete="username" required></div>
    <div class="mb-3"><label class="form-label" for="password">Password</label>
      <input class="form-control" id="password" name="password" type="password" autocomplete="current-password" required></div>
    <button class="btn btn-primary w-100" type="submit">Log in</button>
  </form>

  <form id="twofa-form" class="d-none">
    <div class="mb-3"><label class="form-label" for="code">Authenticator code</label>
      <input class="form-control" id="code" name="code" inputmode="numeric" maxlength="6"
             autocomplete="one-time-code" required></div>
    <button class="btn btn-primary w-100" type="submit">Verify</button>
  </form>

  <p class="text-muted mt-3 mb-0">No account? <a href="{{ url_for('main.register_page') }}">Sign up</a></p>
</div>
{% endblock %}
{% block scripts %}
<script>
const loginForm = document.getElementById('login-form');
const twoFaForm = document.getElementById('twofa-form');
const alertBox = document.getElementById('alert');

loginForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  clearAlert(alertBox);
  const button = loginForm.querySelector('button[type=submit]');
  setBusy(button, true, 'Logging in…');
  try {
    const result = await api('/auth/login', {
      method: 'POST',
      json: { email: loginForm.elements.email.value, password: loginForm.elements.password.value },
    });
    if (result.requires_2fa) {
      loginForm.classList.add('d-none');
      twoFaForm.classList.remove('d-none');
      twoFaForm.elements.code.focus();
      showAlert(alertBox, 'Enter the 6-digit code from your authenticator app.', 'info');
    } else {
      window.location.href = '/analyze';
    }
  } catch (error) {
    showAlert(alertBox, error.message);
  } finally {
    setBusy(button, false);
  }
});

twoFaForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  clearAlert(alertBox);
  const button = twoFaForm.querySelector('button[type=submit]');
  setBusy(button, true, 'Verifying…');
  try {
    await api('/auth/verify-2fa', { method: 'POST', json: { code: twoFaForm.elements.code.value } });
    window.location.href = '/analyze';
  } catch (error) {
    showAlert(alertBox, error.message);
  } finally {
    setBusy(button, false);
  }
});
</script>
{% endblock %}
templates/register.html
html
{% extends "base.html" %}
{% block title %}Sign up: SkillGap{% endblock %}
{% block content %}
<div class="mx-auto" style="max-width: 24rem">
  <h1 class="h3 mb-3">Create your account</h1>
  <div id="alert"></div>
  <form id="register-form">
    <div class="mb-3"><label class="form-label" for="email">Email</label>
      <input class="form-control" id="email" name="email" type="email" autocomplete="username" required></div>
    <div class="mb-3"><label class="form-label" for="password">Password</label>
      <input class="form-control" id="password" name="password" type="password" minlength="8" maxlength="72"
             autocomplete="new-password" required>
      <div class="form-text">At least 8 characters.</div></div>
    <div class="mb-3"><label class="form-label" for="name">Name (optional)</label>
      <input class="form-control" id="name" name="name" maxlength="60" autocomplete="name"></div>
    <div class="mb-3"><label class="form-label" for="contact">Contact (optional)</label>
      <input class="form-control" id="contact" name="contact" maxlength="40" autocomplete="tel"></div>
    <button class="btn btn-primary w-100" type="submit">Sign up</button>
  </form>
  <p class="text-muted mt-3 mb-0">Already registered? <a href="{{ url_for('main.login_page') }}">Log in</a></p>
</div>
{% endblock %}
{% block scripts %}
<script>
const form = document.getElementById('register-form');
const alertBox = document.getElementById('alert');

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  clearAlert(alertBox);
  const button = form.querySelector('button[type=submit]');
  setBusy(button, true, 'Creating account…');
  const credentials = { email: form.elements.email.value, password: form.elements.password.value };
  try {
    await api('/auth/register', {
      method: 'POST',
      json: { ...credentials, name: form.elements.name.value, contact: form.elements.contact.value },
    });
    await api('/auth/login', { method: 'POST', json: credentials });
    window.location.href = '/analyze';
  } catch (error) {
    showAlert(alertBox, error.message);
    setBusy(button, false);
  }
});
</script>
{% endblock %}
templates/analyze.html
html
{% extends "base.html" %}
{% block title %}Analyze: SkillGap{% endblock %}
{% block content %}
<h1 class="h3 mb-3">Analyze a job</h1>
<div id="alert"></div>

<form id="analyze-form">
  <div class="row g-4">
    <div class="col-md-6">
      <div class="card h-100"><div class="card-body">
        <h2 class="h5">Your resume</h2>
        <div class="mb-3">
          <label class="form-label" for="resume_file">Upload (PDF or TXT, max 5 MB)</label>
          <input class="form-control" id="resume_file" name="resume_file" type="file" accept=".pdf,.txt">
          <div class="form-text">Text-based PDFs only; scanned images aren't supported. If you upload a file, the pasted text below is ignored.</div>
        </div>
        <div>
          <label class="form-label" for="resume_text">…or paste the text</label>
          <textarea class="form-control" id="resume_text" name="resume_text" rows="10"></textarea>
        </div>
      </div></div>
    </div>
    <div class="col-md-6">
      <div class="card h-100"><div class="card-body">
        <h2 class="h5">The job</h2>
        <div class="row g-2 mb-3">
          <div class="col-sm-6"><label class="form-label" for="job_title">Title (optional)</label>
            <input class="form-control" id="job_title" name="job_title" maxlength="255"></div>
          <div class="col-sm-6"><label class="form-label" for="company">Company (optional)</label>
            <input class="form-control" id="company" name="company" maxlength="255"></div>
        </div>
        <label class="form-label" for="job_text">Job description</label>
        <textarea class="form-control" id="job_text" name="job_text" rows="10" required></textarea>
      </div></div>
    </div>
  </div>

  <div class="d-flex align-items-center gap-3 mt-4">
    <button class="btn btn-primary btn-lg" type="submit">Analyze</button>
    <div id="busy-note" class="text-muted d-none">
      <span class="spinner-border spinner-border-sm me-2"></span>
      Analyzing… the first run after a restart can take up to a minute while the models load.
    </div>
  </div>
</form>
{% endblock %}
{% block scripts %}
<script>
const form = document.getElementById('analyze-form');
const alertBox = document.getElementById('alert');
const busyNote = document.getElementById('busy-note');

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  clearAlert(alertBox);
  const file = form.elements.resume_file.files[0];
  if (file && file.size > 5 * 1024 * 1024) return showAlert(alertBox, 'That file is larger than 5 MB.');
  if (!file && !form.elements.resume_text.value.trim()) {
    return showAlert(alertBox, 'Upload a resume or paste its text.');
  }

  const button = form.querySelector('button[type=submit]');
  setBusy(button, true, 'Analyzing…');
  busyNote.classList.remove('d-none');
  try {
    const result = await api('/api/analyze', { method: 'POST', form: new FormData(form) });
    window.location.href = `/results/${result.id}`;
  } catch (error) {
    showAlert(alertBox, error.message);
    setBusy(button, false);
    busyNote.classList.add('d-none');
  }
});
</script>
{% endblock %}
templates/results.html
html
{% extends "base.html" %}
{% block title %}Results: SkillGap{% endblock %}
{% block content %}
<div id="alert"></div>
<div id="result"><div class="text-center text-muted py-5"><span class="spinner-border"></span></div></div>
{% endblock %}
{% block scripts %}
<script>
const analysisId = {{ analysis_id|tojson }};
const alertBox = document.getElementById('alert');
const PRIORITY_CLASS = { CRITICAL: 'danger', IMPORTANT: 'warning', NICE_TO_HAVE: 'secondary' };
const PRIORITY_LABEL = { CRITICAL: 'Critical', IMPORTANT: 'Important', NICE_TO_HAVE: 'Nice to have' };

const scoreColor = (score) => (score >= 70 ? 'success' : score >= 40 ? 'warning' : 'danger');

function scoreCard(data) {
  return h('div', { class: 'card mb-4' }, h('div', { class: 'card-body' },
    h('div', { class: 'd-flex align-items-baseline gap-2 flex-wrap' },
      h('span', { class: 'display-5 fw-bold' }, `${data.match_score}%`),
      h('span', { class: 'text-muted' },
        `${data.matched_skills.length} of ${data.job_skills.length} job skills matched`)),
    h('div', { class: 'progress mt-2', style: 'height: 12px' },
      h('div', { class: `progress-bar bg-${scoreColor(data.match_score)}`,
                 style: `width: ${data.match_score}%` }))));
}

function gapsCard(data) {
  if (!data.skill_gaps.length) {
    return h('div', { class: 'alert alert-success' }, 'No gaps: your resume covers every skill we detected in this job.');
  }
  const rows = data.skill_gaps.map((gap) => h('tr', {},
    h('td', { class: 'fw-semibold' }, gap.skill),
    h('td', {}, h('span', { class: `badge text-bg-${PRIORITY_CLASS[gap.priority] || 'secondary'}` },
      PRIORITY_LABEL[gap.priority] || gap.priority)),
    h('td', {}, gap.courses.length
      ? gap.courses.map((course) => h('div', {}, course.name,
          h('span', { class: 'text-muted' }, ` (${course.platform})`)))
      : h('span', { class: 'text-muted' }, 'No curated course yet')),
    h('td', {}, gap.estimated_learning_time || '-')));

  return h('div', { class: 'card mb-4' },
    h('div', { class: 'card-header fw-semibold' }, 'Skill gaps, most important first'),
    h('div', { class: 'table-responsive' },
      h('table', { class: 'table align-middle mb-0' },
        h('thead', {}, h('tr', {}, ['Skill', 'Priority', 'Suggested courses', 'Est. time'].map((t) => h('th', {}, t)))),
        h('tbody', {}, rows))),
    h('div', { class: 'card-footer text-muted' },
      `Estimated total effort for the courses listed: ${data.estimated_total_hours} hours`));
}

function matchedCard(data) {
  return h('div', { class: 'card mb-4' }, h('div', { class: 'card-body' },
    h('h2', { class: 'h5' }, 'Skills you already have'),
    data.matched_skills.length
      ? h('div', { class: 'd-flex flex-wrap gap-2' },
          data.matched_skills.map((skill) => h('span', { class: 'badge text-bg-success' }, skill)))
      : h('span', { class: 'text-muted' }, 'No direct matches yet.')));
}

function feedbackRow(versionId, skill, state, feedbackAlert) {
  const yes = h('button', { class: 'btn btn-sm btn-outline-success', type: 'button', title: 'Correct' }, '✓');
  const no = h('button', { class: 'btn btn-sm btn-outline-danger', type: 'button', title: 'Not a skill on my resume' }, '✗');
  const mark = (value) => {
    yes.classList.toggle('active', value === true);
    no.classList.toggle('active', value === false);
  };
  mark(state);
  for (const [button, value] of [[yes, true], [no, false]]) {
    button.addEventListener('click', async () => {
      try {
        await api('/api/feedback', { method: 'POST',
          json: { version_id: versionId, skill, is_correct: value } });
        mark(value);
        clearAlert(feedbackAlert);
      } catch (error) {
        showAlert(feedbackAlert, error.message);
      }
    });
  }
  return h('div', { class: 'd-flex align-items-center gap-2 border rounded bg-white px-2 py-1' },
    h('span', {}, skill), yes, no);
}

function feedbackCard(data) {
  const versionId = data.resume.version_id;
  if (!versionId) return null;
  const feedbackAlert = h('div', {});
  return h('div', { class: 'card mb-4' }, h('div', { class: 'card-body' },
    h('h2', { class: 'h5' }, 'Did we read your resume correctly?'),
    h('p', { class: 'text-muted' }, 'Mark each detected skill. ✓ = correct, ✗ = wrong. This helps us improve extraction.'),
    feedbackAlert,
    h('div', { class: 'd-flex flex-wrap gap-2' },
      data.resume.skills.map((skill) => feedbackRow(versionId, skill, data.feedback[skill], feedbackAlert)))));
}

function render(data) {
  document.getElementById('result').replaceChildren(
    h('div', { class: 'd-flex justify-content-between align-items-start flex-wrap gap-2 mb-3' },
      h('div', {},
        h('h1', { class: 'h3 mb-1' }, data.job.title),
        h('div', { class: 'text-muted' },
          `${data.job.company || 'Company not specified'} · ${formatDate(data.created_at)} · resume v${data.resume.version_number}`)),
      h('a', { class: 'btn btn-outline-primary', href: '/analyze' }, 'New analysis')),
    scoreCard(data), gapsCard(data), matchedCard(data), feedbackCard(data));
}

api(`/api/analyses/${analysisId}`)
  .then(render)
  .catch((error) => {
    document.getElementById('result').replaceChildren();
    showAlert(alertBox, error.message);
  });
</script>
{% endblock %}
templates/history.html
html
{% extends "base.html" %}
{% block title %}History: SkillGap{% endblock %}
{% block content %}
<h1 class="h3 mb-3">History</h1>
<div id="alert"></div>

<div class="card mb-4">
  <div class="card-header fw-semibold">Past analyses</div>
  <div class="table-responsive"><table class="table align-middle mb-0">
    <thead><tr><th>Date</th><th>Job</th><th>Company</th><th>Match</th><th>Gaps</th><th></th></tr></thead>
    <tbody id="analyses-body"></tbody>
  </table></div>
</div>

<div class="card">
  <div class="card-header fw-semibold">Resume versions</div>
  <div class="card-body">
    <div class="table-responsive mb-3"><table class="table align-middle mb-0">
      <thead><tr><th>Version</th><th>File</th><th>Skills</th><th>Date</th></tr></thead>
      <tbody id="versions-body"></tbody>
    </table></div>
    <div id="compare-controls" class="row g-2 align-items-end d-none">
      <div class="col-auto"><label class="form-label" for="from-select">From</label>
        <select class="form-select" id="from-select"></select></div>
      <div class="col-auto"><label class="form-label" for="to-select">To</label>
        <select class="form-select" id="to-select"></select></div>
      <div class="col-auto"><button class="btn btn-primary" id="compare-btn" type="button">Compare</button></div>
    </div>
    <div id="compare-result" class="mt-3"></div>
  </div>
</div>
{% endblock %}
{% block scripts %}
<script>
const alertBox = document.getElementById('alert');

function renderAnalyses(items) {
  const body = document.getElementById('analyses-body');
  if (!items.length) {
    body.replaceChildren(h('tr', {}, h('td', { colspan: 6, class: 'text-muted' }, 'No analyses yet.')));
    return;
  }
  body.replaceChildren(...items.map((item) => h('tr', {},
    h('td', {}, formatDate(item.created_at)),
    h('td', {}, item.job_title),
    h('td', {}, item.company || '-'),
    h('td', {}, `${item.match_score}%`),
    h('td', {}, item.gap_count),
    h('td', {}, h('a', { class: 'btn btn-sm btn-outline-primary', href: `/results/${item.id}` }, 'Open')))));
}

function renderVersions(versions) {
  const body = document.getElementById('versions-body');
  if (!versions.length) {
    body.replaceChildren(h('tr', {}, h('td', { colspan: 4, class: 'text-muted' }, 'No resume versions yet.')));
    return;
  }
  body.replaceChildren(...versions.map((v) => h('tr', {},
    h('td', {}, `v${v.version}`), h('td', {}, v.file_name),
    h('td', {}, v.skill_count), h('td', {}, formatDate(v.created_at)))));

  if (versions.length < 2) return;
  const fromSelect = document.getElementById('from-select');
  const toSelect = document.getElementById('to-select');
  const options = () => versions.map((v) => h('option', { value: v.version }, `v${v.version} · ${v.file_name}`));
  fromSelect.replaceChildren(...options());
  toSelect.replaceChildren(...options());
  fromSelect.value = versions[versions.length - 1].version; // oldest
  toSelect.value = versions[0].version;                      // newest
  document.getElementById('compare-controls').classList.remove('d-none');
}

function skillColumn(title, skills, badgeClass) {
  return h('div', { class: 'col-md-4' },
    h('h3', { class: 'h6' }, `${title} (${skills.length})`),
    skills.length
      ? h('div', { class: 'd-flex flex-wrap gap-1' },
          skills.map((skill) => h('span', { class: `badge text-bg-${badgeClass}` }, skill)))
      : h('span', { class: 'text-muted' }, 'None'));
}

document.getElementById('compare-btn').addEventListener('click', async () => {
  const from = document.getElementById('from-select').value;
  const to = document.getElementById('to-select').value;
  try {
    const diff = await api(`/api/history/compare?from=${encodeURIComponent(from)}&to=${encodeURIComponent(to)}`);
    document.getElementById('compare-result').replaceChildren(
      h('div', { class: 'row g-3' },
        skillColumn('Gained', diff.gained_skills, 'success'),
        skillColumn('Lost', diff.lost_skills, 'danger'),
        skillColumn('Unchanged', diff.common_skills, 'secondary')));
  } catch (error) {
    showAlert(alertBox, error.message);
  }
});

Promise.all([api('/api/analyses'), api('/api/history')])
  .then(([analyses, versions]) => { renderAnalyses(analyses); renderVersions(versions); })
  .catch((error) => showAlert(alertBox, error.message));
</script>
{% endblock %}
templates/profile.html
html
{% extends "base.html" %}
{% block title %}Profile: SkillGap{% endblock %}
{% block content %}
<h1 class="h3 mb-3">Profile</h1>
<div id="alert"></div>
<div class="row g-4">
  <div class="col-md-6"><div class="card h-100"><div class="card-body">
    <h2 class="h5">Your details</h2>
    <p class="text-muted" id="identity-line"></p>
    <form id="profile-form">
      <div class="mb-3"><label class="form-label" for="name">Name</label>
        <input class="form-control" id="name" name="name" maxlength="60"></div>
      <div class="mb-3"><label class="form-label" for="contact">Contact</label>
        <input class="form-control" id="contact" name="contact" maxlength="40"></div>
      <button class="btn btn-primary" type="submit">Save</button>
    </form>
  </div></div></div>
  <div class="col-md-6"><div class="card h-100"><div class="card-body" id="twofa-card"></div></div></div>
</div>
{% endblock %}
{% block scripts %}
<script>
const alertBox = document.getElementById('alert');
const profileForm = document.getElementById('profile-form');
const twofaCard = document.getElementById('twofa-card');

function renderTwoFactor(enabled) {
  const title = h('h2', { class: 'h5' }, 'Two-factor authentication');
  if (enabled) {
    twofaCard.replaceChildren(title, h('span', { class: 'badge text-bg-success' }, 'Enabled'));
    return;
  }
  const start = h('button', { class: 'btn btn-outline-primary', type: 'button' }, 'Set up 2FA');
  start.addEventListener('click', async () => {
    setBusy(start, true);
    try {
      showSetup(await api('/auth/setup-2fa', { method: 'POST' }));
    } catch (error) {
      showAlert(alertBox, error.message);
      setBusy(start, false);
    }
  });
  twofaCard.replaceChildren(title,
    h('p', { class: 'text-muted' }, 'Add a second login step using an authenticator app.'), start);
}

function showSetup(setup) {
  const input = h('input', { class: 'form-control', inputmode: 'numeric', maxlength: 6,
                             placeholder: '6-digit code', autocomplete: 'one-time-code' });
  const confirm = h('button', { class: 'btn btn-primary', type: 'button' }, 'Confirm and enable');
  confirm.addEventListener('click', async () => {
    setBusy(confirm, true);
    try {
      await api('/auth/confirm-2fa', { method: 'POST', json: { code: input.value } });
      showAlert(alertBox, 'Two-factor authentication is now on.', 'success');
      renderTwoFactor(true);
    } catch (error) {
      showAlert(alertBox, error.message);
      setBusy(confirm, false);
    }
  });
  twofaCard.replaceChildren(
    h('h2', { class: 'h5' }, 'Scan with your authenticator app'),
    h('img', { src: `data:image/png;base64,${setup.qr_code_base64}`, alt: '2FA QR code',
               class: 'img-fluid mb-2', width: 200 }),
    h('p', { class: 'small text-muted' }, 'Can\u2019t scan? Enter this key manually: ', h('code', {}, setup.secret)),
    h('div', { class: 'input-group' }, input, confirm));
}

profileForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = profileForm.querySelector('button[type=submit]');
  setBusy(button, true, 'Saving…');
  try {
    await api('/auth/profile', { method: 'PUT',
      json: { name: profileForm.elements.name.value, contact: profileForm.elements.contact.value } });
    showAlert(alertBox, 'Profile updated.', 'success');
  } catch (error) {
    showAlert(alertBox, error.message);
  } finally {
    setBusy(button, false);
  }
});

api('/auth/profile').then((profile) => {
  document.getElementById('identity-line').textContent = `${profile.email} · ${profile.role}`;
  profileForm.elements.name.value = profile.name || '';
  profileForm.elements.contact.value = profile.contact || '';
  renderTwoFactor(profile.is_2fa_enabled);
}).catch((error) => showAlert(alertBox, error.message));
</script>
{% endblock %}
templates/admin.html

Admins see user IDs, roles and status only, never decrypted emails. That's deliberate.

html
{% extends "base.html" %}
{% block title %}Admin: SkillGap{% endblock %}
{% block content %}
<h1 class="h3 mb-3">Admin</h1>
<div id="alert"></div>

<div class="card mb-4">
  <div class="card-header fw-semibold">Users</div>
  <div class="table-responsive"><table class="table align-middle mb-0">
    <thead><tr><th>ID</th><th>Role</th><th>Status</th><th></th></tr></thead>
    <tbody id="users-body"></tbody>
  </table></div>
</div>

<div class="card">
  <div class="card-header fw-semibold">Skill extraction accuracy (from user feedback)</div>
  <div class="table-responsive"><table class="table align-middle mb-0">
    <thead><tr><th>Skill</th><th>Responses</th><th>Marked wrong</th><th>Accuracy</th></tr></thead>
    <tbody id="report-body"></tbody>
  </table></div>
</div>
{% endblock %}
{% block scripts %}
<script>
const myId = {{ current_user.id|tojson }};
const alertBox = document.getElementById('alert');

async function toggleBan(user) {
  const action = user.is_banned ? 'unban' : 'ban';
  try {
    await api(`/auth/admin/users/${user.id}/${action}`, { method: 'POST' });
    await loadUsers();
  } catch (error) {
    showAlert(alertBox, error.message);
  }
}

async function loadUsers() {
  const users = await api('/auth/admin/users');
  document.getElementById('users-body').replaceChildren(...users.map((user) => {
    const action = user.id === myId
      ? h('span', { class: 'text-muted' }, 'you')
      : h('button', { class: `btn btn-sm btn-outline-${user.is_banned ? 'success' : 'danger'}`,
                      type: 'button', onclick: () => toggleBan(user) },
          user.is_banned ? 'Unban' : 'Ban');
    return h('tr', {},
      h('td', {}, user.id), h('td', {}, user.role),
      h('td', {}, h('span', { class: `badge text-bg-${user.is_banned ? 'danger' : 'success'}` },
        user.is_banned ? 'Banned' : 'Active')),
      h('td', {}, action));
  }));
}

async function loadReport() {
  const rows = await api('/api/admin/feedback-report');
  const body = document.getElementById('report-body');
  if (!rows.length) {
    body.replaceChildren(h('tr', {}, h('td', { colspan: 4, class: 'text-muted' }, 'No feedback yet.')));
    return;
  }
  body.replaceChildren(...rows.map((row) => h('tr', {},
    h('td', {}, row.skill), h('td', {}, row.total_feedback),
    h('td', {}, row.incorrect_count), h('td', {}, `${row.accuracy_pct}%`))));
}

Promise.all([loadUsers(), loadReport()]).catch((error) => showAlert(alertBox, error.message));
</script>
{% endblock %}
tests/test_pages.py
python
from src.database.models import Role
from src.security.user_service import UserService
from tests.helpers import PASSWORD, register_and_login

PUBLIC_PAGES = ["/", "/login", "/register"]
PRIVATE_PAGES = ["/analyze", "/history", "/profile", "/results/1"]


def test_public_pages_render(client):
    for path in PUBLIC_PAGES:
        assert client.get(path).status_code == 200, path


def test_private_pages_redirect_when_logged_out(client):
    for path in PRIVATE_PAGES + ["/admin"]:
        r = client.get(path)
        assert r.status_code == 302 and r.headers["Location"].endswith("/login"), path


def test_private_pages_render_when_logged_in(client):
    register_and_login(client, "pages@example.com")
    for path in PRIVATE_PAGES:
        assert client.get(path).status_code == 200, path


def test_login_page_redirects_when_already_logged_in(client):
    register_and_login(client, "again@example.com")
    r = client.get("/login")
    assert r.status_code == 302 and r.headers["Location"].endswith("/analyze")


def test_admin_page_forbidden_for_regular_user(client):
    register_and_login(client, "plain@example.com")
    r = client.get("/admin")
    assert r.status_code == 403
    assert b"permission" in r.data.lower()


def test_admin_page_renders_for_admin(client, app):
    UserService().register(email="boss@example.com", password=PASSWORD, role=Role.ADMIN)
    assert client.post("/auth/login", json={"email": "boss@example.com",
                                            "password": PASSWORD}).status_code == 200
    assert client.get("/admin").status_code == 200


def test_unknown_page_returns_html_404(client):
    r = client.get("/nope")
    assert r.status_code == 404 and "text/html" in r.content_type


def test_unknown_api_route_returns_json_404(client):
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.get_json()["error"]
tests/test_real_pipeline.py

Everything above runs on fakes. This is the one test that exercises the real models.

python
import os

import pytest

from tests.helpers import analyze, register_and_login

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_SLOW") != "1",
    reason="Loads spaCy + torch models. Run with RUN_SLOW=1.")


def test_real_models_end_to_end(client):
    register_and_login(client, "real@example.com")
    with open("data/raw/sample_resume_1.txt", encoding="utf-8") as f:
        resume = f.read()
    with open("data/raw/job_ml_engineer.txt", encoding="utf-8") as f:
        job = f.read()

    r = analyze(client, resume_text=resume, job_text=job, job_title="ML Engineer")
    assert r.status_code == 201, r.get_json()
    data = r.get_json()
    assert data["resume"]["skills"] and data["job_skills"]
    assert 0 <= data["match_score"] <= 100

    analyze(client, resume_text=resume, job_text=job)  # same resume again
    assert len(client.get("/api/history").get_json()) == 1

## Review outcome and implementation notes

The plan is implemented with repository-specific adjustments. In particular:

- The existing `create_app(config_overrides=None, create_tables=True)` contract is retained so tests can configure SQLite before the database engine is initialized.
- Feedback logic extends the existing `src/services/feedback_services.py`; this repository does not use the proposed singular `feedback_service.py` module name.
- `Resume.resume_version_id` is added as a nullable relation, and startup applies a guarded additive column migration for databases whose `resumes` table already exists. `db.create_all()` alone would not update that old table.
- The old Phase 1 pytest module referenced a removed `Database` class and prevented pytest collection. It was replaced with an opt-in extraction smoke test. Phase 1/2 and real-model checks require `RUN_SLOW=1`; normal tests use isolated SQLite and deterministic fake pipeline objects.
- The global handler handles Werkzeug `HTTPException` values. It does not convert arbitrary Python exceptions to HTTP errors; unexpected errors retain Flask's normal 500 handling and logging.
- The Docker image installs CPU-only PyTorch and bakes NLP assets into the image. This avoids runtime model downloads but substantially increases image size and memory requirements. Docker build and Render resource fit still need to be verified on a machine with Docker and the intended hosting plan.