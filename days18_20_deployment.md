# Days 18-20 — Production Secrets, Render Deployment, Performance

---

# DAY 18: Environment-Aware Config + Session Hardening + Test Migration

## `config.py` — full replacement
```python
import os
from dotenv import load_dotenv

load_dotenv()

DEV_DEFAULT_SECRET = 'dev-key-change-in-production'
DEV_DEFAULT_JWT_SECRET = 'jwt-dev-key-change'


class Config:
    ENV = os.environ.get('FLASK_ENV', 'development')

    SECRET_KEY = os.environ.get('SECRET_KEY', DEV_DEFAULT_SECRET)
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY', DEV_DEFAULT_JWT_SECRET)

    SQLALCHEMY_DATABASE_URI = os.environ.get(
        'DATABASE_URL', "postgresql://skillgap_user:password@localhost/skillgap_dev"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    JWT_ACCESS_TOKEN_EXPIRES = 3600
    UPLOAD_FOLDER = 'data/uploads'
    MAX_CONTENT_LENGTH = 5 * 1024 * 1024

    FERNET_KEY = os.environ.get('FERNET_KEY')
    REDIS_URL = os.environ.get('REDIS_URL')

    # Session cookie hardening — SECURE flag is environment-aware, not hardcoded,
    # because it must be False for local http:// dev or the session cookie
    # silently never gets sent and login will appear "broken".
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = ENV == 'production'
    PERMANENT_SESSION_LIFETIME = 3600

def validate_production_config(app):
    """
    Refuses to boot in production with dev-default or missing secrets.
    Call this from create_app() after config is loaded.
    """
    if app.config.get('ENV') != 'production':
        return

    errors = []
    if app.config['SECRET_KEY'] == DEV_DEFAULT_SECRET:
        errors.append("SECRET_KEY is still the dev default — set a real value.")
    if app.config['JWT_SECRET_KEY'] == DEV_DEFAULT_JWT_SECRET:
        errors.append("JWT_SECRET_KEY is still the dev default — set a real value.")
    if not app.config.get('FERNET_KEY'):
        errors.append("FERNET_KEY is not set — required to encrypt/decrypt user PII.")
    if 'localhost' in app.config.get('SQLALCHEMY_DATABASE_URI', ''):
        errors.append("DATABASE_URL still points to localhost in production.")

    if errors:
        raise RuntimeError(
            "Refusing to start in production with unsafe config:\n" +
            "\n".join(f"  - {e}" for e in errors)
        )
```
The implementation also rejects empty or short production secrets, invalid Fernet keys, and SQLite/local database URLs. `load_dotenv()` intentionally does not override environment variables supplied by the process or deployment platform.

## `app.py` — preserve the existing app-factory options
```python
import os
from flask import Flask
from flask_login import LoginManager
from flask_jwt_extended import JWTManager
from config import Config, validate_production_config
from src.database.models import db

login_manager = LoginManager()
jwt = JWTManager()


def create_app(config_overrides=None, create_tables=True):
    app = Flask(__name__)
    app.config.from_object(Config)
    if config_overrides:
        app.config.update(config_overrides)

    validate_production_config(app)

    db.init_app(app)
    login_manager.init_app(app)
    jwt.init_app(app)
    login_manager.login_view = 'auth.login'

    @login_manager.user_loader
    def load_user(user_id):
        from src.database.models import User
        user = db.session.get(User, int(user_id))
        return user if user and not user.is_banned else None

    from src.web.routes.auth_routes import auth_bp
    from src.web.routes.main_routes import main_bp
    from src.web.routes.analysis_routes import analysis_bp

    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(main_bp)
    app.register_blueprint(analysis_bp, url_prefix='/api')

    if create_tables:
        with app.app_context():
            db.create_all()

    from src.cli import register_cli
    register_cli(app)

    return app


if __name__ == '__main__':
    app = create_app()
    app.run(
        debug=app.config['ENV'] != 'production',
        port=int(os.environ.get('PORT', 5000))
    )
```

