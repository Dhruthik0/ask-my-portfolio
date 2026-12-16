-- Cleaned tables, views and finance macros. The agent's SQL reads these; the raw tables are dropped after this runs.
-- A macro called with a date d answers "as of the close of day d".
-- Point-in-time macros return no rows for a date outside the data, so a missing value is never a number.

-- First and last day with data (2026-01-02 to 2026-11-30).
CREATE VIEW coverage AS SELECT min(date) AS first_date, max(date) AS last_date FROM fx_rates;
CREATE MACRO data_first() AS (SELECT first_date FROM coverage);
CREATE MACRO data_last() AS (SELECT last_date FROM coverage);
CREATE MACRO in_coverage(d) AS CAST(d AS DATE) BETWEEN data_first() AND data_last();

-- GB1 is quoted in pence (close ~1354 while trade T0046 paid 13.54 per unit); the rest are in main units.
CREATE TABLE prices_clean AS
SELECT security_id, date, CASE WHEN security_id = 'GB1' THEN close / 100 ELSE close END AS close
FROM raw_prices;

-- Amounts in USD at the transaction-date rate. T0127 is in CHF, which has no rate: not convertible.
CREATE TABLE txn_clean AS
SELECT t.*, f.rate_to_usd IS NOT NULL AS convertible, t.amount * f.rate_to_usd AS amount_usd
FROM raw_transactions t
ASOF LEFT JOIN fx_rates f ON t.currency = f.currency AND t.date >= f.date;

-- Last known FX rate and price on or before d, so weekend dates work.
CREATE MACRO fx_on(d) AS TABLE
SELECT currency, max_by(rate_to_usd, date) AS rate FROM fx_rates
WHERE date <= CAST(d AS DATE) AND in_coverage(d) GROUP BY currency;

CREATE MACRO price_on(d) AS TABLE
SELECT security_id, max_by(close, date) AS price FROM prices_clean
WHERE date <= CAST(d AS DATE) AND in_coverage(d) GROUP BY security_id;

-- Positions held on d. value, cost and unrealized_gain are in the security's currency; value_usd uses the rate
-- of d, cost_usd each buy's own rate (USD cost basis), and unrealized_gain_usd = value_usd - cost_usd.
CREATE MACRO holdings(d) AS TABLE
WITH last_lot AS (
    SELECT account_id, security_id,
           max_by(units_after, (date, txn_id)) AS units,
           max_by(cost_after, (date, txn_id)) AS cost,
           max_by(cost_after_usd, (date, txn_id)) AS cost_usd
    FROM lots WHERE date <= CAST(d AS DATE) GROUP BY account_id, security_id
)
SELECT l.account_id, a.owner, l.security_id, s.asset_class, s.currency, l.units, l.cost, l.cost_usd, p.price,
       l.units * p.price AS value,
       l.units * p.price * f.rate AS value_usd,
       l.units * p.price - l.cost AS unrealized_gain,
       l.units * p.price * f.rate - l.cost_usd AS unrealized_gain_usd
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
    LEFT JOIN txn_clean t ON t.account_id = a.account_id AND t.date <= CAST(d AS DATE) AND t.convertible
    GROUP BY a.account_id, a.owner, a.currency
)
SELECT b.account_id, b.owner, b.currency, b.cash, b.cash * f.rate AS cash_usd
FROM balance b JOIN fx_on(d) f USING (currency);

-- Value in USD per account and asset class: equity, bond, cash.
CREATE MACRO breakdown(d) AS TABLE
SELECT account_id, owner, asset_class, sum(value_usd) AS value_usd
FROM holdings(d) GROUP BY account_id, owner, asset_class
UNION ALL
SELECT account_id, owner, 'cash' AS asset_class, cash_usd AS value_usd FROM cash(d);

-- Account value in USD: securities + cash. One row per account inside the data, none outside it.
CREATE MACRO account_value(d) AS TABLE
SELECT c.account_id, c.owner,
       coalesce(h.securities_usd, 0) AS securities_usd,
       c.cash_usd,
       coalesce(h.securities_usd, 0) + c.cash_usd AS total_usd
FROM cash(d) c
LEFT JOIN (SELECT account_id, sum(value_usd) AS securities_usd FROM holdings(d) GROUP BY account_id) h
USING (account_id);

-- One row per sale, at average cost (see db.average_cost_lots); gain is in the security's currency.
-- gain_usd = proceeds_usd - cost_usd: proceeds at the sale-date rate, cost at each buy's own rate (USD cost basis).
-- gain_at_sale_fx_usd = gain x the sale-date rate: the same sale without the currency move on the cost.
CREATE VIEW realized_gains AS
SELECT l.txn_id, l.date, l.account_id, a.owner, l.security_id, l.units,
       l.amount AS proceeds, l.avg_cost, l.units * l.avg_cost AS cost,
       l.realized_gain AS gain, l.currency,
       l.amount * f.rate_to_usd AS proceeds_usd, l.units * l.avg_cost_usd AS cost_usd,
       l.realized_gain_usd AS gain_usd, l.realized_gain * f.rate_to_usd AS gain_at_sale_fx_usd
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

