"""Run the eval questions through the agent on every configured model and write a comparison.

Run: .venv/bin/python -m evals.run [--configs gemini,groq] [--limit N] [--retry-errors]
Results for each model are kept in results.json, so one model can be rerun without the others.
"""
import argparse
import hashlib
import json
import os
import re
import statistics
import time
from datetime import date
from pathlib import Path

from agent.agent import SYSTEM_PROMPT, ask
from agent.llm import CONFIGS, PROVIDER_ERRORS, available

HERE = Path(__file__).resolve().parent
RESULTS_JSON = HERE / "results.json"
RESULTS_MD = HERE / "RESULTS.md"
def stamp(agent_dir=HERE.parent / "agent"):
    """Which agent made an answer: the prompt plus the agent's code and views. Saved answers are kept, and shown in
    RESULTS.md, only for the current stamp, so every model in the table ran the same agent."""
    code = "".join((agent_dir / f).read_text() for f in ("agent.py", "db.py", "views.sql"))
    return hashlib.sha256((SYSTEM_PROMPT + code).encode()).hexdigest()[:12]


STAMP = stamp()


def matches(got, want):
    """Within 0.01: a cent, or 0.01 percentage points. Both sides compute from the same data, so a right answer
    differs by rounding at most, while the wrong day or period differs by far more (Monday's value for Sunday's: 64.82)."""
    if isinstance(got, bool) or not isinstance(got, (int, float)):
        return False
    return abs(got - want) <= 0.01


def score(kind, expected, result):
    if kind == "refuse":
        return bool(result.get("refused"))
    if result.get("refused") or result.get("error") or not result.get("rows"):
        return False
    rows, i = result["rows"], result["columns"].index(result["answer_column"])
    if kind == "number":
        return matches(rows[0][i], expected)
    if kind == "label":
        return expected in rows[0]
    if kind == "map":
        return all(any(label in row and matches(row[i], want) for row in rows) for label, want in expected.items())
    raise ValueError(f"unknown question type {kind!r}")


def error_text(kind, e):
    """How a failure is stored: the provider's organization id (org_...) is an account detail, not a cause."""
    return re.sub(r"org_\w+", "org_...", f"{kind}: {type(e).__name__}: {e}")[:300]


def run_one(question, expected, config):
    """Ask one question on one model. Never raises: a provider failure is recorded as a wrong answer."""
    record = {"id": question["id"], "config": config, "correct": False, "answer": None, "refused": False,
              "reason": None, "error": None, "sql": None, "latency_ms": None, "tokens_in": 0, "tokens_out": 0,
              "cost_usd": None, "attempts": 0, "columns": [], "rows": [], "answer_column": None}
    try:
        result = ask(question["question"], config)
    except PROVIDER_ERRORS as e:  # rate limit, quota, network: keep going with the next question
        record["error"] = error_text("provider", e)
        return record
    except Exception as e:  # a bug in the agent: also recorded, and counted as an agent error
        record["error"] = error_text("agent", e)
        return record
    for key in ("answer", "refused", "reason", "error", "sql", "latency_ms", "tokens_in", "tokens_out", "cost_usd", "attempts",
                "columns", "rows", "answer_column"):  # rows are kept so a saved answer can be scored again
        record[key] = result.get(key)
    record["correct"] = score(question["type"], expected, result)
    return record


def summarize(config, records, questions):
    by_id = {q["id"]: q for q in questions}
    latencies = [r["latency_ms"] for r in records if r["latency_ms"] is not None]
    answered = [r for r in records if r.get("attempts")]  # reached the model; provider failures did not
    costs = [r["cost_usd"] for r in answered if r["cost_usd"] is not None]
    groups = {}
    for r in records:
        g = groups.setdefault(by_id[r["id"]]["group"], [0, 0])
        g[0] += r["correct"]
        g[1] += 1
    n = len(records)
    return {
        "config": config,
        "correct": sum(r["correct"] for r in records),
        "total": n,
        "provider_errors": sum(1 for r in records if (r["error"] or "").startswith("provider: ")),
        "agent_errors": sum(1 for r in records if r["error"] and not r["error"].startswith("provider: ")),
        "groups": groups,
        "median_ms": statistics.median(latencies) if latencies else None,
        "max_ms": max(latencies) if latencies else None,
        "mean_tokens_in": sum(r["tokens_in"] or 0 for r in answered) / len(answered) if answered else 0,
        "mean_tokens_out": sum(r["tokens_out"] or 0 for r in answered) / len(answered) if answered else 0,
        "cost_per_question": sum(costs) / len(answered) if costs else None,
    }


