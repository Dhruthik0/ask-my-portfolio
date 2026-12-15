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

-- One row per sale. Cost uses average cost (see db.average_cost_lots); gain_usd converts at the sale-date rate.
CREATE VIEW realized_gains AS
SELECT l.txn_id, l.date, l.account_id, a.owner, l.security_id, l.units,
       l.amount AS proceeds, l.avg_cost, l.units * l.avg_cost AS cost,
       l.realized_gain AS gain, l.currency, l.realized_gain * f.rate_to_usd AS gain_usd
FROM lots l
JOIN accounts a USING (account_id)
ASOF JOIN fx_rates f ON l.currency = f.currency AND l.date >= f.date
WHERE l.type = 'SELL';

-- Units and USD value of every held position on every business day.
-- ponytail: assumes at most one trade per account, security and day (true here); else pick the last by txn_id.
CREATE VIEW positions_daily AS
WITH pairs AS (SELECT DISTINCT account_id, security_id FROM lots)
SELECT p.date, pr.account_id, pr.security_id, l.units_after AS units,
       l.units_after * p.close * f.rate_to_usd AS value_usd
FROM pairs pr
JOIN prices_clean p USING (security_id)
ASOF JOIN lots l ON l.account_id = pr.account_id AND l.security_id = pr.security_id AND p.date >= l.date
JOIN securities s ON s.security_id = pr.security_id
JOIN fx_rates f ON f.currency = s.currency AND f.date = p.date
WHERE l.units_after > 0;

-- Modified Dietz return in USD for a period, per account, per owner and for 'ALL'.
--   R = (V_end - V_start - F) / (V_start + sum(w_i * F_i)),  w_i = (D - d_i) / D
-- V_start is the close of the day before period_start; days are calendar days counted from that day.
-- F_i are deposits (+) and withdrawals (-) inside the period, in USD at the flow-date rate.
CREATE MACRO modified_dietz(period_start, period_end) AS TABLE
WITH flows AS (
    SELECT account_id,
           CASE WHEN type = 'DEPOSIT' THEN amount_usd ELSE -amount_usd END AS flow,
           (CAST(period_end AS DATE) - date) / (CAST(period_end AS DATE) - (CAST(period_start AS DATE) - 1)) AS weight
    FROM txn_clean
    WHERE type IN ('DEPOSIT', 'WITHDRAWAL') AND date BETWEEN CAST(period_start AS DATE) AND CAST(period_end AS DATE)
), by_account AS (
    SELECT s.account_id, s.owner, s.total_usd AS v_start, e.total_usd AS v_end,
           coalesce((SELECT sum(flow) FROM flows f WHERE f.account_id = s.account_id), 0) AS net_flow,
           coalesce((SELECT sum(flow * weight) FROM flows f WHERE f.account_id = s.account_id), 0) AS weighted_flow
    FROM account_value(CAST(period_start AS DATE) - 1) s
    JOIN account_value(CAST(period_end AS DATE)) e USING (account_id)
), scoped AS (
    SELECT account_id AS scope, v_start, v_end, net_flow, weighted_flow FROM by_account
    UNION ALL SELECT owner, v_start, v_end, net_flow, weighted_flow FROM by_account
    UNION ALL SELECT 'ALL', v_start, v_end, net_flow, weighted_flow FROM by_account
)
SELECT scope,
       sum(v_start) AS v_start_usd, sum(v_end) AS v_end_usd,
       sum(net_flow) AS net_flow_usd, sum(weighted_flow) AS weighted_flow_usd,
       (sum(v_end) - sum(v_start) - sum(net_flow)) / nullif(sum(v_start) + sum(weighted_flow), 0) * 100 AS return_pct
FROM scoped GROUP BY scope;
