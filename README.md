# YouRun · מאמן ריצה AI

[![CI](https://github.com/yotamrephaeli/ai-running-coach/actions/workflows/ci.yml/badge.svg)](https://github.com/yotamrephaeli/ai-running-coach/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

מאמן ריצה אישי בעברית: קורא את נתוני Garmin שלך, בונה תוכנית אימונים מחזורית, משוחח איתך ומתאים את התוכנית לאורך הדרך, ושולח את האימונים ישר לשעון.

A Hebrew-first, multi-user AI running coach. It reads your Garmin data, builds a periodized plan, talks it through with you in chat, adapts it as you go, and sends structured workouts to your watch.

<p align="center">
  <img src="docs/screenshots/dashboard.jpg" alt="Dashboard: weekly distance, training load, sleep and upcoming workouts" width="720">
</p>

## Features

- **Dashboard**: weekly distance, training load (ACWR), sleep, HRV, resting heart rate and the next workouts.
- **Training plans**: a deterministic generator with base, build, peak and taper phases. Volume rises at most 10% a week, every fourth week is a recovery week, and the plan accounts for Israeli summer heat.
- **AI coach chat**: separate conversations by topic. The coach reads your data through typed tools, and it never does arithmetic itself.
- **Run analysis**: kilometre splits, heart rate and pace over distance, and time in zones, all from the run's FIT file.
- **Workouts on the watch**: sent through intervals.icu with real pace targets, or downloaded as a FIT file. Workouts that drop out of the plan are removed from the watch.
- **Weekly review**: every Sunday, planned versus done, with no LLM cost.
- **Safety**: a deterministic check for medical red flags always shows a fixed notice and pauses training advice.
- **Your data**: export everything as a ZIP, or delete your account and all its files. A privacy page states exactly what is stored and shared.
- **Installable**: works as a home-screen app on phones (PWA), fully right-to-left.

<table>
  <tr>
    <td><img src="docs/screenshots/chat.jpg" alt="Coach chat with separate conversations" width="420"></td>
    <td><img src="docs/screenshots/calendar.jpg" alt="Training calendar with planned and completed runs" width="420"></td>
  </tr>
  <tr>
    <td align="center">Coach chat, by topic</td>
    <td align="center">Plan calendar: planned and done</td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/mobile-dashboard.jpg" alt="Dashboard on a phone" width="220">
  &nbsp;
  <img src="docs/screenshots/mobile-chat.jpg" alt="Chat on a phone" width="220">
</p>

The screenshots use demo data from the built-in mock Garmin provider.

## How it works

```mermaid
flowchart TB
    Garmin["Garmin API"] -->|hourly pull| Worker["ARQ worker"]
    You["You: profile, goals, chat"] --> Web["FastAPI + Jinja2 + HTMX"]
    Worker --> DB[("PostgreSQL")]
    Web --> DB
    DB --> Domain["domain/: VDOT, HR zones, load, plans"]
    DB --> Coach["AI coach: context + tools"]
    Coach <--> Claude["Claude API (after consent)"]
    Coach --> Intervals["intervals.icu"] --> Watch["Garmin watch"]
```

- **Garmin to database.** Every hour the worker pulls runs, sleep, HRV, stress and Body Battery. It saves its progress in chunks, so an interrupted sync continues where it stopped, and rows are matched on natural keys, so nothing is duplicated.
- **Calculations live in code.** `domain/` is pure logic with no I/O: Daniels-Gilbert VDOT, Karvonen and LTHR zones, Banister TRIMP and 7/28-day ACWR, and the plan generator. These are tested against published tables and across 320 athlete profiles.
- **The coach interprets.** Claude gets the computed numbers through tools with a fixed field list, never raw Garmin data. It writes only to plans, goals, the profile and its memory. The measured runs stay as they came from the watch.
- **Delivering a workout takes two steps.** The coach proposes it, and it is sent only after you confirm in a separate message. This is enforced in code.

Layers: `web → services → domain + db + integrations + ai`. Every user-owned row carries a `user_id`, and it is read only through a repository bound to the signed-in user.

## Tech stack

Python 3.12 · FastAPI · SQLAlchemy 2 (async) · Alembic · PostgreSQL 16 · Redis + ARQ · Jinja2 + HTMX · Bootstrap RTL · Anthropic SDK · Garmin FIT SDK · Docker · uv · ruff · mypy (strict) · pytest

## Quick start

You need [uv](https://docs.astral.sh/uv/) and Docker.

```bash
cp .env.example .env
```

Fill in `.env` yourself. Every variable is explained in [`.env.example`](.env.example). Never commit `.env`.

```bash
docker compose up --build
```

```bash
docker compose exec app alembic upgrade head
```

Open <http://localhost:8000> and sign up with an email that is listed in `SIGNUP_ALLOWLIST`.

Without Garmin credentials the app uses the `mock` provider, a deterministic demo athlete, so every page works out of the box. Without `ANTHROPIC_API_KEY` everything works except the chat.

## Garmin

The app pulls data through Garmin's **Personal API**, which serves only the key owner's own data:

1. Create a Personal API key in Garmin Connect Web. It is shown once and expires after the period you choose.
2. Set `GARMIN_PERSONAL_API_KEY`, `GARMIN_PERSONAL_USER_EMAIL` and `GARMIN_PERSONAL_KEY_EXPIRES_AT` in `.env`.
3. Sign up with that email. The first sync reads 8 weeks of history; later syncs read only recent days.

Other users can connect Garmin once access to Garmin's official partner APIs is granted. The provider interface is ready for that (`integrations/garmin/official.py`). By design the project uses no unofficial Garmin libraries, no scraping and no headless login.

To send workouts to the watch, connect [intervals.icu](https://intervals.icu) (`INTERVALS_*` in `.env`). It syncs workouts to Garmin Connect with absolute pace targets. Without it, each workout can be downloaded as a FIT file and copied to the watch by USB.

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

Tests run on SQLite. CI also applies the migrations to real PostgreSQL 16 and runs a gitleaks secret scan. The coach's LLM calls use fakes in tests, so the suite never spends API credit.

```
src/coach/
  web/          routes, templates, Hebrew strings (locales/he.po), static assets
  services/     use cases shared by pages, coach tools and workers
  domain/       pure training logic: physiology, workouts, planning
  ai/           LLM client, coach agent, tools, prompts and the coaching playbook
  integrations/ Garmin providers, FIT export, intervals.icu
  workers/      hourly Garmin sync and the Sunday weekly review
  db/           models and user-scoped repositories
```

## Deployment

The app runs on any Linux server with Docker. `docker-compose.prod.yml` adds Caddy, the only public service, which gets HTTPS certificates by itself. The app, Postgres and Redis stay internal.

The step-by-step guide is in Hebrew: [docs/deploy-he.md](docs/deploy-he.md). It covers the domain, Google sign-in, nightly backups (`scripts/backup.sh`), updates and pgAdmin over an SSH tunnel.

With `APP_ENV=prod` the app refuses to start unless cookies are secure and `PUBLIC_BASE_URL` is `https://`. Logs become JSON lines that never include exception messages.

## Security and privacy

- Secrets come only from the environment, through `Settings`. Garmin tokens and per-user credentials are encrypted at rest with Fernet.
- Passwords are hashed with argon2. Sessions are opaque cookies, and only their SHA-256 is stored. Every form has a CSRF token.
- The CSP is `self` only: no third-party scripts or CDNs at runtime.
- Sign-in, sign-up and sync are rate limited.
- Athlete data reaches the LLM provider only after recorded consent. Prompts and health data are never logged.

## Disclaimer

YouRun is not a medical service. Its advice is general training guidance. See a doctor about pain, illness or any warning sign.

## License

[MIT](LICENSE)
