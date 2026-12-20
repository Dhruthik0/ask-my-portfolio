"""Small HTTP API for the web page: POST /ask runs the agent, POST /ask/stream does the same and sends each step as it
happens, GET /configs lists usable models."""
import json
import os
import queue
import threading
from typing import Annotated

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, StringConstraints

from agent.agent import ask  # importing builds the database, so the first question is not slow
from agent.llm import PROVIDER_ERRORS, available

app = FastAPI(title="Ask My Portfolio")


class Question(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    config: str | None = None


@app.get("/configs")
def configs():
    names = available()
    default = os.getenv("DEFAULT_CONFIG")
    return {"configs": names, "default": default if default in names else next(iter(names), None)}


def check_config(body):
    if body.config is not None and body.config not in available():
        raise HTTPException(400, f"Unknown or unconfigured model {body.config!r}. Configured: {available() or 'none'}.")


def run(body, on_step=lambda event: None):
    """The agent's result, or an HTTPException saying whether the provider or the agent failed."""
    try:
        return ask(body.question, body.config, on_step)
    except PROVIDER_ERRORS as e:  # rate limit, quota, network, missing key
        raise HTTPException(502, f"The model provider failed: {e}") from e
    except Exception as e:  # a bug in the agent, not the provider
        raise HTTPException(500, f"Agent error: {type(e).__name__}: {e}") from e


@app.post("/ask")
def ask_question(body: Question):
    check_config(body)
    return run(body)


@app.post("/ask/stream")
def ask_stream(body: Question):
    """One JSON object per line: each step as the agent takes it, then {"step": "done", "result": ...} or
    {"step": "error", "status": ..., "detail": ...}."""
    check_config(body)
    events = queue.Queue()

    def work():
        try:
            events.put({"step": "done", "result": run(body, events.put)})
        except HTTPException as e:
            events.put({"step": "error", "status": e.status_code, "detail": e.detail})

    threading.Thread(target=work, daemon=True).start()

    def lines():
        while True:
            event = events.get()
            yield json.dumps(event) + "\n"
            if event["step"] in ("done", "error"):
                return

    return StreamingResponse(lines(), media_type="application/x-ndjson")
