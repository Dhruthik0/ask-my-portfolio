import json

from evals import run
from evals.run import merge_records, rescore, run_one, score, still_to_ask, summarize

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
    old = {"model": "m", "stamp": "p", "records": [{"id": "r1", "v": 1}, {"id": "r2", "v": 1}]}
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


# --- findings from review round 3 ---
def test_results_md_leaves_out_answers_from_other_code(tmp_path, monkeypatch):  # a stale 28/28 sat beside a fresh run
    monkeypatch.setattr(run, "RESULTS_MD", tmp_path / "R.md")
    rec = {"id": "r1", "correct": True, "refused": False, "error": None, "answer": "1", "latency_ms": 1, "tokens_in": 1,
           "tokens_out": 1, "cost_usd": None, "attempts": 1}
    qs = [{"id": "r1", "question": "x", "type": "number", "group": "g"}]
    run.write_markdown({"gemini": {"model": "m", "stamp": "old", "date": "d", "records": [rec]},
                        "groq": {"model": "n", "stamp": run.STAMP, "date": "d", "records": [rec]}}, qs)
    text = (tmp_path / "R.md").read_text()
    assert "| groq: `n`" in text and "| gemini" not in text and "older code: gemini" in text


def test_the_stamp_covers_the_agent_code(tmp_path):  # (review 4) a prompt-only hash passed the old version of this test
    import shutil
    agent_dir = run.HERE.parent / "agent"
    for f in ("agent.py", "db.py", "views.sql"):
        shutil.copy(agent_dir / f, tmp_path / f)
    assert run.stamp(tmp_path) == run.STAMP
    (tmp_path / "db.py").write_text((tmp_path / "db.py").read_text() + "\n# a code change\n")
    assert run.stamp(tmp_path) != run.STAMP


def test_paraphrase_summary_leaves_out_provider_errors():  # 3 rate-limited wordings counted as "all 3 wrong"
    from evals.paraphrase import summary
    err = {"correct": False, "error": "provider: RateLimitError"}
    ok = {"correct": True, "error": None}
    recs = [dict(err, id="p01"), dict(err, id="p01"), dict(err, id="p01"),
            dict(ok, id="p02"), dict(ok, id="p02"), dict(err, id="p02"),
            dict(ok, id="p03"), dict(ok, id="p03"), dict(ok, id="p03")]
    assert summary(recs) == {"right": 5, "answered": 5, "all_right": 1, "mixed": 0, "all_wrong": 0, "provider_errors": 4}


def test_paraphrase_rerun_on_another_prompt_keeps_the_old_entry(tmp_path, monkeypatch):  # run 1 must stay run 1
    import sys
    import agent.agent as agent_mod
    import agent.llm as llm
    import evals.paraphrase as P
    monkeypatch.setattr(P, "RESULTS_JSON", tmp_path / "r.json")
    monkeypatch.setattr(P, "RESULTS_MD", tmp_path / "R.md")
    monkeypatch.setattr(P, "QUESTIONS", [q for q in P.QUESTIONS if q[0] == "p45"])
    monkeypatch.setattr(llm, "available", lambda: ["gemini"])
    monkeypatch.setattr(agent_mod, "ask", lambda q, c=None: {"refused": True, "reason": "No forecasts.", "error": None, "answer": None,
                                                             "columns": [], "rows": [], "answer_column": None, "sql": None,
                                                             "latency_ms": 1, "tokens_in": 0, "tokens_out": 0, "attempts": 1})
    monkeypatch.setenv(llm.CONFIGS["gemini"]["model_env"], "m")
    run1 = {"model": "m", "date": "2026-12-15", "records": [{"id": "p45", "variant": 0, "correct": False, "error": None,
                                                                 "answer": "x", "refused": False, "reason": None, "question": "q",
                                                                 "expected_text": "refuse", "mark": "run 1"}]}
    (tmp_path / "r.json").write_text(json.dumps({"gemini: m": run1}))  # saved before entries carried a prompt stamp
    monkeypatch.setattr(sys, "argv", ["x", "--configs", "gemini", "--pause", "0"])
    P.main()
    saved = json.loads((tmp_path / "r.json").read_text())
    assert saved["gemini: m"] == run1 and len(saved) == 2


