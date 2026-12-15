"""Question -> LLM writes SQL -> DuckDB runs it -> code builds the answer from the rows.

The model never produces a number the user sees: the answer is formatted from the result rows,
and any figure left in the model's own words is dropped.
"""
import datetime
import decimal
import json
import math
import os
import re
import threading
import time

import duckdb

from agent import db
from agent.llm import available, complete

MAX_CALLS = 3
MAX_ROWS = 200
TIMEOUT_SECONDS = 10
NO_DATA = "The data can't answer this."
FALLBACK_EXPLANATION = "Computed by the SQL shown below."

# ponytail: one shared connection built at import; each query gets its own cursor, which DuckDB allows across threads
CON = db.connect()
FIRST_DATE, LAST_DATE = CON.execute("SELECT * FROM coverage").fetchone()
COVERAGE_NOTE = f" (Data covers {FIRST_DATE} to {LAST_DATE}.)"
ACCOUNTS = CON.execute("SELECT account_id, owner, account_type, currency FROM accounts ORDER BY 1").fetchall()
SECURITIES = CON.execute("SELECT security_id, name, asset_class, currency FROM securities ORDER BY 1").fetchall()

# Objects the model may query, with sample arguments used only to read their columns.
OBJECTS = [
    ("accounts", "accounts", "one row per account"),
    ("securities", "securities", "one row per security"),
    ("fx_rates", "fx_rates", "rate_to_usd = USD value of one unit of currency, per business day"),
    ("prices_clean", "prices_clean", "closing price per security and business day, in the security's currency (GB1 already converted from pence)"),
    ("txn_clean", "txn_clean", "every transaction; amount is positive, type gives the direction; amount_usd at the transaction-date rate, NULL when convertible is false (the CHF fee T0127)"),
    ("lots", "lots", "one row per BUY or SELL with running units, cost and average cost"),
    ("realized_gains", "realized_gains", "one row per sale; gain uses average cost; gain_usd at the sale-date rate"),
    ("positions_daily", "positions_daily", "units and USD value of every held position on every business day"),
    ("coverage", "coverage", "first and last date with data"),
    ("holdings(d)", "holdings(DATE '2026-06-30')", "positions held at the close of date d; value, cost and unrealized_gain in the security's currency, *_usd at the rate of d"),
    ("cash(d)", "cash(DATE '2026-06-30')", "cash per account at the close of d, in the account's currency and in USD"),
    ("breakdown(d)", "breakdown(DATE '2026-06-30')", "USD value per account and asset_class (equity, bond, cash) at d"),
    ("account_value(d)", "account_value(DATE '2026-06-30')", "per account at d: securities_usd + cash_usd = total_usd"),
    ("modified_dietz(start, end)", "modified_dietz(DATE '2026-04-01', DATE '2026-06-30')", "Modified Dietz return in USD per scope: each account_id, each owner, and 'ALL'; excludes deposits and withdrawals; period_end is the end actually used"),
    ("dividend_yield(start, end)", "dividend_yield(DATE '2026-04-01', DATE '2026-06-30')", "per security held in the period: dividends_usd / avg_value_usd = yield_pct (not annualized); period_end is the end actually used"),
]

EXAMPLES = [
    {
        "question": "What was the portfolio worth on 2026-03-31?",
        "sql": "SELECT sum(securities_usd) AS securities_usd, sum(cash_usd) AS cash_usd, sum(total_usd) AS total_usd "
               "FROM account_value(DATE '2026-03-31')",
        "answer_column": "total_usd",
    },
    {
        "question": "How much was paid in fees in Q2 2026, by account?",
        "sql": "SELECT account_id, currency, sum(amount) AS fees_local, sum(amount_usd) AS fees_usd FROM txn_clean "
               "WHERE type = 'FEE' AND date BETWEEN DATE '2026-04-01' AND DATE '2026-06-30' "
               "GROUP BY account_id, currency ORDER BY account_id, currency",
        "answer_column": "fees_usd",
    },
    {
        "question": "What was each account's return in August 2026?",
        "sql": "SELECT scope AS account_id, return_pct, period_end FROM modified_dietz(DATE '2026-08-01', DATE '2026-08-31') "
               "WHERE scope IN (SELECT account_id FROM accounts) ORDER BY return_pct DESC",
        "answer_column": "return_pct",
    },
    {
        "question": "Which holding had the largest unrealized gain on 2026-03-31?",
        "sql": "SELECT account_id, security_id, unrealized_gain_usd FROM holdings(DATE '2026-03-31') "
               "ORDER BY unrealized_gain_usd DESC LIMIT 1",
        "answer_column": "unrealized_gain_usd",
    },
    {
        "question": "What was my portfolio worth on 2024-12-31?",
        "cannot_answer": "The data covers only 2026-01-02 to 2026-11-30, so there is no value for 2024-12-31.",
    },
]


def _columns(call):
    return ", ".join(name for name, *_ in CON.execute(f"DESCRIBE SELECT * FROM {call}").fetchall())