def load():
    """The saved results. Another run may be mid-write in an older version that wrote in place, so read again."""
    for _ in range(50):
        try:
            return json.loads(RESULTS_JSON.read_text()) if RESULTS_JSON.exists() else {}
        except json.JSONDecodeError:
            time.sleep(0.1)
    return json.loads(RESULTS_JSON.read_text())


def save(config, entry):
    """Re-read, replace this model's entry, write atomically, so a second run of another model keeps its answers.
    ponytail: no lock, so two writes in the same instant can still drop one answer; --retry-errors asks it again."""
    saved = load()
    saved[config] = entry
    tmp = RESULTS_JSON.with_name(f".{RESULTS_JSON.name}.{os.getpid()}")
    tmp.write_text(json.dumps(saved, indent=2, default=str) + "\n")
    os.replace(tmp, RESULTS_JSON)


def merge_records(saved_entry, model, stamp, records, questions):
    """New answers replace old ones by question id, so a partial rerun keeps the rest. A different model or a changed
    agent starts over: answers from an older agent say nothing about this one."""
    same = (saved_entry or {}).get("model") == model and (saved_entry or {}).get("stamp") == stamp
    old = {r["id"]: r for r in (saved_entry or {}).get("records", [])} if same else {}
    for r in records:  # a rate-limited rerun must not erase an answer the model already gave
        if not (is_provider_error(r) and r["id"] in old and not is_provider_error(old[r["id"]])):
            old[r["id"]] = r
    return [old[q["id"]] for q in questions if q["id"] in old]


def is_provider_error(r):
    return (r.get("error") or "").startswith("provider: ")


def still_to_ask(saved_entry, model, stamp, questions):
    """For --retry-errors: the questions with no saved answer from this agent, or only a provider error."""
    have = {r["id"]: r for r in merge_records(saved_entry, model, stamp, [], questions)}
    return [q for q in questions if q["id"] not in have or is_provider_error(have[q["id"]])]


def rescore(records, questions, expected):
    """Score saved answers again against the current expected answers, so a changed answer key cannot leave stale
    ticks. An answer saved before rows were kept cannot be checked and counts as wrong."""
    kinds = {q["id"]: q["type"] for q in questions}
    for r in records:
        r["correct"] = r.get("columns") is not None and score(kinds[r["id"]], expected[r["id"]], r)
    return records


def cell_text(r):
    text = r["error"] or (f"refused: {r['reason']}" if r["refused"] else r["answer"]) or ""
    return text.replace("|", "/").replace("\n", " ")[:120]


