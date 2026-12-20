# Ask My Portfolio

An agent that answers plain-English questions about the Kestrel portfolio. A language model writes one SQL query, DuckDB runs it, and code builds the answer from the result rows. The page shows the answer, the SQL that ran, and the rows it used.

## Setup

Needs Python 3.11+, Node 20.19+ or 22.12+ and `make`. Uses ports 8000 and 5173.

```bash
git clone <repo-url> ask-my-portfolio && cd ask-my-portfolio
cp .env.example .env        # add at least one free API key and model name
make setup                  # Python venv and web packages
make dev                    # open http://localhost:5173
make eval                   # runs the eval on every configured model, writes evals/RESULTS.md
```

`make test` runs the 299 tests and needs no API key. `.venv/bin/python -m agent.llm` lists the models each key can use.

## How it works

```
Question
   ▼
LLM  (prompt: the views and their columns, rules, data dates, accounts and securities)
   ▼  JSON: {sql, answer_column, explanation}  or  {cannot_answer: reason}
DuckDB, read-only: one SELECT, 10 s limit, 200 rows
   │  error → sent back to the model, at most 3 calls
   ▼
Rows → code formats the answer from answer_column; any figure in the model's own words is dropped
   ▼
FastAPI POST /ask/stream → React page: each step as it happens, then answer, SQL, rows
```

The finance math lives in tested SQL views (`agent/views.sql`): holdings, cash, account value, Modified Dietz, average-cost realized gains, dividend yield. The model only composes short queries over them, so it never has to get Modified Dietz or average cost right on its own. The views also fix the data problems below, and the raw tables are dropped once the clean ones are built, so no query can reach GB1's prices in pence.

## Eval results

All three models answered the 28 questions on the same agent code (stamp `58cc8aa8fb95`, 2026-12-19), one run each at temperature 0, on free tiers, with no provider errors. Wrong answers are never re-asked. Per-question answers and accuracy by group are in `evals/RESULTS.md`. After this run, `ask()` gained a progress callback so the page can stream each step; it does not change the prompt or the answers, but it changes the stamp, so a new `make eval` starts a fresh set.

| Model | Correct | Median latency | Max latency | Cost per question |
|---|---|---|---|---|
| Gemini `gemini-3.5-flash-lite` | 28/28 | 1.2 s | 5.0 s | $0.00153 |
| Groq `openai/gpt-oss-120b` | 27/28 | 0.7 s | 7.8 s | $0.00053 |
| OpenRouter `nvidia/nemotron-3.5-super-vl:free` | 28/28 | 5.5 s | 38.5 s | $0.00093 |

The free tiers billed nothing; the cost column is the same model's paid list price on OpenRouter for the tokens used. Groq's free tier allows 8,000 tokens a minute, about two questions, so its run waits 35 s between questions (`EVAL_PAUSE_SECONDS=35`). Groq's miss is r5, the equity share: it showed both figures but led with the share including cash (75.59%, securities only: 79.37%), against the reading chosen in section 4 below. The scores are optimistic, because the prompt rules were written with these questions in view. The held-out check below is the fairer number.

28 questions: the 6 from the brief, 14 more on values, returns, income and gains, 4 the data cannot answer, 1 ambiguous, and 3 edge cases. Expected answers come from `evals/expected.py`, a pandas script that shares no code with the agent. Before any model ran, its 20 numeric and label answers were compared with the agent's views: all agree. A model's answer counts as right only within 0.01 (a cent, or 0.01 percentage points), so the wrong day or period fails.

### Held-out check: 50 new questions, each asked three ways

After the prompt was finished, 50 more questions were written, none from the brief or the eval, and each was asked in three wordings (150 asks). Expected answers come from the same pandas script. They were written by the same author as the prompt, so they are held out from the prompt but not blind. Results are in `evals/PARAPHRASE.md`.

| Model | Prompt | Correct |
|---|---|---|
| Gemini `gemini-3.5-flash-lite` | held out (`5578e7ce9ceb`) | 139/150 (93%) |
| Groq `openai/gpt-oss-20b` | held out (`5578e7ce9ceb`) | 139/148 (94%); 2 asks got a provider error instead of an answer |
| Gemini `gemini-3.5-flash-lite` | after fixes (`1773b256fb86`) | 148/150 (99%) |
| Gemini `gemini-3.5-flash-lite` | final prompt (`b3c88cb0609f`) | 149/150 (99%) |