# --- findings from review round 4 ---
def test_a_rate_limited_rerun_keeps_the_saved_answers():  # 3 good answers became provider errors
    old = {"model": "m", "stamp": "s", "records": [{"id": "r1", "correct": True, "error": None}, {"id": "r2", "correct": True, "error": None}]}
    new = [{"id": "r1", "correct": False, "error": "provider: RateLimitError"}, {"id": "r2", "correct": False, "error": "agent: boom"}]
    merged = merge_records(old, "m", "s", new, QS)
    assert merged[0]["correct"] is True and merged[1]["error"] == "agent: boom"


def test_retry_errors_asks_only_the_missing_and_rate_limited():
    qs = QS + [{"id": "r3", "group": "g"}]
    saved = {"model": "m", "stamp": "s", "records": [{"id": "r1", "error": None}, {"id": "r2", "error": "provider: 429"}]}
    assert [q["id"] for q in still_to_ask(saved, "m", "s", qs)] == ["r2", "r3"]
    assert [q["id"] for q in still_to_ask(saved, "m", "other agent", qs)] == ["r1", "r2", "r3"]


def test_paraphrase_marks_which_rows_are_held_out(tmp_path, monkeypatch):  # after-fix rows sat under a held-out header
    import evals.paraphrase as P
    monkeypatch.setattr(P, "RESULTS_MD", tmp_path / "P.md")
    rec = {"id": "p01", "variant": 0, "correct": True, "error": None, "answer": "1", "refused": False, "reason": None,
           "question": "q", "expected_text": "1"}
    P.write_markdown({f"gemini: m @ {P.HELD_OUT_STAMP}": {"model": "m", "date": "d", "records": [rec]},
                      "gemini: m @ later0000000": {"model": "m", "date": "d", "records": [rec]}})
    text = (tmp_path / "P.md").read_text()
    assert f"gemini: m @ {P.HELD_OUT_STAMP} (held out)" in text and "gemini: m @ later0000000 (after fixes, not held out)" in text


# --- findings from review round 5 ---
def test_paraphrase_unstamped_rows_say_the_prompt_is_not_recorded(tmp_path, monkeypatch):  # run 1 showed as "after fixes"
    import evals.paraphrase as P
    monkeypatch.setattr(P, "RESULTS_MD", tmp_path / "P.md")
    rec = {"id": "p01", "variant": 0, "correct": True, "error": None, "answer": "1", "refused": False, "reason": None,
           "question": "q", "expected_text": "1"}
    P.write_markdown({"gemini: m": {"model": "m", "date": "d", "records": [rec]}})
    text = (tmp_path / "P.md").read_text()
    assert "gemini: m (prompt not recorded)" in text and "after fixes" not in text.split("## ")[-1]


def test_results_md_flags_an_incomplete_run(tmp_path, monkeypatch):  # 9/10 sat beside 28/28 under "Questions: 28"
    monkeypatch.setattr(run, "RESULTS_MD", tmp_path / "R.md")
    rec = {"id": "r1", "correct": True, "refused": False, "error": None, "answer": "1", "latency_ms": 1, "tokens_in": 1,
           "tokens_out": 1, "cost_usd": None, "attempts": 1}
    qs = [{"id": "r1", "question": "x", "type": "number", "group": "g"}, {"id": "r2", "question": "y", "type": "number", "group": "g"}]
    run.write_markdown({"gemini": {"model": "m", "stamp": run.STAMP, "date": "d", "records": [rec]}}, qs)
    text = (tmp_path / "R.md").read_text()
    assert "(incomplete: 1 of 2 asked)" in text and "list price on OpenRouter" in text  # (review 6) the price source


def test_two_eval_runs_do_not_wipe_each_other(tmp_path, monkeypatch):  # each rewrote the whole file from its own copy
    monkeypatch.setattr(run, "RESULTS_JSON", tmp_path / "r.json")
    (tmp_path / "r.json").write_text(json.dumps({"groq": {"model": "g", "records": []}}))
    run.save("gemini", {"model": "m", "records": []})
    assert set(json.loads((tmp_path / "r.json").read_text())) == {"groq", "gemini"}


