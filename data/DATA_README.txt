Take-home A - data notes

Coverage: 2026-01-02 to 2026-11-30, business days only. Dates are ISO (YYYY-MM-DD).

transactions.csv
  - amount is always positive; `type` gives the direction.
  - BUY / SELL: `units` traded and `amount` = total cost / proceeds, in `currency`.
  - DIVIDEND / INTEREST: cash received. FEE: cash charged.
  - DEPOSIT / WITHDRAWAL: money the owner adds to or takes out of the account.
  - Each account holds cash in its own currency (accounts.csv). Every transaction
    moves cash in that account.

prices.csv   closing price on each business day, in the security's currency.
fx_rates.csv rate_to_usd = USD value of one unit of the currency (USD rows are 1.0).

If anything in the data looks inconsistent, note it in your README with the
assumption you made.