def _build_prompt():
    objects = "\n".join(f"- {sig}: {about}\n  columns: {_columns(call)}" for sig, call, about in OBJECTS)
    accounts = "\n".join(f"- {a} | owner {o} | {t} | {c}" for a, o, t, c in ACCOUNTS)
    securities = "\n".join(f"- {s} | {n} | {k} | {c}" for s, n, k, c in SECURITIES)
    examples = "\n".join(
        f"Q: {e['question']}\nA: " + json.dumps({k: v for k, v in e.items() if k != "question"} |
                                                ({"explanation": "<one sentence on the method>"} if "sql" in e else {}))
        for e in EXAMPLES
    )
    return f"""You answer questions about an investment portfolio by writing one DuckDB SQL query.
Code runs your query and shows the numbers from its rows. You never calculate or state numbers yourself.

Reply with JSON only, one of:
{{"sql": "<one SELECT>", "answer_column": "<column holding the answer>", "explanation": "<one sentence on the method, with no figures>"}}
{{"cannot_answer": "<short reason>"}}

DATA
Data covers {FIRST_DATE} to {LAST_DATE}, business days only. Base currency USD. Only USD, EUR and GBP amounts exist,
apart from one CHF fee (T0127) that has no exchange rate.
Accounts:
{accounts}
Securities:
{securities}

OBJECTS (only these exist; there are no other tables)
{objects}

RULES
- Pass dates as DATE 'YYYY-MM-DD'. Quarters: Q1 = Jan 1 to Mar 31, Q2 = Apr 1 to Jun 30, Q3 = Jul 1 to Sep 30, Q4 = Oct 1 to Dec 31.
- "Today", "now" and "latest" mean {LAST_DATE}. "Last quarter" means Q3 2026. "2026" or "this year" means 2026-01-01 to {LAST_DATE}.
- Weekend and holiday dates inside the data are valid: the macros use the last business day on or before them.
- A value on a date outside {FIRST_DATE} to {LAST_DATE} cannot be answered. A period that runs past {LAST_DATE} is measured to
  {LAST_DATE}: select period_end so the end used is shown. A period starting before 2026-01-01 cannot be answered.
- "My portfolio", "total" and "all accounts" mean all four accounts unless an account or owner is named.
- Portfolio or market value = securities + cash. Select securities_usd, cash_usd and total_usd together; answer_column total_usd.
- Equity share = equity value / (securities + cash) x 100 from breakdown(d), as equity_share_pct. Also select the share of
  securities only (equity / (equity + bond) x 100) as equity_share_of_securities_pct.
- Returns use modified_dietz(start, end); it already excludes deposits and withdrawals.
- Realized gains come from realized_gains (gain_usd). Unrealized gains come from holdings(d) (unrealized_gain_usd).
- Fees, dividends, interest, deposits and withdrawals come from txn_clean filtered by type; amounts are positive.
  Fee answers group by account_id and currency so the unconverted CHF fee shows as its own row with NULL fees_usd.
- Dividend yield uses dividend_yield(start, end). "The bond fund" is ambiguous: USBF and EUBF are both bond funds, so return both.
- Report amounts in USD unless the question asks for the account's own currency.
- For a single total ("all", "total", one account's figure), return one row with no GROUP BY.
  Return one row per account, owner, security or sale only when the question asks "by", "each" or "which",
  and then select that id column (account_id, owner, security_id, txn_id or scope) next to the answer.
- Name USD amount columns ending in _usd and percentage columns ending in _pct. Do not round; code formats the numbers.
- Never wrap an answer in coalesce(..., 0): a missing value must stay NULL.
- Do not use current_date, now() or today().
- Use cannot_answer when the question needs dates outside the data, an account, security or currency that does not exist,
  outside facts (benchmarks, taxes, forecasts, news), or asks to change data. Never guess.

EXAMPLES
{examples}"""


SYSTEM_PROMPT = _build_prompt()

THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S | re.I)
CLOCK = re.compile(r"\b(current_date|current_timestamp)\b|\b(today|now)\s*\(", re.I)
ALLOWED_DIGITS = re.compile(
    r"\d{4}-\d{2}-\d{2}|\bQ[1-4]\b|\b(?:19|20)\d{2}\b|\bACC-\d+\b|\bT\d{4}\b|\b(?:"
    + "|".join(re.escape(s) for s, *_ in SECURITIES) + r")\b",
    re.I,
)


def parse_reply(text):
    """First JSON object in the reply that has a sql or a cannot_answer key."""
    text = THINK_BLOCK.sub("", text or "")
    decoder = json.JSONDecoder()
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        try:
            obj, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(obj, dict) and ("sql" in obj or "cannot_answer" in obj):
            return obj
    raise ValueError('Reply with one JSON object: {"sql", "answer_column", "explanation"} or {"cannot_answer": "..."}.')


