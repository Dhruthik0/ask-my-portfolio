import json

import pytest

from agent import agent
from agent.agent import EXAMPLES, ask, check_sql
from conftest import q


def fake(monkeypatch, *replies):
    queue = list(replies)
    monkeypatch.setattr(agent, "complete", lambda config, messages: {"text": queue.pop(0), "tokens_in": 0, "tokens_out": 0, "cost_usd": None})


GOOD = '{"sql": "SELECT sum(total_usd) AS total_usd FROM account_value(DATE \'2026-09-30\')", "answer_column": "total_usd", "explanation": "Sum of securities and cash across all accounts."}'


def test_happy_path(monkeypatch):
    fake(monkeypatch, GOOD); r = ask("total value on 2026-09-30?")
    assert r["answer"] == "1,011,411.53 USD" and r["attempts"] == 1 and not r["refused"] and r["error"] is None
    assert r["columns"] == ["total_usd"] and "2026-11-30" in r["explanation"]


def test_fenced_and_wrapped_json(monkeypatch):   # Review Focus 4
    fake(monkeypatch, "Sure!\n```json\n" + GOOD + "\n```"); assert ask("q")["answer"] == "1,011,411.53 USD"


def test_garbage_then_good_retries(monkeypatch):   # Review Focus 4
    fake(monkeypatch, "no json here", GOOD); assert ask("q")["attempts"] == 2


def test_three_failures_is_error_not_refusal(monkeypatch):
    fake(monkeypatch, "x", "y", "z"); r = ask("q")
    assert r["error"] and not r["refused"] and r["answer"] is None


@pytest.mark.parametrize("sql", ["DROP TABLE lots", "SELECT 1; SELECT 2", "COPY lots TO 'x.csv'", "  delete from lots"])
def test_check_sql_rejects(sql):   # Review Focus 3
    with pytest.raises(ValueError): check_sql(sql)


def test_file_read_never_returns_rows(monkeypatch):   # Review Focus 3
    bad = '{"sql": "SELECT * FROM read_csv(\'data/accounts.csv\')", "answer_column": "owner", "explanation": "x"}'
    fake(monkeypatch, bad, bad, bad); assert ask("q")["rows"] == []


def test_no_rows_is_refusal(monkeypatch):   # Review Focus 5
    fake(monkeypatch, '{"sql": "SELECT account_id, amount_usd AS fees_usd FROM txn_clean WHERE type=\'FEE\' AND account_id=\'ACC-9\'", "answer_column": "fees_usd", "explanation": "x"}')
    r = ask("fees for ACC-9?"); assert r["refused"] and r["reason"] == "The data can't answer this."


def test_null_answer_is_refusal(monkeypatch):   # Review Focus 5
    fake(monkeypatch, '{"sql": "SELECT sum(amount_usd) AS fees_usd FROM txn_clean WHERE account_id=\'ACC-9\'", "answer_column": "fees_usd", "explanation": "x"}')
    assert ask("q")["refused"]


def test_cannot_answer(monkeypatch):
    fake(monkeypatch, '{"cannot_answer": "No data for 2025."}'); r = ask("yield in 2025?")
    assert r["refused"] and r["reason"] == "No data for 2025." and r["sql"] is None


def test_figures_in_explanation_are_dropped(monkeypatch):
    fake(monkeypatch, GOOD.replace("Sum of securities and cash across all accounts.", "The total is 1,011,411 USD."))
    assert ask("q")["explanation"].startswith("Computed by the SQL shown below.")


def test_dates_and_ids_in_explanation_are_kept(monkeypatch):
    fake(monkeypatch, GOOD.replace("Sum of securities and cash across all accounts.", "Value of ACC-1 and US3 on 2026-09-30, Q3 2026."))
    assert ask("q")["explanation"].startswith("Value of ACC-1")


def test_missing_answer_column_retries(monkeypatch):
    fake(monkeypatch, GOOD.replace('"answer_column": "total_usd"', '"answer_column": "nope"'), GOOD); assert ask("q")["attempts"] == 2


def test_multi_row_answer(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT account_id, total_usd FROM account_value(DATE \'2026-09-30\') ORDER BY 1", "answer_column": "total_usd", "explanation": "x"}')
    assert ask("q")["answer"].startswith("ACC-1: 311,860.66 USD; ACC-2: 227,162.92 USD")


def test_prompt_examples_run(con):
    for ex in EXAMPLES:
        if "sql" in ex: assert ex["answer_column"] in [d[0] for d in con.execute(check_sql(ex["sql"])).description]


def test_some_null_answers_are_not_a_refusal(monkeypatch):   # (review) the CHF fee row
    fake(monkeypatch, '{"sql": "SELECT txn_id, amount_usd AS fee_usd FROM txn_clean WHERE txn_id IN (\'T0127\', \'T0124\') ORDER BY txn_id DESC", "answer_column": "fee_usd", "explanation": "x"}')
    r = ask("q"); assert not r["refused"] and r["answer"].startswith("T0127: n/a; T0124: ")


# --- edge cases ---
def test_think_block_and_stray_braces(monkeypatch):
    fake(monkeypatch, '<think>maybe {"x": 1} or {broken</think>\n' + GOOD); assert ask("q")["attempts"] == 1


def test_leading_comments_are_stripped():
    assert check_sql("-- total\n/* x */ SELECT 1;") == "SELECT 1"


@pytest.mark.parametrize("sql", ["SELECT current_date", "SELECT * FROM account_value(today())", "SELECT now()"])
def test_clock_functions_are_rejected(sql):
    with pytest.raises(ValueError): check_sql(sql)


def test_cells_are_json_safe_and_column_match_ignores_case(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT DATE \'2026-09-30\' AS day, 1.5::DECIMAL(9,2) AS x_usd, \'nan\'::DOUBLE AS y", "answer_column": "X_USD", "explanation": "x"}')
    r = ask("q"); assert r["rows"] == [["2026-09-30", 1.5, None]] and r["answer"] == "1.50 USD"; json.dumps(r)


def test_nan_answer_is_refusal(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT 0.0/0 AS r_pct", "answer_column": "r_pct", "explanation": "x"}'); assert ask("q")["refused"]


def test_value_after_the_data_ends_is_refusal(monkeypatch):      # needs Step 0
    fake(monkeypatch, GOOD.replace("2026-09-30", "2026-12-31")); assert ask("q")["refused"]


def test_refusal_reason_with_a_figure_is_replaced(monkeypatch):
    fake(monkeypatch, '{"cannot_answer": "No 2025 data, but it was about 3.2 percent."}'); assert ask("q")["reason"] == "The data can't answer this."


def test_cannot_answer_wins_over_sql(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT 1 AS a", "answer_column": "a", "cannot_answer": "No data for 2025."}'); assert ask("q")["refused"]


def test_provider_failure_propagates(monkeypatch):
    def boom(config, messages): raise RuntimeError("429")
    monkeypatch.setattr(agent, "complete", boom)
    with pytest.raises(RuntimeError): ask("q")


def test_prompt_names_every_account_and_security(con):
    for (name,) in q(con, "SELECT account_id FROM accounts UNION ALL SELECT security_id FROM securities UNION ALL SELECT name FROM securities"):
        assert name in agent.SYSTEM_PROMPT


def test_prompt_says_weekend_dates_are_valid():  # eval run 1: a model refused 2026-09-27, a Sunday
    assert "weekend" in agent.SYSTEM_PROMPT.lower()


def test_prompt_separates_totals_from_breakdowns():  # eval run 1: a model listed per-security rows for a total
    assert "a single total" in agent.SYSTEM_PROMPT.lower()
