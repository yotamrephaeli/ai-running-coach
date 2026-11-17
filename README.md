# מאמן ריצה AI · AI Running Coach

מאמן ריצה אישי בעברית, המחובר לנתוני גרמין, בונה תוכנית אימונים ומתאים אותה לאורך הדרך.

A Hebrew-first AI running coach that reads Garmin data, builds periodized plans and delivers structured workouts to the watch.

> Status: Phase 1 (foundation). The coach, Garmin integration and plans arrive in later phases.

## Architecture

```mermaid
flowchart LR
    Browser["דפדפן / נייד<br/>Jinja2 + HTMX"] --> App["FastAPI app"]
    App --> DB[("PostgreSQL 16")]
    App --> Redis[("Redis")]
    Redis --> Worker["ARQ worker"]
    Worker --> DB
    Worker -.-> Garmin["Garmin APIs (Phase 3)"]
    App -.-> LLM["Anthropic API (Phase 4)"]
```

## Local setup

Requires [uv](https://docs.astral.sh/uv/) and Docker Desktop.

```bash
cp .env.example .env
```

Fill in `.env` yourself; never commit it or paste its values anywhere. Then:

```bash
docker compose up --build
```

```bash
docker compose exec app alembic upgrade head
```

The app is at <http://localhost:8000>.

## Development

```bash
uv sync
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

```bash
uv run pre-commit install
```

## Environment variables

Every variable is listed and explained in [`.env.example`](.env.example).

## Garmin setup

The app works without Garmin using the `mock` provider. To use your own data:

1. Create a Personal API key in Garmin Connect Web. It is shown once and expires after the period you choose.
2. Add `GARMIN_PERSONAL_API_KEY`, `GARMIN_PERSONAL_USER_EMAIL` and `GARMIN_PERSONAL_KEY_EXPIRES_AT` to `.env`.
3. Sign up with that email. The worker syncs every hour and at startup: 8 weeks of history first, then recent days.

The Personal API is for your own data only, so only that one account can use it. Before the key expires, create a new one and update `.env`.

## Deployment

Any Linux VPS with Docker. `docker-compose.prod.yml` adds Caddy, which is the only public service and obtains HTTPS certificates itself; the app, Postgres and Redis stay internal. The step-by-step guide (Hebrew) is [docs/deploy-he.md](docs/deploy-he.md), including Google redirect setup, nightly backups (`scripts/backup.sh`), updates and pgAdmin over an SSH tunnel.

With `APP_ENV=prod` the app refuses to start unless `COOKIE_SECURE=true` and `PUBLIC_BASE_URL` is an `https://` address.