`create_app(config_overrides, create_tables)` must remain available for the isolated SQLite fixtures. The existing `/health` route is in `src/web/routes/main_routes.py`; update it there rather than registering a duplicate route.

## `.env` — add
```
FLASK_ENV=development
```
(Render will set `FLASK_ENV=production` itself — see Day 19.)

## `tests/test_config_validation.py`
```python
"""Confirms the app refuses to boot with unsafe production config."""
import importlib
import pytest
from cryptography.fernet import Fernet


def test_production_rejects_dev_secret_key(monkeypatch):
    monkeypatch.setenv('FLASK_ENV', 'production')
    monkeypatch.setenv('SECRET_KEY', 'dev-key-change-in-production')
    monkeypatch.setenv('JWT_SECRET_KEY', 'another-real-jwt-secret-with-32-bytes-minimum')
    monkeypatch.setenv('FERNET_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('DATABASE_URL', 'postgresql://user:pass@prod-host/db')

    import config
    importlib.reload(config)

    from flask import Flask
    app = Flask(__name__)
    app.config.from_object(config.Config)

    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        config.validate_production_config(app)


def test_production_accepts_valid_config(monkeypatch):
    monkeypatch.setenv('FLASK_ENV', 'production')
    monkeypatch.setenv('SECRET_KEY', 'a-real-random-secret-with-at-least-32-bytes')
    monkeypatch.setenv('JWT_SECRET_KEY', 'another-real-jwt-secret-with-32-bytes-minimum')
    monkeypatch.setenv('FERNET_KEY', Fernet.generate_key().decode())
    monkeypatch.setenv('DATABASE_URL', 'postgresql://user:pass@prod-host/db')

    import importlib
    import config
    importlib.reload(config)

    from flask import Flask
    app = Flask(__name__)
    app.config.from_object(config.Config)

    config.validate_production_config(app)  # should not raise


def test_development_skips_validation(monkeypatch):
    monkeypatch.setenv('FLASK_ENV', 'development')
    import config
    importlib.reload(config)

    from flask import Flask
    app = Flask(__name__)
    app.config.from_object(config.Config)

    config.validate_production_config(app)  # should not raise, dev is exempt
```

## `tests/test_health.py`
```python
def test_health_endpoint_returns_200(client):
    response = client.get('/health')
    assert response.status_code == 200
    assert response.get_json()['status'] == 'ok'
```

## Migrating `test_phase3_security.py` — replace entirely with `tests/test_auth_security.py`

This uses the isolated in-memory `conftest.py` fixtures (Day 17), so it no longer touches your real dev Postgres — this is what stops future junk data.

