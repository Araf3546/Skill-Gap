# SkillGap Project — Current State

Status as of 2026-12-31.

## Implemented

- **Environment and production configuration:** [`config.py`](./config.py) distinguishes development from production, uses environment variables without overriding platform-provided values, configures secure production cookies, and rejects unsafe production secrets, Fernet keys, or local database URLs.
- **App startup and health:** [`app.py`](./app.py) retains its test-friendly app-factory options and validates production configuration at startup. [`main_routes.py`](./src/web/routes/main_routes.py) exposes `/health` and reports Redis availability.
- **Authentication and testing:** Registration/profile input validation, expiring 2FA pending sessions, and banned-user session rejection are implemented. Auth/security tests use the in-memory SQLite fixture in [`tests/conftest.py`](./tests/conftest.py); the old standalone database-mutating test was replaced by [`tests/test_auth_security.py`](./tests/test_auth_security.py).
- **Optional caching:** [`redis_client.py`](./src/cache/redis_client.py) degrades to no-cache mode for unavailable or malformed Redis URLs. Skill embeddings and full analysis results are cacheable.
- **Deployment configuration:** [`render.yaml`](./render.yaml) defines a Docker web service, health check, generated application secrets, and PostgreSQL. `FERNET_KEY` remains a manual secret.
- **Performance and diagnostics:** [`models.py`](./src/database/models.py) declares the requested indexes; `flask create-indexes` in [`cli.py`](./src/cli.py) adds missing indexes without dropping data. [`analysis_orchestrator.py`](./src/analysis/analysis_orchestrator.py) combines matching, gap analysis, recommendations, and optional result caching. [`load_check.py`](./scripts/load_check.py) provides a small bounded concurrency check.
- **Analysis product flow:** Authenticated analyze, user-owned result/history APIs, PDF/TXT/text input validation, feedback submission and admin report endpoints are implemented. Analysis results do not persist raw resume text.
- **Web UI:** Public landing, login/registration, analysis form, results, feedback, version history/compare, profile/2FA, and admin pages are implemented in [`templates/`](./templates) and [`static/js/app.js`](./static/js/app.js).
- **Pipeline and tests:** [`pipeline.py`](./src/services/pipeline.py) lazily shares NLP components and serializes inference. Heavy model-backed Phase 1/2 checks are opt-in with `RUN_SLOW=1`; deterministic fake-pipeline coverage runs by default.
- Day 17–20 and supporting implementation notes were updated to correct Redis-free Compose usage and implementation-specific differences: [`day17_containerization.md`](./day17_containerization.md), [`days18_20_deployment.md`](./days18_20_deployment.md), [`implementation materials.md`](<./supporting docs/implementation materials.md>).

## Verification

- Full collection succeeds: **98 tests collected**.
- App suite with network/model-heavy tests excluded: **93 passed, 3 skipped, 2 deselected**. Redis fallback tests separately passed **5/5**, including the unreachable-host case; only the real model-backed matcher test remains unrun.
- Skipped tests are the model-heavy Phase 1, Phase 2, and real-pipeline checks; they require `RUN_SLOW=1`.
- Python compilation and `git diff --check` passed.
- Config validation, routes/UI, ownership isolation, persistence, index migration, orchestrator cache hit/miss, load-check handling, and Redis fallback were covered.

## Not Yet Verified / Remaining Work

- Docker is unavailable here, so the enlarged CPU-only model image and Compose services still need a real build/runtime check. Model downloads increase image size, and the small Render plan may not have enough memory for spaCy plus PyTorch; validate resource needs before deploying.
- The Render Blueprint has not been deployed, and `scripts/load_check.py` has not been run against a live server.
- After deploying the index changes, run `flask create-indexes` against the intended database, then create the initial admin with `flask create-admin`. Set `FERNET_KEY` in Render before verifying health, login, secure cookies, and 2FA.
- The model-backed skill matcher test was not run; run it and the other opt-in model checks with the model assets available and `RUN_SLOW=1`.
- Changes remain in the local working tree and are not committed.

## Suggested Next Steps

1. Build the CPU-only Docker image and test Compose with the bundled models; check memory use.
2. Deploy the Blueprint from the connected Git repository and set `FERNET_KEY` securely.
3. Apply indexes, create the production admin, and complete the live verification checklist.
4. Run the live load check and the opt-in model-backed tests when resources are available.

## Challenges Encountered During Day 18–20

- Several guide examples did not match the repository exactly: `FeedbackService` lives in [`feedback_services.py`](./src/services/feedback_services.py), the app factory already accepts test overrides, and `/health` already existed. The implementation was adapted to those existing patterns instead of replacing them literally.
- The old security test called `db.drop_all()` on the configured database. The test fixture also kept an application context open across requests, which could retain stale login state. The old test was replaced, and the fixture now limits setup/teardown to its in-memory SQLite database and gives each request its own context.
- The auth tests exposed missing ban/unban service methods and showed banned users could retain access through an existing session or pending 2FA flow. Those paths now reject banned users.
- `redis.from_url()` can raise `ValueError` for a malformed optional Redis URL, not just `RedisError`; that previously could prevent app import. The cache client now logs the configuration failure and degrades to no-cache mode.
- `db.create_all()` does not add indexes to existing tables. Rather than follow the guide’s destructive reset suggestion, an idempotent `flask create-indexes` command was added to apply them without deleting data.
- Importing the matcher loads its heavyweight embedding dependency, which made isolated orchestration tests slow and potentially network-dependent. The orchestrator now loads the matcher lazily and allows a deterministic matcher in tests.
- The proposal expected a legacy `Database` class in `src/database/models.py`; it no longer exists, so the old Phase 1 pytest module could not even be collected. That stale test was replaced with an opt-in current extraction smoke test, and the existing Phase 2 model test was also made opt-in.
- The proposal’s app replacement changed the existing `create_app(config_overrides, create_tables)` interface and pointed at a singular feedback module that the repository does not have. The existing factory contract was preserved and the current `feedback_services.py` module was extended instead.
- Adding a resume-version foreign key requires an existing database schema change; a guarded additive migration was added rather than relying on `create_all()` to alter existing tables.
