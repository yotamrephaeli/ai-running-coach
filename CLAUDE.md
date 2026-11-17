# AI Running Coach (מאמן ריצה AI)

Multi-user running coach. All user-facing text is Hebrew (RTL). The plan lives in phases; each phase is one branch and one PR, merged only after the owner approves.

## Commands
- Install: `uv sync`
- Run all: `docker compose up --build`
- Run app locally: `uv run uvicorn --factory coach.main:create_app --reload`
- Test: `uv run pytest` (coverage: add `--cov`)
- Lint: `uv run ruff check . && uv run ruff format --check .`
- Types: `uv run mypy`
- Migrate: `uv run alembic upgrade head`
- New migration: `uv run alembic revision --autogenerate -m "..."`

## Architecture
- `api/web → services → domain + db repositories + integrations + ai`
- `domain/` is pure logic with no I/O.
- `services/` holds use cases shared by routers, LLM tools and workers.
- User-owned models inherit `UserOwned` and are read via `UserScopedRepository`, bound to a `user_id`. `AccountRepository` is only for pre-login lookups.
- Tests use SQLite; CI also runs migrations on real PostgreSQL 16.

## Conventions and defaults
- Python 3.12, uv, ruff, mypy strict.
- Text lives in `src/coach/web/locales/he.po`, read by Babel at startup, with no compile step. Templates use `t("key")`. No Hebrew literals in templates (a test enforces this).
- Mixed-direction values use the `ltr` Jinja filter (`<bdi dir="ltr">`).
- Bootstrap RTL, HTMX and Heebo are self-hosted in `web/static`. No third-party CDN at runtime; the CSP is `self`-only, so no inline scripts or styles.
- Sessions: opaque cookie; only its SHA-256 is stored.
- CSRF: per-session token. Before login, a double-submit cookie. Forms use a hidden `csrf_token`; HTMX sends `X-CSRF-Token`.
- Passwords: argon2. Encryption at rest: `MultiFernet`, first key encrypts.
- Registration is invite-only through `SIGNUP_ALLOWLIST`.
- Jobs: ARQ via `coach.workers.queue.enqueue`, so the backend can be swapped. ARQ's maintenance status has not been verified.
- Deployment: any Linux VPS, `docker-compose.prod.yml` + Caddy (`deploy/Caddyfile`), guide in `docs/deploy-he.md`. Only Caddy is public; Postgres stays on the server's 127.0.0.1 for an SSH tunnel.
- Production (`APP_ENV=prod`) refuses to start without secure cookies and an https `PUBLIC_BASE_URL`, and logs JSON lines.
- Static CSS/JS go through `asset()` in templates, which adds a content hash so browsers never keep an old version.

## Domain logic
- `physiology.py`: VDOT uses the Daniels-Gilbert formulas; tests check against Daniels' tables. HR zones: Karvonen and Friel LTHR. Load: Banister TRIMP and rolling 7/28-day ACWR.
- `heat_slowdown_percent` is a project heuristic, not a published formula.
- `workouts.py`: Pydantic models that serialize to `planned_workouts.steps`. Each step ends by distance or time, never both.
- `planning.py`: `generate_plan` is deterministic. Weeks run Sunday to Saturday; weekday 0 is Sunday. Plans start on the next Sunday. Failures raise `PlanError` with a stable `code` for translation.
- Volume rule: at most 10% above the highest earlier non-recovery week, every 4th week at 80%. A test checks this across 320 athlete profiles. Easy runs absorb the remainder, so they aren't rounded to neat distances.
- Long runs are capped by distance per race and by `MAX_LONG_RUN_SECONDS` (3h at easy pace). The marathon taper is two weeks (Bosquet 2007).
- `src/coach/ai/prompts/playbook_he.md` is the coaching method, graded by evidence, with sources. Domain rules that come from it cite its section. Change both together.
- CI fails if coverage of `coach.domain` drops below 80%.

## Security rules (non-negotiable)
- Never ask for API keys, passwords or tokens in chat. The owner writes `.env`.
- Never read, print, cat, grep or log `.env` or any secrets file. Reference variable names only.
- Secrets load only through `Settings`, never hard-coded or in logs and errors.
- Garmin tokens and per-user credentials are encrypted at rest.
- `.env.example` lists every variable. Keep it current.
- Do not log prompts, tool payloads or health data in plaintext.
- Athlete data reaches the LLM provider only after recorded consent (`users.ai_data_consent_at`).
- Never run `docker compose config`: it expands `env_file` and prints secrets.
- Sign-in, sign-up and sync are rate limited in `core/ratelimit.py` (in memory: one app process). Move it to Redis before running more than one.
- Unhandled errors log only type, route and stack frames, never the message.
- `services/account.py` exports and deletes every table with a `user_id`. A new user table must be added to the list in `tests/test_account.py`, and secrets go in `SKIPPED_TABLES`/`SKIPPED_COLUMNS`.
- `/privacy` describes exactly what is stored and shared. Change it with any new data or third party.

