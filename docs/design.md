# Ask My Portfolio agent: design

Status: draft for approval · 2026-12-15 · Atrean take-home A

## 1. Intent

Build an agent that answers plain-English questions about an investment portfolio with numbers a
user can trust and check. It is a hiring take-home. Atrean will compare our numbers with their own
calculation, read the code and README, and then ask for a small change live on a 20-minute call.
The brief is in `docs/brief.md`; its six required questions and four README analyses are the spec.

So two things matter more than features:

- **Correct numbers**, with every assumption written down.
- **Small, plain code** that its author can explain and change live.

## 2. Goals, non-goals, anti-goals

**Goals**

1. Agent (Python): question → SQL → run → number plus a one-line explanation.
2. All arithmetic in SQL or Python. The language model never computes or types a number.
3. The agent says "the data can't answer this" instead of guessing.
4. Web app: React page plus a small Python API. Shows the answer, the SQL that ran, and the rows.
5. Eval harness: 28 questions with independently computed expected answers. Reports accuracy,
   latency and cost per question for two or more models, at least one open-source. One command.
6. README with the four written analyses, setup in 5 commands or fewer, and a `.env.example`.
7. AI chat logs in `/ai-logs`. Git history with a commit per build step.

**Non-goals**

Login or per-user data, multi-turn chat, charts, token-by-token streaming, caching, deployment, voice. (The page does stream the agent's steps: model call, checked SQL, rows, retries.)

**Anti-goals (these make it a failure even if it runs)**

- The model doing arithmetic, or a number in the answer that is not in the result rows.
- A guess presented as an answer.
- Expected eval answers that come from the agent's own code.
- A framework (LangChain and similar) that hides the logic from the person presenting it.

## 3. Constraints

- No Anthropic key. Models come from the free tiers of **Google Gemini**, **Groq** and
  **OpenRouter**. Free tiers have rate limits, so the eval run must wait and retry.
- Machine: Python 3.12, Node 24, GNU Make, git. `duckdb` and `pandas` are not installed yet.
- Deadline 2026-12-20. Brief says about 5 hours; time actually spent is reported honestly.
- Never commit API keys.

## 4. Approaches considered

| Approach | Trade-off |
|---|---|
| 1. Raw text-to-SQL on the five CSVs | Least code. The model must get Modified Dietz, average cost and the data fixes right every time. Unreliable, more so on open-source models. |
| **2. Tested SQL views plus model-written SQL (chosen)** | The hard finance math and the data fixes live in views we test and hand-check. The model writes short SQL over them. Meets "writes SQL". |
| 3. Fixed Python tools, model only picks one | Most accurate, but the model writes no SQL, which the brief asks for, and it cannot answer questions we did not predict. |

Chosen: approach 2, picked by the user on 2026-12-15. It is also Atrean's own product idea: no
language model doing the financial math.

## 5. Architecture

```
Question
   ▼
LLM  (prompt: view schemas, rules, data coverage dates)
   ▼  JSON: {sql, answer_column, explanation}  or  {cannot_answer: reason}
DuckDB, read-only, one SELECT statement
   │  SQL error → error text goes back to the LLM, at most 2 retries
   ▼
Rows → code builds the answer from the rows, adds the LLM's explanation
   ▼
FastAPI  POST /ask  →  React page: answer · SQL · rows
```

### 5.1 Repo layout

```
data/              the five CSVs, unchanged
agent/db.py        load CSVs into DuckDB, build views, compute realized gains
agent/views.sql    the cleaned views and finance macros
agent/agent.py     question → LLM → SQL → rows → answer
agent/llm.py       one OpenAI-compatible client, provider chosen by config
api.py             FastAPI app with POST /ask
web/               Vite + React, one page
evals/questions.json   the 28 questions
evals/expected.py      independent pandas calculation → expected.json
evals/run.py           runs every model config → RESULTS.md
tests/             checks of the views against hand-computed values
ai-logs/  README.md  .env.example  Makefile  requirements.txt
```

### 5.2 Data layer

Built once at startup into a DuckDB file, then opened read-only for the agent.

| Object | What it gives |
|---|---|
| `prices_clean` | Prices with GB1 divided by 100 (pence to pounds). |
| `txn_clean` | Transactions with the amount in USD and a `convertible` flag (false for the CHF fee). Fees, dividends, interest, deposits and withdrawals are read from here by `type`. |
| `lots` | One row per buy or sell with running units and average cost, built in Python. |
| `holdings(d)` | Per account and security on date `d`: units, cost, price, value and unrealized gain. |
| `cash(d)` | Cash per account in its own currency up to date `d`. |
| `account_value(d)` | Per account: securities, cash and total, in USD. |
| `breakdown(d)` | Per account and asset class (equity, bond, cash): value in USD. Only classes held have a row; the prompt sums a class or security with `CASE ... ELSE 0`, so one not held is a 0.00% share, while no rows at all (outside the data) still refuses. |
| `modified_dietz(start, end)` | Return per account, per owner, and for all accounts together. |
| `realized_gains` | One row per sale: proceeds, average cost, gain, in local currency and USD. |
| `positions_daily` | Per account, security and business day: units held and value in USD. |
| `dividend_yield(start, end)` | Per security: dividends received, average daily value held, and the yield. |

Rules the views follow:

- **The raw `prices` and `transactions` tables are dropped** once `prices_clean` and `txn_clean` are
  built from them. No query can reach the uncleaned data, so none can return GB1's pence prices.
- **Price and FX on a date** use the last row on or before that date, so weekend dates work.
- **Values** convert at the FX rate of the valuation date. **Transactions** convert at the FX rate
  of the transaction date.
- **Cash** = deposits − withdrawals − buys + sells + dividends + interest − fees.
- **Realized gain** uses average cost, computed in Python at load time because average cost
  depends on the order of trades. It handles a buy after a sell even though this data has none.

### 5.3 Agent

- One LLM call per question, plus a retry if the SQL fails, or if a value or share answer left out its other reading (the last of 3 calls, or one past the 90 s time limit, answers with one reading). A send-back drops the first answer: if the next call hits a provider error, the question gets no answer. Temperature 0.
- The prompt holds the view schemas, the rules in section 6, and the data coverage dates. It never
  holds transaction, price or FX rows; it does list the 4 accounts and 10 securities so names resolve.
  Its worked examples never reuse an eval question, so the eval is not leaked.
- The model returns JSON only. `answer_column` names the column holding the headline number.
- **The answer shown to the user is built by code** from the result rows: the value in
  `answer_column`, formatted, plus the model's one-line explanation of the method.
- **Model-written text is checked in code.** Dates, years, quarters and ids are allowed. A sentence or
  clause with any other digit is dropped; if nothing is left, a fixed line is shown instead.
- Code appends the fixed note "Data covers 2026-01-02 to 2026-11-30" to every answer.
- Percentages come back as percent with 2 decimals in a column ending `_pct`.
- Amounts: a column ending `_usd` shows USD. `_eur`, `_gbp` or `_chf` shows that unit only when the SQL reads an FX
  rate or every row is in that currency, so a local sum misnamed `fees_eur` beside a CHF row never shows the CHF fee as euros.
  Local-currency amounts end `_local` and keep their currency in the row label ("2 GBP: 80.57"). A Modified Dietz
  return says "in USD" ("ACC-3: 1.76% in USD"); a price change the model computes itself does not, nor does any return in a
  query that reads prices or a return column named for another currency.
  A price, cost or gain of one named security, with nothing converted, shows that security's currency ("52.90 EUR").

**Refusals, two layers**

1. The model returns `cannot_answer` with a reason when the question is outside the data: dates
   outside 2026-01-02 to 2026-11-30, securities or currencies not in the data, anything needing
   outside facts such as a benchmark or tax rules.
2. If the SQL returns no rows, or a NULL answer in every row, code picks the reply from the SQL's dates:
   "The data covers only 2026-01-02 to 2026-11-30." when they fall outside the data, "No matching records
   in the data." when nothing matched inside it (fees in Q1, account ACC-9), "Fee T0127, CHF 31.47, has
   no USD rate." when the missing figure is that fee's, and "The data can't answer this." when the rows
   exist but the figure is missing for another reason. A NULL in only some rows is shown as `n/a` (the
   unconverted CHF fee).

**SQL safety** (the SQL comes from a model, so it is untrusted input)

- Read-only connection, external file access switched off, and no extension installs, extension auto-loads or
  persistent secrets, whose errors would name folders in the user's home. One thread, so the same query returns its
  rows in the same order every time (with more threads a GROUP BY came back in a different order from run to run).
- One statement, which DuckDB's own parser must classify as a SELECT (so `WITH`, `FROM`-first and a
  trailing comment all pass), reading at least one data object and not the real clock. The checks read
  past string literals and comments with DuckDB's own tokenizer, so code cannot hide in a `$$...$$` or
  `E'...'` string.