def write_markdown(saved, questions):
    stale = [c for c, e in saved.items() if e.get("stamp") != STAMP]
    saved = {c: e for c, e in saved.items() if c not in stale}
    configs = list(saved)
    lines = [f"# Eval results\n\nGenerated by `make eval`. Questions: {len(questions)}. Agent stamp: `{STAMP}`.\n"]
    if stale:
        lines.append(f"Not shown, answers from older code: {', '.join(stale)}. Rerun with `--configs {','.join(stale)}`.\n")
    lines.append("| Model | Run date | Correct | Accuracy | Provider errors | Agent errors | Median latency | Max latency | Mean tokens in / out | Cost per question |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for c in configs:
        s = summarize(c, saved[c]["records"], questions)
        cost = f"${s['cost_per_question']:.5f}" if s["cost_per_question"] is not None else "n/a (free tier)"
        ms = lambda v: f"{v / 1000:.1f} s" if v is not None else "n/a"
        partial = f" (incomplete: {s['total']} of {len(questions)} asked)" if s["total"] < len(questions) else ""
        lines.append(f"| {c}: `{saved[c]['model']}`{partial} | {saved[c]['date']} | {s['correct']}/{s['total']} | "
                     f"{s['correct'] / s['total'] * 100:.0f}% | {s['provider_errors']} | {s['agent_errors']} | "
                     f"{ms(s['median_ms'])} | {ms(s['max_ms'])} | {s['mean_tokens_in']:.0f} / {s['mean_tokens_out']:.0f} | {cost} |")
    groups = list(dict.fromkeys(q["group"] for q in questions))
    lines.append("\n## Accuracy by question group\n")
    lines.append("| Group | " + " | ".join(configs) + " |")
    lines.append("|---|" + "---|" * len(configs))
    for g in groups:
        row = []
        for c in configs:
            got = summarize(c, saved[c]["records"], questions)["groups"].get(g, [0, 0])
            row.append(f"{got[0]}/{got[1]}" if got[1] else "—")
        lines.append(f"| {g} | " + " | ".join(row) + " |")
    lines.append("\n## Per question\n\n✓ = correct. For a wrong answer the agent's reply is shown.\n")
    lines.append("| Id | Question | " + " | ".join(configs) + " |")
    lines.append("|---|---|" + "---|" * len(configs))
    for q in questions:
        cells = []
        for c in configs:
            r = next((r for r in saved[c]["records"] if r["id"] == q["id"]), None)
            cells.append("—" if r is None else "✓" if r["correct"] else f"✗ {cell_text(r)}")
        lines.append(f"| {q['id']} | {q['question']} | " + " | ".join(cells) + " |")
    lines.append("\n## Notes\n")
    lines.append("- One run per model at temperature 0. Provider errors (rate limits, quota, network) count as wrong answers.")
    lines.append("- Latency is measured inside the agent and includes any provider back-off and retries; the pause between questions is not counted.")
    lines.append("- Free models change over time, so the model id and run date identify the run.")
    lines.append("- Cost is the same model's paid list price on OpenRouter for the tokens used (see agent/llm.py); "
                 "the free tiers used here bill nothing.")
    RESULTS_MD.write_text("\n".join(lines) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--configs", help="comma-separated, default: every config with a key and a model")
    parser.add_argument("--limit", type=int, help="only the first N questions")
    parser.add_argument("--retry-errors", action="store_true", help="only ask questions with no saved answer or a provider error")
    args = parser.parse_args()
    questions = json.loads((HERE / "questions.json").read_text())
    expected = json.loads((HERE / "expected.json").read_text())
    ready = available()
    wanted = args.configs.split(",") if args.configs else list(CONFIGS)
    configs = [c for c in wanted if c in ready]
    for c in wanted:
        if c not in ready:
            print(f"skipping {c}: no API key or model in .env")
    if not configs:
        raise SystemExit("No model to run: add a key and a model to .env (see .env.example).")
    pause = float(os.getenv("EVAL_PAUSE_SECONDS", "4"))
    for c in configs:
        model = os.getenv(CONFIGS[c]["model_env"])
        before = load().get(c)
        todo = questions[: args.limit]
        if args.retry_errors:
            todo = still_to_ask(before, model, STAMP, todo)
        records = []
        for n, q in enumerate(todo, 1):
            if n > 1:
                time.sleep(pause)
            r = run_one(q, expected[q["id"]], c)
            records.append(r)
            print(f"[{c}] {n:2}/{len(todo)} {q['id']:3} {'✓' if r['correct'] else '✗'}  {cell_text(r)[:90]}", flush=True)
            save(c, {"model": model, "stamp": STAMP, "date": date.today().isoformat(),  # after every answer: a stop loses nothing
                     "records": merge_records(before, model, STAMP, records, questions)})
        entry = load().get(c) or {"records": []}
        s = summarize(c, rescore(entry["records"], questions, expected), questions)
        print(f"[{c}] {s['correct']}/{s['total']} correct\n")
    saved = load()
    for entry in saved.values():  # models not rerun this time are scored against the current answers too
        rescore(entry["records"], questions, expected)
    write_markdown(saved, questions)
    print(f"wrote {RESULTS_MD}")


if __name__ == "__main__":
    main()