On the held-out prompt Gemini answered all three wordings right for 44 of the 50 questions, was mixed on 4 and wrong on all three for 2. gpt-oss-20b was right on all three for 42, mixed on 5 and wrong on all three for 1 (ACC-2's unrealized gain, listed per holding instead of summed); 2 questions lost one wording to a provider error. The after-fixes row is not a fresh measurement: its rules came from the held-out misses on these same questions, so it shows only that those rules work. On the final prompt Gemini's one miss was "How much was the whole portfolio worth", answered with securities only: the rule against reading "total" as "with cash" overshot. Groq and OpenRouter could not rerun the 150 within their free daily limits.

## Written analysis

### 1. Hand check: realized gain on all 2026 sales

Agent and independent script both give **13,022.04 USD** (average cost, as the brief says; USD cost basis). By hand, the GB2 sale T0094: ACC-4 bought 4,637 units for 55,922.22 GBP on 2026-04-13 (12.06 GBP each, 15.091884 USD at that day's 1.2514) and sold 2,616 for 35,917.68 GBP on 2026-08-27 at 1.1617.

- Proceeds 35,917.68 × 1.1617 = 41,725.57 USD; cost 2,616 × 15.091884 = 39,480.37 USD; gain **2,245.20 USD**.
- In pounds the gain is 4,368.72 GBP (5,075.14 USD at the sale-date rate); the 2,829.94 gap is the pound's fall on the cost, 31,548.96 GBP × (1.2514 − 1.1617).

`.venv/bin/python -m evals.expected` prints the same working for all 7 sales.

### 2. A $50,000 deposit the day before the quarter ends

Start 100,000, investments +2% over the 92-day quarter, 50,000 deposited on day 91, end 152,000 (`docs/deposit_example.py`). Naive end ÷ start says **52.00%**, counting the deposit as profit. Modified Dietz weights the deposit by (92 − 91) / 92: (152,000 − 100,000 − 50,000) / (100,000 + 0.0109 × 50,000) = **1.99%**, close to the true 2%.

### 3. The question type the agent gets wrong most

Questions whose wording leaves the base open: "total market value", "share of the total portfolio". In the eval on the earlier prompt, every miss (Gemini 1 of 28, OpenRouter 1 of the 19 it answered before its daily cap, Groq 2 of 28) was one of these: the right figures, but the reading with cash first. "Total" sounds like "everything", so models read it as asking for cash in. The prompt now says only a question that names cash asks for it, with two examples; on the final prompt one such miss remains (Groq, r5). In the held-out check on the original prompt the most missed type was returns "from January 1", moved to January 2 (the first day with prices), which changes every Modified Dietz weight (ACC-1's first half: 8.71% vs 8.66%); a prompt rule fixed it.

### 4. Problems in the data and the brief, and what I assumed

| Issue | Assumption |
|---|---|
| GB1 prices are in pence (close ~1,354; trade T0046 paid 13.54). | Divide GB1 prices by 100. |
| T0127: a 31.47 CHF fee, and no CHF rate. | Not converted; left out of USD totals and cash. Fee answers list it as its own row, and a USD total it changes says it leaves it out. |
| Bond fund yield "in 2025", but the data starts 2026-01-02. | Refuse. |
| "The bond fund": there are two. | Answer for both (2026: USBF 2.77%, EUBF 3.21%). |
| Dividends per unit differ by account on the same day. | Yield = dividends received ÷ average value held, pooled, not annualized. |
| "Total market value": units × price × FX leaves cash out. | Follow the brief: **631,818.64 USD** on 2026-09-30, securities only. "Worth" and "value" include cash. Both figures are always shown: "631,818.64 USD (with cash: 1,011,411.53 USD)". |
| "Share of the total portfolio": no share is defined. | Each slice is a market value, so the base is total market value: equities **79.37%** on 2026-06-30 (with cash 75.59%). Cash is a share of everything, so equity + bond + cash shares add to 104.77%. |
| A USD gain: cost at each purchase's rate, or local gain at the sale-date rate. | USD cost basis (13,022.04); it matches the USD returns. |
| Returns in USD or in each account's currency. | USD. ACC-3's Q3: +1.76% USD, −1.13% EUR; first either way. |
| "2026" and "last quarter" end on 2026-11-30. | "2026" runs to 2026-11-30 (the answer says so); "last quarter" is Q3. |
| A period from 2026-01-01 has no earlier value. | Start value 0: accounts open with their first deposit. |

## Known limits

- Returns are per account, per owner and in total, not per security.
- A Modified Dietz denominator at or below zero gives no answer.
- `positions_daily` assumes at most one trade per account, security and day, which holds in this data.
- Figures written as words in the model's explanation are not caught.
- A figure typed into the SQL beside a data object (`SELECT 13500 AS gain_usd FROM accounts`), or a CTE named after one, gets past the data-read check. The SQL is shown under every answer.
- No follow-up questions: each question stands alone.
- The prompt rules were written with these 28 questions in view, so their accuracy is optimistic; the held-out check above measures questions the prompt was not tuned on.
- Dividend yield is pooled over the accounts holding a security; the agent refuses a per-account or whole-portfolio yield.
- "No matching records" (nothing happened in a period inside the data) is told apart from "outside the data" by the dates in the SQL.

## Time spent and what another week would add

About **9 hours** of my own time over four days (2026-12-15 to 12-18), against the suggested 5. The session logs to 2026-12-18 show about 13 to 18 hours of activity, which includes time when review agents and evals ran on their own. Most of the extra time went into 18 rounds of review by fresh AI reviewers, with fixes, and into deciding how market value and shares treat cash. In hindsight I would have stopped the reviews sooner: from round 8 on they found mostly minor issues.

With another week:
- Eval questions written by someone who has not seen the prompt, to measure accuracy on unseen questions honestly.
- Several runs per model to report variance, and a paid model as a reference point.
- Security-level returns and a time-weighted return alongside Modified Dietz.
- Follow-up questions that keep the previous question's context.
- A check that every number in the explanation also appears in the rows, instead of dropping the explanation.
- A cheaper prompt: the ~4,300-token system prompt is sent on every call and is most of the cost. I would try prompt caching first (the model sees the same text, so accuracy cannot change), then trim duplicated rules and re-check on the 28 eval and 150 held-out questions.