def test_paraphrase_rerun_keeps_answers_when_rate_limited(tmp_path, monkeypatch):  # three right answers became 429s
    import sys
    import agent.agent as agent_mod
    import agent.llm as llm
    import evals.paraphrase as P
    monkeypatch.setattr(P, "RESULTS_JSON", tmp_path / "r.json")
    monkeypatch.setattr(P, "RESULTS_MD", tmp_path / "R.md")
    monkeypatch.setattr(P, "QUESTIONS", [q for q in P.QUESTIONS if q[0] == "p45"])
    monkeypatch.setattr(llm, "available", lambda: ["gemini"])
    monkeypatch.setenv(llm.CONFIGS["gemini"]["model_env"], "m")
    def rate_limited(q, c=None):
        raise RuntimeError("429 rate limit")
    monkeypatch.setattr(agent_mod, "ask", rate_limited)
    good = [{"id": "p45", "variant": v, "correct": True, "error": None, "answer": None, "refused": True, "reason": "No.",
             "question": "q", "expected_text": "refuse"} for v in range(3)]
    key = f"gemini: m @ {P.prompt_stamp()}"
    (tmp_path / "r.json").write_text(json.dumps({key: {"model": "m", "date": "2026-12-15", "records": good}}))
    monkeypatch.setattr(sys, "argv", ["x", "--configs", "gemini", "--pause", "0"])
    P.main()
    assert [r["correct"] for r in json.loads((tmp_path / "r.json").read_text())[key]["records"]] == [True, True, True]


def test_paraphrase_marks_the_current_prompt(tmp_path, monkeypatch):  # (review 6) two after-fix rows looked alike
    import evals.paraphrase as P
    monkeypatch.setattr(P, "RESULTS_MD", tmp_path / "P.md")
    rec = {"id": "p01", "variant": 0, "correct": True, "error": None, "answer": "1", "refused": False, "reason": None,
           "question": "q", "expected_text": "1"}
    now = P.prompt_stamp()
    P.write_markdown({f"gemini: m @ {now}": {"model": "m", "date": "d", "records": [rec]},
                      "gemini: m @ old000000000": {"model": "m", "date": "d", "records": [rec]}})
    text = (tmp_path / "P.md").read_text()
    assert f"gemini: m @ {now} (after fixes, current prompt)" in text and "gemini: m @ old000000000 (after fixes, not held out)" in text


# --- findings from review round 7 ---
def test_paraphrase_zero_accepts_only_zero_or_no_match():  # accepting any refusal still passed every test
    import evals.paraphrase as P
    from agent.agent import NO_MATCH, OUTSIDE
    answered = lambda x: {"refused": False, "rows": [[x]], "columns": ["v"], "answer_column": "v"}
    assert P.score_one("zero", None, {"refused": True, "reason": NO_MATCH}, NO_MATCH)
    assert not P.score_one("zero", None, {"refused": True, "reason": OUTSIDE}, NO_MATCH)
    assert P.score_one("zero", None, answered(0.0), NO_MATCH) and not P.score_one("zero", None, answered(5.0), NO_MATCH)


def test_provider_errors_are_stored_without_account_ids(monkeypatch):  # 28 Groq org ids were in paraphrase_results.json
    import httpx
    import openai
    import agent.agent as agent_mod
    import evals.paraphrase as P
    err = openai.RateLimitError("Rate limit reached for model `m` in organization `org_01abcDEF` on requests per day",
                                response=httpx.Response(429, request=httpx.Request("POST", "http://x")), body=None)
    def limited(q, c=None):
        raise err
    monkeypatch.setattr(run, "ask", limited)
    monkeypatch.setattr(agent_mod, "ask", limited)
    for rec in (run_one({"id": "r1", "question": "x", "type": "number"}, 1.0, "gemini"), P.ask_one("x", "number", 1.0, "gemini", "n")):
        assert rec["error"].startswith("provider: RateLimitError") and "org_01abcDEF" not in rec["error"]


def test_expected_json_matches_the_answer_key_script():  # review 16: r5's formula could change with every test passing
    from evals import expected
    assert json.loads(json.dumps(expected.compute()[0], default=float)) == json.loads(expected.OUT.read_text())


def test_paraphrase_wordings_that_name_market_value_or_cash_get_their_own_answer():  # p42 w2 says "including cash"
    from evals.paraphrase import expected, want_for
    want = expected()
    assert round(want_for(want, "p42", 0), 2) == 15.53 and round(want_for(want, "p42", 1), 2) == 9.70  # w1 securities, w2 cash
    assert round(want_for(want, "p42", 2), 2) == 15.53 and round(want_for(want, "p01", 2) / want_for(want, "p01", 0), 2) < 1
    assert want_for(want, "p02", 1) == want["p02"]