## Garmin rules
- No unofficial libraries (garth, python-garminconnect, scraping, headless login).
- Never guess endpoints, payloads or auth flows. Implement only what official docs provided by the owner specify.
- The Personal API is owner-only and pull-only. The Starter tier is push-only with no historical data.

- Provider selection is in `services/garmin_sync.py`. `personal` works only for `GARMIN_PERSONAL_USER_EMAIL`; `mock` never runs with `APP_ENV=prod`.
- Personal API facts:
  - From the docs: endpoints from the Swagger; no refresh tokens; tokens last 24h; sleep and Body Battery ranges at most 31 days, stress at most 28 (we use 28).
  - From a live call, undocumented: the token endpoint returns the JWT as `text/plain`; send it as `Authorization: Bearer`.
- The Swagger lists no VO2max or training readiness endpoint.
- We don't fetch nutrition, weight or menstrual cycle data; they aren't needed for coaching yet.
- FIT: the SDK encoder silently drops subfield names like `duration_distance`. Write base fields with raw scaled values (`duration_value`, `custom_target_value_low`). Always test with an encode-decode round trip. HR targets are bpm + 100.
- Never print Garmin values during debugging; report counts and field names only.

## Workout delivery
- Order (`choose_delivery`): Garmin Training API (not yet available), then intervals.icu, then FIT download for USB.
- `integrations/intervals.py` only sends workouts. Never read Garmin-sourced data through it; Garmin's terms are expected to block that.
- Facts verified live on 2026-11-16:
  - Basic auth `API_KEY:<key>`; `POST /athlete/{id}/events` with category `WORKOUT`, type `Run`, `start_date_local` `YYYY-MM-DDT00:00:00`.
  - Steps go as text in `description` with absolute `/km Pace` targets, which reach the watch as real paces.
  - Uploading a FIT file instead gives %pace, which Garmin shows as percentages.
- Text syntax: `400mtr` for meters, since a bare `m` means minutes. Absolute bpm and open steps are undocumented, so those workouts raise `UnsupportedWorkoutError` and fall back to FIT.
- The personal intervals.icu key serves only `INTERVALS_USER_EMAIL`, which defaults to the Garmin owner. Resending a workout PUTs to `remote_event_id`.
- In the calendar, pressing "send to watch" is the athlete's explicit confirmation. In chat, `deliver_workout` keeps its two-message rule.
- Weekly review: a Sunday cron writes deterministic metrics to `weekly_reviews`, with no LLM cost. The coach sees the latest review in its context block.

## AI layer
- `ai/llm_client.py` is the only module that calls Anthropic. Default model `claude-opus-5-5`, set with `ANTHROPIC_MODEL`. `fallbacks: "default"` is on, so a refused request reruns server-side.
- Cached prefix: tools, then `prompts/system_he.md`. Per-request context (date, name, facts, summary) goes in a later system block, so never add volatile text to the stable prompt.
- History stores text only. Tool and thinking blocks live only within one turn; tool calls go to `audit_log` as name and outcome, never arguments.
- Tools take identity only from `ToolContext`; `_activity_view` is a fixed field list, so raw Garmin data never reaches the model.
- `deliver_workout` is two steps across two athlete messages, enforced in code: a matching `is_confirmation` and a workout already `awaiting_confirmation` when the turn began.
- `ai/safety.py` is a deterministic backstop. A red flag always shows a fixed notice and adds an instruction, whatever the model does.
- Limits: `LLM_MAX_OUTPUT_TOKENS`, `LLM_MAX_TOOL_ROUNDS`, `LLM_DAILY_MESSAGE_LIMIT`, `CHAT_MAX_MESSAGE_CHARS`. Cost per call is in `llm_usage`.
- Tests use `tests/ai/fakes.py`. A test with the real API costs money, so run it deliberately.

## Coach rules
- Hebrew persona: warm, direct, evidence-based, never generic; correct gender and name.
- Ground advice in the athlete's data and goals; ask rather than guess.
- About 80/20 intensity; flag weekly increase over about 10% or ACWR over 1.3; periodize base, build, peak, taper; recovery weeks; consider Israeli heat.
- Adapt after fatigue, illness or missed sessions, and explain why.
- Not a doctor. Chest pain, fainting, severe or persistent pain, disordered eating or overtraining signs: pause training advice and refer to a medical professional. No medication advice.
- All calculation lives in `domain/`. The LLM calls tools and never does arithmetic or invents numbers.
- Tools validate with Pydantic, enforce the user scope server-side, and log each call. `deliver_workout` requires explicit confirmation in chat.

## Working rules
- Tests with every feature; run before each commit; keep CI green.
- Small commits. Verify external facts or ask; don't guess.
- End each phase with a Hebrew report: what was built, how to run it, what's missing, decisions needed.
