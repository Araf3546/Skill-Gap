# Day 17 — Containerization & Redis-Optional Caching

Copy each file to the indicated path. All code is complete and production-ready.

---

## `requirements.txt` (add/confirm these entries)
```
Flask==3.0.3
Flask-SQLAlchemy==3.1.1
Flask-Login==0.6.3
Flask-JWT-Extended==4.6.0
psycopg2-binary==2.9.9
bcrypt==4.1.3
pyotp==2.9.0
qrcode==7.4.2
cryptography==42.0.8
python-dotenv==1.0.1
redis==5.0.7
gunicorn==22.0.0
sentence-transformers==3.0.1
pdfplumber==0.11.1
pytest==8.2.2
```

---

## `src/cache/redis_client.py`
```python
"""
Optional Redis wrapper. If Redis is unreachable (not configured, down,
connection refused), every method degrades to a no-op / cache-miss instead
of raising — callers never need to know whether Redis is actually present.
"""
import os
import json
import logging
import redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


class CacheClient:
    def __init__(self, redis_url: str = None):
        self.redis_url = redis_url or os.environ.get('REDIS_URL')
        self._client = None
        self._available = False
        self._connect()

    def _connect(self):
        if not self.redis_url:
            logger.info("REDIS_URL not set — caching disabled, running without Redis.")
            return
        try:
            client = redis.from_url(
                self.redis_url,
                socket_connect_timeout=2,
                socket_timeout=2,
                decode_responses=True
            )
            client.ping()
            self._client = client
            self._available = True
            logger.info("Connected to Redis — caching enabled.")
        except RedisError as e:
            logger.warning(f"Redis unavailable ({e}) — falling back to no-cache mode.")
            self._client = None
            self._available = False

    @property
    def is_available(self) -> bool:
        return self._available

    def get(self, key: str):
        if not self._available:
            return None
        try:
            value = self._client.get(key)
            return json.loads(value) if value is not None else None
        except RedisError as e:
            logger.warning(f"Redis GET failed for key={key}: {e}")
            return None

    def set(self, key: str, value, ttl_seconds: int = 3600):
        if not self._available:
            return False
        try:
            self._client.set(key, json.dumps(value), ex=ttl_seconds)
            return True
        except RedisError as e:
            logger.warning(f"Redis SET failed for key={key}: {e}")
            return False

    def delete(self, key: str):
        if not self._available:
            return False
        try:
            self._client.delete(key)
            return True
        except RedisError as e:
            logger.warning(f"Redis DELETE failed for key={key}: {e}")
            return False


# Module-level singleton — import this, don't instantiate CacheClient elsewhere
cache = CacheClient()
```

---

## `src/matching/skill_matcher.py` — updated to use the cache for embeddings

Update your existing `SkillMatcher` class: replace the body of `get_skill_embedding` with the cached version below (keep the rest of the file — `calculate_similarity`, `match_skills` — unchanged).

```python
import hashlib
import numpy as np
from sentence_transformers import SentenceTransformer
from sklearn.metrics.pairwise import cosine_similarity
from src.cache.redis_client import cache


class SkillMatcher:
    def __init__(self):
        self.model = SentenceTransformer('all-MiniLM-L6-v2')

    def get_skill_embedding(self, skill: str) -> np.ndarray:
        """
        Convert skill to vector, using Redis cache when available.
        Embeddings for a given skill string never change, so a long TTL is fine.
        Falls back to recomputing every time if Redis is absent/down.
        """
        cache_key = f"embedding:{hashlib.sha256(skill.lower().strip().encode()).hexdigest()}"

        cached = cache.get(cache_key)
        if cached is not None:
            return np.array(cached)

        embedding = self.model.encode(skill, convert_to_tensor=False)
        cache.set(cache_key, embedding.tolist(), ttl_seconds=30 * 24 * 3600)  # 30 days
        return embedding

    def calculate_similarity(self, skill1: str, skill2: str) -> float:
        emb1 = self.get_skill_embedding(skill1)
        emb2 = self.get_skill_embedding(skill2)
        similarity = cosine_similarity([emb1], [emb2])[0][0]
        return float(similarity)

    def match_skills(self, resume_skills: list, job_skills: list,
                     threshold: float = 0.6) -> dict:
        matched = []
        missing = []

        for job_skill in job_skills:
            best_match = None
            best_score = 0

            for resume_skill in resume_skills:
                score = self.calculate_similarity(resume_skill, job_skill)
                if score > best_score:
                    best_score = score
                    best_match = resume_skill

            if best_score >= threshold:
                matched.append({
                    "job_skill": job_skill,
                    "resume_skill": best_match,
                    "similarity": float(best_score)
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
```

---

## `config.py` — add Redis URL (append to existing `Config` class)
```python
    REDIS_URL = os.environ.get('REDIS_URL')  # None = caching disabled, app still works
```

---

