import json

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    import api
    return TestClient(api.app)


def test_ask_ok(client, monkeypatch):
    monkeypatch.setattr("api.ask", lambda q, c=None, on_step=None: {"answer": "1 USD", "question": q})
    r = client.post("/ask", json={"question": "hi"})
    assert r.status_code == 200 and r.json()["answer"] == "1 USD"


def test_question_is_stripped_and_config_defaults_to_none(client, monkeypatch):
    seen = {}
    monkeypatch.setattr("api.ask", lambda q, c=None, on_step=None: seen.update(q=q, c=c) or {})
    client.post("/ask", json={"question": "  hi  "})
    assert seen == {"q": "hi", "c": None}


def test_blank_question_422(client):
    assert client.post("/ask", json={"question": "  "}).status_code == 422


def test_configs_without_keys_is_empty_not_an_error(client, monkeypatch):
    monkeypatch.setattr("api.available", lambda: [])
    assert client.get("/configs").json()["configs"] == []


def test_long_question_422(client):
    assert client.post("/ask", json={"question": "x" * 501}).status_code == 422


def test_unknown_config_400(client):
    assert client.post("/ask", json={"question": "hi", "config": "nope"}).status_code == 400


def test_provider_failure_502(client, monkeypatch):
    def boom(q, c=None, on_step=None):
        raise RuntimeError("rate limited")
    monkeypatch.setattr("api.ask", boom)
    r = client.post("/ask", json={"question": "hi"})
    assert r.status_code == 502 and "rate limited" in r.json()["detail"]


def test_agent_bug_is_500_not_a_provider_failure(client, monkeypatch):  # (review)
    def bug(q, c=None, on_step=None): raise AttributeError("'int' object has no attribute 'strip'")
    monkeypatch.setattr("api.ask", bug)
    r = client.post("/ask", json={"question": "hi"})
    assert r.status_code == 500 and "provider" not in r.json()["detail"]


def test_configs_default_falls_back_when_its_key_is_missing(client, monkeypatch):  # (review 2) untested
    monkeypatch.setenv("DEFAULT_CONFIG", "gemini")
    monkeypatch.setattr("api.available", lambda: ["groq"])
    assert client.get("/configs").json() == {"configs": ["groq"], "default": "groq"}


def test_stream_sends_each_step_then_the_result(client, monkeypatch):
    def fake_ask(q, c=None, on_step=None):
        on_step({"step": "model", "attempt": 1, "config": "gemini"})
        on_step({"step": "sql", "attempt": 1, "sql": "SELECT 1"})
        return {"answer": "1 USD", "question": q}
    monkeypatch.setattr("api.ask", fake_ask)
    r = client.post("/ask/stream", json={"question": "hi"})
    events = [json.loads(line) for line in r.text.splitlines()]
    assert [e["step"] for e in events] == ["model", "sql", "done"] and events[-1]["result"]["answer"] == "1 USD"


def test_stream_ends_with_the_error_and_its_status(client, monkeypatch):
    def boom(q, c=None, on_step=None):
        raise RuntimeError("rate limited")
    monkeypatch.setattr("api.ask", boom)
    events = [json.loads(line) for line in client.post("/ask/stream", json={"question": "hi"}).text.splitlines()]
    assert events == [{"step": "error", "status": 502, "detail": "The model provider failed: rate limited"}]


def test_stream_rejects_an_unknown_model_before_streaming(client):
    assert client.post("/ask/stream", json={"question": "hi", "config": "nope"}).status_code == 400
