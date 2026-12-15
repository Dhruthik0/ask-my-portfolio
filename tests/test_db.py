import pytest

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
