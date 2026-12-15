import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def client():
    import api
    return TestClient(api.app)


def test_ask_ok(client, monkeypatch):
    monkeypatch.setattr("api.ask", lambda q, c=None: {"answer": "1 USD", "question": q})
    r = client.post("/ask", json={"question": "hi"})
    assert r.status_code == 200 and r.json()["answer"] == "1 USD"


def test_question_is_stripped_and_config_defaults_to_none(client, monkeypatch):
    seen = {}
    monkeypatch.setattr("api.ask", lambda q, c=None: seen.update(q=q, c=c) or {})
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
    def boom(q, c=None):
        raise RuntimeError("rate limited")
    monkeypatch.setattr("api.ask", boom)
    r = client.post("/ask", json={"question": "hi"})
    assert r.status_code == 502 and "rate limited" in r.json()["detail"]


def test_agent_bug_is_500_not_a_provider_failure(client, monkeypatch):  # (review)
    def bug(q, c=None): raise AttributeError("'int' object has no attribute 'strip'")
    monkeypatch.setattr("api.ask", bug)
    r = client.post("/ask", json={"question": "hi"})
    assert r.status_code == 500 and "provider" not in r.json()["detail"]


def test_configs_default_falls_back_when_its_key_is_missing(client, monkeypatch):  # (review 2) untested
    monkeypatch.setenv("DEFAULT_CONFIG", "gemini")
    monkeypatch.setattr("api.available", lambda: ["groq"])
    assert client.get("/configs").json() == {"configs": ["groq"], "default": "groq"}
