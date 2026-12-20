import json
import re
import subprocess
import sys

import pytest

from agent import agent
from agent.agent import EXAMPLES, ask, check_sql
from conftest import q


def fake(monkeypatch, *replies):
    queue = list(replies)
    monkeypatch.setattr(agent, "complete", lambda config, messages: {"text": queue.pop(0), "tokens_in": 0, "tokens_out": 0, "cost_usd": None})


GOOD = '{"sql": "SELECT sum(securities_usd) AS securities_usd, sum(total_usd) AS total_usd FROM account_value(DATE \'2026-09-30\')", "answer_column": "total_usd", "explanation": "Sum of securities and cash across all accounts."}'
ANSWER = "1,011,411.53 USD (securities only: 631,818.64 USD)"


def test_happy_path(monkeypatch):
    fake(monkeypatch, GOOD); r = ask("total value on 2026-09-30?")
    assert r["answer"] == ANSWER and r["attempts"] == 1 and not r["refused"] and r["error"] is None
    assert r["columns"] == ["securities_usd", "total_usd"] and "2026-11-30" in r["explanation"]


def test_fenced_and_wrapped_json(monkeypatch):   # Review Focus 4
    fake(monkeypatch, "Sure!\n```json\n" + GOOD + "\n```"); assert ask("q")["answer"] == ANSWER


def test_garbage_then_good_retries(monkeypatch):   # Review Focus 4
    fake(monkeypatch, "no json here", GOOD); assert ask("q")["attempts"] == 2


def test_three_failures_is_error_not_refusal(monkeypatch):
    fake(monkeypatch, "x", "y", "z"); r = ask("q")
    assert r["error"] and not r["refused"] and r["answer"] is None


@pytest.mark.parametrize("sql", ["DROP TABLE lots", "SELECT 1; SELECT 2", "SELECT * FROM accounts; SELECT * FROM accounts",
                                 "COPY lots TO 'x.csv'", "  delete from lots",
                                 "WITH x AS (SELECT 1) DELETE FROM lots", "EXPLAIN SELECT 1", "CALL pragma_version()", "", "-- only a comment"])
def test_check_sql_rejects(sql):   # Review Focus 3
    with pytest.raises(ValueError): check_sql(sql)


def test_file_read_never_returns_rows(monkeypatch):   # Review Focus 3
    bad = '{"sql": "SELECT * FROM accounts, read_csv(\'data/accounts.csv\')", "answer_column": "owner", "explanation": "x"}'
    fake(monkeypatch, bad, bad, bad); assert ask("q")["rows"] == []


def test_no_rows_is_refusal(monkeypatch):   # Review Focus 5
    fake(monkeypatch, '{"sql": "SELECT account_id, amount_usd AS fees_usd FROM txn_clean WHERE type=\'FEE\' AND account_id=\'ACC-9\'", "answer_column": "fees_usd", "explanation": "x"}')
    r = ask("fees for ACC-9?"); assert r["refused"] and r["reason"] == NO_MATCH_TEXT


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
    fake(monkeypatch, '{"sql": "SELECT account_id, securities_usd, total_usd FROM account_value(DATE \'2026-09-30\') ORDER BY 1", "answer_column": "securities_usd", "explanation": "x"}')
    assert ask("q")["answer"].startswith("ACC-1: 173,109.65 USD (with cash: 311,860.66 USD); ACC-2: 150,475.94 USD (with cash: 227,162.92 USD)")


def test_a_value_without_its_other_reading_is_sent_back(monkeypatch):  # both readings show, the model's column first
    alone = GOOD.replace("sum(securities_usd) AS securities_usd, ", "")
    fake(monkeypatch, alone, GOOD); r = ask("q")
    assert r["attempts"] == 2 and r["answer"] == ANSWER
    share = ('{"sql": "SELECT sum(value_usd) FILTER (WHERE asset_class = \'equity\') / sum(value_usd) FILTER (WHERE asset_class <> \'cash\') * 100 '
             'AS equity_share_of_securities_pct, sum(value_usd) FILTER (WHERE asset_class = \'equity\') / sum(value_usd) * 100 AS equity_share_pct '
             'FROM breakdown(DATE \'2026-06-30\')", "answer_column": "equity_share_of_securities_pct", "explanation": "x"}')
    fake(monkeypatch, share); assert ask("q")["answer"] == "79.37% (with cash: 75.59%)"
    led_with_cash = share.replace('"answer_column": "equity_share_of_securities_pct"', '"answer_column": "equity_share_pct"')
    fake(monkeypatch, led_with_cash); r = ask("q")   # the model's column leads: the prompt rules pick it
    assert r["answer"] == "75.59% (securities only: 79.37%)" and r["answer_column"] == "equity_share_pct"
    us3 = ('{"sql": "WITH h AS (SELECT sum(value_usd) FILTER (WHERE security_id = \'US3\') AS v, sum(value_usd) AS sec '
           'FROM holdings(DATE \'2026-09-30\')) SELECT v / sec * 100 AS security_share_of_securities_pct, '
           'v / (SELECT sum(value_usd) FROM breakdown(DATE \'2026-09-30\')) * 100 AS security_share_pct FROM h", '
           '"answer_column": "security_share_pct", "explanation": "x"}')
    fake(monkeypatch, us3); assert ask("q")["answer"] == "16.87% (securities only: 27.00%)"


def test_prompt_examples_run(con):
    for ex in EXAMPLES:
        if "sql" in ex: assert ex["answer_column"] in [d[0] for d in con.execute(check_sql(ex["sql"])).description]


def test_some_null_answers_are_not_a_refusal(monkeypatch):   # (review) the CHF fee row
    fake(monkeypatch, '{"sql": "SELECT txn_id, amount_usd AS fee_usd FROM txn_clean WHERE txn_id IN (\'T0127\', \'T0124\') ORDER BY txn_id DESC", "answer_column": "fee_usd", "explanation": "x"}')
    r = ask("q"); assert not r["refused"] and r["answer"].startswith("T0127: n/a; T0124: ")


# --- edge cases ---
def test_think_block_and_stray_braces(monkeypatch):  # (review 7) the draft now has "sql", so it must be stripped, not skipped
    draft = '{"sql": "SELECT 1", "answer_column": "x", "explanation": "x"}'
    fake(monkeypatch, f'<think>maybe {draft} or {{broken</think>\n' + GOOD); assert ask("q")["attempts"] == 1


def test_comments_and_a_trailing_semicolon_are_accepted():
    assert agent.run_sql(check_sql("-- total\n/* x */ SELECT count(*) AS a FROM accounts; -- done"))[1] == [[4]]


@pytest.mark.parametrize("sql", ["SELECT current_date AS d FROM accounts", "SELECT * FROM account_value(today())",
                                 "SELECT now() AS t FROM accounts", "SELECT current_localtimestamp() AS t FROM accounts",
                                 "SELECT current_localtime() AS t FROM accounts"])
def test_clock_functions_are_rejected(sql):  # each reads the data, so only the clock check can reject it
    with pytest.raises(ValueError, match="current date"): check_sql(sql)


def test_cells_are_json_safe_and_column_match_ignores_case(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT DATE \'2026-09-30\' AS day, 1.5::DECIMAL(9,2) AS x_usd, \'nan\'::DOUBLE AS y FROM coverage", "answer_column": "X_USD", "explanation": "x"}')
    r = ask("q"); assert r["rows"] == [["2026-09-30", 1.5, None]] and r["answer"] == "2026-09-30: 1.50 USD"; json.dumps(r)