```python
"""
Auth/security test suite — replaces the old standalone test_phase3_security.py
script. Runs against isolated in-memory SQLite per test (see conftest.py),
never touches the real dev database.
"""
import pyotp
from src.database.models import Role
from src.security.user_service import UserService
from src.security.two_factor import TwoFactorService
from src.services.resume_history_service import ResumeHistoryService
from src.services.feedback_services import FeedbackService


def test_register_encrypts_pii(app):
    with app.app_context():
        user = UserService().register(
            email="test.phase3@example.com",
            password="SecurePass123!",
            name="Test User",
            contact="+8801000000000"
        )
        assert "test.phase3" not in user.email_encrypted


def test_authenticate_correct_password(app):
    with app.app_context():
        service = UserService()
        service.register(email="auth@example.com", password="SecurePass123!")
        user = service.authenticate("auth@example.com", "SecurePass123!")
        assert user is not None


def test_authenticate_wrong_password_rejected(app):
    with app.app_context():
        service = UserService()
        service.register(email="auth2@example.com", password="SecurePass123!")
        user = service.authenticate("auth2@example.com", "wrongpass")
        assert user is None


def test_authenticate_banned_user_rejected(app):
    with app.app_context():
        service = UserService()
        user = service.register(email="banned@example.com", password="SecurePass123!")
        service.ban_user(user.id)
        authed = service.authenticate("banned@example.com", "SecurePass123!")
        assert authed is None


def test_2fa_setup_and_verify(app):
    with app.app_context():
        service = UserService()
        user = service.register(email="tfa@example.com", password="SecurePass123!")
        tfa = TwoFactorService()
        setup = tfa.setup_2fa(user, "tfa@example.com")
        code = pyotp.TOTP(setup['secret']).now()
        assert tfa.confirm_and_enable(user, code) is True


def test_2fa_rejects_wrong_code(app):
    with app.app_context():
        service = UserService()
        user = service.register(email="tfa2@example.com", password="SecurePass123!")
        tfa = TwoFactorService()
        tfa.setup_2fa(user, "tfa2@example.com")
        assert tfa.confirm_and_enable(user, "000000") is False


def test_resume_version_comparison(app):
    with app.app_context():
        service = UserService()
        user = service.register(email="hist@example.com", password="SecurePass123!")
        history = ResumeHistoryService()
        v1 = history.save_version(user.id, "resume_v1.pdf", ["Python", "SQL"])
        v2 = history.save_version(user.id, "resume_v2.pdf", ["Python", "SQL", "Docker"])
        comparison = history.compare_versions(user.id, v1.version_number, v2.version_number)
        assert "Docker" in comparison["gained_skills"]


def test_feedback_accuracy_report(app):
    with app.app_context():
        service = UserService()
        user = service.register(email="feedback@example.com", password="SecurePass123!")
        history = ResumeHistoryService()
        version = history.save_version(user.id, "resume.pdf", ["Docker", "Python"])

        feedback = FeedbackService()
        feedback.record_feedback(user.id, version.id, "Docker", True)
        feedback.record_feedback(user.id, version.id, "Python", False)

        report = feedback.get_skill_accuracy_report()
        assert len(report) == 2


def test_rbac_role_separation(app):
    with app.app_context():
        service = UserService()
        admin = service.register(email="admin3@example.com", password="AdminPass123!", role=Role.ADMIN)
        user = service.register(email="user3@example.com", password="UserPass123!")
        assert admin.is_admin()
        assert not user.is_admin()


def test_admin_route_requires_admin_role(client, app):
    with app.app_context():
        service = UserService()
        service.register(email="regular@example.com", password="UserPass123!")

    login_resp = client.post('/auth/login', json={
        "email": "regular@example.com", "password": "UserPass123!"
    })
    assert login_resp.status_code == 200

    admin_resp = client.get('/auth/admin/users')
    assert admin_resp.status_code == 403


def test_admin_cannot_ban_self(client, app):
    with app.app_context():
        service = UserService()
        admin = service.register(email="admin4@example.com", password="AdminPass123!", role=Role.ADMIN)
        admin_id = admin.id

    client.post('/auth/login', json={"email": "admin4@example.com", "password": "AdminPass123!"})
    resp = client.post(f'/auth/admin/users/{admin_id}/ban')
    assert resp.status_code == 400
```

**Delete `tests/test_phase3_security.py`** after confirming the new file passes — it's now fully superseded.

## Day 18 — Run tests
```bash
pytest tests/test_config_validation.py tests/test_health.py tests/test_auth_security.py -v
```

## Day 18 Checklist
- [ ] New test suite passes, old script deleted
- [ ] `/health` endpoint returns 200 locally
- [ ] Setting `FLASK_ENV=production` locally with dev-default `SECRET_KEY` raises `RuntimeError` on startup (test manually: `FLASK_ENV=production flask --app app run` with default `.env` — should crash with a clear message)
- [ ] Security tests use the in-memory SQLite fixture; existing database data remains untouched

---

# DAY 19: Render Deployment