- Row cap of 200 and a query timeout.

### 5.4 API and web page

- `POST /ask {question, config?}` returns `{answer, explanation, sql, columns, rows, refused, reason,
  error, latency_ms, tokens_in, tokens_out, cost_usd, attempts}`. `GET /configs` lists the models
  that have a key, for a dropdown on the page.
- One React page: question box, a few example questions to click, then the answer, the SQL, and
  the rows as a table. Loading and error states. No routing, no state library.

```
┌──────────────────────────────────────────────────────────┐
│ Ask My Portfolio                                         │
│ [ What was the total market value on 2026-09-30?  ] [Ask]│
│ Try: fees by account · Q3 returns · realized gains       │
├──────────────────────────────────────────────────────────┤
│ Answer      <number> USD                                 │
│             <one-line explanation of the method>         │
│ SQL         SELECT ... FROM account_value(...)           │
│ Rows used   account | securities_usd | cash_usd | total  │
└──────────────────────────────────────────────────────────┘
```

### 5.5 Models

All three providers offer an OpenAI-compatible endpoint, so `llm.py` is one client with a small
table of provider → base URL, key variable, model name.

| Config | Provider | Kind |
|---|---|---|
| A | Google Gemini, free tier | closed model |
| B | Groq, free tier | open-source model (Llama or Qwen family) |
| C (if rate limits allow) | OpenRouter, free tier | a second open-source model |