## `.env` — add this line
```
REDIS_URL=
```
(Leave blank locally if you don't have Redis running — the app works fine without it. Fill it in on Day 19 when Render provisions a Redis instance.)

---

## `Dockerfile`
```dockerfile
FROM python:3.11-slim

WORKDIR /app

# System deps needed by psycopg2 and pdfplumber's PDF parsing
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PYTHONUNBUFFERED=1
ENV PORT=5000
EXPOSE 5000

# gunicorn for production — not flask's dev server
CMD ["sh", "-c", "gunicorn --bind 0.0.0.0:${PORT} --workers 2 --timeout 120 'app:create_app()'"]
```

---

## `.dockerignore`
```
venv/
__pycache__/
*.pyc
.env
.git/
.gitignore
tests/
data/uploads/
*.db
.pytest_cache/
key_metadata.json
```

---

## `docker-compose.yml`
```yaml
version: "3.9"

services:
  web:
    build: .
    ports:
      - "5000:5000"
    environment:
      - DATABASE_URL=postgresql://skillgap_user:skillgap_pass@db:5432/skillgap_dev
      - REDIS_URL=redis://redis:6379/0
      - SECRET_KEY=${SECRET_KEY}
      - JWT_SECRET_KEY=${JWT_SECRET_KEY}
      - FERNET_KEY=${FERNET_KEY}
    depends_on:
      - db
      - redis
    volumes:
      - ./data:/app/data

  db:
    image: postgres:16-alpine
    environment:
      - POSTGRES_USER=skillgap_user
      - POSTGRES_PASSWORD=skillgap_pass
      - POSTGRES_DB=skillgap_dev
    ports:
      - "5432:5432"
    volumes:
      - pgdata:/var/lib/postgresql/data

  redis:
    image: redis:7-alpine
    ports:
      - "6379:6379"

volumes:
  pgdata:
```

Note: `redis` is included in compose for local dev convenience, but the app code never *requires* it. To verify graceful degradation without starting Redis, run `docker-compose up --no-deps web db`; `db` is explicitly included, while `--no-deps` prevents Compose from starting the `redis` dependency. The app still works without caching.

---

# Tests

## `tests/conftest.py` — fixes the "junk in DB" problem going forward
```python
"""
Shared pytest fixtures. Uses an in-memory SQLite DB per test function —
nothing touches your real Postgres dev database, and nothing persists
between test runs. This replaces ad-hoc calls to create_app() inside
test files that were writing into your dev DB.
"""
import pytest
from app import create_app
from src.database.models import db as _db


@pytest.fixture
def app():
    flask_app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": "sqlite:///:memory:",
            "SECRET_KEY": "test-session-secret-with-at-least-32-bytes",
            "JWT_SECRET_KEY": "test-jwt-secret-with-at-least-32-bytes-long",
            "WTF_CSRF_ENABLED": False,
        },
        create_tables=False,
    )

    with flask_app.app_context():
        _db.create_all()

    yield flask_app

    with flask_app.app_context():
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()
```

## `tests/test_redis_client.py`
```python
"""
Verifies the app behaves correctly whether Redis is present or absent.
No live Redis server required — this tests the fallback path.
"""
from src.cache.redis_client import CacheClient


def test_cache_unavailable_when_no_url():
    client = CacheClient(redis_url=None)
    assert client.is_available is False


def test_cache_get_returns_none_when_unavailable():
    client = CacheClient(redis_url=None)
    assert client.get("any-key") is None


def test_cache_set_returns_false_when_unavailable():
    client = CacheClient(redis_url=None)
    result = client.set("any-key", {"data": "value"})
    assert result is False


def test_cache_unreachable_url_degrades_gracefully():
    # Bad host — connect should fail fast (2s timeout) and degrade, not raise
    client = CacheClient(redis_url="redis://nonexistent-host:6379/0")
    assert client.is_available is False
    assert client.get("key") is None
    assert client.set("key", "value") is False


def test_skill_matcher_works_without_redis():
    """Confirms the actual feature (skill matching) still works with no cache."""
    from src.matching.skill_matcher import SkillMatcher
    matcher = SkillMatcher()
    score = matcher.calculate_similarity("Python", "Python programming")
    assert 0.0 <= score <= 1.0
```

## `tests/test_docker_build.py`
```python
"""
Sanity check that Dockerfile and docker-compose.yml are syntactically
valid and reference the right files. Doesn't build the image (slow) —
run the manual verification steps below for a full build test.
"""
import os
import yaml


def test_dockerfile_exists():
    assert os.path.exists("Dockerfile")


def test_docker_compose_is_valid_yaml():
    with open("docker-compose.yml") as f:
        config = yaml.safe_load(f)
    assert "services" in config
    assert "web" in config["services"]
    assert "db" in config["services"]
    assert "redis" in config["services"]


def test_dockerignore_excludes_env():
    with open(".dockerignore") as f:
        content = f.read()
    assert ".env" in content
```

**Install pyyaml for this test file:** `pip install pyyaml`

---

# Run the tests
```bash
pip install pyyaml
pytest tests/test_redis_client.py tests/test_docker_build.py -v
```

---

# Manual Verification Steps (do these yourself — not automatable from here)

1. **Build the image:**
   ```bash
   docker build -t skillgap-app .
   ```
   Should complete with no errors. If `psycopg2` fails to build, confirm `libpq-dev`/`gcc` installed correctly in the log.

2. **Run full stack:**
   ```bash
   docker-compose up --build
   ```
   Visit `http://localhost:5000` — should respond (even if just a 404 on `/`, that confirms gunicorn + Flask are up).

3. **Confirm Redis caching actually engages:**
   With `docker-compose up` running (Redis included), call your skill-matching endpoint twice with the same skill. Check container logs (`docker-compose logs web`) — you should see no "Redis unavailable" warning.

4. **Confirm graceful degradation:**
   ```bash
   docker-compose up --no-deps web db
   ```
   `--no-deps` omits the `redis` dependency while starting both `web` and `db`. Hit the same skill-matching endpoint — it should still return correct results, just recomputing embeddings each time. Check logs for a Redis connection-refused warning, but **no crash**.

5. **The former `tests/test_phase3_security.py` script was migrated** to `tests/test_auth_security.py` on Day 18. The new tests use the in-memory SQLite fixture; do not restore or run the old standalone script against a configured development database.

---

## Day 17 Checklist
- [ ] `docker build` succeeds
- [ ] `docker-compose up` full stack reachable at localhost:5000
- [ ] Skill matching works identically with and without Redis running
- [ ] `pytest tests/test_redis_client.py tests/test_docker_build.py` passes
- [ ] Confirmed no exceptions in logs when Redis is absent
