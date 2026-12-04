# AI Learning Path Generator

Type a learning goal, get a structured roadmap of milestones with hour estimates and resources, and every resource link the AI suggests is checked by the server before you see it.

**Live:** [ai-path-blush.vercel.app](https://ai-path-blush.vercel.app) (no sign-in needed to generate a path)

[![CI](https://github.com/GibbHubb/ai-learning-path-generator/actions/workflows/ci.yml/badge.svg)](https://github.com/GibbHubb/ai-learning-path-generator/actions/workflows/ci.yml) ![FastAPI](https://img.shields.io/badge/FastAPI-0.115-green) ![React](https://img.shields.io/badge/React-18-blue) ![Postgres](https://img.shields.io/badge/Postgres-Supabase-336791) ![License](https://img.shields.io/badge/license-MIT-green)

![Generating a path: the milestones render, then each suggested link gets a check result](docs/media/generate.gif)

<sub>Recorded locally on the real app ([how](reports/browser_verify/2026-11-25_ap50/make_gif.py)). The path is a real `gemini-3.6-flash` reply recorded on 2026-11-25 for the eval set; the resource suggestions are scripted so the recording spends no quota, and one of them is a made-up URL, the way a model sometimes invents one. The link checks are real requests to the real sites, and the server labels the made-up page "Broken link".</sub>

## What makes this production-grade

Each item links to the code or the test that proves it.

- **Model output is validated before it is stored.** The JSON must match [`schemas.py`](backend/schemas.py); one retry on a bad reply, then a clean error with zero rows written. [`test_schema_conformance_ap33.py`](backend/tests/test_schema_conformance_ap33.py)
- **AI-suggested links are checked, not trusted.** [`link_check.py`](backend/link_check.py) labels every resource link verified, unconfirmed or broken, with an SSRF guard on every redirect hop and hard time limits. [`test_link_check_ap50.py`](backend/tests/test_link_check_ap50.py). See [Grounding](#grounding-every-suggested-link-is-checked).
- **Deterministic evals with a regression gate.** A 15-goal gold set in 6 languages scored by 5 checks that never use a model. [`backend/evals/`](backend/evals/), gated in pytest by [`test_evals_ap39.py`](backend/tests/test_evals_ap39.py). See [Evaluation](#evaluation).
- **Spend control on a free tier.** Every model call is capped (`max_tokens`, timeout) and recorded in a `model_calls` ledger; a `DAILY_CALL_BUDGET` ceiling stops calls before the provider client is built; `GET /api/admin/usage` reports it. [`usage.py`](backend/usage.py), [`test_usage_ap36.py`](backend/tests/test_usage_ap36.py)
- **A durable generation cache.** A database table keyed on the normalised request, the model id and `PROMPT_VERSION`, so a prompt or model change never serves stale output. [`test_generation_cache_ap37.py`](backend/tests/test_generation_cache_ap37.py)
- **Rate limiting that survives serverless cold starts.** Per visitor, stored in the database, safe under concurrent requests. [`rate_limit.py`](backend/rate_limit.py), [`test_rate_limit_ap35.py`](backend/tests/test_rate_limit_ap35.py), [`test_rate_limit_concurrency_ap35.py`](backend/tests/test_rate_limit_concurrency_ap35.py)
- **Bounded, delimited user input.** Length limits and allowlists on every field that reaches a prompt, and user text wrapped in a labelled block. [`test_input_validation_ap34.py`](backend/tests/test_input_validation_ap34.py)
- **An authorization guard over every route.** The test enumerates the app's routes and fails if one has no ownership check and no written exemption. [`test_route_authz_ap32.py`](backend/tests/test_route_authz_ap32.py)
- **CI on the engine production runs.** Postgres 17 and SQLite legs over one suite, plus a floor on the collected test count so a suite that silently shrinks goes red. [`ci.yml`](.github/workflows/ci.yml)
- **Accessibility checked in a real browser.** Keyboard-only walkthrough and axe-core reports in [`reports/browser_verify/2026-10-02_ap40`](reports/browser_verify/2026-10-02_ap40), with a static regression guard in [`test_frontend_a11y_ap40.py`](backend/tests/test_frontend_a11y_ap40.py).
- **Config and health that fail safely.** No hardcoded secret fallback and a `.env.example` drift test ([`test_config_ap38.py`](backend/tests/test_config_ap38.py)); `/health` reports a database outage without leaking the host ([`test_health_ap49.py`](backend/tests/test_health_ap49.py)).

**480 automated tests** (`pytest --collect-only` on this commit). The suite mocks the model provider and the link checker's DNS and HTTP, so it needs no API key and no network.

## Grounding: every suggested link is checked

Resources come from the model, and a model can name a page that never existed. After a path is generated, the server asks each suggested URL's site whether the page is there and stores the answer on the resource. It spends no model quota.

| Label | Meaning |
|---|---|
| ✓ Link checked | the final response was 2xx or 3xx |
| ? Unconfirmed | 401, 403, 405, 429, any 5xx, a timeout or a TLS error. Many real sites refuse requests from a datacentre, so a refusal is not treated as a missing page |
| ✕ Broken link | the host does not exist, the connection is refused, the site answers 404 or 410, or the URL is not http(s) (a `javascript:` or `data:` URL is never made clickable) |
| – Not checked | a link stored before checking existed |

- **Label, never drop.** A broken link stays on the page, muted and struck through, so a false "broken" never deletes a good resource.
- **SSRF guard.** The server is fetching URLs a model chose, so every hop, redirects included, must be http(s) on a host that resolves only to public addresses. `127.0.0.1`, `169.254.169.254`, private ranges, `file://` and a public URL that redirects into a private network are all refused without a request.
- **Bounded cost.** 4 seconds per URL, ports 80 and 443 only, at most 3 redirects, a milestone's links checked concurrently under a 4 second deadline, and no response body is read (HEAD, then a GET closed at the headers when HEAD is refused). The GET fallback matters: during development `kaggle.com/learn` answered HEAD with 404 and GET with 200.
- **Visible in the UI** as text plus an icon (never colour alone), and the "verify before using" note only appears when a milestone has a link that is not verified.
- **Measured.** `GET /api/admin/usage` counts stored labels, and `python backend/verify_links.py --report` re-checks every stored link read-only and prints the share in each label.

"Link checked" means the site answered, not that the page teaches what the title says.

**Production, 2026-11-30** (`verify_links.py --report`, read-only): 41 milestones, 123 stored links, 81 distinct URLs.

| Label | Stored at enrichment | Re-checked now (81 URLs, 7.3 s) |
|---|---|---|
| verified | 91 (74.0%) | 63 (77.8%) |
| unverified | 2 (1.6%) | 8 (9.9%) |
| dead | 12 (9.8%) | 10 (12.3%) |
| unchecked (enriched before AP50) | 18 (14.6%) | |

About one link in eight that the model suggests is dead, which is why the labels exist.

## Evaluation

[`backend/evals/`](backend/evals/) scores the generator against 15 goals ([`goldset.json`](backend/evals/goldset.json): 6 categories, 6 languages) on five deterministic checks:

| Check | Passes when |
|---|---|
| `schema` | the model's JSON validates against `GeneratedPath` |
| `category` | the category matches the gold label |
| `milestone_count` | 5 to 8 milestones |
| `keyword_recall` | the path mentions the gold keywords, written from each goal before any response existed |
| `monotonic_hours` | `estimated_hours` never decreases |

The offline run feeds stored model replies through the real `POST /api/generate` (prompt build, validation, category coercion, database write, response model), so a pipeline change moves the score. Only a live run re-measures the model.

**Live results so far** (`gemini-3.6-flash`, recorded 2026-11-25 and 2026-12-04, 10 of 15 cases; raw rows in [`reports/evals/`](reports/evals/)):

| case | schema | category | count | keyword recall | monotonic hours | total |
|---|---|---|---|---|---|---|
| py-data | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| rest-api | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| sql | 1.00 | 1.00 | 1.00 | 0.80 | 0.00 | 0.76 |
| ml-fr | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| figma | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| small-biz | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| pm-de | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| finance | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| orgchem | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| astronomy | 1.00 | 1.00 | 1.00 | 1.00 | 0.00 | 0.80 |
| **aggregate** | **1.000** | **1.000** | **1.000** | **0.980** | **0.000** | **0.796** |

What the live run shows:

- **`monotonic_hours` drift is real.** None of the 10 live paths keeps hours non-decreasing; the model front-loads a big milestone and then shrinks the next one (py-data: 12, 15, 10, 25, 15, 20 hours; finance: 4, 5, 4, 6, 6, 5). The check may be too strict for how people actually learn, or the prompt needs a rule. That is an open decision, not a hidden failure.
- **The `sql` path never mentions indexes**, so keyword recall drops to 0.80 there.
- Every reply validated against the schema on the first try.

The other 5 fixtures are still the original hand-written ones (written before an API key was available, by the same person who wrote the keywords, so their keyword recall is 1.00 by construction). They are being re-recorded in batches of at most 5 a day, because the eval and the live demo share the free tier's 20 calls a day. Every run prints the fixtures' source and dates next to the score.

Offline gate on the current mixed set (pinned in [`baseline.json`](backend/evals/baseline.json)): schema 1.000, category 1.000, milestone count 1.000, keyword recall 0.987, monotonic hours 0.067, total 0.811.

```bash
python backend/evals/run.py                    # offline: fixtures through the real app, no network
python backend/evals/run.py --live             # real Gemini calls (asks first)
python backend/evals/run.py --record --cases py-data,sql   # live, then overwrite those fixtures
python backend/evals/run.py --write-baseline   # after an intended change: re-pin baseline.json
```

After any change to the prompt in `ai_service.py`: bump `PROMPT_VERSION`, re-record, review the table, then `--write-baseline`.

## Features

- Paths in 6 languages (English, Dutch, Spanish, French, German, Portuguese), delivered over Server-Sent Events
- Anonymous generation; magic-link sign-in claims the paths made in that browser
- Progress tracking with XP, streaks and badges; per-milestone sub-task checklists and notes
- Comprehension quizzes that gate milestone completion for signed-in users
- Difficulty feedback that adjusts the remaining milestones, with version history and restore
- Public share links, an Explore page, public profiles with a generated social card
- Calendar export (`.ics`) and email study reminders

## Stack

| Layer | Choice |
|---|---|
| Backend | FastAPI, SQLAlchemy, Pydantic |
| Database | Postgres on Supabase in production; SQLite for local development |
| Model | Gemini through its OpenAI-compatible endpoint: `gemini-3.6-flash` writes paths, `gemini-3.5-flash-lite` suggests resources and writes quizzes ([`llm.py`](backend/llm.py)) |
| Frontend | React 18, Vite, plain CSS |
| Hosting | Vercel (static frontend and a Python serverless function), free tier |

## Architecture

```
 Browser (React SPA)
   │  POST /api/generate/stream  (SSE)
   ▼
 FastAPI on Vercel ──► rate limit (DB) ──► cache lookup (DB)
   │                                          │ miss
   │                                          ▼
   │                         Gemini: generate path ──► schema validation (1 retry)
   │                                          │
   ▼                                          ▼
 Postgres (Supabase) ◄── path + milestones written, response streamed
   ▲
   │  background task, per milestone
   └── Gemini (light model): suggest resources ──► link_check: SSRF guard,
                                                    HEAD/GET, label each link
```

Every model call goes through one choke point, `llm.chat_json`, which enforces the daily budget and records the call in `model_calls`.

## Run it locally

```bash
cp .env.example .env            # set GEMINI_API_KEY (free key from aistudio.google.com)
docker compose up --build       # frontend :3000, backend :8000, API docs :8000/docs
```

Or without Docker (Python 3.10+, Node 20):

```bash
python -m venv venv && source venv/bin/activate     # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt                 # one list, at the repo root (Vercel reads it there)
cd backend && python main.py                        # terminal 1: http://localhost:8000
cd frontend && npm install && npm run dev           # terminal 2: http://localhost:5173, proxies /api to :8000
```

Local development uses a SQLite file unless `DATABASE_URL` is set.

## Tests and CI

Every push and pull request runs [`.github/workflows/ci.yml`](.github/workflows/ci.yml):

| Job | Engine | What it runs |
|---|---|---|
| `backend (postgres)` | Postgres 17 service container, the engine production runs | `pytest backend/tests` |
| `backend (sqlite)` | SQLite file, the local default | the same suite, so the two legs are comparable |
| `frontend` | none | `npm ci && npm run build` |

Each backend leg first checks the collected test count against a floor (`MIN_TESTS`), because a suite that silently collects fewer tests looks exactly like one that passed. No API key is set in CI.

```bash
python -m pytest backend/tests -q                       # SQLite (default)

# Postgres, the production engine: a throwaway local container
docker run -d --name ap-test-pg -e POSTGRES_PASSWORD=pw -p 55441:5432 postgres:17-alpine
TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55441/postgres python -m pytest backend/tests -q
```

The suite reads `TEST_DATABASE_URL`, never `DATABASE_URL`, and refuses any host that is not `localhost`/`127.0.0.1`: it drops every table before every test, so it must never be able to reach a real database.

## API

Interactive docs at `/docs` when running locally. The main endpoints:

| Method | Path | What it does |
|---|---|---|
| `POST` | `/api/generate/stream` | generate a path, streamed as SSE (the UI uses this) |
| `POST` | `/api/generate` | generate a path, one JSON response |
| `GET` | `/api/paths` | the caller's paths (signed-in user, or this browser's anonymous cookie) |
| `GET` | `/api/paths/{id}` | one path the caller owns |
| `PATCH` | `/api/milestones/{id}` | mark a milestone complete |
| `GET` | `/api/paths/{id}/calendar.ics` | calendar export |
| `GET` | `/api/admin/usage` | today's model calls and the stored link labels (`X-Cron-Secret` header) |

A milestone's `resources` entries are JSON objects once enrichment has run:

```json
{"title": "10 minutes to pandas", "url": "https://pandas.pydata.org/docs/user_guide/10min.html",
 "type": "docs", "link_status": "verified", "checked_at": "2026-11-25T03:05:58+00:00"}
```

## Design decisions

- **Gemini's free tier, not a paid key.** The project runs at zero cost, so quota is the real constraint: a durable cache, a daily call budget and a light model for the high-volume calls keep the demo inside it.
- **Validate, then store.** A malformed model reply never reaches the database; the user gets a clear retry message instead of a half-written path.
- **Deterministic evals over LLM-as-judge.** Every check is reproducible and free to run in CI; a judge model would cost quota on every run and give a different answer each time.
- **Label links, never drop them.** Sites block datacentre requests often enough that dropping "unreachable" links would delete good resources.
- **Postgres in production, SQLite locally**, with CI running both so the local engine cannot hide a production bug.

## Roadmap

- Retrieval over a curated resource catalogue, so links come from known sources instead of model memory
- Automatic replacement of broken links
- Latency columns on the model-call ledger (needs migrations, which are not in place yet)
- Alembic migrations

## License

MIT

## Author

**Max** · [GitHub @GibbHubb](https://github.com/GibbHubb)
