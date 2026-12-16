import os
import shutil
import subprocess
import sys
from pathlib import Path

import datetime

import pytest

from agent import db
from agent.db import average_cost_lots
from conftest import A, q

def test_gb1_is_pounds(con):
    assert q(con, "SELECT close FROM prices_clean WHERE security_id='GB1' AND date='2026-04-16'")[0][0] == A(13.54)
    assert q(con, "SELECT close FROM prices_clean WHERE security_id='GB2' AND date='2026-04-16'")[0][0] == A(11.62)

def test_chf_fee_not_converted(con):
    assert q(con, "SELECT convertible, amount_usd FROM txn_clean WHERE txn_id='T0127'") == [(False, None)]
    assert q(con, "SELECT count(*) FROM txn_clean WHERE NOT convertible") == [(1,)]

def test_units(con):
    got = dict(((a, s), u) for a, s, u in q(con, "SELECT account_id, security_id, units FROM holdings(DATE '2026-11-30')"))
    assert got == {("ACC-1","US1"):149, ("ACC-1","US2"):245, ("ACC-1","US3"):249, ("ACC-1","USBF"):3153,
                   ("ACC-2","US3"):240, ("ACC-2","US4"):265, ("ACC-2","USBF"):3687,
                   ("ACC-3","EU1"):1807, ("ACC-3","EU2"):89, ("ACC-3","EUBF"):2079,
                   ("ACC-4","GB1"):7247, ("ACC-4","GB2"):2021}

def test_cash(con):
    got = dict(q(con, "SELECT account_id, cash FROM cash(DATE '2026-11-30')"))
    assert got == {"ACC-1": A(176809.92), "ACC-2": A(77253.39), "ACC-3": A(89568.97), "ACC-4": A(77383.32)}

def test_account_value(con):
    got = dict(q(con, "SELECT account_id, total_usd FROM account_value(DATE '2026-09-30')"))
    assert got == {"ACC-1": A(311860.66), "ACC-2": A(227162.92), "ACC-3": A(245623.53), "ACC-4": A(226764.41)}
    assert q(con, "SELECT sum(securities_usd), sum(total_usd) FROM account_value(DATE '2026-09-30')")[0] == (pytest.approx(631818.64, abs=0.02), pytest.approx(1011411.53, abs=0.02))

def test_breakdown(con):
    got = dict(q(con, "SELECT asset_class, sum(value_usd) FROM breakdown(DATE '2026-06-30') GROUP BY 1"))
    assert got == {"equity": pytest.approx(674864.87, abs=0.02), "bond": pytest.approx(175372.26, abs=0.02), "cash": pytest.approx(42569.52, abs=0.02)}

def test_weekend_uses_friday(con):   # Review Focus 1
    sunday = q(con, "SELECT account_id, total_usd FROM account_value(DATE '2026-09-27') ORDER BY 1")
    friday = q(con, "SELECT account_id, total_usd FROM account_value(DATE '2026-09-25') ORDER BY 1")
    assert len(sunday) == 4 and sunday == [(a, A(v)) for a, v in friday]

def test_unrealized_is_value_minus_cost(con):
    assert q(con, "SELECT count(*) FROM holdings(DATE '2026-11-30') WHERE abs(unrealized_gain - (value - cost)) > 0.01") == [(0,)]

def test_connection_is_locked_down(con):
    with pytest.raises(Exception): con.execute("CREATE TABLE x(i INT)")
    with pytest.raises(Exception): con.execute("SELECT * FROM read_csv('data/accounts.csv')")


def test_raw_tables_are_hidden(con):
    for name in ("prices", "transactions"):
        with pytest.raises(Exception):
            con.execute(f"SELECT * FROM {name} LIMIT 1")
    assert q(con, "SELECT count(*) FROM prices_clean") == [(2370,)] and q(con, "SELECT count(*) FROM txn_clean") == [(142,)]


def test_coverage(con):
    assert q(con, "SELECT * FROM coverage") == [(datetime.date(2026, 1, 2), datetime.date(2026, 11, 30))]


@pytest.mark.parametrize("d", ["2026-12-01", "2026-12-31", "2030-01-01", "2025-06-30", "2026-01-01"])
def test_valuation_outside_coverage_has_no_rows(con, d):
    for macro in ("account_value", "holdings", "cash", "breakdown"):
        assert q(con, f"SELECT * FROM {macro}(DATE '{d}')") == []


def test_selling_more_than_held_fails_loudly():
    with pytest.raises(ValueError, match="T2"):
        average_cost_lots([("T1", "2026-01-01", "A", "S", "BUY", 10, 1000.0, "USD", 1.0),
                           ("T2", "2026-01-02", "A", "S", "SELL", 11, 1200.0, "USD", 1.0)])


