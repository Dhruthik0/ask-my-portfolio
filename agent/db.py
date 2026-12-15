"""Load the CSVs into DuckDB and build the views the agent queries (see views.sql)."""
import os
import tempfile
from collections import defaultdict
from pathlib import Path

import duckdb

HERE = Path(__file__).parent
# CSV name -> table name. Prices and transactions are loaded under raw_ names so that SQL
# reaching for the uncleaned data (GB1 in pence, the CHF fee) fails instead of quietly using it.
TABLES = {"accounts": "accounts", "securities": "securities", "fx_rates": "fx_rates",
          "prices": "raw_prices", "transactions": "raw_transactions"}


def average_cost_lots(trades):
    """One row per BUY or SELL with the running position, using average cost.

    A buy adds its units and cost. A sell removes units at the running average
    cost, and the difference to the proceeds is the realized gain.
    """
    units, cost, rows = defaultdict(float), defaultdict(float), []
    for txn_id, date, account, security, kind, n, amount, currency in trades:
        key = (account, security)
        gain = None
        if kind == "BUY":
            units[key] += n
            cost[key] += amount
            avg = cost[key] / units[key]
        else:
            if n > units[key] + 1e-9:
                raise ValueError(f"{txn_id} sells {n} units of {security} in {account} but only {units[key]} are held")
            avg = cost[key] / units[key]
            gain = amount - n * avg
            units[key] -= n
            cost[key] -= n * avg
        rows.append((txn_id, date, account, security, kind, n, amount, currency, units[key], cost[key], avg, gain))
    return rows


def build(db_path, data_dir=HERE.parent / "data"):
    con = duckdb.connect(str(db_path))
    for csv_name, table in TABLES.items():
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv('{data_dir}/{csv_name}.csv')")
    trades = con.execute(
        "SELECT txn_id, date, account_id, security_id, type, units, amount, currency "
        "FROM raw_transactions WHERE type IN ('BUY', 'SELL') ORDER BY date, txn_id"
    ).fetchall()
    con.execute(
        "CREATE TABLE lots (txn_id VARCHAR, date DATE, account_id VARCHAR, security_id VARCHAR, type VARCHAR, "
        "units DOUBLE, amount DOUBLE, currency VARCHAR, units_after DOUBLE, cost_after DOUBLE, "
        "avg_cost DOUBLE, realized_gain DOUBLE)"
    )
    con.executemany("INSERT INTO lots VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", average_cost_lots(trades))
    con.execute((HERE / "views.sql").read_text())
    con.close()


def connect(db_path=None):
    """Read-only connection for model-written SQL. With no path, build a fresh database first."""
    if db_path is None:
        # ponytail: one temp file per process, left for the OS to clean up
        db_path = os.path.join(tempfile.mkdtemp(prefix="portfolio-"), "portfolio.duckdb")
        build(db_path)
    con = duckdb.connect(str(db_path), read_only=True)
    con.execute("SET enable_external_access = false")
    con.execute("SET memory_limit = '512MB'")
    con.execute("SET lock_configuration = true")
    return con
