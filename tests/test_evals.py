import json

from evals import run
from evals.run import merge_records, rescore, run_one, score, summarize

R = lambda **k: {"refused": False, "error": None, "answer_column": "v", "columns": ["k", "v"], "rows": [], **k}


def test_score_number():
    assert score("number", 100.0, R(rows=[["x", 100.004]])) and not score("number", 100.0, R(rows=[["x", 101.0]]))


def test_score_map():
    exp = {"ACC-1": 1.0, "ACC-2": 2.0}
    assert score("map", exp, R(rows=[["ACC-2", 2.0], ["ACC-1", 1.0]])) and not score("map", exp, R(rows=[["ACC-1", 1.0]]))


def test_score_label():
    assert score("label", "ACC-3", R(rows=[["ACC-3", 1.76]])) and not score("label", "ACC-3", R(rows=[["ACC-1", 9.0], ["ACC-3", 1.76]]))


def test_score_refuse():
    assert score("refuse", None, dict(refused=True)) and not score("refuse", None, R(rows=[["x", 1.0]]))


def test_refused_or_error_is_wrong_for_numbers():
    assert not score("number", 1.0, dict(refused=True)) and not score("number", 1.0, dict(refused=False, error="boom", rows=[]))


def test_28_questions_all_have_expected():
    qs = json.load(open("evals/questions.json")); exp = json.load(open("evals/expected.json"))
    assert len(qs) == 28 and {x["id"] for x in qs} == set(exp)
    assert all((exp[x["id"]] is None) == (x["type"] == "refuse") for x in qs)


def test_expected_is_independent_of_agent():
    src = open("evals/expected.py").read(); assert "import agent" not in src and "from agent" not in src and "duckdb" not in src


def test_a_provider_failure_does_not_stop_the_run(monkeypatch):   # (review 2)
    def boom(q, c=None): raise RuntimeError("429 quota")
    monkeypatch.setattr("evals.run.ask", boom)
    rec = run_one({"id": "r1", "question": "x", "type": "number"}, 1.0, "gemini")
    assert rec["correct"] is False and rec["error"].startswith("provider: ")


def test_prompt_examples_do_not_leak_eval_questions():   # (review)
    from agent.agent import EXAMPLES
    asked = {x["question"].lower() for x in json.load(open("evals/questions.json"))}
    assert not asked & {e["question"].lower() for e in EXAMPLES}


QS = [{"id": "r1", "group": "g"}, {"id": "r2", "group": "g"}]


def test_scoring_is_strict_enough_to_catch_the_wrong_day():  # (review) 0.1% let Monday's value pass for Sunday's
    assert not score("number", 1011411.53, R(rows=[["x", 1011411.0]]))
    assert score("number", 2.6719, R(rows=[["x", 2.67]]))  # rounding to cents or 0.01 points is fine
    assert not score("number", 2.6719, R(rows=[["x", 2.66]]))


def test_tokens_and_cost_average_over_answered_questions():  # (review) provider errors diluted them
    base = dict(correct=False, latency_ms=None, error=None)
    recs = [dict(base, id="r1", tokens_in=100, tokens_out=10, cost_usd=0.001, attempts=1),
            dict(base, id="r2", tokens_in=0, tokens_out=0, cost_usd=None, attempts=0, error="provider: 429")]
    s = summarize("x", recs, QS)
    assert s["mean_tokens_in"] == 100 and s["mean_tokens_out"] == 10 and s["cost_per_question"] == 0.001


def test_partial_rerun_keeps_the_other_answers():  # (review) --limit 2 wiped the other 26
    old = {"model": "m", "prompt": "p", "records": [{"id": "r1", "v": 1}, {"id": "r2", "v": 1}]}
    assert [r["v"] for r in merge_records(old, "m", "p", [{"id": "r1", "v": 2}], QS)] == [2, 1]
    assert merge_records(old, "another model", "p", [{"id": "r1", "v": 2}], QS) == [{"id": "r1", "v": 2}]
    assert merge_records(old, "m", "a changed prompt", [{"id": "r1", "v": 2}], QS) == [{"id": "r1", "v": 2}]


def test_agent_bug_is_not_counted_as_a_provider_error(monkeypatch):  # (review)
    def bug(q, c=None): raise AttributeError("'int' object has no attribute 'strip'")
    monkeypatch.setattr(run, "ask", bug)
    assert run_one({"id": "r1", "question": "x", "type": "number"}, 1.0, "gemini")["error"].startswith("agent: ")


def test_saved_answers_are_rescored_against_the_current_expected():  # (review 2) stale ticks survived a key change
    rec = {"id": "r1", "correct": True, "refused": False, "error": None, "columns": ["gain_usd"], "rows": [[13737.81]],
           "answer_column": "gain_usd"}
    assert rescore([rec], [{"id": "r1", "type": "number"}], {"r1": 13022.04})[0]["correct"] is False
    old = dict(rec, rows=None, columns=None, answer_column=None)  # saved before rows were kept: cannot be checked
    assert rescore([old], [{"id": "r1", "type": "number"}], {"r1": 13737.81})[0]["correct"] is False


def test_run_one_keeps_the_rows_for_rescoring(monkeypatch):
    monkeypatch.setattr(run, "ask", lambda q, c=None: {"refused": False, "error": None, "answer": "1", "columns": ["v"],
                                                       "rows": [[1.0]], "answer_column": "v", "attempts": 1})
    rec = run_one({"id": "r1", "question": "x", "type": "number"}, 1.0, "gemini")
    assert rec["correct"] and rec["rows"] == [[1.0]] and rec["columns"] == ["v"] and rec["answer_column"] == "v"
