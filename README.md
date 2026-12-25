# LLM Gateway with cost tracking

One API in front of an LLM: API-key sign-in with user and admin roles, model fallback, a usage dashboard, per-user rate limit and budget, and a log of tokens, estimated cost and latency.

## Run
    pip install -r requirements.txt
    uvicorn app:app --reload
Open http://localhost:8000 and use the key `demo-key` (user) or `admin-key` (admin). These are demo keys: set your own `API_KEYS` before deploying. Set `LLM_FALLBACK_MODEL` to retry on a second model (same provider and prices). Without settings it runs in **mock mode** (no real model; tokens are word counts).

For a real model, set `LLM_BASE_URL` (OpenAI-compatible), `LLM_API_KEY`, `LLM_MODEL`, `PRICE_IN`, `PRICE_OUT` as environment variables.

## Test
    python -m pytest

## Design
Request -> check API key -> check rate limit and budget -> call model -> log usage -> reply

## Limitations
- SQLite suits one instance; several instances need a shared store such as Redis and PostgreSQL.
- Budget is checked before a call, so concurrent calls can overshoot it.
- One provider at a time; no streaming; not yet deployed to a cloud.

Built with AI assistance.
