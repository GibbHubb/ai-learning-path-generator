# ai-learning-path-generator: Prod Readiness

Stack: Python · FastAPI · React · Postgres (Supabase; SQLite for local dev) · Gemini (free tier, OpenAI-compatible endpoint) · Vercel

Status as of 2026-11-25. ✅ done, ◐ partly done, ☐ open.

### 1. Async FastAPI + streaming LLM responses
- ◐ SSE endpoint `POST /api/generate/stream`. Frames are sent after the whole path is generated and validated, not token by token: token streaming conflicts with validate-then-retry (AP33) and is deliberately out of scope.
- ☐ Convert blocking model calls to async (`httpx` / official async client)
- ☐ `asyncio.TaskGroup` for parallel sub-path generation, cancellation on client disconnect
- ☐ Benchmark p95 time-to-first-token, before/after in README

### 2. SQLite → Postgres + repository pattern
- ✅ Production runs on Postgres (Supabase), with the engine sized for serverless (AP31, AP41)
- ✅ The suite runs against a Postgres 17 service container in CI, next to a SQLite leg (AP41)
- ✅ DI via FastAPI `Depends(get_db)`
- ◐ `docker-compose.yml` for local dev exists, on SQLite (no Postgres or pgAdmin service yet)
- ☐ Data access in `repositories/` with Protocols (not ABCs)
- ☐ Alembic migrations (tracked as AP49(b))

### 3. Prompt engineering + evals pipeline
- ✅ Model output validated against Pydantic models, one retry, before anything is stored (AP33)
- ◐ Prompt version pinned in the cache key (`PROMPT_VERSION` in `ai_service.py`, AP37); no `prompts/` directory or changelog yet
- ✅ Deterministic eval harness (AP39): `backend/evals/`, a 15-case gold set, five no-model checks, offline run gated in pytest against `baseline.json`. Re-recording the fixtures from the live model is in progress (AP50).
- ✅ Per-call cost ledger: every model call recorded in `model_calls` with tokens, plus a daily call budget (AP36)
- ✅ Grounding: every AI-suggested resource link is checked server-side and labelled (AP50)
- ☐ Embedding cosine and LLM-as-judge scoring (both cost a model call per case per run)
- ☐ Latency per request (needs a schema change, waits on migrations) and OpenTelemetry traces
