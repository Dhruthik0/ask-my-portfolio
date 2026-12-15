import pytest

from conftest import A, q


def test_realized_gains(con):
    got = dict(q(con, "SELECT txn_id, gain FROM realized_gains"))
    assert got == {"T0084": A(-173.80), "T0092": A(-836.49), "T0094": A(4368.72), "T0103": A(909.84),
                   "T0116": A(254.80), "T0126": A(6697.42), "T0128": A(1563.22)}
    assert q(con, "SELECT sum(gain_usd) FROM realized_gains")[0][0] == pytest.approx(13737.81, abs=0.02)


def test_dietz_q3(con):
    got = dict(q(con, "SELECT scope, return_pct FROM modified_dietz(DATE '2026-07-01', DATE '2026-09-30')"))
    assert got["ACC-1"] == A(-3.1977) and got["ACC-2"] == A(-6.5093)
    assert got["ACC-3"] == A(1.7629) and got["ACC-4"] == A(-8.1748) and got["ALL"] == A(-4.0517)
    assert {"Mei Lin", "Tomas Novak"} <= set(got)


def test_dietz_from_year_start(con):   # Review Focus 2
    rows = q(con, "SELECT scope, v_start_usd, return_pct FROM modified_dietz(DATE '2026-01-01', DATE '2026-11-30')")
    assert len(rows) == 7 and all(v == 0 and r is not None for _, v, r in rows)


def test_dietz_no_flows_is_simple_return(con):   # October has no deposits or withdrawals
    s, e, r = q(con, "SELECT v_start_usd, v_end_usd, return_pct FROM modified_dietz(DATE '2026-10-01', DATE '2026-10-31') WHERE scope='ALL'")[0]
    assert r == A((e - s) / s * 100)


def test_positions_daily_matches_holdings(con):
    assert q(con, "SELECT sum(value_usd) FROM positions_daily WHERE date='2026-09-30'")[0][0] == pytest.approx(631818.64, abs=0.02)


def test_fees_usd_by_account(con):
    got = dict(q(con, "SELECT account_id, sum(amount_usd) FROM txn_clean WHERE type='FEE' GROUP BY 1"))
    assert got == {"ACC-1": A(363.23), "ACC-2": A(371.25), "ACC-3": A(334.71), "ACC-4": A(317.54)}
