# Walkthrough for the live call

## What each file does

| File | Job |
|---|---|
| `data/` | The five CSVs, unchanged. |
| `agent/db.py` | Loads the CSVs into DuckDB, computes average-cost lots in Python, builds the views, opens a read-only connection. |
| `agent/views.sql` | All finance math: cleaned prices and transactions, holdings, cash, account value, Modified Dietz, realized gains, dividend yield. |
| `agent/llm.py` | One OpenAI-compatible client for Gemini, Groq and OpenRouter. |
| `agent/agent.py` | The prompt, the SQL guard, the retry loop, and the answer built from rows. |
| `api.py` | `POST /ask` and `GET /configs`. |
| `web/src/App.jsx` | The page. |
| `evals/questions.json` | The 28 eval questions. |
| `evals/expected.py` | Independent pandas calculation of every expected answer. |
| `evals/run.py` | Runs the questions on each model, scores them, writes `RESULTS.md`. |
| `tests/` | Pytest checks for the views, the agent, the API and the scoring. |

Commands: `make test` (no keys needed), `make dev`, `make eval`.

## Four likely changes

### 1. Make market value include cash

Market value is securities only now, with the total including cash shown beside it. To lead with cash instead: in `agent/agent.py`, `SYSTEM_PROMPT`, in the rule that starts "A portfolio, owner or account value", change `units x price x FX, securities only: answer_column securities_usd, unless the question asks for cash in: then total_usd.` (it spans two lines) to `securities + cash: answer_column total_usd, unless the question leaves cash out: then securities_usd.`, and `(securities_usd for market value)` to `(total_usd for market value)`, and in the next sentence change `do not: "total market value" answers with securities_usd.` to `do not.` In `EXAMPLES`, the market value example ("What was the market value of Tomas Novak's accounts on 2026-05-15?") answers with `securities_usd`: change it to `total_usd`. Update the comment above `OTHER_READING`, which says market value is securities only. `test_prompt_rules_from_review_12`, `test_prompt_rules_from_review_13` and `test_prompt_rules_from_the_lead_fix` check the old wording: update their market value lines. In `evals/expected.py`, change `r1` to `total(D("2026-09-30"))` (1,011,411.53) and its comment, then run `.venv/bin/python -m evals.expected`. Run `make test`, then ask question 1 in the page: it shows "1,011,411.53 USD (securities only: 631,818.64 USD)" when the model follows the rule. The README market value row and the design.md "Account value" row describe the old rule until edited.

### 2. Add an eval question

Add `{"id": "x1", "group": "...", "type": "number", "question": "..."}` to `evals/questions.json`. In `evals/expected.py`, add `"x1": <pandas calculation>` to the dict in `compute()`. Run `.venv/bin/python -m evals.expected`, then `.venv/bin/python -m evals.run --retry-errors`, which asks only the questions with no saved answer on the current code (here, the new one, once the saved results are from the current code; otherwise it asks every question), or the full `make eval`. `tests/test_evals.py` checks that every question has an expected answer; update its count of 28.

### 3. Add a model

Add an entry to `CONFIGS` in `agent/llm.py` with the provider's OpenAI-compatible `base_url`, the names of its key and model variables, and its list prices as `price_in` and `price_out` (USD per million tokens; leave them out and the cost shows n/a). Add the two variables to `.env.example` and `.env`. It then appears in the page's model menu and in `make eval`.

### 4. Change or add a view

Edit `agent/views.sql`. Write anything that reads `txn_clean` as a table macro (`CREATE MACRO name() AS TABLE ...`), not a view: the T0127 check reruns the query with `txn_clean` swapped, and that swap reaches inside macros but not views, so a view would lose the T0127 note. The check also runs only when the SQL names `amount_usd` or `convertible`: add the macro's name to that pattern in `rated_answer()` in `agent/agent.py`, or a question answered from the macro gets no note. Add the new object to `OBJECTS` in `agent/agent.py` so the prompt lists it; its columns are read from the database automatically. Add a test in `tests/test_db.py` or `tests/test_returns.py` with a hand-checked value first, watch it fail, then make it pass.