def check_sql(sql):
    """Allow exactly one read-only SELECT. Returns the SQL without leading comments or a trailing ';'."""
    s = sql.strip()
    while s.startswith(("--", "/*")):
        if s.startswith("--"):
            s = s.partition("\n")[2].lstrip()
        else:
            s = s.partition("*/")[2].lstrip()
    s = s.rstrip()
    if s.endswith(";"):
        s = s[:-1].rstrip()
    if ";" in s:
        raise ValueError("Send exactly one SQL statement.")
    if not re.match(r"(select|with)\b", s, re.I):
        raise ValueError("The SQL must be a single SELECT (or WITH ... SELECT) statement.")
    if CLOCK.search(s):
        raise ValueError(f"Do not use the current date or time; the latest data date is DATE '{LAST_DATE}'.")
    return s


def json_safe(value):
    if isinstance(value, decimal.Decimal):
        value = float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return str(value)


def run_sql(sql):
    """Run one query with a time limit. Returns (columns, rows, truncated) with JSON-safe cells."""
    cursor = CON.cursor()
    timer = threading.Timer(TIMEOUT_SECONDS, cursor.interrupt)
    timer.start()
    try:
        cursor.execute(sql)
        columns = [d[0] for d in cursor.description]
        rows = cursor.fetchmany(MAX_ROWS + 1)
    except duckdb.InterruptException:
        raise ValueError("query timed out") from None
    finally:
        timer.cancel()
        cursor.close()
    return columns, [[json_safe(v) for v in row] for row in rows[:MAX_ROWS]], len(rows) > MAX_ROWS


def format_value(value, column):
    if value is None:
        return "n/a"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    text = f"{value:,}" if isinstance(value, int) else f"{value:,.2f}"
    if column.lower().endswith("_usd"):
        return text + " USD"
    if column.lower().endswith("_pct"):
        return text + "%"
    return text


def format_answer(columns, rows, column, truncated):
    i = columns.index(column)
    if len(rows) == 1:
        return format_value(rows[0][i], column)
    parts = []
    for row in rows[:10]:
        # Label each value with the row's text columns, e.g. "ACC-3 CHF"; else with the first other column.
        labels = [str(v) for j, v in enumerate(row) if j != i and isinstance(v, str)]
        if not labels:
            labels = [str(v) for j, v in enumerate(row) if j != i][:1]
        value = format_value(row[i], column)
        parts.append(f"{' '.join(labels)}: {value}" if labels else value)
    answer = "; ".join(parts)
    if len(rows) > 10:
        answer += f" … ({'more than ' + str(MAX_ROWS) if truncated else len(rows)} rows)"
    return answer


def clean_text(text, fallback):
    """The model's own words may name dates and ids, but no figures: those must come from the rows."""
    text = (text or "").strip()
    return text if text and not re.search(r"\d", ALLOWED_DIGITS.sub("", text)) else fallback


def ask(question, config=None):
    started = time.perf_counter()
    config = config or os.getenv("DEFAULT_CONFIG") or next(iter(available()), None)
    result = {
        "question": question, "config": config, "refused": False, "reason": None, "error": None,
        "answer": None, "explanation": None, "answer_column": None, "sql": None, "columns": [], "rows": [],
        "truncated": False, "latency_ms": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": None, "attempts": 0,
    }
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": question}]
    for attempt in range(1, MAX_CALLS + 1):
        reply = complete(config, messages)
        result["attempts"] = attempt
        result["tokens_in"] += reply.get("tokens_in") or 0
        result["tokens_out"] += reply.get("tokens_out") or 0
        if reply.get("cost_usd") is not None:
            result["cost_usd"] = (result["cost_usd"] or 0) + reply["cost_usd"]
        try:
            obj = parse_reply(reply["text"])
            if "cannot_answer" in obj:
                result.update(refused=True, reason=clean_text(str(obj["cannot_answer"]), NO_DATA), sql=None, error=None)
                break
            result["sql"] = str(obj["sql"])
            sql = check_sql(result["sql"])
            result["sql"] = sql
            columns, rows, truncated = run_sql(sql)
            wanted = str(obj.get("answer_column") or "").lower()
            column = next((c for c in columns if c.lower() == wanted), None)
            if column is None:
                raise ValueError(f"answer_column {obj.get('answer_column')!r} is not one of the result columns {columns}.")
        except (ValueError, duckdb.Error) as e:
            result["error"] = str(e)
            messages += [
                {"role": "assistant", "content": reply["text"]},
                {"role": "user", "content": f"That failed: {e}\nReply again with corrected JSON only."},
            ]
            continue
        result.update(columns=columns, rows=rows, truncated=truncated, answer_column=column, error=None)
        i = columns.index(column)
        if all(row[i] is None for row in rows):  # also true when there are no rows
            result.update(refused=True, reason=NO_DATA)
        else:
            result["answer"] = format_answer(columns, rows, column, truncated)
            result["explanation"] = clean_text(obj.get("explanation"), FALLBACK_EXPLANATION) + COVERAGE_NOTE
        break
    result["latency_ms"] = round((time.perf_counter() - started) * 1000)
    return result
