import os, tempfile
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(), "t.db"), RATE_LIMIT="3",
                  API_KEYS="k1:a,k2:b,k3:admin", LLM_BASE_URL="")
from fastapi.testclient import TestClient
import app as gateway

client = TestClient(gateway.app)
A, B = {"x-api-key": "k1"}, {"x-api-key": "k2"}


def ask(headers):
    return client.post("/chat", json={"prompt": "hello there"}, headers=headers)


def test_rejects_bad_key():
    assert ask({"x-api-key": "no"}).status_code == 401


def test_logs_usage_and_limits_each_user():
    assert [ask(A).status_code for _ in range(4)] == [200, 200, 200, 429]
    usage = client.get("/usage", headers=A).json()
    assert usage["requests"] == 3 and usage["input_tokens"] == 6
    assert usage["estimated_cost_usd"] > 0
    assert ask(B).status_code == 200


def test_budget_blocks(monkeypatch):
    monkeypatch.setattr(gateway, "BUDGET", 0)
    assert ask(B).status_code == 429


def test_provider_failure(monkeypatch):
    monkeypatch.setattr(gateway, "LLM_URL", "http://127.0.0.1:1")
    assert ask(B).status_code == 502


def test_only_admin_sees_all_users():
    assert client.get("/admin/usage", headers=A).status_code == 403
    rows = client.get("/admin/usage", headers={"x-api-key": "k3"}).json()
    assert {"a", "b"} <= {r["user"] for r in rows}


def test_falls_back_to_second_model(monkeypatch):
    def flaky(prompt, model):
        if model == "first":
            raise ValueError("down")
        return "ok", 1, 1

    monkeypatch.setattr(gateway, "RATE_LIMIT", 100)
    monkeypatch.setattr(gateway, "LLM_URL", "http://unused")
    monkeypatch.setattr(gateway, "LLM_MODEL", "first")
    monkeypatch.setattr(gateway, "FALLBACK_MODEL", "second")
    monkeypatch.setattr(gateway, "call_model", flaky)
    assert ask(B).json()["model"] == "second"


def test_dashboard_loads():
    assert client.get("/").status_code == 200
