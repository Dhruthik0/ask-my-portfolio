"""Load the CSVs into DuckDB and build the views the agent queries (see views.sql)."""
import atexit
import os
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path

import duckdb

HERE = Path(__file__).parent
# CSV name -> table name. Prices and transactions load under raw_ names; views.sql cleans them into
# prices_clean and txn_clean, then build() drops the raw tables, so no query can reach GB1 in pence.
TABLES = {"accounts": "accounts", "securities": "securities", "fx_rates": "fx_rates",
          "prices": "raw_prices", "transactions": "raw_transactions"}


def average_cost_lots(trades):
    """One row per BUY or SELL with the running position, using average cost.

    A buy adds its units and cost. A sell removes units at the running average
    cost, and the difference to the proceeds is the realized gain. The cost is also
    kept in USD with each trade at its own date's rate (USD cost basis), so a USD
    gain includes the currency move since purchase. `rate` is the trade date's rate_to_usd.
    """
    units, cost, cost_usd, rows = defaultdict(float), defaultdict(float), defaultdict(float), []
    for txn_id, date, account, security, kind, n, amount, currency, rate in trades:
        if rate is None:
            raise ValueError(f"{txn_id} has no {currency} exchange rate on {date}")
        key = (account, security)
        gain = gain_usd = None
        if kind == "BUY":
            units[key] += n
            cost[key] += amount
            cost_usd[key] += amount * rate
            avg, avg_usd = cost[key] / units[key], cost_usd[key] / units[key]
        else:
            if n > units[key] + 1e-9:
                raise ValueError(f"{txn_id} sells {n} units of {security} in {account} but only {units[key]} are held")
            avg, avg_usd = cost[key] / units[key], cost_usd[key] / units[key]
            gain, gain_usd = amount - n * avg, amount * rate - n * avg_usd
            units[key] -= n
            cost[key] -= n * avg
            cost_usd[key] -= n * avg_usd
        rows.append((txn_id, date, account, security, kind, n, amount, currency, units[key], cost[key], avg, gain,
                     cost_usd[key], avg_usd, gain_usd))
    return rows


def build(db_path, data_dir=HERE.parent / "data"):
    con = duckdb.connect(str(db_path), config={"threads": 1})  # many threads stored rows in a different order each start
    for csv_name, table in TABLES.items():
        path = str(Path(data_dir) / f"{csv_name}.csv").replace("'", "''")  # a quote in the folder name stays text
        con.execute(f"CREATE TABLE {table} AS SELECT * FROM read_csv('{path}')")
    trades = con.execute(
        "SELECT t.txn_id, t.date, t.account_id, t.security_id, t.type, t.units, t.amount, t.currency, f.rate_to_usd "
        "FROM raw_transactions t ASOF LEFT JOIN fx_rates f ON t.currency = f.currency AND t.date >= f.date "
        "WHERE t.type IN ('BUY', 'SELL') ORDER BY t.date, t.txn_id"
    ).fetchall()
    con.execute(
        "CREATE TABLE lots (txn_id VARCHAR, date DATE, account_id VARCHAR, security_id VARCHAR, type VARCHAR, "
        "units DOUBLE, amount DOUBLE, currency VARCHAR, units_after DOUBLE, cost_after DOUBLE, "
        "avg_cost DOUBLE, realized_gain DOUBLE, cost_after_usd DOUBLE, avg_cost_usd DOUBLE, realized_gain_usd DOUBLE)"
    )
    con.executemany(f"INSERT INTO lots VALUES ({', '.join(['?'] * 15)})", average_cost_lots(trades))
    con.execute((HERE / "views.sql").read_text())
    con.execute("DROP TABLE raw_prices; DROP TABLE raw_transactions")
    con.close()


def connect(db_path=None):
    """Read-only connection for model-written SQL. With no path, build a fresh database first."""
    if db_path is None:
        folder = tempfile.mkdtemp(prefix="portfolio-")
        atexit.register(shutil.rmtree, folder, ignore_errors=True)
        db_path = os.path.join(folder, "portfolio.duckdb")
        build(db_path)
    con = duckdb.connect(str(db_path), read_only=True, config={  # set later, their errors still named a folder in the user's home
        "allow_persistent_secrets": False, "autoinstall_known_extensions": False, "autoload_known_extensions": False,
        "threads": 1})  # one thread: the same query returns its rows in the same order every time
    con.execute("SET enable_external_access = false")
    con.execute("SET memory_limit = '512MB'")
    con.execute("SET lock_configuration = true")
    return con
