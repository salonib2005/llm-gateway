"""Small LLM gateway: authentication, routing, rate limit, budget, cost log."""
import os, sqlite3, time
from contextlib import closing

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

DB = os.getenv("DB_PATH", "gateway.db")
RATE_LIMIT = int(os.getenv("RATE_LIMIT", "10"))        # requests per minute per user
BUDGET = float(os.getenv("BUDGET_USD", "1.0"))         # total spend per user
LLM_URL = os.getenv("LLM_BASE_URL", "")                # any OpenAI-compatible API
LLM_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")
FALLBACK_MODEL = os.getenv("LLM_FALLBACK_MODEL", "")  # tried if the first model fails
ADMINS = set(os.getenv("ADMIN_USERS", "admin").split(","))
# USD per 1,000 tokens (input, output). Set these from your provider's price page.
PRICE_IN = float(os.getenv("PRICE_IN", "0.001"))
PRICE_OUT = float(os.getenv("PRICE_OUT", "0.002"))
# Format: "key1:alice,key2:bob"
API_KEYS = dict(p.split(":", 1) for p in os.getenv("API_KEYS", "demo-key:demo,admin-key:admin").split(","))

app = FastAPI(title="LLM Gateway")


def db():
    conn = sqlite3.connect(DB, timeout=10, isolation_level=None)
    conn.execute("""CREATE TABLE IF NOT EXISTS requests(
        id INTEGER PRIMARY KEY, user TEXT, model TEXT, created REAL,
        input_tokens INT DEFAULT 0, output_tokens INT DEFAULT 0,
        cost REAL DEFAULT 0, latency_ms INT DEFAULT 0, status TEXT)""")
    return conn


def current_user(x_api_key: str = Header(default="")):
    if x_api_key not in API_KEYS:
        raise HTTPException(401, "Invalid API key")
    return API_KEYS[x_api_key]


class Chat(BaseModel):
    prompt: str = Field(min_length=1, max_length=4000)


def reserve(user, model):
    """Check limits and record the request in one transaction."""
    with closing(db()) as c:
        c.execute("BEGIN IMMEDIATE")
        recent = c.execute("SELECT COUNT(*) FROM requests WHERE user=? AND created>?",
                           (user, time.time() - 60)).fetchone()[0]
        spent = c.execute("SELECT COALESCE(SUM(cost),0) FROM requests WHERE user=?",
                          (user,)).fetchone()[0]
        if recent >= RATE_LIMIT or spent >= BUDGET:
            c.execute("ROLLBACK")
            raise HTTPException(429, "Rate limit exceeded" if recent >= RATE_LIMIT else "Budget used up")
        row = c.execute("INSERT INTO requests(user,model,created,status) VALUES(?,?,?,'pending')",
                        (user, model, time.time())).lastrowid
        c.execute("COMMIT")
        return row


def finish(row, status, tokens_in=0, tokens_out=0, latency=0):
    cost = tokens_in / 1000 * PRICE_IN + tokens_out / 1000 * PRICE_OUT
    with closing(db()) as c:
        c.execute("UPDATE requests SET status=?,input_tokens=?,output_tokens=?,cost=?,latency_ms=? WHERE id=?",
                  (status, tokens_in, tokens_out, cost, latency, row))
    return cost


def call_model(prompt, model):
    """Return (answer, input_tokens, output_tokens)."""
    if not LLM_URL:  # mock mode: no key needed, token counts are word counts
        answer = f"Mock reply to: {prompt}"
        return answer, len(prompt.split()), len(answer.split())
    r = httpx.post(f"{LLM_URL.rstrip('/')}/chat/completions",
                   headers={"Authorization": f"Bearer {LLM_KEY}"},
                   json={"model": model, "messages": [{"role": "user", "content": prompt}]},
                   timeout=60)
    r.raise_for_status()
    data = r.json()
    usage = data["usage"]
    return data["choices"][0]["message"]["content"], usage["prompt_tokens"], usage["completion_tokens"]


@app.get("/health")
def health():
    return {"status": "ok", "mode": "live" if LLM_URL else "mock"}


@app.post("/chat")
def chat(body: Chat, user: str = Depends(current_user)):
    models = [LLM_MODEL] if LLM_URL else ["mock"]
    if LLM_URL and FALLBACK_MODEL:
        models.append(FALLBACK_MODEL)
    for model in models:
        row = reserve(user, model)  # every attempt is limited and logged
        start = time.time()
        try:
            answer, tokens_in, tokens_out = call_model(body.prompt, model)
        except (httpx.HTTPError, KeyError, ValueError):
            finish(row, "error", latency=int((time.time() - start) * 1000))
            continue
        cost = finish(row, "ok", tokens_in, tokens_out, int((time.time() - start) * 1000))
        return {"answer": answer, "model": model, "input_tokens": tokens_in,
                "output_tokens": tokens_out, "estimated_cost_usd": round(cost, 6)}
    raise HTTPException(502, "Model provider failed")


@app.get("/usage")
def usage(user: str = Depends(current_user)):
    with closing(db()) as c:
        n, ti, to, cost, ms = c.execute(
            """SELECT COUNT(*),COALESCE(SUM(input_tokens),0),COALESCE(SUM(output_tokens),0),
               COALESCE(SUM(cost),0),COALESCE(AVG(latency_ms),0) FROM requests WHERE user=?""",
            (user,)).fetchone()
    return {"user": user, "requests": n, "input_tokens": ti, "output_tokens": to,
            "estimated_cost_usd": round(cost, 6), "avg_latency_ms": round(ms),
            "budget_left_usd": round(max(BUDGET - cost, 0), 6)}


@app.get("/admin/usage")
def all_usage(user: str = Depends(current_user)):
    if user not in ADMINS:
        raise HTTPException(403, "Admins only")
    with closing(db()) as c:
        rows = c.execute("""SELECT user,model,COUNT(*),SUM(input_tokens+output_tokens),
            SUM(cost),SUM(status='error') FROM requests GROUP BY user,model""").fetchall()
    keys = ["user", "model", "requests", "tokens", "cost_usd", "errors"]
    return [dict(zip(keys, r)) for r in rows]


@app.get("/")
def dashboard():
    return FileResponse(os.path.join(os.path.dirname(__file__), "dashboard.html"))
