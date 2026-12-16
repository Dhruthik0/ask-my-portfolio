"""One small client for several free LLM providers, all through their OpenAI-compatible endpoints."""
import os
import sys
from functools import cache

from dotenv import load_dotenv
import openai
from openai import BadRequestError, OpenAI

load_dotenv()

# Prices are USD per million tokens (input, output): each model's paid list price on OpenRouter,
# from https://openrouter.ai/api/v1/models on 2026-12-15. The free tiers used here bill nothing;
# the price shows what the same run would cost on a paid plan.
CONFIGS = {
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "key_env": "GEMINI_API_KEY",
        "model_env": "GEMINI_MODEL",
        "price_in": 0.30,
        "price_out": 2.50,
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key_env": "GROQ_API_KEY",
        "model_env": "GROQ_MODEL",
        "price_in": 0.09,
        "price_out": 0.36,
    },
    "openrouter": {
        "base_url": "https://openrouter.ai/api/v1",
        "key_env": "OPENROUTER_API_KEY",
        "model_env": "OPENROUTER_MODEL",
        "price_in": 0.15,
        "price_out": 0.47,
    },
}


# Errors that mean the model provider failed (rate limit, quota, network) or is not configured (a missing key
# raises RuntimeError below); anything else is a bug in the agent.
PROVIDER_ERRORS = (openai.APIError, RuntimeError)


def available():
    """Configs that have both an API key and a model name set."""
    return [name for name, c in CONFIGS.items() if os.getenv(c["key_env"]) and os.getenv(c["model_env"])]


@cache
def client(config):
    c = CONFIGS[config]
    key = os.getenv(c["key_env"])
    if not key:
        raise RuntimeError(f"{c['key_env']} is not set: add it to .env (see .env.example)")
    return OpenAI(base_url=c["base_url"], api_key=key, timeout=60, max_retries=2)


def complete(config, messages):
    """Send a chat to one provider. Returns the reply text, token counts and cost."""
    if config not in CONFIGS:
        raise RuntimeError("No model is configured: add an API key and model name to .env (see .env.example)")
    c = CONFIGS[config]
    model = os.getenv(c["model_env"])
    if not model:
        raise RuntimeError(f"{c['model_env']} is not set: add it to .env (see .env.example)")
    options = {"temperature": 0, "response_format": {"type": "json_object"}}
    while True:
        try:
            reply = client(config).chat.completions.create(model=model, messages=messages, **options)
            break
        except BadRequestError as e:
            # Some models reject JSON mode or a fixed temperature: drop that option once and retry.
            rejected = [name for name in options if name in str(e)] or [n for n in ["response_format"] if n in options]
            if not rejected:
                raise
            print(f"[{config}] {model} rejected {rejected[0]}; retrying without it", file=sys.stderr)
            options.pop(rejected[0])
    usage = reply.usage
    tokens_in = (usage and usage.prompt_tokens) or 0
    tokens_out = (usage and usage.completion_tokens) or 0
    cost = None
    if c.get("price_in") is not None and c.get("price_out") is not None:  # a model added without prices has no cost
        cost = (tokens_in * c["price_in"] + tokens_out * c["price_out"]) / 1_000_000
    text = reply.choices[0].message.content if reply.choices else None
    return {"text": text or "", "tokens_in": tokens_in, "tokens_out": tokens_out, "cost_usd": cost}


if __name__ == "__main__":
    # Lists the models each key can use, so a model name can be picked for .env.
    names = [name for name, c in CONFIGS.items() if os.getenv(c["key_env"])]
    if not names:
        sys.exit("No API key in .env yet: add at least one key (see .env.example), then rerun.")
    for name in names:
        print(f"== {name} (selected: {os.getenv(CONFIGS[name]['model_env']) or 'none yet'})")
        for model in sorted(m.id for m in client(name).models.list()):
            print("  ", model)
