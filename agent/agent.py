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
from functools import cache

import duckdb

from agent import db
from agent.llm import available, complete

MAX_CALLS = 3
MAX_ROWS = 200
TIMEOUT_SECONDS = 10
DEADLINE_SECONDS = 90  # no new model call after this; a call already running may finish
NO_DATA = "The data can't answer this."
MAX_TEXT = 1000  # longest text cell returned; the database caps memory, not the size of the reply
FALLBACK_EXPLANATION = "Computed by the SQL shown below."

# ponytail: one shared connection built at import; each query gets its own cursor, which DuckDB allows across threads
CON = db.connect()
FIRST_DATE, LAST_DATE = CON.execute("SELECT * FROM coverage").fetchone()
COVERAGE_NOTE = f" (Data covers {FIRST_DATE} to {LAST_DATE}.)"
OUTSIDE = f"The data covers only {FIRST_DATE} to {LAST_DATE}."
NO_MATCH = f"No matching records in the data, which covers {FIRST_DATE} to {LAST_DATE}."  # true even when the SQL's period is outside it
# Years the model's own words may name without a question asking about them: the data years and one either side.
DATA_YEARS = {str(y) for y in range(FIRST_DATE.year - 1, LAST_DATE.year + 2)}
ACCOUNTS = CON.execute("SELECT account_id, owner, account_type, currency FROM accounts ORDER BY 1").fetchall()
SECURITIES = CON.execute("SELECT security_id, name, asset_class, currency FROM securities ORDER BY 1").fetchall()
SECURITY_CURRENCY = {s: c for s, _, _, c in SECURITIES}
TXN_TYPES = [t for (t,) in CON.execute("SELECT DISTINCT type FROM txn_clean ORDER BY 1").fetchall()]

# Objects the model may query, with sample arguments used only to read their columns.
OBJECTS = [
    ("accounts", "accounts", "one row per account"),
    ("securities", "securities", "one row per security"),
    ("fx_rates", "fx_rates", "rate_to_usd = USD per one unit of the currency on each business day: the EURUSD or GBPUSD quote, "
     "reported as it is; to turn USD into EUR or GBP, divide by rate_to_usd"),
    ("prices_clean", "prices_clean", "closing price per security and business day, in the security's currency (GB1 already converted from pence)"),
    ("txn_clean", "txn_clean", "every transaction; amount is positive, type gives the direction; amount_usd at the transaction-date rate, NULL when convertible is false (the CHF fee T0127)"),
    ("lots", "lots", "one row per BUY or SELL with running units, cost and average cost"),
    ("realized_gains", "realized_gains", "one row per sale at average cost; gain in the security's currency; gain_usd = proceeds_usd - cost_usd "
     "on a USD cost basis (each buy at its own date's rate); gain_at_sale_fx_usd = gain x the sale-date rate"),
    ("positions_daily", "positions_daily", "units and USD value of every held position on every business day"),
    ("coverage", "coverage", "first and last date with data"),
    ("fx_on(d)", "fx_on(DATE '2026-05-31')", "rate = USD per one unit of the currency on d, or on the last business day before it "
     "(weekends, holidays); divide a USD amount by it to get that currency"),
    ("price_on(d)", "price_on(DATE '2026-05-31')", "closing price per security on d, or on the last business day before it, in the security's currency"),
    ("holdings(d)", "holdings(DATE '2026-06-30')", "positions held at the close of date d; value, cost and unrealized_gain in the security's currency; "
     "value_usd at the rate of d; cost_usd at each buy's own rate; unrealized_gain_usd = value_usd - cost_usd"),
    ("cash(d)", "cash(DATE '2026-06-30')", "cash per account at the close of d, in the account's currency and in USD"),
    ("breakdown(d)", "breakdown(DATE '2026-06-30')", "USD value per account and asset_class (equity, bond, cash) at d"),
    ("account_value(d)", "account_value(DATE '2026-06-30')", "per account at d: securities_usd + cash_usd = total_usd"),
    ("modified_dietz(start, end)", "modified_dietz(DATE '2026-04-01', DATE '2026-06-30')", "Modified Dietz return in USD per scope: each account_id, each owner, and 'ALL'; excludes deposits and withdrawals; period_end is the end actually used"),
    ("dividend_yield(start, end)", "dividend_yield(DATE '2026-04-01', DATE '2026-06-30')", "per security held in the period: dividends_usd / avg_value_usd = yield_pct (not annualized); period_end is the end actually used"),
]