def test_nan_answer_is_refusal(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT 0.0/0 AS r_pct FROM coverage", "answer_column": "r_pct", "explanation": "x"}'); assert ask("q")["refused"]


def test_value_after_the_data_ends_is_refusal(monkeypatch):      # needs Step 0
    fake(monkeypatch, GOOD.replace("2026-09-30", "2026-12-31")); r = ask("q")
    assert r["refused"] and r["reason"] == "The data covers only 2026-01-02 to 2026-11-30."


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


# --- findings from the code review ---
@pytest.mark.parametrize("empty", ["null", '""', "false"])
def test_empty_cannot_answer_next_to_sql_runs_the_sql(monkeypatch, empty):  # JSON-mode models send every key
    fake(monkeypatch, GOOD[:-1] + f', "cannot_answer": {empty}}}')
    r = ask("q"); assert r["answer"] == ANSWER and not r["refused"]


def test_reply_without_sql_or_reason_retries(monkeypatch):
    fake(monkeypatch, '{"cannot_answer": null}', GOOD); r = ask("q")
    assert r["attempts"] == 2 and r["answer"] == ANSWER


def test_non_text_explanation_is_replaced(monkeypatch):  # "explanation": 5 crashed with a 502
    fake(monkeypatch, GOOD.replace('"Sum of securities and cash across all accounts."', "5"))
    r = ask("q"); assert r["answer"] == ANSWER and r["explanation"].startswith("Computed by the SQL")


def test_one_row_answer_names_what_it_is(monkeypatch):  # "Which account..." showed only "1.76%"
    fake(monkeypatch, '{"sql": "SELECT scope AS account_id, return_pct, period_end FROM modified_dietz(DATE \'2026-07-01\', '
                      'DATE \'2026-09-30\') WHERE scope LIKE \'ACC-%\' ORDER BY return_pct DESC LIMIT 1", "answer_column": "return_pct", "explanation": "x"}')
    assert ask("Which account had the highest return in Q3 2026?")["answer"] == "ACC-3: 1.76% in USD"


def test_whole_portfolio_scope_is_not_a_label(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT scope, return_pct, period_end FROM modified_dietz(DATE \'2026-07-01\', DATE \'2026-09-30\') '
                      'WHERE scope = \'ALL\'", "answer_column": "return_pct", "explanation": "x"}')
    assert ask("q")["answer"] == "-4.05% in USD"


def test_labels_use_ids_not_names_or_dates(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT security_id, name, asset_class, yield_pct, period_end FROM dividend_yield(DATE \'2026-01-01\', '
                      'DATE \'2026-11-30\') WHERE asset_class = \'bond\' ORDER BY yield_pct DESC", "answer_column": "yield_pct", "explanation": "x"}')
    assert ask("q")["answer"] == "EUBF: 3.21%; USBF: 2.77%; (measured to 2026-11-30, the last day of data)"


def test_nothing_in_a_period_inside_the_data_says_so(monkeypatch):  # "fees in Q1" was "can't answer"
    fake(monkeypatch, '{"sql": "SELECT sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = \'FEE\' '
                      'AND date BETWEEN DATE \'2026-01-01\' AND DATE \'2026-03-31\'", "answer_column": "fees_usd", "explanation": "x"}')
    r = ask("fees in Q1 2026?"); assert r["refused"] and r["reason"] == NO_MATCH_TEXT


def test_unconverted_value_is_not_reported_as_no_records(monkeypatch):  # the CHF fee exists but has no USD value
    fake(monkeypatch, '{"sql": "SELECT txn_id, amount, amount_usd AS fee_usd FROM txn_clean WHERE txn_id = \'T0127\' '
                      'AND date >= DATE \'2026-01-01\'", "answer_column": "fee_usd", "explanation": "x"}')
    assert ask("q")["reason"] == "Fee T0127, CHF 31.47, has no USD rate."  # (review 8) names why, not just that


def test_default_config_without_a_key_falls_back(monkeypatch):  # /configs and /ask disagreed
    monkeypatch.setenv("DEFAULT_CONFIG", "gemini")
    monkeypatch.setattr(agent, "available", lambda: ["groq"])
    fake(monkeypatch, GOOD); assert ask("q")["config"] == "groq"


def test_no_new_model_call_after_the_time_limit(monkeypatch):  # 429 retries could spin for minutes
    monkeypatch.setattr(agent, "DEADLINE_SECONDS", 0)
    fake(monkeypatch, "not json", GOOD); r = ask("q")
    assert r["attempts"] == 1 and "time limit" in r["error"]


def test_explanation_years_must_be_in_the_question_or_the_data(monkeypatch):  # "sold 1953 units" passed as a year
    fake(monkeypatch, GOOD.replace("Sum of securities and cash across all accounts.", "Sold 1953 units."))
    assert ask("q")["explanation"].startswith("Computed by the SQL")
    fake(monkeypatch, GOOD.replace("Sum of securities and cash across all accounts.", "Compared 2025 with 2026."))
    assert ask("2025 vs now?")["explanation"].startswith("Compared 2025 with 2026.")


@pytest.mark.parametrize("sql", ["SELECT 'a;b' AS s FROM accounts", "SELECT 1 AS a FROM accounts; -- done", "FROM accounts SELECT account_id",
                                 "(SELECT 1 AS a FROM accounts)", "SELECT 'as of now (latest)' AS note FROM coverage",
                                 "SELECT data_last() AS last_day"])
def test_check_sql_accepts_valid_selects(sql):  # each cost a retry before
    assert check_sql(sql)


def test_prompt_rules_from_the_review():
    p = agent.SYSTEM_PROMPT
    assert "percent points" in p and "currency column" in p and "gain_at_sale_fx_usd" in p


# --- findings from review round 2 ---
def test_sql_must_read_the_data(monkeypatch):  # SELECT 13500.00 AS gain_usd passed as a computed answer
    for sql in ("SELECT 13500.00 AS gain_usd", "SELECT 13500 AS cash", "SELECT 'from holdings' AS s"):
        with pytest.raises(ValueError, match="data"): check_sql(sql)
    fake(monkeypatch, '{"sql": "SELECT 13500.00 AS gain_usd", "answer_column": "gain_usd", "explanation": "x"}', GOOD)
    assert ask("q")["attempts"] == 2


def test_unknown_account_inside_the_data_has_no_records(monkeypatch):
    fake(monkeypatch, GOOD.replace("FROM account_value(DATE \'2026-09-30\')", "FROM account_value(DATE \'2026-09-30\') WHERE account_id = \'ACC-9\'"))
    assert ask("q")["reason"] == NO_MATCH_TEXT


def test_before_the_first_data_day_is_outside(monkeypatch):  # 2026-01-01 is a holiday before 2026-01-02
    fake(monkeypatch, GOOD.replace("2026-09-30", "2026-01-01")); assert ask("q")["reason"] == "The data covers only 2026-01-02 to 2026-11-30."


def test_period_before_the_data_is_outside(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = \'FEE\' AND date BETWEEN DATE \'2025-01-01\' '
                      'AND DATE \'2025-12-31\'", "answer_column": "fees_usd", "explanation": "x"}')
    assert ask("q")["reason"] == "The data covers only 2026-01-02 to 2026-11-30."


def test_id_answer_is_named_by_its_formatted_figure(monkeypatch):  # was "-8.17480054920513: ACC-4"
    fake(monkeypatch, '{"sql": "SELECT scope AS account_id, return_pct FROM modified_dietz(DATE \'2026-07-01\', DATE \'2026-09-30\') '
                      'WHERE scope LIKE \'ACC-%\' AND return_pct < 0 ORDER BY return_pct", "answer_column": "account_id", "explanation": "x"}')
    assert ask("q")["answer"] == "ACC-4: -8.17% in USD; ACC-2: -6.51% in USD; ACC-1: -3.20% in USD"


def test_all_scope_is_named_in_a_list(monkeypatch):  # the whole-portfolio row was a bare "-4.05%"
    fake(monkeypatch, '{"sql": "SELECT scope, return_pct FROM modified_dietz(DATE \'2026-07-01\', DATE \'2026-09-30\') ORDER BY scope", '
                      '"answer_column": "return_pct", "explanation": "x"}')
    assert "; ALL: -4.05%" in ask("q")["answer"]


def test_one_row_answer_keeps_a_date_that_is_the_answer(monkeypatch):  # "On which day..." lost the day
    fake(monkeypatch, '{"sql": "SELECT account_id, date, amount_usd FROM txn_clean WHERE type = \'DEPOSIT\' ORDER BY amount_usd DESC LIMIT 1", '
                      '"answer_column": "amount_usd", "explanation": "x"}')
    assert ask("When was the largest deposit made?")["answer"] == "ACC-2 2026-01-07: 227,300.00 USD"


def test_long_text_cells_are_cut(monkeypatch):  # SELECT repeat('x', 400000000) went whole into the JSON reply
    fake(monkeypatch, '{"sql": "SELECT repeat(\'x\', 5000) AS s, count(*) AS n FROM accounts", "answer_column": "n", "explanation": "x"}')
    assert len(ask("q")["rows"][0][0]) <= 1001


def test_an_empty_reply_is_not_sent_back_empty(monkeypatch):  # Gemini rejects an empty text part with a 400
    seen, queue = [], ["", GOOD]
    def complete(config, messages):
        seen.append([m["content"] for m in messages])
        return {"text": queue.pop(0), "tokens_in": 0, "tokens_out": 0, "cost_usd": None}
    monkeypatch.setattr(agent, "complete", complete)
    assert ask("q")["attempts"] == 2 and all(content for content in seen[1])


def test_slow_query_is_stopped(monkeypatch):
    monkeypatch.setattr(agent, "TIMEOUT_SECONDS", 1)
    with pytest.raises(ValueError, match="timed out"):
        agent.run_sql("SELECT count(*) FROM range(3000000) a, range(3000000) b WHERE a.range + b.range = 7")


def test_rows_are_capped_at_200():
    columns, rows, truncated = agent.run_sql("SELECT range AS n FROM range(500)")
    assert len(rows) == 200 and truncated


def test_prompt_rules_from_the_held_out_check():  # each wording below was missed by a model on a new question
    p = agent.SYSTEM_PROMPT
    assert "'DIVIDEND'" in p and "'INTEREST'" in p            # a model guessed type = 'DIV' and got nothing
    assert "EURUSD or GBPUSD quote, reported as it is" in p    # "EURUSD" answered as 1 / rate_to_usd
    assert "do not move it to 2026-01-02" in p                  # "from January 1" run from the first data day
    assert "scope = the owner's name" in p                      # an owner's combined return added up by hand
    assert "never add, average or recompute return_pct" in p


# --- findings from review round 3 ---
NO_MATCH_TEXT = "No matching records in the data, which covers 2026-01-02 to 2026-11-30."


def test_no_match_names_the_coverage():  # "month(date) = 12" got a plain "no records", read as "no fees in December"
    assert agent.NO_MATCH == NO_MATCH_TEXT


@pytest.mark.parametrize("sql", ["SELECT range(5000000) AS r, count(*) AS n FROM coverage", "SELECT {'a': 1} AS s FROM coverage",
                                 "SELECT map([1], [2]) AS m FROM coverage", "SELECT 'x'::BLOB AS b FROM coverage",
                                 "SELECT [1, 2]::INTEGER[2] AS a FROM coverage", "SELECT '101'::BIT AS b FROM coverage"])
def test_lists_and_structs_are_refused_before_fetching(sql):  # a 5M-element list went out as a 44 MB cell
    with pytest.raises(ValueError, match="plain values"):
        agent.run_sql(sql)


def test_a_count_or_typed_id_beside_an_empty_sum_is_no_match(monkeypatch):  # was "The data can't answer this."
    fake(monkeypatch, '{"sql": "SELECT \'ACC-1\' AS account_id, count(*) AS n, sum(amount_usd) AS withdrawals_usd FROM txn_clean '
                      'WHERE type = \'WITHDRAWAL\' AND account_id = \'ACC-1\'", "answer_column": "withdrawals_usd", "explanation": "x"}')
    assert ask("q")["reason"] == NO_MATCH_TEXT


def test_a_period_cut_at_the_data_end_says_so(monkeypatch):  # "return in Q4 2026" covers only Oct 1 to Nov 30
    fake(monkeypatch, '{"sql": "SELECT return_pct, period_end FROM modified_dietz(DATE \'2026-10-01\', DATE \'2026-12-31\') '
                      'WHERE scope = \'ACC-3\'", "answer_column": "return_pct", "explanation": "x"}')
    assert ask("q")["answer"] == "-6.34% in USD (measured to 2026-11-30, the last day of data)"


def test_fx_rates_show_four_decimals(monkeypatch):  # EURUSD 1.0632 showed as "1.06 USD"
    fake(monkeypatch, '{"sql": "SELECT rate_to_usd FROM fx_rates WHERE currency = \'EUR\' AND date = DATE \'2026-06-30\'", '
                      '"answer_column": "rate_to_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "1.0632"


@pytest.mark.parametrize("sql", ["SELECT 13500 AS gain_usd -- from accounts", "SELECT 13500 AS gain_usd /* join holdings */"])
def test_a_comment_does_not_count_as_reading_the_data(sql):
    with pytest.raises(ValueError, match="data"): check_sql(sql)


@pytest.mark.parametrize("sql", ["SELECT count(*) AS n FROM main.accounts", 'SELECT count(*) AS n FROM "accounts"',
                                 "SELECT count(*) AS n FROM /* all */ accounts", "SELECT count(*) AS n FROM accounts -- as of now (latest day)"])
def test_quoted_names_and_comments_are_accepted(sql):  # each cost a retry
    assert check_sql(sql)


def test_one_statement_check_rejects_two_reads():  # (review 4) both statements read the data
    with pytest.raises(ValueError, match="exactly one"): check_sql("SELECT * FROM accounts; SELECT * FROM accounts")


# --- findings from review round 4 ---
def test_prompt_rules_from_review_4():
    p = agent.SYSTEM_PROMPT
    assert "fx_on(d)" in p and "price_on(d)" in p                    # a rate on Sunday 2026-05-31 found no row
    assert "never add amounts in different currencies" in p          # ACC-3's fees in euros included the CHF fee
    assert "divide by rate_to_usd" in p and "never invert" not in p  # ACC-1 in euros is USD / rate
    assert "v_end_usd - v_start_usd - net_flow_usd" in p              # the dollar gain was forbidden


def test_rate_on_a_weekend_uses_the_last_business_day(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT rate FROM fx_on(DATE \'2026-05-31\') WHERE currency = \'EUR\'", "answer_column": "rate", "explanation": "x"}')
    assert ask("q")["answer"] == "1.0660"


def test_two_level_breakdown_keeps_both_names(monkeypatch):  # "Mei Lin: 4.44%; ...; Mei Lin: 8.57%" lost the quarter
    fake(monkeypatch, '{"sql": "SELECT scope, return_pct, period_end FROM (SELECT * FROM modified_dietz(DATE \'2026-01-01\', DATE \'2026-03-31\') '
                      'UNION ALL SELECT * FROM modified_dietz(DATE \'2026-04-01\', DATE \'2026-06-30\')) WHERE scope IN (\'Mei Lin\', \'Tomas Novak\') '
                      'ORDER BY period_end, scope", "answer_column": "return_pct", "explanation": "x"}')
    assert ask("q")["answer"] == ("Mei Lin 2026-03-31: 4.44% in USD; Tomas Novak 2026-03-31: 5.81% in USD; "
                                  "Mei Lin 2026-06-30: 8.57% in USD; Tomas Novak 2026-06-30: -3.24% in USD")


def test_owner_by_asset_class_keeps_the_owner(monkeypatch):  # "bond: 124,731.20 USD; ... bond: 50,641.06 USD"
    fake(monkeypatch, '{"sql": "SELECT owner, asset_class, sum(value_usd) AS value_usd FROM breakdown(DATE \'2026-06-30\') '
                      'GROUP BY owner, asset_class ORDER BY owner, asset_class", "answer_column": "value_usd", "explanation": "x"}')
    assert ask("q")["answer"].startswith("Mei Lin bond: ")


def test_a_rate_named_eur_usd_shows_four_decimals(monkeypatch):  # a real model aliased rate_to_usd as eur_usd
    fake(monkeypatch, '{"sql": "SELECT rate_to_usd AS eur_usd FROM fx_rates WHERE currency = \'EUR\' AND date = DATE \'2026-06-30\'", '
                      '"answer_column": "eur_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "1.0632"


def test_nested_columns_are_refused_before_any_fetch(monkeypatch):  # a check after fetchmany would convert 5M items first
    class Spy:
        def __init__(self, cursor): self.cursor, self.fetched = cursor, False
        def __getattr__(self, name): return getattr(self.cursor, name)
        def fetchmany(self, n): self.fetched = True; return self.cursor.fetchmany(n)
    spy = Spy(agent.CON.cursor())
    monkeypatch.setattr(agent, "CON", type("Con", (), {"cursor": lambda self: spy})())
    with pytest.raises(ValueError, match="plain values"): agent.run_sql("SELECT range(3) AS r FROM coverage")
    assert not spy.fetched


def test_variant_columns_are_refused_and_odd_values_are_cut():  # range(5000000)::VARIANT went out as a 44 MB cell
    with pytest.raises(ValueError, match="plain values"): agent.run_sql("SELECT range(3)::VARIANT AS v FROM coverage")
    big = type("Big", (), {"__str__": lambda self: "x" * 5000})()
    assert len(agent.json_safe(big)) <= agent.MAX_TEXT + 1


def test_an_apostrophe_in_a_quoted_name_is_not_a_string():  # cost a retry with the wrong message
    assert check_sql('SELECT sum(total_usd) AS "Tomas Novak\'s total_usd" FROM account_value(DATE \'2026-09-30\') '
                     "WHERE owner = 'Tomas Novak'")


def test_prompt_says_which_way_to_convert():  # gemini multiplied fx_on's rate: ACC-1 in euros 341,019.63, not 285,194.93
    p = agent.SYSTEM_PROMPT
    fx_on_line = next(line for line in p.splitlines() if line.startswith("- fx_on(d)"))
    assert "divide" in fx_on_line
    assert "USD into EUR or GBP: divide by the rate; EUR or GBP into USD: multiply" in p


def test_conversion_example_divides_and_runs():  # a worked example of USD into another currency
    ex = next(e for e in agent.EXAMPLES if "in pounds" in e["question"])
    assert "/ f.rate" in ex["sql"]
    columns, rows, _ = agent.run_sql(check_sql(ex["sql"]))
    total_usd, rate = agent.CON.execute("SELECT v.total_usd, f.rate FROM account_value(DATE '2026-03-31') v, "
                                        "fx_on(DATE '2026-03-31') f WHERE v.account_id = 'ACC-2' AND f.currency = 'GBP'").fetchone()
    assert rows[0][columns.index(ex["answer_column"])] == pytest.approx(total_usd / rate)


def test_euro_and_pound_columns_show_their_unit(monkeypatch):  # "839,735.37" had no currency
    fake(monkeypatch, '{"sql": "SELECT sum(total_usd) / (SELECT rate FROM fx_on(DATE \'2026-06-30\') WHERE currency = \'EUR\') AS total_eur '
                      'FROM account_value(DATE \'2026-06-30\')", "answer_column": "total_eur", "explanation": "x"}')
    assert ask("q")["answer"] == "839,735.37 EUR"


# --- findings from review round 5 ---
def test_local_sums_are_named_local_so_no_unit_is_guessed():  # (review 5) "CHF: 31.47 EUR" came from a fees_eur alias
    assert "Name local-currency amount columns ending in _local" in agent.SYSTEM_PROMPT


@pytest.mark.parametrize("alias", ["eur_to_usd", "usd_per_eur", "fx_eur", "rate"])
def test_rate_aliases_show_four_decimals(alias):
    assert agent.format_value(1.0632, alias) == "1.0632"


@pytest.mark.parametrize("column, shown", [("income_generated_usd", "2,203.04 USD"), ("fx_gain_usd", "2,203.04 USD")])
def test_a_name_merely_containing_rate_or_fx_is_an_amount(column, shown):  # "generated" contains "rate"
    assert agent.format_value(2203.04, column) == shown


def test_a_list_with_one_period_cut_short_says_so(monkeypatch):  # "Q3: -4.05%; Q4: -0.17%" hid that Q4 stops at Nov 30
    fake(monkeypatch, '{"sql": "SELECT \'Q3\' AS quarter, return_pct, period_end FROM modified_dietz(DATE \'2026-07-01\', DATE \'2026-09-30\') '
                      'WHERE scope = \'ALL\' UNION ALL SELECT \'Q4\', return_pct, period_end FROM modified_dietz(DATE \'2026-10-01\', '
                      'DATE \'2026-12-31\') WHERE scope = \'ALL\' ORDER BY 1", "answer_column": "return_pct", "explanation": "x"}')
    assert ask("q")["answer"] == "Q3: -4.05% in USD; Q4: -0.17% in USD; (Q4 measured to 2026-11-30, the last day of data)"


@pytest.mark.parametrize("sql", ['SELECT "now"() AS t FROM accounts', 'SELECT * FROM account_value("today"())'])
def test_quoted_clock_functions_are_rejected(sql):
    with pytest.raises(ValueError, match="current date"): check_sql(sql)


def test_a_value_too_large_to_fetch_is_a_retry_not_a_crash():  # was OverflowError -> 500
    with pytest.raises(ValueError, match="too large"): agent.run_sql("SELECT INTERVAL 100000000 YEAR AS i FROM accounts")


def test_prompt_rules_from_review_5():
    p = agent.SYSTEM_PROMPT
    assert p.count("except local-currency amounts, which group by currency") == 2   # no rule pushes EUR + CHF into one sum
    assert "currency is asked, convert the column this rule picks" in " ".join(p.split())
    assert '"Last month" means November 2026' in p


# --- findings from review round 6 ---
def test_a_one_currency_list_keeps_its_currency(monkeypatch):  # "2: 80.57; 3: 84.40; 4: 98.10" named no currency
    fake(monkeypatch, '{"sql": "SELECT quarter(date) AS quarter, currency, sum(amount) AS fees_local FROM txn_clean WHERE type = \'FEE\' '
                      'AND account_id = \'ACC-4\' GROUP BY quarter, currency ORDER BY quarter", "answer_column": "fees_local", "explanation": "x"}')
    assert ask("q")["answer"] == "2 GBP: 80.57; 3 GBP: 84.40; 4 GBP: 98.10"


def test_converted_values_keep_their_unit_beside_the_account_currency(monkeypatch):  # "ACC-4 GBP: 195,144.14" was in EUR
    fake(monkeypatch, '{"sql": "SELECT v.account_id, a.currency, v.total_usd / f.rate AS total_eur FROM account_value(DATE \'2026-06-30\') v '
                      'JOIN accounts a ON a.account_id = v.account_id, fx_on(DATE \'2026-06-30\') f WHERE f.currency = \'EUR\' '
                      'ORDER BY v.account_id", "answer_column": "total_eur", "explanation": "x"}')
    parts = ask("q")["answer"].split("; ")
    assert len(parts) == 4 and all(p.endswith(" EUR") for p in parts)


def test_a_stray_digit_drops_only_its_clause():  # the T0127 note vanished with "all 4 accounts"
    text = "Sum of fees across all 4 accounts; the CHF fee T0127 has no USD rate and is left out."
    assert agent.clean_text(text, "fallback") == "the CHF fee T0127 has no USD rate and is left out."
    assert agent.clean_text("It was 5 percent.", "fallback") == "fallback"


def test_a_pair_named_amount_is_not_a_rate():  # sum(value_usd) AS gbp_usd showed 142,583.9100
    assert agent.format_value(142583.91, "gbp_usd") == "142,583.91 USD"
    assert agent.format_value(1.2161, "gbp_usd") == "1.2161"


def test_a_euro_named_local_sum_is_not_shown_as_euros(monkeypatch):  # (review 5 again) "CHF: 31.47 EUR" without any FX rate read
    fake(monkeypatch, '{"sql": "SELECT currency, sum(amount) AS fees_eur FROM txn_clean WHERE type = \'FEE\' AND account_id = \'ACC-3\' '
                      'GROUP BY currency ORDER BY currency", "answer_column": "fees_eur", "explanation": "x"}')
    assert ask("q")["answer"] == "CHF: 31.47; EUR: 310.50"


def test_a_pound_account_sum_named_in_euros_shows_its_own_currency(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT quarter(date) AS quarter, currency, sum(amount) AS fees_eur FROM txn_clean WHERE type = \'FEE\' '
                      'AND account_id = \'ACC-4\' GROUP BY quarter, currency ORDER BY quarter", "answer_column": "fees_eur", "explanation": "x"}')
    assert ask("q")["answer"] == "2 GBP: 80.57; 3 GBP: 84.40; 4 GBP: 98.10"


def test_the_note_never_has_an_empty_label():  # the cut row was past the 10 shown: "( measured to ...)"
    rows = [[f"M{k:02d}", 1.0, "2026-10-31"] for k in range(1, 12)] + [["M12", 2.0, "2026-11-30"]]
    answer = agent.format_answer(["month", "return_pct", "period_end"], rows, "return_pct", False)
    assert answer.endswith("; (rows ending 2026-11-30 are measured to the last day of data)")


def test_local_amounts_come_with_their_currency():  # "2: 80.57; 3: 84.40" named no currency: the SQL had none
    assert "Name local-currency amount columns ending in _local and select currency beside them" in agent.SYSTEM_PROMPT


def test_prompt_rules_from_review_6():
    p = agent.SYSTEM_PROMPT
    assert '"by", "each", "every", "per" or "which"' in p                       # "the value of every account" is a list
    assert "when the security's own currency is asked, answer with gain" in p   # "realized gain on GB1 in pounds"
    assert "or unrealized_gain in the security's own currency" in p


def test_a_dropped_temperature_is_logged(monkeypatch, capsys):  # it was dropped silently, so a run's settings were unknown
    import httpx
    from types import SimpleNamespace
    import agent.llm as llm
    calls = []

    def create(**kw):
        calls.append(kw)
        if "temperature" in kw:
            raise llm.BadRequestError("temperature is not supported", body=None,
                                      response=httpx.Response(400, request=httpx.Request("POST", "http://x")))
        return SimpleNamespace(usage=None, choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(llm, "client", lambda config: fake_client)
    monkeypatch.setenv(llm.CONFIGS["gemini"]["model_env"], "m")
    assert llm.complete("gemini", [{"role": "user", "content": "q"}])["text"] == "{}"
    assert len(calls) == 2 and "rejected temperature" in capsys.readouterr().err


# --- findings from review round 7 ---
def test_prompt_rules_from_review_7():
    p = agent.SYSTEM_PROMPT
    assert "A share of the portfolio for any asset class (equity, bond or cash)" in p   # p42: bonds had no rule (7.05%, 15.53%)
    assert "breakdown(d) already has the cash rows: never add cash(d) to it" in p
    assert "Returns are measured in USD only" in p        # "ACC-3's return in euros" would get the USD figure
    assert "USD amounts come from the _usd columns (amount_usd), never from amount" in p   # sum(amount) AS deposits_usd


@pytest.mark.parametrize("sql", ["SELECT * FROM accounts, (SELECT * FROM query('SELECT today() AS d'))",
                                 "SELECT * FROM accounts, query_table('accounts')",
                                 'SELECT * FROM accounts, "duckdb_settings"()'])
def test_sql_that_runs_other_sql_or_reads_settings_is_refused(sql):  # query() hid today(); settings showed home paths
    with pytest.raises(ValueError, match="query"): check_sql(sql)


def test_a_sum_running_past_the_data_says_where_it_stops(monkeypatch):  # "Interest in Q4 2026?" had no note
    fake(monkeypatch, '{"sql": "SELECT sum(amount_usd) AS interest_usd FROM txn_clean WHERE type = \'INTEREST\' '
                      'AND date BETWEEN DATE \'2026-10-01\' AND DATE \'2026-12-31\'", "answer_column": "interest_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "2,632.12 USD (measured to 2026-11-30, the last day of data)"


def test_one_row_with_a_unit_drops_the_currency_label(monkeypatch):  # p36 showed "EUR: 4,834.91 USD"
    fake(monkeypatch, '{"sql": "SELECT currency, sum(gain_usd) AS gain_usd FROM realized_gains WHERE security_id = \'EU2\' '
                      'GROUP BY currency", "answer_column": "gain_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "3,076.56 USD"


def test_explanations_may_name_half_years_and_indexes():  # "H1 2026" and "FTSE 100" were read as figures
    assert agent.clean_text("Return for H1 2026 from modified_dietz.", "f") == "Return for H1 2026 from modified_dietz."
    assert agent.clean_text("The data has no S&P 500 or FTSE 100 prices.", "f") == "The data has no S&P 500 or FTSE 100 prices."


def test_cost_comes_from_the_list_prices_and_a_model_may_have_none(monkeypatch):  # (review 7) no test of the formula;
    from types import SimpleNamespace                                               # a config without prices raised KeyError
    import agent.llm as llm
    reply = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=1_000_000, completion_tokens=2_000_000),
                            choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))])
    monkeypatch.setattr(llm, "client", lambda config: SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: reply))))
    monkeypatch.setenv(llm.CONFIGS["gemini"]["model_env"], "m")
    c = llm.CONFIGS["gemini"]
    assert llm.complete("gemini", [])["cost_usd"] == pytest.approx(c["price_in"] + 2 * c["price_out"])
    monkeypatch.setitem(llm.CONFIGS, "x", {"base_url": "http://x", "key_env": "X_KEY", "model_env": "X_MODEL"})
    monkeypatch.setenv("X_MODEL", "m")
    assert llm.complete("x", [])["cost_usd"] is None


def test_the_returns_rule_gives_the_reason_to_show():  # Gemini showed the user "use cannot_answer and say so"
    assert '{"cannot_answer": "Returns are measured in USD only."}' in agent.SYSTEM_PROMPT


def test_a_sum_to_the_data_end_says_so(monkeypatch):  # the model ended Q4 at 2026-11-30 itself, and no note showed
    fake(monkeypatch, '{"sql": "SELECT sum(amount_usd) AS interest_usd FROM txn_clean WHERE type = \'INTEREST\' '
                      'AND date BETWEEN DATE \'2026-10-01\' AND DATE \'2026-11-30\'", "answer_column": "interest_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "2,632.12 USD (measured to 2026-11-30, the last day of data)"


T0127_NOTE = "(leaves out fee T0127, CHF 31.47, which has no USD rate)"


def test_a_usd_fee_total_names_the_fee_it_leaves_out(monkeypatch):  # Groq's total said nothing about T0127
    fake(monkeypatch, '{"sql": "SELECT sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = \'FEE\'", '
                      '"answer_column": "fees_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "1,386.74 USD " + T0127_NOTE


def test_a_fee_list_and_a_with_query_name_it_too(monkeypatch):
    fake(monkeypatch, '{"sql": "SELECT account_id, sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = \'FEE\' '
                      'GROUP BY account_id ORDER BY account_id", "answer_column": "fees_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "ACC-1: 363.23 USD; ACC-2: 371.25 USD; ACC-3: 334.71 USD; ACC-4: 317.54 USD; " + T0127_NOTE
    fake(monkeypatch, '{"sql": "-- fees\\nWITH f AS (SELECT * FROM txn_clean WHERE type = \'FEE\') SELECT sum(amount_usd) AS fees_usd FROM f", '
                      '"answer_column": "fees_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "1,386.74 USD " + T0127_NOTE


@pytest.mark.parametrize("sql, column", [
    ("SELECT sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = 'FEE' AND account_id = 'ACC-1'", "fees_usd"),
    ("SELECT count(*) AS n FROM txn_clean WHERE type = 'FEE'", "n"),
    ("SELECT currency, sum(amount) AS fees_local FROM txn_clean WHERE type = 'FEE' GROUP BY currency ORDER BY currency", "fees_local")])
def test_answers_t0127_cannot_change_have_no_note(monkeypatch, sql, column):
    import json
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    assert "T0127" not in ask("q")["answer"]


# --- findings from review round 8 ---
def test_prompt_rules_from_review_8():
    p = agent.SYSTEM_PROMPT
    assert "a date or a whole period outside the data" in p             # "October through December" was refused
    assert "a period that only runs past 2026-11-30 is answered to 2026-11-30" in p
    assert "never use holdings(d) alone for an asset-class share" in p   # it also banned "what % is US3?"
    assert "A single fee total leaves T0127 out (it has no USD rate); the answer notes it." in p
    assert "there is no per-account or whole-portfolio yield, so use cannot_answer for those" in p


def test_a_picked_row_keeps_its_currency_label(monkeypatch):  # "which currency held the least cash?" showed "75,413.37 USD"
    fake(monkeypatch, '{"sql": "SELECT currency, sum(cash_usd) AS cash_usd FROM cash(DATE \'2026-09-30\') GROUP BY currency '
                      'ORDER BY cash_usd LIMIT 1", "answer_column": "cash_usd", "explanation": "x"}')
    assert ask("q")["answer"] == "EUR: 75,413.37 USD"


@pytest.mark.parametrize("sql, column", [("SELECT txn_id, amount_usd FROM txn_clean WHERE txn_id = 'T0127'", "amount_usd"),
                                         ("SELECT sum(amount_usd) AS fee_usd FROM txn_clean WHERE currency = 'CHF'", "fee_usd")])
def test_an_answer_that_is_only_t0127_says_it_has_no_rate(monkeypatch, sql, column):  # was "No matching records"
    import json
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    r = ask("q")
    assert r["refused"] and r["reason"] == "Fee T0127, CHF 31.47, has no USD rate."


@pytest.mark.parametrize("sql", ["SELECT * FROM accounts, json_execute_serialized_sql(json_serialize_sql('SELECT current_date AS d'))",
                                 "SELECT current_setting('temp_directory') AS t FROM accounts",
                                 "SELECT * FROM accounts, pragma_table_info('accounts')"])
def test_more_functions_that_run_sql_or_show_paths_are_refused(sql):
    with pytest.raises(ValueError, match="query"): check_sql(sql)


@pytest.mark.parametrize("sql, column", [("SELECT txn_id, amount_usd FROM txn_clean ORDER BY amount_usd DESC LIMIT 1", "amount_usd"),
                                         ("SELECT count(*) AS n FROM txn_clean WHERE amount_usd > 1000", "n")])
def test_t0127_at_any_real_rate_would_not_change_these(monkeypatch, sql, column):  # the 1e12 probe topped every ranking
    import json
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    assert "T0127" not in ask("q")["answer"]


def test_a_fee_ranking_t0127_could_flip_gets_the_note(monkeypatch):  # ACC-3 334.71 + T0127 passes ACC-2's 371.25
    fake(monkeypatch, '{"sql": "SELECT account_id, sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = \'FEE\' '
                      'GROUP BY account_id ORDER BY fees_usd DESC LIMIT 1", "answer_column": "account_id", "explanation": "x"}')
    assert ask("q")["answer"].endswith(T0127_NOTE)


def test_a_conversion_date_is_not_the_period(monkeypatch):  # Q2 fees at the Nov 30 rate said "measured to 2026-11-30"
    fake(monkeypatch, '{"sql": "SELECT sum(t.amount_usd) / f.rate AS fees_eur FROM txn_clean t, fx_on(DATE \'2026-11-30\') f '
                      'WHERE t.type = \'FEE\' AND t.date BETWEEN DATE \'2026-04-01\' AND DATE \'2026-06-30\' AND f.currency = \'EUR\' '
                      'GROUP BY f.rate", "answer_column": "fees_eur", "explanation": "x"}')
    assert "measured to" not in ask("q")["answer"]


# --- findings from review round 9 ---
def test_prompt_rules_from_review_9():
    p = " ".join(agent.SYSTEM_PROMPT.split())
    assert ("A security's share = its holdings(d) value_usd summed over the accounts in scope / sum(holdings(d) value_usd)"
            " over the same accounts x 100, as security_share_of_securities_pct, and also / sum(breakdown(d) value_usd) over the"
            " same accounts x 100, as security_share_pct: one row (for the whole portfolio, all accounts)") in p  # US3 in ACC-1 read 79.26%, not 48.38%
    assert "never from amount, which is in the transaction's own currency (the currency column)" in p  # T0127 is CHF in a EUR account


@pytest.mark.parametrize("sql", ["SELECT $$'$$ AS a, current_setting('secret_directory') AS b, $$'$$ AS c FROM accounts LIMIT 1",
                                 "SELECT E'\\'' AS a, today() AS d, E'\\'' AS c FROM accounts",
                                 "SELECT name, setting FROM accounts, pg_settings",
                                 "SELECT path FROM accounts, duckdb_databases"])
def test_literals_and_views_cannot_hide_settings_or_the_clock(sql):  # $$ and E'' strings fooled the regex; views need no "("
    with pytest.raises(ValueError, match="current date|query"):
        check_sql(sql)


def test_literals_and_comments_are_read_as_duckdb_reads_them():  # DuckDB counts bytes: "é" is two
    assert agent.code_only("SELECT $$é'$$ AS a -- it's\nFROM t") == "SELECT '' AS a  \nFROM t"
    assert agent.without_comments("SELECT E'\\'' AS a /* x' */ FROM t") == "SELECT E'\\'' AS a   FROM t"


@pytest.mark.parametrize("sql, column, answer", [
    ("SELECT txn_id, account_id, type, currency FROM txn_clean WHERE amount_usd IS NULL", "txn_id", "T0127"),
    ("SELECT count(*) AS n FROM txn_clean WHERE amount_usd IS NULL", "n", "1"),
    ("SELECT count(*) AS n FROM txn_clean WHERE NOT convertible", "n", "1")])
def test_an_answer_about_the_unrated_rows_has_no_left_out_note(monkeypatch, sql, column, answer):  # it said it left out T0127
    import json
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    text = ask("q")["answer"]
    assert text.startswith(answer) and "leaves out" not in text


# --- findings from review round 10 ---
def test_prompt_rules_from_review_10():
    p = " ".join(agent.SYSTEM_PROMPT.split())
    assert ("A price, cost or gain in the security's own currency is shown with it: select currency beside it "
            "(lots, realized_gains and holdings(d) have it; join securities for price_on(d)).") in p  # EU1 "52.90" had no EUR
    assert any("price_on" in e.get("sql", "") and "currency" in e.get("sql", "") for e in EXAMPLES)  # the rule alone: groq still said "52.90"


@pytest.mark.parametrize("sql, column, answer", [
    ("SELECT scope AS account_id, return_pct FROM modified_dietz(DATE '2026-07-01', DATE '2026-09-30') WHERE scope = 'ACC-3'",
     "return_pct", "ACC-3: 1.76% in USD"),
    ("SELECT scope AS account_id, return_pct FROM modified_dietz(DATE '2026-07-01', DATE '2026-09-30') "
     "WHERE scope IN ('ACC-1', 'ACC-3') ORDER BY return_pct DESC", "account_id", "ACC-3: 1.76% in USD; ACC-1: "),
    ("SELECT (b.price / a.price - 1) * 100 AS return_pct FROM price_on(DATE '2026-09-30') b "
     "JOIN price_on(DATE '2026-06-30') a USING (security_id) WHERE security_id = 'EU1'", "return_pct", None)])
def test_a_return_says_it_is_in_usd(monkeypatch, sql, column, answer):  # ACC-3 made 1.76% in USD but lost 1.13% in EUR
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    text = ask("q")["answer"]
    assert text.startswith(answer) if answer else "USD" not in text  # a price change in euros is not a USD return


@pytest.mark.parametrize("extra", ["count(*) FILTER (WHERE amount_usd IS NULL) AS unconverted",
                                   "bool_or(amount_usd IS NULL) AS any_unconverted"])
def test_a_fee_total_beside_a_check_for_unrated_rows_keeps_the_note(monkeypatch, extra):  # round 9's skip matched these
    fake(monkeypatch, json.dumps({"sql": f"SELECT sum(amount_usd) AS fees_usd, {extra} FROM txn_clean WHERE type = 'FEE'",
                                  "answer_column": "fees_usd", "explanation": "x"}))
    assert ask("q")["answer"].endswith(T0127_NOTE)


def test_a_fee_list_with_the_n_a_row_keeps_the_note(monkeypatch):  # the n/a row shows the fee is missing; the note says why
    fake(monkeypatch, json.dumps({"sql": "SELECT account_id, currency, sum(amount_usd) AS fees_usd FROM txn_clean "
                                         "WHERE type = 'FEE' GROUP BY account_id, currency ORDER BY account_id, currency",
                                  "answer_column": "fees_usd", "explanation": "x"}))
    assert ask("q")["answer"].endswith(T0127_NOTE)


def test_a_row_picked_without_limit_keeps_its_currency(monkeypatch):  # arg_min picked EUR; the answer said only "75,413.37 USD"
    fake(monkeypatch, json.dumps({"sql": "SELECT arg_min(currency, cash_usd) AS currency, min(cash_usd) AS cash_usd FROM "
                                         "(SELECT currency, sum(cash_usd) AS cash_usd FROM cash(DATE '2026-09-30') GROUP BY currency)",
                                  "answer_column": "cash_usd", "explanation": "x"}))
    assert ask("q")["answer"] == "EUR: 75,413.37 USD"


@pytest.mark.parametrize("sql", ["SELECT * FROM which_secret('s3://b/k', 's3')",
                                 "SELECT * FROM sqlite_scan('x.db', 't')"])
def test_errors_do_not_show_the_home_folder(sql):  # a secret lookup or an extension install named /home/<user>/.duckdb
    import os
    try:
        shown = str(agent.run_sql(sql))
    except Exception as e:
        shown = str(e)
    assert os.path.expanduser("~") not in shown


def test_a_lone_surrogate_from_the_model_cannot_break_the_reply(monkeypatch):  # json.loads makes one from "\ud800"; the API sent 500
    fake(monkeypatch, '{"sql": "SELECT \'\\ud800\' AS x FROM accounts", "answer_column": "x", "explanation": "a \\ud800 b"}')
    json.dumps(ask("q"), ensure_ascii=False).encode("utf-8")  # what the API sends


@pytest.mark.parametrize("sql, column, answer", [
    ("SELECT p.price FROM price_on(DATE '2026-07-15') p WHERE p.security_id = 'EU1'", "price", "52.90 EUR"),
    ("SELECT avg_cost FROM lots WHERE account_id = 'ACC-4' AND security_id = 'GB2' AND date <= DATE '2026-06-30' "
     "ORDER BY date DESC LIMIT 1", "avg_cost", "12.06 GBP"),
    ("SELECT s.currency, p.price FROM price_on(DATE '2026-07-15') p JOIN securities s USING (security_id) "
     "WHERE p.security_id = 'EU1'", "price", "EUR: 52.90"),
    ("SELECT units FROM holdings(DATE '2026-06-30') WHERE security_id = 'EU1' AND account_id = 'ACC-3'", "units", None),
    ("SELECT value_usd AS value FROM holdings(DATE '2026-06-30') WHERE security_id = 'EU1' AND account_id = 'ACC-3'", "value", None),
    ("SELECT p.price * f.rate AS price FROM price_on(DATE '2026-07-15') p, fx_on(DATE '2026-07-15') f "
     "WHERE p.security_id = 'EU1' AND f.currency = 'EUR'", "price", None),
    ("SELECT security_id, price FROM price_on(DATE '2026-07-15') WHERE security_id IN ('EU1', 'GB2')", "price", None)])
def test_a_local_price_of_one_security_shows_its_currency(monkeypatch, sql, column, answer):  # groq left EUR out, rule or not
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    text = ask("q")["answer"]
    assert text == answer if answer else not re.search(r"EUR|GBP", text)  # units, USD values and converted prices get no EUR


# --- findings from review round 11 ---
def test_no_view_column_hides_its_currency_mid_name():  # gain_usd_at_sale_fx showed as "5,075.14 GBP"
    for sig, call, about in agent.OBJECTS:
        names = [r[0] for r in agent.CON.execute(f"DESCRIBE SELECT * FROM {call}").fetchall()]
        assert not [n for n in names if re.search(r"_(?:usd|eur|gbp|chf)_", n)], sig


@pytest.mark.parametrize("sql, column, answer", [
    ("SELECT gain_at_sale_fx_usd FROM realized_gains WHERE security_id = 'GB2'", "gain_at_sale_fx_usd", "5,075.14 USD"),
    ("SELECT currency, gain_at_sale_fx_usd FROM realized_gains WHERE security_id = 'GB2'", "gain_at_sale_fx_usd", "5,075.14 USD"),
    ("SELECT cost_after_usd FROM lots WHERE account_id = 'ACC-4' AND security_id = 'GB1' ORDER BY date DESC LIMIT 1",
     "cost_after_usd", "121,340.61 USD")])
def test_a_usd_figure_from_a_view_shows_usd(monkeypatch, sql, column, answer):  # the gain in pounds is 4,368.72
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    assert ask("q")["answer"] == answer


@pytest.mark.parametrize("sql, column", [
    ("SELECT account_id, sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = 'FEE' GROUP BY account_id "
     "ORDER BY fees_usd DESC", "account_id"),
    ("SELECT account_id FROM txn_clean WHERE type = 'FEE' GROUP BY account_id ORDER BY sum(amount_usd) DESC", "account_id"),
    ("SELECT account_id, rank() OVER (ORDER BY sum(amount_usd) DESC) AS fee_rank FROM txn_clean WHERE type = 'FEE' "
     "GROUP BY account_id ORDER BY fee_rank", "fee_rank"),
    ("SELECT sum(amount_usd) / count(*) AS avg_fee_usd FROM txn_clean WHERE type = 'FEE'", "avg_fee_usd"),  # counted, not summed
    ("SELECT sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = 'FEE' AND convertible", "fees_usd"),
    ("SELECT txn_id, amount_usd AS fee_usd FROM txn_clean WHERE type = 'FEE' ORDER BY date, txn_id", "fee_usd")])  # 13th of 13
def test_an_answer_t0127_could_change_says_it_leaves_it_out(monkeypatch, sql, column):  # ACC-3 tops the fees at a CHF rate over 1.161
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    assert ask("q")["answer"].endswith(T0127_NOTE)


def test_the_same_question_gives_the_same_answer_every_time(monkeypatch):  # a LIMIT with no ORDER BY drew a stray note 18 times in 60
    reply = json.dumps({"sql": "SELECT account_id, sum(amount_usd) AS interest_usd FROM txn_clean WHERE type = 'INTEREST' "
                               "GROUP BY account_id LIMIT 2", "answer_column": "interest_usd", "explanation": "x"})
    answers = set()
    for _ in range(30):
        fake(monkeypatch, reply)
        answers.add(ask("q")["answer"])
    assert len(answers) == 1 and "leaves out" not in answers.pop()


def test_a_sums_last_digit_is_not_a_change(monkeypatch):  # one fee total came back as 1386.736314 and 1386.7363140000002
    real = agent.run_sql
    def noisy(sql):
        columns, rows, truncated = real(sql)
        if sql.startswith("WITH txn_clean AS"):  # the T0127 probes
            rows = [[v + 1e-9 if isinstance(v, float) else v for v in row] for row in rows]
        return columns, rows, truncated
    monkeypatch.setattr(agent, "run_sql", noisy)
    fake(monkeypatch, json.dumps({"sql": "SELECT sum(amount_usd) AS fees_usd FROM txn_clean WHERE type = 'FEE' "
                                         "AND account_id = 'ACC-1'", "answer_column": "fees_usd", "explanation": "x"}))
    assert "leaves out" not in ask("q")["answer"]


@pytest.mark.parametrize("sql, column", [
    ("SELECT (b.price / a.price - 1) * 100 AS eu1_return_pct, d.return_pct FROM modified_dietz(DATE '2026-07-01', "
     "DATE '2026-09-30') d, price_on(DATE '2026-09-30') b JOIN price_on(DATE '2026-06-30') a USING (security_id) "
     "WHERE d.scope = 'ACC-3' AND b.security_id = 'EU1'", "eu1_return_pct"),  # a euro price change beside a return
    ("SELECT return_pct AS return_eur_pct FROM modified_dietz(DATE '2026-07-01', DATE '2026-09-30') WHERE scope = 'ACC-3'",
     "return_eur_pct"),  # named for another currency
    ("SELECT scope AS account_id, 100.0 * v_end_usd / sum(v_end_usd) OVER () AS weight_pct "
     "FROM modified_dietz(DATE '2026-07-01', DATE '2026-09-30') WHERE scope <> 'ALL'", "weight_pct")])  # a share
def test_in_usd_is_said_only_of_a_usd_return(monkeypatch, sql, column):
    fake(monkeypatch, json.dumps({"sql": sql, "answer_column": column, "explanation": "x"}))
    text = ask("q")["answer"]
    assert "%" in text and "in USD" not in text


def test_a_lone_surrogate_in_the_question_cannot_break_the_reply(monkeypatch):  # the page sends JSON.stringify of broken text
    fake(monkeypatch, GOOD)
    json.dumps(ask("total \ud800 value"), ensure_ascii=False).encode("utf-8")


# --- findings from review round 12 ---
def _reply(sql, column):
    return json.dumps({"sql": sql, "answer_column": column, "explanation": "x"})


SHARES = ("SELECT sum(value_usd) FILTER (WHERE asset_class = 'bond') / sum(value_usd) FILTER (WHERE asset_class <> 'cash') * 100 "
          "AS bond_share_of_securities_pct, sum(value_usd) FILTER (WHERE asset_class = 'bond') / sum(value_usd) * 100 AS bond_share_pct "
          "FROM breakdown(DATE '2026-09-30')")


def test_a_share_without_its_partner_outside_the_value_macros_is_answered(monkeypatch):  # StopIteration, a 500 on the page
    fake(monkeypatch, _reply("SELECT sum(p.value_usd) FILTER (WHERE s.asset_class = 'equity') / sum(p.value_usd) * 100 AS equity_share_pct "
                             "FROM positions_daily p JOIN securities s USING (security_id) WHERE p.date = DATE '2026-06-30'", "equity_share_pct"))
    r = ask("q"); assert r["answer"] == "79.37%" and r["error"] is None and r["attempts"] == 1


def test_a_share_without_its_partner_from_breakdown_is_sent_back(monkeypatch):
    alone = SHARES.replace("sum(value_usd) FILTER (WHERE asset_class = 'bond') / sum(value_usd) FILTER (WHERE asset_class <> 'cash') * 100 "
                           "AS bond_share_of_securities_pct, ", "")
    fake(monkeypatch, _reply(alone, "bond_share_pct"), _reply(SHARES, "bond_share_pct"))
    r = ask("q"); assert r["attempts"] == 2 and r["answer"] == "9.70% (securities only: 15.53%)"


def test_a_total_over_holdings_is_not_sent_back_for_a_cash_reading(monkeypatch):  # groq p06, right before, failed after 3 calls
    fake(monkeypatch, _reply("SELECT sum(value_usd) AS total_usd FROM holdings(DATE '2026-08-31') WHERE security_id IN ('EUBF','USBF')",
                             "total_usd"))
    r = ask("q"); assert r["attempts"] == 1 and r["answer"] == "173,960.61 USD"


@pytest.mark.parametrize("column", ["equity_share_pct", "equity_share_of_securities_pct"])
def test_a_share_with_no_securities_stays_zero(monkeypatch, column):  # ACC-4 held only cash: was 0.00%, became a refusal
    fake(monkeypatch, _reply("SELECT sum(CASE WHEN asset_class = 'equity' THEN value_usd ELSE 0 END) / sum(value_usd) * 100 AS equity_share_pct, "
                             "sum(CASE WHEN asset_class = 'equity' THEN value_usd ELSE 0 END) / sum(CASE WHEN asset_class IN ('equity', 'bond') "
                             "THEN value_usd ELSE 0 END) * 100 AS equity_share_of_securities_pct "
                             "FROM breakdown(DATE '2026-02-27') WHERE account_id = 'ACC-4'", column))
    r = ask("q"); assert r["answer"] == "0.00% (securities only: n/a)" and not r["refused"]


def test_the_other_reading_is_not_part_of_a_row_label(monkeypatch):  # "ACC-1 208,162.97 USD: 215,982.02 USD (securities only: ...)"
    sql = ("SELECT account_id, securities_usd, total_usd FROM account_value(DATE '2026-06-30') WHERE account_id = 'ACC-1' UNION ALL "
           "SELECT account_id, securities_usd, total_usd FROM account_value(DATE '2026-09-30') WHERE account_id = 'ACC-1'")
    fake(monkeypatch, _reply(sql, "total_usd"))
    assert ask("q")["answer"] == "215,982.02 USD (securities only: 208,162.97 USD); 311,860.66 USD (securities only: 173,109.65 USD)"


def test_row_order_is_the_same_in_every_process():  # the build ran on many threads: ACC-3,4,1,2 one start, ACC-1,2,4,3 the next
    code = ("from agent import agent; print([r[0] for r in agent.run_sql(\"SELECT account_id, sum(amount_usd) FROM txn_clean "
            "WHERE type = 'DEPOSIT' GROUP BY account_id\")[1]])")
    runs = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout for _ in range(4)}
    assert len(runs) == 1


def test_prompt_rules_from_review_12():
    p = " ".join(agent.SYSTEM_PROMPT.split())
    assert '"Market value" = units x price x FX, securities only: answer_column securities_usd, unless' in p
    assert "A portfolio, owner or account value comes from account_value(d)" in p   # not GB2's market value from holdings
    assert "Equity or bond: select its share of securities only" in p and "and its share with cash" in p


# --- findings from review round 13 ---
V3 = "SELECT sum(securities_usd) AS securities_usd, sum(cash_usd) AS cash_usd, sum(total_usd) AS total_usd FROM account_value(DATE '2026-09-30')"


def test_cash_usd_is_not_a_row_label_either(monkeypatch):  # "7,819.05 USD: 215,982.02 USD (...)"
    sql = ("SELECT securities_usd, cash_usd, total_usd FROM account_value(DATE '2026-06-30') WHERE account_id = 'ACC-1' UNION ALL "
           "SELECT securities_usd, cash_usd, total_usd FROM account_value(DATE '2026-09-30') WHERE account_id = 'ACC-1'")
    fake(monkeypatch, _reply(sql, "total_usd"))
    assert ask("q")["answer"] == "215,982.02 USD (securities only: 208,162.97 USD); 311,860.66 USD (securities only: 173,109.65 USD)"


def test_a_share_list_keeps_the_models_column_when_some_rows_have_none(monkeypatch):  # ACC-4 held only cash on 2026-02-27
    sql = ("SELECT account_id, sum(CASE WHEN asset_class = 'equity' THEN value_usd ELSE 0 END) / sum(value_usd) * 100 AS equity_share_pct, "
           "sum(CASE WHEN asset_class = 'equity' THEN value_usd ELSE 0 END) / sum(CASE WHEN asset_class IN ('equity', 'bond') "
           "THEN value_usd ELSE 0 END) * 100 AS equity_share_of_securities_pct FROM breakdown(DATE '2026-02-27') GROUP BY account_id ORDER BY 1")
    fake(monkeypatch, _reply(sql, "equity_share_of_securities_pct"))   # NULL for ACC-4 only: the list keeps its column
    assert ask("q")["answer"].endswith("ACC-4: n/a (with cash: 0.00%)")


def test_a_security_share_without_its_partner_from_holdings_is_sent_back(monkeypatch):
    alone = ("SELECT sum(value_usd) FILTER (WHERE security_id = 'US3') / sum(value_usd) * 100 AS security_share_of_securities_pct "
             "FROM holdings(DATE '2026-09-30')")
    us3 = ("WITH h AS (SELECT sum(value_usd) FILTER (WHERE security_id = 'US3') AS v, sum(value_usd) AS sec FROM holdings(DATE '2026-09-30')) "
           "SELECT v / sec * 100 AS security_share_of_securities_pct, v / (SELECT sum(value_usd) FROM breakdown(DATE '2026-09-30')) * 100 "
           "AS security_share_pct FROM h")
    fake(monkeypatch, _reply(alone, "security_share_of_securities_pct"), _reply(us3, "security_share_of_securities_pct"))
    r = ask("q"); assert r["attempts"] == 2 and r["answer"] == "27.00% (with cash: 16.87%)"


def test_prompt_rules_from_review_13():
    p = " ".join(agent.SYSTEM_PROMPT.split())
    assert "unless the question asks for cash in: then total_usd" in p
    assert "convert the column this rule picks" in p
    assert "unless the question leaves cash out: then securities_usd" in p   # "total value excluding cash"


MIXED = V3.replace("AS securities_usd", "AS Securities_USD").replace("AS total_usd", "AS Total_Usd")


@pytest.mark.parametrize("sql, column, answer", [(V3, "securities_usd", "631,818.64 USD (with cash: 1,011,411.53 USD)"),
                                                 (V3, "total_usd", "1,011,411.53 USD (securities only: 631,818.64 USD)"),
                                                 (MIXED, "Total_Usd", "1,011,411.53 USD (securities only: 631,818.64 USD)"),
                                                 (SHARES, "bond_share_of_securities_pct", "15.53% (with cash: 9.70%)")])
def test_the_models_column_leads_and_the_other_reading_follows(monkeypatch, sql, column, answer):  # the prompt rules pick it
    fake(monkeypatch, _reply(sql, column)); r = ask("What was the total market value on 2026-09-30?")
    assert r["answer"] == answer and r["attempts"] == 1


def test_the_last_try_answers_with_one_reading(monkeypatch):  # three send-backs used to end with no answer at all
    alone = _reply("SELECT sum(total_usd) AS total_usd FROM account_value(DATE '2026-09-30')", "total_usd")
    fake(monkeypatch, alone, alone, alone); r = ask("q")
    assert r["attempts"] == 3 and r["answer"] == "1,011,411.53 USD" and r["error"] is None


def test_no_send_back_when_the_time_limit_blocks_the_next_call(monkeypatch):  # review 16: a right answer ended as an error
    monkeypatch.setattr(agent, "DEADLINE_SECONDS", 0)
    alone = _reply("SELECT sum(total_usd) AS total_usd FROM account_value(DATE '2026-09-30')", "total_usd")
    fake(monkeypatch, alone, alone); r = ask("q")
    assert r["attempts"] == 1 and r["answer"] == "1,011,411.53 USD" and r["error"] is None


def test_a_data_object_after_lateral_counts_as_a_data_read():  # review 16: refused on every try
    check_sql("SELECT v.total_usd FROM (VALUES (DATE '2026-03-31')) q(d), LATERAL account_value(q.d) v")


def test_a_class_the_account_does_not_hold_is_a_zero_share(monkeypatch):  # review 17: ACC-4 has no bonds, was "No matching records"
    bond = "sum(CASE WHEN asset_class = 'bond' THEN value_usd ELSE 0 END)"  # the prompt's form (review 18)
    fake(monkeypatch, _reply(f"SELECT {bond} / sum(CASE WHEN asset_class IN ('equity', 'bond') THEN value_usd END) * 100 "
                             f"AS bond_share_of_securities_pct, {bond} / sum(value_usd) * 100 AS bond_share_pct "
                             "FROM breakdown(DATE '2026-09-30') WHERE account_id = 'ACC-4'", "bond_share_of_securities_pct"))
    assert ask("What share of ACC-4 was in bonds on 2026-09-30?")["answer"] == "0.00% (with cash: 0.00%)"


def test_breakdown_lists_only_the_classes_held():  # review 18: zero rows for every class made ACC-4 "hold" bonds
    rows = agent.run_sql("SELECT DISTINCT asset_class FROM breakdown(DATE '2026-02-27') WHERE account_id = 'ACC-4'")[1]
    assert rows == [["cash"]]


def test_prompt_rules_from_review_18():  # a class or security not held is a 0 share; no rows at all stays NULL
    assert "THEN value_usd ELSE 0 END" in agent.SYSTEM_PROMPT


def test_prompt_rules_from_the_lead_fix():  # final eval: gemini and groq read "total" as cash in (Q1, Q5)
    p = agent.SYSTEM_PROMPT
    assert 'A question asks for cash in only when it names cash' in p and '"total market value" answers with securities_usd' in p
    assert "unless the question names cash" in p and '"The total portfolio" or "the whole portfolio" does not name cash' in p
    market = next(e for e in EXAMPLES if e["question"].startswith("What was the market value"))
    share = next(e for e in EXAMPLES if e["question"].startswith("What percentage of the whole portfolio"))
    assert market["answer_column"] == "securities_usd" and share["answer_column"] == "bond_share_of_securities_pct"


def test_on_step_reports_each_step_as_it_happens(monkeypatch):
    bad = '{"sql": "DELETE FROM accounts", "answer_column": "x"}'
    fake(monkeypatch, bad, GOOD)
    steps = []
    ask("total value on 2026-09-30?", on_step=steps.append)
    assert [s["step"] for s in steps] == ["model", "retry", "model", "sql", "rows"]
    assert steps[1]["reason"].startswith("Send exactly one SELECT") and steps[4]["count"] == 1
