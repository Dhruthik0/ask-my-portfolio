-- Cleaned views and finance macros. The agent's SQL reads these, never the raw tables.
-- A macro called with a date d answers "as of the close of day d".

-- GB1 is quoted in pence (close ~1354 while trade T0046 paid 13.54 per unit); the rest are in main units.
CREATE VIEW prices_clean AS
SELECT security_id, date, CASE WHEN security_id = 'GB1' THEN close / 100 ELSE close END AS close
FROM prices;

-- Amounts in USD at the transaction-date rate. T0127 is in CHF, which has no rate: not convertible.
CREATE VIEW txn_clean AS
SELECT t.*, f.rate_to_usd IS NOT NULL AS convertible, t.amount * f.rate_to_usd AS amount_usd
FROM transactions t
ASOF LEFT JOIN fx_rates f ON t.currency = f.currency AND t.date >= f.date;

-- Last known FX rate and price on or before d, so weekend dates work.
CREATE MACRO fx_on(d) AS TABLE
SELECT currency, max_by(rate_to_usd, date) AS rate FROM fx_rates WHERE date <= d GROUP BY currency;

CREATE MACRO price_on(d) AS TABLE
SELECT security_id, max_by(close, date) AS price FROM prices_clean WHERE date <= d GROUP BY security_id;

-- Positions held on d. value, cost and unrealized_gain are in the security's currency.
CREATE MACRO holdings(d) AS TABLE
WITH last_lot AS (
    SELECT account_id, security_id,
           max_by(units_after, (date, txn_id)) AS units,
           max_by(cost_after, (date, txn_id)) AS cost
    FROM lots WHERE date <= d GROUP BY account_id, security_id
)
SELECT l.account_id, a.owner, l.security_id, s.asset_class, s.currency, l.units, l.cost, p.price,
       l.units * p.price AS value,
       l.units * p.price * f.rate AS value_usd,
       l.units * p.price - l.cost AS unrealized_gain,
       (l.units * p.price - l.cost) * f.rate AS unrealized_gain_usd
FROM last_lot l
JOIN accounts a USING (account_id)
JOIN securities s USING (security_id)
JOIN price_on(d) p USING (security_id)
JOIN fx_on(d) f ON f.currency = s.currency
WHERE l.units > 0;

-- Cash per account: money in (deposits, sales, dividends, interest) minus money out.
CREATE MACRO cash(d) AS TABLE
WITH balance AS (
    SELECT a.account_id, a.owner, a.currency,
           coalesce(sum(CASE WHEN t.type IN ('DEPOSIT', 'SELL', 'DIVIDEND', 'INTEREST')
                             THEN t.amount ELSE -t.amount END), 0) AS cash
    FROM accounts a
    LEFT JOIN txn_clean t ON t.account_id = a.account_id AND t.date <= d AND t.convertible
    GROUP BY a.account_id, a.owner, a.currency
)
SELECT b.account_id, b.owner, b.currency, b.cash, coalesce(b.cash * f.rate, 0) AS cash_usd
FROM balance b LEFT JOIN fx_on(d) f USING (currency);

-- Value in USD per account and asset class: equity, bond, cash.
CREATE MACRO breakdown(d) AS TABLE
SELECT account_id, owner, asset_class, sum(value_usd) AS value_usd
FROM holdings(d) GROUP BY account_id, owner, asset_class
UNION ALL
SELECT account_id, owner, 'cash' AS asset_class, cash_usd AS value_usd FROM cash(d);

-- Account value in USD: securities + cash. Always one row per account.
CREATE MACRO account_value(d) AS TABLE
SELECT c.account_id, c.owner,
       coalesce(h.securities_usd, 0) AS securities_usd,
       c.cash_usd,
       coalesce(h.securities_usd, 0) + c.cash_usd AS total_usd
FROM cash(d) c
LEFT JOIN (SELECT account_id, sum(value_usd) AS securities_usd FROM holdings(d) GROUP BY account_id) h
USING (account_id);
