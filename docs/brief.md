# Take-home A: Ask My Portfolio agent (the brief, as received)

Dec 15, 2026 · shariq

Build an AI agent that answers plain-English questions about an investment portfolio, correctly and
with its working shown. Expect about 5 hours of work; you have 4 days to submit.

## The scenario

Kestrel is a fictional personal-investing app. Its users hold stocks, bonds and funds across several
accounts and currencies. They want to ask questions like "How did my portfolio do last quarter?" and
get answers they can trust and check.

## Finance primer

You don't need any finance background. Everything you need is here, and learning it quickly is part
of the test.

- **Position:** the number of units of a security held in an account. Market value = units × price ×
  FX rate to the base currency.
- **Base currency:** USD. Convert using the FX rate on the relevant date.
- **External flows:** deposits and withdrawals are money the user adds or takes out. They change the
  balance, but they are not gains or losses.
- **Performance:** price changes, dividends, interest and fees.
- **Realized vs unrealized gain:** realized gain happens on a sale (proceeds minus cost). Unrealized
  gain is the paper gain on holdings still held. Use average cost to work out the cost of units sold.
- **Return when money moves in or out during the period (the Modified Dietz method).** V is portfolio
  value, F_i is each external flow (deposits positive, withdrawals negative), F is their sum, D is
  the days in the period and d_i is the day of flow i:

  R = (V_end − V_start − F) / (V_start + Σ w_i F_i),  with  w_i = (D − d_i) / D

## Your data

| File | Columns |
|---|---|
| accounts.csv | account_id, owner, account_type, currency |
| securities.csv | security_id, name, asset_class, currency |
| transactions.csv | txn_id, date, account_id, type (BUY, SELL, DIVIDEND, INTEREST, FEE, DEPOSIT, WITHDRAWAL), security_id, units, amount, currency |
| prices.csv | security_id, date, close |
| fx_rates.csv | currency, date, rate_to_usd |

## What to build

1. **The agent (Python).** It takes a question, writes SQL (DuckDB is recommended), runs it, and
   replies with the number plus a one-line explanation. All arithmetic must happen in code or SQL,
   never inside the language model. If the data can't answer a question, the agent must say so
   instead of guessing.
2. **A small web app (React, plus a lightweight Python API).** The user types a question and sees the
   answer, the SQL or code that ran, and the rows it used.
3. **An eval harness.** At least 20 questions, each with an expected answer you computed
   independently of the agent, for example in a separate script or notebook. Report accuracy, latency
   and cost per question. Run it in two configurations (two models, at least one open-source, or two
   prompt versions) and include a comparison table. It must be rerunnable with one command.
4. **Written analysis in your README** (see below).

Your agent and evals must handle at least these questions:

1. What was the total market value of all accounts in USD on 2026-09-30?
2. Which account had the highest return in Q3 2026, excluding deposits and withdrawals?
3. How much was paid in fees in 2026, by account?
4. What is the realized gain on all sales in 2026?
5. What share of the total portfolio was in equities on 2026-06-30?
6. What was the bond fund's dividend yield in 2025?

## Written analysis (README, 1 page maximum)

1. Pick one of the questions above and check the agent's answer by hand. Show the calculation.
2. A user deposits $50,000 the day before a quarter ends. Use numbers to show what a naive
   "end value ÷ start value" return would report, and what Modified Dietz reports.
3. Which kind of question does your agent get wrong most often, and why? What would fix it?
4. Anything in the data or this brief that looked wrong or ambiguous, and the assumption you made.

## Rules

- AI tools are allowed and expected. Put your AI chat logs or prompt history in an `/ai-logs` folder.
  Using AI never counts against you; using it without disclosing it does.
- Use git and commit as you go. Share a private repo, or send a zip that includes the `.git` folder.
- Setup in 5 commands or fewer. Include a `.env.example`, and never commit API keys. If API costs are
  a problem, tell us and we'll provide a key.
- Keep to about 5 hours. We're judging judgment, not volume. Say what you would do with another week.

## How we'll evaluate it

- Correct numbers, checked against our own independent calculation.
- How you verify your work: evals, tests and hand-checks.
- Clear, lean code and a clear README.
- What you notice and how honestly you report it.

## Logistics (from the cover email)

- Deadline: Sunday 2026-12-20. Submit a repository link, or a zip that includes the `.git` folder.
- Record a 5-minute Loom video explaining the work and send the link.
- Afterwards: a 20-minute video call to walk through the work and make a small change live.

## DATA_README.txt (shipped with the data)

Coverage: 2026-01-02 to 2026-11-30, business days only. Dates are ISO (YYYY-MM-DD).

transactions.csv
- amount is always positive; `type` gives the direction.
- BUY / SELL: `units` traded and `amount` = total cost / proceeds, in `currency`.
- DIVIDEND / INTEREST: cash received. FEE: cash charged.
- DEPOSIT / WITHDRAWAL: money the owner adds to or takes out of the account.
- Each account holds cash in its own currency (accounts.csv). Every transaction moves cash in that
  account.

prices.csv: closing price on each business day, in the security's currency.
fx_rates.csv: rate_to_usd = USD value of one unit of the currency (USD rows are 1.0).

If anything in the data looks inconsistent, note it in your README with the assumption you made.