The first build step lists the models each key can actually use and picks from that list. Model
names and prices are not assumed in this document.

The user creates the three free keys and puts them in `.env`. A and B are required. If a free
quota cannot finish the eval run, the fallback is the brief's offer: ask Atrean for a key.

### 5.6 Eval harness

- `evals/expected.py` reads the raw CSVs with pandas and applies its own copy of the data fixes.
  It imports nothing from `agent/`. It writes `expected.json`.
- 28 questions in these groups:

| Group | Count | Example |
|---|---|---|
| Required by the brief | 6 | the six listed questions |
| Valuation | 4 | one account, a weekend date, by owner, by currency |
| Returns | 3 | the whole portfolio in Q3 and year to date, one account in Q2 |
| Income and flows | 4 | dividends by security, interest by account, total deposits |
| Gains | 3 | realized by security, unrealized on a date |
| Unanswerable | 4 | a 2025 date, December 2026, a benchmark comparison, tax owed |
| Ambiguous | 1 | "the bond fund" when there are two |
| Edge cases | 3 | a month with no data, an account that does not exist, an instruction disguised as a question |

- Scoring by answer type: a number within 0.01 (no relative tolerance); a labelled set where every label matches;
  a label such as an account id; or a refusal.
- Per question and per config: correct or not, latency, tokens in and out, cost.
- **Cost on a free tier is $0 billed.** The table reports tokens and the cost at the provider's
  published paid price where one exists, looked up at build time.