def test_average_cost_with_a_buy_after_a_sell():  # a path the real data never takes
    rows = average_cost_lots([("T1", "2026-01-01", "A", "S", "BUY", 10, 1000.0, "USD", 1.0),
                              ("T2", "2026-01-02", "A", "S", "BUY", 10, 2000.0, "USD", 1.0),
                              ("T3", "2026-01-03", "A", "S", "SELL", 5, 900.0, "USD", 1.0),
                              ("T4", "2026-01-04", "A", "S", "BUY", 5, 1500.0, "USD", 1.0)])
    assert rows[2][-1] == A(150.0)  # 900 - 5 x 150
    assert rows[3][8:11] == (20, A(3750.0), A(187.5))  # units, cost and average after the later buy


def test_data_assumptions_hold(con):
    # every trade executes at the cleaned close: this is also the evidence for the GB1 pence fix
    assert q(con, "SELECT count(*) FROM lots l JOIN prices_clean p ON p.security_id = l.security_id AND p.date = l.date "
                  "WHERE abs(l.amount / l.units / p.close - 1) > 0.02") == [(0,)]
    # T0127 is the only transaction not in its account's currency
    assert q(con, "SELECT txn_id FROM txn_clean t JOIN accounts a USING (account_id) WHERE t.currency <> a.currency") == [("T0127",)]
    # every security sits in an account of its own currency
    assert q(con, "SELECT count(*) FROM lots l JOIN accounts a USING (account_id) JOIN securities s USING (security_id) "
                  "WHERE a.currency <> s.currency") == [(0,)]


def test_average_cost_in_usd_uses_each_buy_date_rate():  # (review) USD cost basis
    rows = average_cost_lots([("T1", "2026-01-01", "A", "S", "BUY", 10, 100.0, "GBP", 1.30),
                              ("T2", "2026-01-02", "A", "S", "BUY", 10, 120.0, "GBP", 1.20),
                              ("T3", "2026-01-03", "A", "S", "SELL", 5, 70.0, "GBP", 1.10)])
    assert rows[2][11] == A(15.0)                         # local gain: 70 - 5 x 11
    assert rows[2][12:15] == (A(205.5), A(13.7), A(8.5))  # USD cost left, USD average cost, USD gain 77 - 5 x 13.7


def test_raw_tables_are_gone(con):  # (review) DuckDB's "did you mean raw_prices" hint led to pence prices
    names = {n for (n,) in q(con, "SELECT table_name FROM information_schema.tables")}
    assert not any(n.startswith("raw_") for n in names) and {"prices_clean", "txn_clean"} <= names
    assert q(con, "SELECT close FROM prices_clean WHERE security_id = 'GB1' AND date = DATE '2026-04-16'") == [(A(13.54),)]


def test_temp_database_is_removed_at_exit():  # (review) every process left a folder in /tmp
    code = ("from agent import db; c = db.connect(); "
            "print(c.execute('SELECT path FROM duckdb_databases() WHERE NOT internal').fetchone()[0])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         cwd=Path(__file__).parent.parent)
    assert out.stdout.strip() and not os.path.exists(os.path.dirname(out.stdout.strip()))


def test_pinned_cost_in_both_currencies(con):  # ACC-4 bought 7,247 GB1 for 98,124.38 GBP on 2026-04-16 at 1.2366
    assert q(con, "SELECT cost, cost_usd FROM holdings(DATE '2026-11-30') WHERE account_id = 'ACC-4' AND security_id = 'GB1'") \
        == [(A(98124.38), A(121340.61))]


def test_build_works_from_a_folder_with_a_quote(tmp_path):  # (review 2) the path was pasted into the SQL
    data = tmp_path / "o'brien"
    shutil.copytree(Path(__file__).parent.parent / "data", data)
    db.build(tmp_path / "x.duckdb", data)


# --- findings from review round 7 ---
def test_settings_are_locked_and_memory_is_capped(con):  # nothing failed when these were dropped
    import duckdb
    with pytest.raises(Exception): con.execute("SET memory_limit = '8GB'")
    ref = duckdb.connect(); ref.execute("SET memory_limit = '512MB'")
    assert con.execute("SELECT current_setting('memory_limit')").fetchone() == ref.execute("SELECT current_setting('memory_limit')").fetchone()


def test_a_negative_dietz_denominator_gives_no_return(tmp_path):  # nullif caught only exactly zero
    data = tmp_path / "data"
    shutil.copytree(Path(__file__).parent.parent / "data", data)
    tx = data / "transactions.csv"
    tx.write_text(tx.read_text().rstrip("\n") + "\nT9999,2026-07-01,ACC-1,WITHDRAWAL,,,10000000,USD\n")
    db.build(tmp_path / "x.duckdb", data)
    row = db.connect(tmp_path / "x.duckdb").execute(
        "SELECT return_pct, v_start_usd + weighted_flow_usd FROM modified_dietz(DATE '2026-07-01', DATE '2026-07-31') "
        "WHERE scope = 'ACC-1'").fetchone()
    assert row[1] < 0 and row[0] is None
