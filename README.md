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

Documented in Phase 3.

## Deployment

Documented in Phase 6. Target to be decided; the stack stays container-portable.