-- A period is valid when it starts on or after 1 January of the first data year and does not end
-- before it starts. Its end is cut to the last data day: "2026" means 2026-01-01 to 2026-11-30.
CREATE MACRO period_end_used(period_end) AS least(CAST(period_end AS DATE), data_last());
CREATE MACRO valid_period(period_start, period_end) AS
    CAST(period_start AS DATE) >= date_trunc('year', data_first())
    AND period_end_used(period_end) >= CAST(period_start AS DATE);

-- Modified Dietz return in USD for a period, per account, per owner and for 'ALL'.
--   R = (V_end - V_start - F) / (V_start + sum(w_i * F_i)),  w_i = (D - d_i) / D
-- V_start is the close of the day before period_start; days are calendar days counted from that day.
-- F_i are deposits (+) and withdrawals (-) inside the period, in USD at the flow-date rate.
-- Before the first data day every account was empty (each opens with a deposit), so its value counts as 0.
CREATE MACRO modified_dietz(period_start, period_end) AS TABLE
WITH flows AS (
    SELECT account_id,
           CASE WHEN type = 'DEPOSIT' THEN amount_usd ELSE -amount_usd END AS flow,
           (period_end_used(period_end) - date) / (period_end_used(period_end) - (CAST(period_start AS DATE) - 1)) AS weight
    FROM txn_clean
    WHERE type IN ('DEPOSIT', 'WITHDRAWAL') AND date BETWEEN CAST(period_start AS DATE) AND period_end_used(period_end)
), by_account AS (
    SELECT a.account_id, a.owner,
           coalesce(s.total_usd, 0) AS v_start,
           coalesce(e.total_usd, 0) AS v_end,
           coalesce((SELECT sum(flow) FROM flows f WHERE f.account_id = a.account_id), 0) AS net_flow,
           coalesce((SELECT sum(flow * weight) FROM flows f WHERE f.account_id = a.account_id), 0) AS weighted_flow,
           period_end_used(period_end) AS end_used
    FROM accounts a
    LEFT JOIN account_value(CAST(period_start AS DATE) - 1) s USING (account_id)
    LEFT JOIN account_value(period_end_used(period_end)) e USING (account_id)
    WHERE valid_period(period_start, period_end)
), scoped AS (
    SELECT account_id AS scope, v_start, v_end, net_flow, weighted_flow, end_used FROM by_account
    UNION ALL SELECT owner, v_start, v_end, net_flow, weighted_flow, end_used FROM by_account
    UNION ALL SELECT 'ALL', v_start, v_end, net_flow, weighted_flow, end_used FROM by_account
)
SELECT scope,
       sum(v_start) AS v_start_usd, sum(v_end) AS v_end_usd,
       sum(net_flow) AS net_flow_usd, sum(weighted_flow) AS weighted_flow_usd,
       -- a denominator at or below zero (withdrawals larger than the capital at work) has no meaningful return
       (sum(v_end) - sum(v_start) - sum(net_flow))
         / CASE WHEN sum(v_start) + sum(weighted_flow) > 0 THEN sum(v_start) + sum(weighted_flow) END * 100 AS return_pct,
       any_value(end_used) AS period_end
FROM scoped GROUP BY scope;

-- Dividend yield per security over a period, pooled over accounts, not annualized:
-- dividends received (USD, pay-date rate) / average daily USD value on the business days it was held.
-- Per-unit dividends differ by account for the same security, so a per-unit yield is not used.
CREATE MACRO dividend_yield(period_start, period_end) AS TABLE
WITH daily AS (
    SELECT security_id, date, sum(value_usd) AS value_usd
    FROM positions_daily
    WHERE date BETWEEN CAST(period_start AS DATE) AND period_end_used(period_end)
      AND valid_period(period_start, period_end)
    GROUP BY security_id, date
), held AS (
    SELECT security_id, avg(value_usd) AS avg_value_usd FROM daily GROUP BY security_id
), paid AS (
    SELECT security_id, sum(amount_usd) AS dividends_usd FROM txn_clean
    WHERE type = 'DIVIDEND' AND date BETWEEN CAST(period_start AS DATE) AND period_end_used(period_end)
    GROUP BY security_id
)
SELECT h.security_id, s.name, s.asset_class,
       coalesce(p.dividends_usd, 0) AS dividends_usd,
       h.avg_value_usd,
       coalesce(p.dividends_usd, 0) / h.avg_value_usd * 100 AS yield_pct,
       period_end_used(period_end) AS period_end
FROM held h
JOIN securities s USING (security_id)
LEFT JOIN paid p USING (security_id);