EXAMPLES = [
    {
        "question": "What was the market value of Tomas Novak's accounts on 2026-05-15?",
        "sql": "SELECT sum(securities_usd) AS securities_usd, sum(cash_usd) AS cash_usd, sum(total_usd) AS total_usd "
               "FROM account_value(DATE '2026-05-15') WHERE owner = 'Tomas Novak'",
        "answer_column": "securities_usd",
    },
    {
        "question": "What percentage of the whole portfolio was in bonds on 2026-03-13?",
        "sql": "SELECT sum(CASE WHEN asset_class = 'bond' THEN value_usd ELSE 0 END) "
               "/ sum(CASE WHEN asset_class <> 'cash' THEN value_usd ELSE 0 END) * 100 AS bond_share_of_securities_pct, "
               "sum(CASE WHEN asset_class = 'bond' THEN value_usd ELSE 0 END) / sum(value_usd) * 100 AS bond_share_pct "
               "FROM breakdown(DATE '2026-03-13')",
        "answer_column": "bond_share_of_securities_pct",
    },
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
        "question": "What was ACC-2 worth in pounds on 2026-03-31?",
        "sql": "SELECT v.account_id, v.total_usd / f.rate AS total_gbp FROM account_value(DATE '2026-03-31') v, "
               "fx_on(DATE '2026-03-31') f WHERE v.account_id = 'ACC-2' AND f.currency = 'GBP'",
        "answer_column": "total_gbp",
    },
    {
        "question": "What was EU2's closing price on 2026-04-30?",
        "sql": "SELECT s.currency, p.price FROM price_on(DATE '2026-04-30') p JOIN securities s USING (security_id) "
               "WHERE p.security_id = 'EU2'",
        "answer_column": "price",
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
- "Today", "now" and "latest" mean {LAST_DATE}; say "as of {LAST_DATE}" in the explanation. "Last quarter" means Q3 2026, the latest complete quarter. "Last month" means November 2026, the latest complete month. "2026" or "this year" means 2026-01-01 to {LAST_DATE}.
- Weekend and holiday dates inside the data are valid: the macros use the last business day on or before them.
- A value on a date outside {FIRST_DATE} to {LAST_DATE} cannot be answered. A period that runs past {LAST_DATE} is measured to
  {LAST_DATE}: select period_end so the end used is shown. A period starting before 2026-01-01 cannot be answered.
- Use the question's own dates. A period from January 1 starts at DATE '2026-01-01', which is valid (accounts were
  empty before {FIRST_DATE}): do not move it to {FIRST_DATE}. prices_clean and fx_rates hold business days only, so
  for a price or rate on a date use price_on(d) or fx_on(d), which take the last business day on or before d.
- "My portfolio", "total" and "all accounts" mean all four accounts unless an account or owner is named.
- A named owner's figure is one combined number for all of that owner's accounts,
  except local-currency amounts, which group by currency: sum over their accounts (txn_clean has no owner column,
  so join accounts), and for a return read the modified_dietz row with scope = the owner's name. List each account
  only when asked.
- A portfolio, owner or account value comes from account_value(d): select securities_usd, cash_usd and total_usd together,
  under those names. "Market value" = units x price x FX, securities only: answer_column securities_usd, unless the question
  asks for cash in: then total_usd. Any other value or worth = securities + cash: answer_column total_usd, unless the
  question leaves cash out: then securities_usd. When another currency is asked, convert the column this rule picks
  (securities_usd for market value) and answer with that.
  A question asks for cash in only when it names cash ("including cash", "with cash", "plus cash"). "Total", "all
  accounts", "whole", "combined" and "portfolio" do not: "total market value" answers with securities_usd.
- A share of the portfolio for any asset class (equity, bond or cash) comes from the breakdown(d) rows in scope.
  breakdown(d) already has the cash rows: never add cash(d) to it, and never use holdings(d) alone for an asset-class share.
  Cash: cash value_usd / sum(value_usd) x 100, as cash_share_pct.
  Equity or bond: select its share of securities only (class / (equity + bond) x 100), as equity_share_of_securities_pct
  or bond_share_of_securities_pct, and its share with cash (class / sum(value_usd) x 100), as equity_share_pct or bond_share_pct.
  A security's share = its holdings(d) value_usd summed over the accounts in scope / sum(holdings(d) value_usd)
  over the same accounts x 100, as security_share_of_securities_pct, and also / sum(breakdown(d) value_usd) over the
  same accounts x 100, as security_share_pct: one row (for the whole portfolio, all accounts).
  Sum a class or a security as sum(CASE WHEN ... THEN value_usd ELSE 0 END): one not held is a 0 share, not missing.
  For an equity, bond or security share, answer with the share of securities only, unless the question names cash
  (as for values): then the share with cash. "The total portfolio" or "the whole portfolio" does not name cash.
