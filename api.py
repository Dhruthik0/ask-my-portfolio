"""Small HTTP API for the web page: POST /ask runs the agent, GET /configs lists usable models."""
import os
from typing import Annotated

from fastapi import FastAPI, HTTPException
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


@app.post("/ask")
def ask_question(body: Question):
    if body.config is not None and body.config not in available():
        raise HTTPException(400, f"Unknown or unconfigured model {body.config!r}. Configured: {available() or 'none'}.")
    try:
        return ask(body.question, body.config)
    except PROVIDER_ERRORS as e:  # rate limit, quota, network, missing key
        raise HTTPException(502, f"The model provider failed: {e}") from e
    except Exception as e:  # a bug in the agent, not the provider
        raise HTTPException(500, f"Agent error: {type(e).__name__}: {e}") from e