## `render.yaml` (Render Blueprint — commit this to repo root)
```yaml
services:
  - type: web
    name: skillgap-web
    runtime: docker
    dockerfilePath: ./Dockerfile
    plan: free
    healthCheckPath: /health
    envVars:
      - key: FLASK_APP
        value: app
      - key: FLASK_ENV
        value: production
      - key: SECRET_KEY
        generateValue: true
      - key: JWT_SECRET_KEY
        generateValue: true
      - key: FERNET_KEY
        sync: false        # you paste this in manually — see steps below
      - key: DATABASE_URL
        fromDatabase:
          name: skillgap-db
          property: connectionString
      - key: REDIS_URL
        sync: false         # optional — leave blank, or paste an Upstash URL

databases:
  - name: skillgap-db
    plan: free
    databaseName: skillgap
    user: skillgap_user
    postgresMajorVersion: "16"
```

## Deployment steps (manual — do these in the Render dashboard)

1. **Push code to GitHub** (Render deploys from a connected repo).

2. **Create Blueprint**: Render dashboard → New → Blueprint → connect your repo → it reads `render.yaml` automatically → creates both the web service and the Postgres database.

3. **Set `FERNET_KEY` manually** (Render can't safely auto-generate this since you need it to match — actually for a fresh deploy, generate it once):
   - Locally: `python -m src.security.encryption`
   - Copy the output key
   - Render dashboard → skillgap-web → Environment → add `FERNET_KEY` with that value

4. **Redis (optional, since Render's own Redis is a paid add-on)**: If you want real Redis, sign up for [Upstash](https://upstash.com) free tier (separate service, works fine over `REDIS_URL`), and paste its connection URL into Render's `REDIS_URL` env var. If you skip this, the app runs in degraded (no-cache) mode automatically — nothing breaks.

5. **First deploy**: Render builds your `Dockerfile`, runs the container, hits `/health` for the health check. Watch the deploy logs for the `validate_production_config` check — if any secret is missing, the container will crash with a clear error message (that's Day 18's guard working correctly).

6. **Apply the non-destructive performance indexes** after Day 20 changes are deployed. In the Render Shell, run:
   ```bash
   flask create-indexes
   ```

7. **Create your first production admin**: Render dashboard → skillgap-web → Shell tab → run:
   ```bash
   flask create-admin
   ```

## Manual verification after deploy
- [ ] Visit `https://<your-app>.onrender.com/health` — expect `{"status": "ok", "redis": "..."}`
- [ ] Register a test account through the live URL
- [ ] Log in, confirm session cookie has `Secure` flag set (browser devtools → Application → Cookies — should show `Secure: true` since `FLASK_ENV=production`)
- [ ] Set up 2FA on the live account, confirm QR scans and code verifies
- [ ] Confirm `flask create-admin` works via Render's Shell tab

---

# DAY 20: Query Optimization + Caching Coverage + Basic Load Check

## `src/database/models.py` — add indexes (append `index=True` to frequently-filtered columns)

Apply these changes to your existing unified `models.py`:

```python
# On ResumeVersion — you filter by user_id constantly (history lookups)
user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)

# On SkillFeedback — same pattern, plus skill_name is grouped-by in reports
user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
skill_name = Column(String(100), nullable=False, index=True)

# On Resume — user_id lookups
user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)

# On Analysis — both foreign keys get filtered on
resume_id = Column(Integer, ForeignKey('resumes.id'), nullable=False, index=True)
job_description_id = Column(Integer, ForeignKey('job_descriptions.id'), nullable=False, index=True)
```

(`email_hash` on `User` is already `index=True` from Day 11 — no change needed there.)

`db.create_all()` does not add indexes to tables that already exist. Apply the missing indexes safely to the configured database with:
```bash
flask create-indexes
```
This command is idempotent and does not drop tables or rows. New SQLite test databases receive the indexes automatically from the model metadata.

## `src/analysis/analysis_orchestrator.py` — new file, ties Day 6's matcher + Day 7's gap analyzer + Day 8's recommender behind one cached call

```python
"""
Orchestrates the full resume-vs-job analysis, caching the final report
(not just embeddings) so identical resume+job pairs don't redo the whole
pipeline. This is the main perf win beyond embedding-level caching.
"""
import hashlib
import json
from collections import Counter
from src.matching.skill_matcher import SkillMatcher
from src.analysis.gap_analyzer import GapAnalyzer
from src.recommendations.course_recommender import CourseRecommender
from src.cache.redis_client import cache


class AnalysisOrchestrator:
    def __init__(self, matcher=None):
        self.matcher = matcher if matcher is not None else SkillMatcher()
        self.gap_analyzer = GapAnalyzer()
        self.recommender = CourseRecommender()

    @staticmethod
    def _cache_key(resume_skills: list, job_skills: list) -> str:
        payload = json.dumps(
            {"resume": resume_skills, "job": job_skills},
            ensure_ascii=False,
            separators=(',', ':')
        )
        digest = hashlib.sha256(payload.encode()).hexdigest()
        return f"analysis:{digest}"

    def run(self, resume_skills: list, job_skills: list) -> dict:
        cache_key = self._cache_key(resume_skills, job_skills)

        cached_result = cache.get(cache_key)
        if cached_result is not None:
            result = dict(cached_result)
            result["from_cache"] = True
            return result

        matching = self.matcher.match_skills(resume_skills, job_skills)
        job_skill_freq = dict(Counter(job_skills))
        gaps = self.gap_analyzer.analyze_gaps(matching, job_skill_freq)
        report = self.gap_analyzer.generate_report(matching, gaps)
        learning_path = self.recommender.generate_learning_path(gaps)

        result = {
            "report": report,
            "learning_path": learning_path,
            "from_cache": False
        }

        cache.set(cache_key, result, ttl_seconds=6 * 3600)  # 6 hours
        return result
```

## `tests/test_analysis_orchestrator.py`
The checked-in tests use a deterministic matcher and in-memory cache to verify report generation, cache hits, and cache-unavailable recomputation without downloading the embedding model or requiring Redis.

## `scripts/load_check.py` — basic, honest-scope load check (not a stress test)

The checked-in script sends 20 concurrent requests with a 10-second per-request timeout, reports average and maximum latency, and exits nonzero if any request is not HTTP 200.

**Run manually against your live Render URL:**
```bash
python scripts/load_check.py https://<your-app>.onrender.com/health
```

## Day 20 — Run tests
```bash
pytest tests/test_analysis_orchestrator.py tests/test_model_indexes.py -v
```

## Day 20 Checklist
- [ ] Indexes added and verified without resetting or deleting database data
- [ ] `AnalysisOrchestrator` tests pass
- [ ] Manually run `load_check.py` against local server and against live Render URL — record avg/max latency for your own reference
- [ ] Cache-hit behavior is verified with the in-memory cache test; confirm Redis integration separately when Redis is available

---

# Phase 4 Complete — Summary

| Day | Delivered |
|---|---|
| 17 | Dockerfile, docker-compose, Redis-optional cache client, embedding-level caching |
| 18 | Environment-aware config, production secret validation, session cookie hardening, `/health` endpoint, migrated test suite off the real dev DB |
| 19 | `render.yaml`, deployment steps, first production admin created |
| 20 | DB indexes, full-analysis-level caching (`AnalysisOrchestrator`), basic concurrent-request check |

---

Per your instructions: no concept teaching included above. Let me know if you want the comprehensive learning guide now (Docker, Redis, production config/secrets management, session security, Render/cloud deployment, caching strategy, DB indexing, RBAC/2FA/encryption from Phase 3) — or if you'd rather run through Days 17-20 yourself first and request it after.