- `make eval` runs every config in order, waits and retries on rate limits, and writes
  `evals/RESULTS.md` with the comparison table. The README copies that table.

## 6. Finance definitions and assumptions

Each of these is a call made in this design and is reported in the README.

| Topic | Decision |
|---|---|
| Account value | "Market value" is securities only, as the brief's primer defines it (units × price × FX). Any other value or worth is securities plus cash. The answer shows the other reading beside it, added by code (`OTHER_READING`). The prompt picks which reading comes first; code only adds the other one and sends back a query that left it out. Code once chose the first reading from the question's wording; three review rounds kept finding wordings it got wrong, so the model's column, which matches its own ranking and explanation, leads. |
| Share of the portfolio | Owner's decision (2026-12-18): a share is built from market values, so it follows the brief's market value definition. Equity, bond or a single security: ÷ securities, with the share of securities + cash beside it; the prompt asks for the securities-only share first unless the question asks for cash in. Cash: ÷ (securities + cash), from `breakdown(d)`. |
| Modified Dietz | Start value is the close of the day before the period. `D` and `d_i` are calendar days counted from that day. Q3 2026: start 2026-06-30, end 2026-09-30, D = 92. Flows count at end of day. |
| Periods starting 2026-01-01 | Same rule, with a start value of 0: every account opens with its first deposit (2026-01-07 to 2026-01-12), so it was empty before. Year to date runs from 2025-12-31 to 2026-11-30, D = 334. Periods starting before 2026-01-01 are refused. |
| Cost of units sold | Average cost, as the brief states. Not FIFO. |
| Return currency | USD. Flows convert at the flow-date rate. The eval script also computes local-currency returns so the README can say whether the ranking changes. |
| Realized and unrealized gain in USD | USD cost basis: proceeds (or today's value) at that day's rate, minus the average cost in USD with each buy at its own date's rate, so a USD gain includes the currency move since purchase. The local gain × the sale-date rate stays available as `gain_at_sale_fx_usd` (13,737.81 for all 2026 sales, against 13,022.04). Chosen with the user after the code review. |
| Dividend yield | Dividends received in the period ÷ average daily market value of the holding over the days it was held in the period, both in USD, pooled over the accounts in scope. Not annualized. A per-unit yield is not used because per-unit dividends differ by account (see below). |
| "2026" | Year to date through 2026-11-30. The answer says so. |
| "My portfolio" | No login, so all four accounts unless an owner or account is named. |
| "Last quarter" | Relative to the last data date, 2026-11-30, so Q3 2026. |

**Data problems found and how they are handled**

| Problem | Handling |
|---|---|
| GB1 prices are in pence (close about 1354; trade T0046 at 13.54 per unit). GB2 is in pounds. | Divide GB1 prices by 100. |
| T0127 is a 31.47 CHF fee in ACC-3, a EUR account. No CHF rate exists. | Not converted. Left out of USD totals and of cash. Shown as its own row. A USD answer built from `amount_usd` or `convertible` that it could change says so: code reruns the SQL as if T0127 had the highest rate in the data and, if the answer reads differently (any row, figure, label or the order of a ranking), adds "(leaves out fee T0127, CHF 31.47, which has no USD rate)". An answer that reports the unrated rows themselves (their id, their count) gets no note: code also reruns the SQL without them, and an answer that reads the same with T0127 rated or gone was about them. Values and cash also leave the fee out, with no note. |
| "Bond fund's dividend yield in 2025": no 2025 data. | Refuse, and offer 2026 year to date. |
| "The bond fund": there are two, USBF and EUBF. | Answer for both. |
| The same security pays different dividends per unit in different accounts on the same day. US3 on 2026-03-16: 148.85 on 91 units in ACC-1 (1.636 each), 249.32 on 240 units in ACC-2 (1.039 each). | Dividends are taken as cash received per account. Yield is computed on the holding, not per unit. Reported in the README. |

## 7. Edge cases

Found by probing the built data layer on 2026-12-15 and by reading the design against likely inputs.
"Refusal" means one of the fixed replies in 5.3 or the model's own reason.

| Input or condition | Handling |
|---|---|
| Value on a date after 2026-11-30 (also 2030, also today's date) | Point-in-time macros return no rows → refusal. Was returning the stale November value. |
| Value on a date before 2026-01-02 | No rows → refusal. Was returning 0.00. |
| Weekend or holiday inside the data | Last price and FX rate on or before the date. |
| Period running past 2026-11-30 ("2026", "Q4") | Measured to 2026-11-30; the rows show the end date used and the answer says so. |
| Period entirely after the data, or reversed | No rows → refusal. Reversed was returning −11.14%. |
| Period starting before 2026-01-01 | No rows → refusal. Was returning 15.51%. |
| A return in EUR or GBP | Refused: "Returns are measured in USD only." |
| A Modified Dietz denominator at or below zero (large early withdrawals; not in this data) | No return → refusal. |
| Period starting 2026-01-01 | Start value 0; accounts open with their first deposit. |
| Period before an account is funded | Return is NULL → refusal for that scope. |
| Account, owner or security not in the data | No rows → "No matching records in the data." The prompt lists the valid ones. |
| Currency other than USD, EUR, GBP | Refusal. The CHF fee is shown as its own unconverted row. |
| A sum over nothing (fees in Q1) | NULL → "No matching records in the data." The prompt forbids turning NULL into 0. |
| Division by zero, NaN, infinity | Treated as NULL. |
| SQL reads the raw pence prices | Raw tables are dropped, so the query fails and the model retries on the clean table. |
| SQL that is not one read-only SELECT; file or environment access; `query()`, `query_table()`, `json_execute_serialized_sql()`, `current_setting()`, or any `pragma_`, `pg_` or `duckdb_` function or view | Rejected before running; the connection is read-only with external access off. |
| SQL uses the real clock (`current_date`) | Rejected; the model is told to use 2026-11-30. |
| Runaway query | 10-second limit, 200-row cap, 512 MB memory limit. |
| Reply is not clean JSON, has a thinking block, or lacks required keys | Parsed if possible, otherwise retried, at most 3 model calls. |
| A figure in the model's explanation or refusal reason | That sentence or clause is dropped; a fixed sentence if nothing is left. |
| Dates, decimals and NaN in result rows | Converted to JSON-safe values before display. |
| Provider down, rate-limited or out of quota | Web: a 502 with a clear message. Evals: recorded as a provider error and the run continues. |
| No API key configured | Tests still pass (no network). The page says no key is configured. |
| A sale of more units than held (not in this data) | The loader stops with an error naming the transaction. |
| A buy after a sell (not in this data) | Average cost handles it; covered by a unit test with made-up trades. |
| An instruction disguised as a question | Nothing destructive can run; expected result is a refusal. |

Not handled, and listed in the README: security-level returns, two trades in the same account and security on one day in `positions_daily`, figures
written as words, and multi-turn follow-ups.

## 8. Left to the builder

- Exact SQL of each view and macro, and whether a given object is a view, a macro or a table.
- The prompt wording and JSON parsing details.
- Page styling.
- Which of the six required questions gets the hand check in the README.

## 9. README contents

Setup, how to run, the eval comparison table, then one page with: a hand-checked answer; the
$50,000 deposit example comparing end ÷ start with Modified Dietz; the question type the agent
gets wrong most, with the cause and the fix; data and brief issues with the assumptions from
section 6. It closes with time spent and what another week would add.

## 10. Build order

One commit per step.

1. Repo setup, data files, data layer, tests, one hand-checked number.
2. Agent loop with one model.
3. `expected.py`, the questions, the eval harness, runs on every config.
4. API and React page.
5. README, AI logs, Loom video.
