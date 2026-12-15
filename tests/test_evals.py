import json

from evals.run import run_one, score

R = lambda **k: {"refused": False, "error": None, "answer_column": "v", "columns": ["k", "v"], "rows": [], **k}


def test_score_number():
    assert score("number", 100.0, R(rows=[["x", 100.004]])) and not score("number", 100.0, R(rows=[["x", 101.0]]))
    assert score("number", 1011411.53, R(rows=[["x", 1011411.0]]))          # within 0.1%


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