- Returns use modified_dietz(start, end); it already excludes deposits and withdrawals. Answer with its return_pct as it
  is: never add, average or recompute return_pct across rows or from its parts. The dollar gain over the period is
  v_end_usd - v_start_usd - net_flow_usd from the same row.
  Returns are measured in USD only: for a return in another currency, reply
  {{"cannot_answer": "Returns are measured in USD only."}}
- Realized gains come from realized_gains: answer with gain_usd and also select gain_at_sale_fx_usd, so both readings show;
  when the security's own currency is asked, answer with gain (named gain_local, with currency).
  Unrealized gains come from holdings(d) (unrealized_gain_usd, or unrealized_gain in the security's own currency).
- Fees, dividends, interest, deposits and withdrawals come from txn_clean filtered by type; amounts are positive.
  The only type values are {", ".join(f"'{t}'" for t in TXN_TYPES)}.
  Fees by account group by account_id and currency, so the CHF fee T0127 shows as its own row with NULL fees_usd.
  A single fee total leaves T0127 out (it has no USD rate); the answer notes it.
- Dividend yield uses dividend_yield(start, end), pooled over every account holding the security;
  there is no per-account or whole-portfolio yield, so use cannot_answer for those. "The bond fund" is ambiguous: USBF and EUBF are both bond funds, so return both.
- Report amounts in USD unless the question asks for the account's own currency; then also select the currency column.
  USD amounts come from the _usd columns (amount_usd), never from amount, which is in the transaction's own currency
  (the currency column).
  A price, cost or gain in the security's own currency is shown with it: select currency beside it
  (lots, realized_gains and holdings(d) have it; join securities for price_on(d)).
  Sum local-currency amounts per currency (GROUP BY currency): never add amounts in different currencies (T0127 is a
  CHF fee in ACC-3, a EUR account). To convert, USD into EUR or GBP: divide by the rate; EUR or GBP into USD: multiply.
- For a single total ("all", "total", one account's figure), return one row with no GROUP BY,
  except local-currency amounts, which group by currency.
  Return one row per account, owner, security or sale only when the question asks "by", "each", "every", "per" or "which",
  and then select that id column (account_id, owner, security_id, txn_id or scope) next to the answer.
- Name USD amount columns ending in _usd and percentage columns ending in _pct, in percent points (x 100: 12.5 means 12.5%).
  Name local-currency amount columns ending in _local and select currency beside them (GROUP BY currency); name a
  converted amount after its currency (total_eur, total_gbp).
  Do not round; code formats the numbers.
- Never wrap an answer in coalesce(..., 0): a missing value must stay NULL.
- Do not use current_date, now() or today().
- Use cannot_answer when the question needs a date or a whole period outside the data
  (a period that only runs past {LAST_DATE} is answered to {LAST_DATE}), an account, security or currency that does not exist,
  outside facts (benchmarks, taxes, forecasts, news), or asks to change data. Never guess.

EXAMPLES
{examples}"""


SYSTEM_PROMPT = _build_prompt()

THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S | re.I)
# A string literal (group 1) or a comment. Checks read the SQL without comments, and the code checks without literals.
DATE_LITERAL = re.compile(r"'(\d{4}-\d{2}-\d{2})'")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}$")
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
CLOCK = re.compile(r"\b(current_date|current_time|current_timestamp|current_localtime|current_localtimestamp|localtime|localtimestamp)\b"
                   r"|\b(today|now|get_current_date|get_current_time|get_current_timestamp|transaction_timestamp)\"?\s*\(", re.I)
ALLOWED_DIGITS = re.compile(
    r"\d{4}-\d{2}-\d{2}|\bQ[1-4]\b|\bH[12]\b|\bACC-\d+\b|\bT\d{4}\b"
    r"|S&P 500\b|\b(?:FTSE 100|FTSE 250|Nasdaq 100|Euro Stoxx 50|DAX 40|CAC 40|Nikkei 225)\b|\b(?:"
    + "|".join(re.escape(s) for s, *_ in SECURITIES) + r")\b",
    re.I,
)


# Every answer must read the data: FROM or JOIN one of the objects, or call data_first()/data_last(). A SELECT of
# typed-in figures would pass for a computed answer, and a bare name could be a column alias ("13500 AS cash").
# query('...') runs SQL these checks never see (today() got through); duckdb_settings() shows home and temp paths.
OTHER_SQL = re.compile(r'\b(?:(?:query|query_table|json_execute_serialized_sql|current_setting)"?\s*\(|(?:pragma|pg|duckdb)_\w+)', re.I)
DATA_READ = re.compile(r'\b(?:from|join|lateral)\s+(?:"?main"?\.)?"?(?:'
                       + "|".join(sorted({sig.split("(")[0] for sig, *_ in OBJECTS} | {"fx_on", "price_on"}))
                       + r")\b|\bdata_(?:first|last)\s*\(", re.I)
# Lists, structs, maps, unions, blobs and bit strings can be huge, and are converted whole when fetched.
NESTED = re.compile(r"\]$|^(?:STRUCT|MAP|UNION)\(|^(?:BLOB|BIT|VARIANT)$")
# An FX rate under another name: eur_usd, gbpusd, eur_to_usd, usd_per_eur.
CURRENCY_CODES = ("usd", "eur", "gbp", "chf")
FX_PAIR = re.compile(r"(?:usd|eur|gbp|chf)_?(?:(?:to|per)_)?(?:usd|eur|gbp|chf)")


def strip_sql(sql, literal):
    """sql with each comment made a space and each string literal passed through literal(), as DuckDB's own tokenizer
    reads them: a regex misread $$...$$ and E'...' strings, and code hidden behind one got past the checks."""
    raw, tokens = sql.encode(), duckdb.tokenize(sql)  # token positions count bytes
    out, last = [], 0
    for (start, kind), (end, _) in zip(tokens, tokens[1:] + [(len(raw), None)]):
        if kind in (duckdb.token_type.comment, duckdb.token_type.string_const):
            end = start + len(raw[start:end].rstrip())
            out += [raw[last:start].decode(), " " if kind == duckdb.token_type.comment else literal(raw[start:end].decode())]
            last = end
    return "".join(out) + raw[last:].decode()


def without_comments(sql):
    return strip_sql(sql, lambda s: s)


def code_only(sql):
    return strip_sql(sql, lambda s: "''")


def parse_reply(text):
    """First JSON object in the reply that has a sql or a cannot_answer key."""
    text = THINK_BLOCK.sub("", text or "")
    decoder = json.JSONDecoder()
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        try:
            obj, _ = decoder.raw_decode(text, start)
        except ValueError:
            continue
        if isinstance(obj, dict) and ("sql" in obj or "cannot_answer" in obj):  # a "\ud800" escape would break the UTF-8 reply
            return {k: v.encode("utf-8", "replace").decode() if isinstance(v, str) else v for k, v in obj.items()}
    raise ValueError('Reply with one JSON object: {"sql", "answer_column", "explanation"} or {"cannot_answer": "..."}.')


def check_sql(sql):
    """Allow exactly one read-only SELECT, as DuckDB's own parser reads it. A syntax error raises duckdb.ParserException."""
    statements = duckdb.extract_statements(sql)
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise ValueError("Send exactly one SELECT (or WITH ... SELECT) statement.")
    code = code_only(sql)
    if CLOCK.search(code):
        raise ValueError(f"Do not use the current date or time; the latest data date is DATE '{LAST_DATE}'.")
    if OTHER_SQL.search(code):
        raise ValueError("Do not use query(), query_table(), json_execute_serialized_sql(), current_setting(), or any "
                         "pragma_, pg_ or duckdb_ function or view; read the data objects in the prompt.")
    if not DATA_READ.search(code):
        raise ValueError("Read the answer from the data objects in the prompt; do not type figures into the SQL.")
    return sql.strip()


def json_safe(value):
    if isinstance(value, decimal.Decimal):
        value = float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return value if len(value) <= MAX_TEXT else value[:MAX_TEXT] + "…"
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return json_safe(str(value))  # intervals, UUIDs and the like, cut like any text


def run_sql(sql):
    """Run one query with a time limit. Returns (columns, rows, truncated) with JSON-safe cells."""
    cursor = CON.cursor()
    timer = threading.Timer(TIMEOUT_SECONDS, cursor.interrupt)
    timer.start()
    try:
        cursor.execute(sql)
        columns = [d[0] for d in cursor.description]
        odd = [d[0] for d in cursor.description if NESTED.search(str(d[1]))]
        if odd:  # refused before fetching: a 5M-element list would otherwise be converted whole
            raise ValueError(f"Select plain values (numbers, text, dates), not lists, structs or binary data: {', '.join(odd)}.")
        rows = cursor.fetchmany(MAX_ROWS + 1)
    except duckdb.InterruptException:
        raise ValueError("query timed out") from None
    except OverflowError:  # INTERVAL 100000000 YEAR fails in the fetch, not in DuckDB
        raise ValueError("A value is too large to show; select plain numbers, text or dates.") from None
    finally:
        timer.cancel()
        cursor.close()
    return columns, [[json_safe(v) for v in row] for row in rows[:MAX_ROWS]], len(rows) > MAX_ROWS


# A value read through an FX rate: only then can an _eur/_gbp/_chf column hold a currency other than the row's own.
FX_READ = re.compile(r"\bfx_(?:on|rates)\b", re.I)


# A value or a share is shown both ways; the model's answer column (from the prompt rules) leads:
# "market value" with securities only, as the brief defines it, "worth" with cash too.
# answer column -> (the other reading's column, its label in the answer)
OTHER_READING = {"securities_usd": ("total_usd", "with cash"), "total_usd": ("securities_usd", "securities only"),
                 "equity_share_of_securities_pct": ("equity_share_pct", "with cash"),
                 "equity_share_pct": ("equity_share_of_securities_pct", "securities only"),
                 "bond_share_of_securities_pct": ("bond_share_pct", "with cash"),
                 "bond_share_pct": ("bond_share_of_securities_pct", "securities only"),
                 "security_share_of_securities_pct": ("security_share_pct", "with cash"),
                 "security_share_pct": ("security_share_of_securities_pct", "securities only")}


def has_unit(column):
    return column.lower()[-4:] in ("_usd", "_eur", "_gbp", "_chf", "_pct")


def format_value(value, column, unit=True, usd_return=False):
    if value is None:
        return "n/a"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    name = column.lower()
    words = name.split("_")
    pair = FX_PAIR.fullmatch(name) or (words[0] == "fx" and all(w in CURRENCY_CODES for w in words[1:]))
    is_rate = "rate" in words or (pair and abs(value) < 10)  # every rate here is 0.7 to 1.4; gbp_usd = 142,583.91 is an amount
    if is_rate and not name.endswith("_pct"):  # an FX rate such as EURUSD 1.0632, not an amount
        return f"{value:,.4f}"
    text = f"{value:,}" if isinstance(value, int) else f"{value:,.2f}"
    if unit and name[-4:] in ("_usd", "_eur", "_gbp", "_chf"):  # the model's stated unit; local sums are named _local
        return f"{text} {name[-3:].upper()}"
    if column.lower().endswith("_pct"):  # a Modified Dietz return is in USD: ACC-3 made 1.76% in USD and lost 1.13% in EUR
        return text + ("% in USD" if usd_return and "return" in name and not set(words) & {"eur", "gbp", "chf"} else "%")
    return text


def row_labels(columns, rows, i, unit=True, picked=False, usd_return=False):
    """What names each row, e.g. "ACC-3", "ACC-3 CHF" or "ACC-2 2026-01-07": its id and date columns, else its other
    text. A period_start or period_end date only echoes the question. In a list, a column with the same value in every row names
    nothing and is left out; a single row's scope 'ALL' (the whole portfolio) is left out too."""
    single = len(rows) == 1
    own_unit = unit and has_unit(columns[i])
    beside = {OTHER_READING.get(columns[i].lower(), (None,))[0]}  # shown beside the figure, not as its name
    if columns[i].lower() in ("securities_usd", "total_usd"):
        beside.add("cash_usd")  # selected with every value, as the prompt asks
    keep = [j for j in range(len(columns)) if j != i and columns[j].lower() not in beside
            and not (single and own_unit and not picked and columns[j].lower() == "currency")  # "EUR: 3,076.56 USD" misleads
            and (single or len({row[j] for row in rows}) > 1
                 or (columns[j].lower() == "currency" and not own_unit))]  # "2 GBP: 80.57": the only unit there

    def names_row(j, v):
        if isinstance(v, str) and ISO_DATE.match(v):
            return columns[j].lower() not in ("period_start", "period_end")
        return columns[j].lower().endswith("_id") or columns[j].lower() in ("scope", "currency", "asset_class", "type")

    labels = []
    for row in rows:
        cells = [(j, row[j]) for j in keep if row[j] is not None and not (single and columns[j].lower() == "scope" and row[j] == "ALL")]
        ids = [str(v) for j, v in cells if names_row(j, v)]
        texts = [v for j, v in cells if isinstance(v, str) and not ISO_DATE.match(v)]
        figures = [] if single else [format_value(v, columns[j], usd_return=usd_return) for j, v in cells][:1]
        labels.append(" ".join(ids or texts or figures))
    if not single and len(set(labels)) < len(labels):  # two levels (owner and quarter): name every column that varies
        labels = [" ".join(format_value(row[j], columns[j], usd_return=usd_return) for j in keep if row[j] is not None) for row in rows]
    return labels


def format_answer(columns, rows, column, truncated, sql="", limit=10):
    i = columns.index(column)
    shown = rows[:limit]
    parts = []
    name = column.lower()
    currencies = {str(row[k]).lower() for row in rows for k, c in enumerate(columns) if c.lower() == "currency"}
    # fees_eur beside a CHF row, with no FX rate read, is a local sum named after the account, not euros
    unit = name[-4:] not in ("_eur", "_gbp", "_chf") or not currencies - {name[-3:]} or bool(FX_READ.search(code_only(sql)))
    code = code_only(sql)
    usd_return = bool(re.search(r"\bmodified_dietz\s*\(", code, re.I)) and not re.search(r"\bprice", code, re.I)  # a price change is local
    picked = bool(re.search(r"\b(?:limit|qualify|arg_min|arg_max|min_by|max_by)\b", code, re.I))  # "which currency..."
    labels = row_labels(columns, shown, i, unit, picked, usd_return)
    # one named security's own price, cost or gain: "52.90 EUR", though the model left the currency out (groq did, rule or not)
    named = set(re.findall(r"'([^']*)'", without_comments(sql))) & SECURITY_CURRENCY.keys()
    local = (SECURITY_CURRENCY[min(named)] if len(named) == 1 and "currency" not in [c.lower() for c in columns]
             and not has_unit(column) and re.search(r"price|close|cost|gain|value|proceeds", name)
             and not re.search(r"_(?:usd|eur|gbp|chf)\b", code, re.I) and not FX_READ.search(code) else None)
    other, other_label = OTHER_READING.get(name, (None, None))
    j = next((k for k, c in enumerate(columns) if c.lower() == other), None)
    for row, label in zip(shown, labels):
        text = format_value(row[i], column, unit, usd_return) + (f" {local}" if local and isinstance(row[i], float) else "")
        if j is not None:  # "631,818.64 USD (with cash: 1,011,411.53 USD)"
            text += f" ({other_label}: {format_value(row[j], columns[j], unit, usd_return)})"
        # A text answer (an id) comes first: "ACC-4: -8.17%"; a figure comes after its name: "ACC-3: 1.76%".
        parts.append((f"{text}: {label}" if isinstance(row[i], str) else f"{label}: {text}") if label else text)
    answer = "; ".join(parts)
    if len(rows) > len(shown):
        answer += f" … ({'more than ' + str(MAX_ROWS) if truncated else len(rows)} rows)"
    ends = {row[j] for row in rows for j, c in enumerate(columns) if c.lower() == "period_end"} - {None}
    # "interest in Q4 2026" summed to 2026-12-31 with no period_end column: the data stops at 2026-11-30 all the same
    period_sql = re.sub(r"\b(?:fx_on|price_on)\s*\(\s*(?:DATE\s*)?'[^']*'\s*\)", "", without_comments(sql), flags=re.I)
    past = not ends and max(DATE_LITERAL.findall(period_sql), default="") >= str(LAST_DATE)
    if past or str(LAST_DATE) in ends:  # "Q4 2026" was cut short at the data end, or ran to it
        if past or len(ends) == 1:
            note = f"(measured to {LAST_DATE}, the last day of data)"
        else:
            j = [c.lower() for c in columns].index("period_end")
            cut = [label for row, label in zip(shown, labels) if row[j] == str(LAST_DATE)]
            if cut and all(cut) and len(rows) <= len(shown):  # every row ending then is shown, with a name
                note = f"({', '.join(cut)} measured to {LAST_DATE}, the last day of data)"
            else:
                note = f"(rows ending {LAST_DATE} are measured to the last day of data)"
        answer += ("; " if len(rows) > 1 else " ") + note  # its own list item on the page, not part of the last row
    return answer


@cache
def unrated():
    """Transactions with no USD rate (the CHF fee T0127), as an answer names them: "fee T0127, CHF 31.47"."""
    rows = run_sql("SELECT txn_id, type, currency, amount FROM txn_clean WHERE amount_usd IS NULL ORDER BY txn_id")[1]
    return [f"{t.lower()} {i}, {c} {a:,.2f}" for i, t, c, a in rows]


# T0127 at the highest rate in the data: a real rate, so it cannot top a ranking or pass a threshold it never could
RATED = ("SELECT * REPLACE (coalesce(amount_usd, amount * (SELECT max(rate_to_usd) FROM main.fx_rates)) AS amount_usd, "
         "true AS convertible) FROM main.txn_clean")


def rerun(sql, column, txn_clean):
    """The answer as it would read, every row of it, with txn_clean swapped for the SELECT given (merged into the
    model's own WITH clause if it has one); None when the SQL cannot run that way."""
    code = without_comments(sql).strip()
    shadow = f"txn_clean AS ({txn_clean})"
    head = re.match(r"with\s+(?:recursive\s+)?", code, re.I)
    try:
        columns, rows, truncated = run_sql(f"{code[:head.end()]}{shadow}, {code[head.end():]}" if head else f"WITH {shadow} {code}")
        return format_answer(columns, rows, column, truncated, sql, limit=None)
    except Exception:  # ponytail: a probe that cannot run counts as no change, so no note
        return None


def rated_answer(columns, rows, column, truncated, sql):
    """The answer as if T0127 had a USD rate, or None when a rate would not change it. A USD sum skips T0127 without
    a word. The answers are compared as they read: every row, figures to the cent, labels and order (a ranking)."""
    if not unrated() or not re.search(r"\b(?:amount_usd|convertible)\b", code_only(sql), re.I):
        return None
    rated = rerun(sql, column, RATED)
    return None if rated is None or rated == format_answer(columns, rows, column, truncated, sql, limit=None) else rated


def left_out_note(columns, rows, column, truncated, sql):
    rated = rated_answer(columns, rows, column, truncated, sql)
    # the same whether T0127 is rated or gone: the answer is about the unrated rows themselves (their id, their count)
    if rated is None or rerun(sql, column, "SELECT * FROM main.txn_clean WHERE amount_usd IS NOT NULL") == rated:
        return ""
    return ("; " if len(rows) > 1 else " ") + f"(leaves out {' and '.join(unrated())}, which has no USD rate)"


def unrated_reason():
    """Why an answer that is only T0127 has no USD figure: "Fee T0127, CHF 31.47, has no USD rate." """
    items = " and ".join(unrated())
    return f"{items[0].upper()}{items[1:]}, {'has' if len(unrated()) == 1 else 'have'} no USD rate."


def clean_text(text, fallback, question=""):
    """The model's own words may name dates, ids and years from the question or the data, but no figures:
    those must come from the rows."""
    text = text.strip() if isinstance(text, str) else ""
    years = DATA_YEARS | set(YEAR.findall(question or ""))

    def has_figure(part):
        return re.search(r"\d", YEAR.sub(lambda m: "" if m.group() in years else m.group(), ALLOWED_DIGITS.sub("", part)))

    # A clause with a figure is dropped, not the whole text: "across all 4 accounts; T0127 is left out" keeps the note.
    return " ".join(p for p in re.split(r"(?<=[.;!?])\s+", text) if p and not has_figure(p)) or fallback


def empty_reason(sql, rows):
    """Why the answer column has no value: the row exists but its figure is missing (the CHF fee has no USD rate),
    the SQL's dates fall outside the data, or nothing matched inside it (no fees in Q1, no account ACC-9)."""
    # A figure beside the empty answer (the CHF fee's 31.47) means the row exists; ids, typed-in text and zero counts don't.
    if any(isinstance(v, (int, float)) and not isinstance(v, bool) and v != 0 for row in rows for v in row):
        return NO_DATA
    dates = DATE_LITERAL.findall(without_comments(sql))
    inside = not dates or (f"{FIRST_DATE.year}-01-01" <= min(dates) <= str(LAST_DATE) and max(dates) >= str(FIRST_DATE))
    return NO_MATCH if inside else OUTSIDE


def ask(question, config=None, on_step=lambda event: None):
    """on_step gets each step as it happens (model call, checked SQL, rows, retry), so the page can show progress."""
    started = time.perf_counter()
    question = question.encode("utf-8", "replace").decode()  # a lone surrogate (broken pasted text) would break the JSON reply
    names = available()
    default = os.getenv("DEFAULT_CONFIG")
    config = config or (default if default in names else next(iter(names), None))
    result = {
        "question": question, "config": config, "refused": False, "reason": None, "error": None,
        "answer": None, "explanation": None, "answer_column": None, "sql": None, "columns": [], "rows": [],
        "truncated": False, "latency_ms": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": None, "attempts": 0,
    }
    messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": question}]
    for attempt in range(1, MAX_CALLS + 1):
        if attempt > 1 and time.perf_counter() - started > DEADLINE_SECONDS:
            result["error"] = f"Stopped at the {DEADLINE_SECONDS} s time limit. Last error: {result['error']}"
            break
        on_step({"step": "model", "attempt": attempt, "config": config})
        reply = complete(config, messages)
        result["attempts"] = attempt
        result["tokens_in"] += reply.get("tokens_in") or 0
        result["tokens_out"] += reply.get("tokens_out") or 0
        if reply.get("cost_usd") is not None:
            result["cost_usd"] = (result["cost_usd"] or 0) + reply["cost_usd"]
        try:
            obj = parse_reply(reply["text"])
            reason = obj.get("cannot_answer")
            if reason and str(reason).strip():  # null, "" or false next to a sql means the model can answer
                result.update(refused=True, reason=clean_text(reason, NO_DATA, question), sql=None, error=None)
                break
            if not isinstance(obj.get("sql"), str) or not obj["sql"].strip():
                raise ValueError('Reply with a "sql" string, or a non-empty "cannot_answer" reason.')
            result["sql"] = obj["sql"]
            sql = check_sql(result["sql"])
            result["sql"] = sql
            on_step({"step": "sql", "attempt": attempt, "sql": sql})
            columns, rows, truncated = run_sql(sql)
            on_step({"step": "rows", "count": len(rows), "truncated": truncated})
            wanted = str(obj.get("answer_column") or "").lower()
            column = next((c for c in columns if c.lower() == wanted), None)
            if column is None:
                raise ValueError(f"answer_column {obj.get('answer_column')!r} is not one of the result columns {columns}.")
            other = OTHER_READING.get(column.lower(), (None,))[0]
            # a value pair comes from account_value; a total_usd summed over holdings has no cash reading
            source = "account_value" if column.lower() in ("securities_usd", "total_usd") else "breakdown|holdings"
            if (other and other not in [c.lower() for c in columns] and attempt < MAX_CALLS  # the last call, or past the time limit, answers with one
                    and time.perf_counter() - started <= DEADLINE_SECONDS
                    and re.search(rf"\b(?:{source})\s*\(", code_only(sql), re.I)):
                raise ValueError(f"Also select {other} beside {column}, so the answer shows both readings.")
            k = next((k for k, c in enumerate(columns) if c.lower() == other), None)
            i = columns.index(column)
            if k is not None and all(row[i] is None for row in rows):
                column = columns[k]  # a share of an account that held only cash: 0.00% with cash, none of securities
        except (ValueError, duckdb.Error) as e:
            result["error"] = str(e)
            on_step({"step": "retry", "attempt": attempt, "reason": str(e)})
            messages += [
                {"role": "assistant", "content": reply["text"] or "(empty reply)"},
                {"role": "user", "content": f"That failed: {e}\nReply again with corrected JSON only."},
            ]
            continue
        result.update(columns=columns, rows=rows, truncated=truncated, answer_column=column, error=None)
        i = columns.index(column)
        if all(row[i] is None for row in rows):  # also true when there are no rows
            result.update(refused=True, reason=unrated_reason() if rated_answer(columns, rows, column, truncated, sql) is not None
                          else empty_reason(sql, rows))
        else:
            result["answer"] = format_answer(columns, rows, column, truncated, sql) + left_out_note(columns, rows, column, truncated, sql)
            result["explanation"] = clean_text(obj.get("explanation"), FALLBACK_EXPLANATION, question) + COVERAGE_NOTE
        break
    result["latency_ms"] = round((time.perf_counter() - started) * 1000)
    return result
