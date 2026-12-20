"""Expected answers for the eval, computed straight from the CSVs with pandas.

This file shares no code with agent/ and does not use DuckDB, so a mistake in the agent's views
shows up as a wrong answer instead of being copied into the expected answers.
Run: python -m evals.expected   (writes evals/expected.json and prints the README working)
"""
import json
from pathlib import Path

import pandas as pd

DATA = Path(__file__).resolve().parent.parent / "data"
OUT = Path(__file__).resolve().parent / "expected.json"

accounts = pd.read_csv(DATA / "accounts.csv")
securities = pd.read_csv(DATA / "securities.csv").set_index("security_id")
tx = pd.read_csv(DATA / "transactions.csv", parse_dates=["date"]).sort_values(["date", "txn_id"])
prices = pd.read_csv(DATA / "prices.csv", parse_dates=["date"])
fx = pd.read_csv(DATA / "fx_rates.csv", parse_dates=["date"])

# Data fix 1: GB1 is quoted in pence (close ~1354, but trade T0046 paid 13.54 a unit).
prices.loc[prices.security_id == "GB1", "close"] /= 100
# Data fix 2: T0127 is a CHF fee and there is no CHF rate. It is left out of every USD figure and of cash.
chf = tx[~tx.currency.isin(fx.currency.unique())]
tx = tx[tx.currency.isin(fx.currency.unique())]

PX = prices.pivot(index="date", columns="security_id", values="close").sort_index()
FX = fx.pivot(index="date", columns="currency", values="rate_to_usd").sort_index()
FIRST, LAST = FX.index.min(), FX.index.max()
ACCOUNT_CCY = accounts.set_index("account_id").currency
OWNER = accounts.set_index("account_id").owner
SIGN = {"DEPOSIT": 1, "SELL": 1, "DIVIDEND": 1, "INTEREST": 1, "BUY": -1, "FEE": -1, "WITHDRAWAL": -1}


def D(text):
    return pd.Timestamp(text)


def rate(ccy, d):
    """FX rate on d, or the last one before it (weekends)."""
    return FX.loc[:d, ccy].iloc[-1]


def usd(row):
    return row.amount * rate(row.currency, row.date)


def units_held(d):
    trades = tx[tx.type.isin(["BUY", "SELL"]) & (tx.date <= d)]
    signed = trades.units.where(trades.type == "BUY", -trades.units)
    held = signed.groupby([trades.account_id, trades.security_id]).sum()
    return held[held > 0]


def value(d):
    """Per account on d: equity, bond and cash in USD. Empty before the data starts."""
    if d < FIRST:
        return {a: {"equity": 0.0, "bond": 0.0, "cash": 0.0} for a in accounts.account_id}
    out = {a: {"equity": 0.0, "bond": 0.0, "cash": 0.0} for a in accounts.account_id}
    for (a, s), n in units_held(d).items():
        sec = securities.loc[s]
        out[a][sec.asset_class] += n * PX.loc[:d, s].iloc[-1] * rate(sec.currency, d)
    moved = tx[tx.date <= d]
    for a, amount in (moved.amount * moved.type.map(SIGN)).groupby(moved.account_id).sum().items():
        out[a]["cash"] += amount * rate(ACCOUNT_CCY[a], d)
    return out


def total(d, accts=None):
    v = value(d)
    return sum(sum(x.values()) for a, x in v.items() if accts is None or a in accts)


def modified_dietz(start, end, accts, in_usd=True):
    """R = (V_end - V_start - F) / (V_start + sum(w_i F_i)), w_i = (D - d_i) / D, days from the day before start."""
    base = D(start) - pd.Timedelta(days=1)
    end = D(end)
    days = (end - base).days

    def val(d):
        v = value(d)
        if in_usd:
            return sum(sum(v[a].values()) for a in accts)
        return sum(sum(v[a].values()) / (rate(ACCOUNT_CCY[a], d) if d >= FIRST else 1) for a in accts)

    flows = tx[tx.type.isin(["DEPOSIT", "WITHDRAWAL"]) & tx.account_id.isin(accts) & (tx.date > base) & (tx.date <= end)]
    f = [(r.amount if r.type == "DEPOSIT" else -r.amount) * (rate(r.currency, r.date) if in_usd else 1) for r in flows.itertuples()]
    w = [(days - (r.date - base).days) / days for r in flows.itertuples()]
    v0, v1 = val(base), val(end)
    return (v1 - v0 - sum(f)) / (v0 + sum(fi * wi for fi, wi in zip(f, w))) * 100


def sales():
    """Every sale with its average-cost gain: in local currency; in USD on a USD cost basis (proceeds at the sale-date
    rate, cost at each buy's own rate), which is the answer; and as the local gain x the sale-date rate, for comparison."""
    pos, out = {}, []
    for r in tx[tx.type.isin(["BUY", "SELL"])].itertuples():
        units, cost, cost_usd = pos.get((r.account_id, r.security_id), (0.0, 0.0, 0.0))
        if r.type == "BUY":
            pos[(r.account_id, r.security_id)] = (units + r.units, cost + r.amount, cost_usd + usd(r))
            continue
        avg, avg_usd = cost / units, cost_usd / units
        gain = r.amount - r.units * avg
        out.append({"txn_id": r.txn_id, "date": r.date.date().isoformat(), "account_id": r.account_id,
                    "security_id": r.security_id, "units": r.units, "proceeds": r.amount, "avg_cost": avg,
                    "gain": gain, "fx": rate(r.currency, r.date), "proceeds_usd": usd(r), "avg_cost_usd": avg_usd,
                    "gain_usd": usd(r) - r.units * avg_usd, "gain_at_sale_fx_usd": gain * rate(r.currency, r.date)})
        pos[(r.account_id, r.security_id)] = (units - r.units, cost - r.units * avg, cost_usd - r.units * avg_usd)
    return pd.DataFrame(out)


def remaining_cost(d):
    """Average cost of what is still held on d, per (account, security): in local currency and in USD at each buy's rate."""
    pos = {}
    for r in tx[tx.type.isin(["BUY", "SELL"]) & (tx.date <= d)].itertuples():
        units, cost, cost_usd = pos.get((r.account_id, r.security_id), (0.0, 0.0, 0.0))
        if r.type == "BUY":
            pos[(r.account_id, r.security_id)] = (units + r.units, cost + r.amount, cost_usd + usd(r))
        else:
            pos[(r.account_id, r.security_id)] = (units - r.units, cost - r.units * cost / units, cost_usd - r.units * cost_usd / units)
    return pos


def flows_usd(kind, start="2026-01-01", end="2026-11-30"):
    rows = tx[(tx.type == kind) & (tx.date >= D(start)) & (tx.date <= D(end))].copy()
    rows["usd"] = [usd(r) for r in rows.itertuples()]
    return rows


def dividend_yield(start, end):
    """Dividends received / average daily value on the business days the security was held, both in USD, pooled."""
    days = PX.loc[D(start):D(end)].index
    out = {}
    for s in securities.index:
        daily = []
        for d in days:
            held = units_held(d)
            n = held[held.index.get_level_values(1) == s].sum()
            if n > 0:
                daily.append(n * PX.loc[d, s] * rate(securities.loc[s].currency, d))
        if daily:
            paid = flows_usd("DIVIDEND", start, end)
            out[s] = paid[paid.security_id == s].usd.sum() / (sum(daily) / len(daily)) * 100
    return out


ALL = list(accounts.account_id)


def compute():
    q3 = {a: modified_dietz("2026-07-01", "2026-09-30", [a]) for a in ALL}
    v0630, v0930, v1130 = value(D("2026-06-30")), value(D("2026-09-30")), value(D("2026-11-30"))
    s = sales()
    fees = flows_usd("FEE")
    unreal = 0.0
    for (a, sec), (units, cost, cost_usd) in remaining_cost(D("2026-11-30")).items():
        if a == "ACC-1" and units > 0:
            ccy = securities.loc[sec].currency
            unreal += units * PX.loc[:D("2026-11-30"), sec].iloc[-1] * rate(ccy, D("2026-11-30")) - cost_usd
    yields = dividend_yield("2026-01-01", "2026-11-30")
    eq = sum(x["equity"] for x in v0630.values())
    return {
        "r1": sum(x["equity"] + x["bond"] for x in v0930.values()),  # market value: units x price x FX, no cash
        "r2": max(q3, key=q3.get),
        "r3": fees.groupby("account_id").usd.sum().to_dict(),
        "r4": s.gain_usd.sum(),
        "r5": eq / sum(x["equity"] + x["bond"] for x in v0630.values()) * 100,  # equity share of securities only
        "r6": None,
        "v1": sum(v0630["ACC-3"].values()),
        "v2": total(D("2026-09-27")),
        "v3": {o: total(D("2026-11-30"), [a for a in ALL if OWNER[a] == o]) for o in OWNER.unique()},
        "v4": {a: v1130[a]["cash"] / rate(ACCOUNT_CCY[a], D("2026-11-30")) for a in ALL},
        "t1": modified_dietz("2026-07-01", "2026-09-30", ALL),
        "t2": modified_dietz("2026-04-01", "2026-06-30", ["ACC-2"]),
        "t3": modified_dietz("2026-01-01", "2026-11-30", ALL),
        "i1": flows_usd("DIVIDEND").groupby("security_id").usd.sum().to_dict(),
        "i2": flows_usd("INTEREST").groupby("account_id").usd.sum().to_dict(),
        "i3": flows_usd("DEPOSIT").usd.sum(),
        "i4": flows_usd("WITHDRAWAL").query("account_id == 'ACC-2'").usd.sum(),
        "g1": s.groupby("security_id").gain_usd.sum().to_dict(),
        "g2": unreal,
        "g3": s.loc[s.gain_usd.idxmin(), "txn_id"],
        "u1": None, "u2": None, "u3": None, "u4": None,
        "a1": {k: v for k, v in yields.items() if securities.loc[k].asset_class == "bond"},
        "e1": None, "e2": None, "e3": None,
    }, {"q3": q3, "v0630": v0630, "v0930": v0930, "sales": s}


def report(expected, extra):
    """Working for the README: alternative readings and a hand check."""
    print("Q3 2026 returns per account, USD vs local currency:")
    for a in ALL:
        print(f"  {a}: USD {extra['q3'][a]:.4f}%   local {modified_dietz('2026-07-01', '2026-09-30', [a], in_usd=False):.4f}%")
    s = extra["sales"]
    print(f"Realized gain 2026: {s.gain_usd.sum():,.2f} USD on a USD cost basis (the answer: cost at buy-date FX); "
          f"{s.gain_at_sale_fx_usd.sum():,.2f} USD as the local gain x sale-date FX")
    v = extra["v0930"]
    print(f"2026-09-30 value: {sum(x['equity'] + x['bond'] for x in v.values()):,.2f} USD securities only; "
          f"{total(D('2026-09-30')):,.2f} USD with cash")
    v6 = extra["v0630"]
    eq = sum(x["equity"] for x in v6.values())
    print(f"2026-06-30 equity share: {eq / sum(x['equity'] + x['bond'] for x in v6.values()) * 100:.4f}% of securities only; "
          f"{eq / sum(sum(x.values()) for x in v6.values()) * 100:.4f}% with cash")
    print(f"CHF fee left out of USD totals: {chf[['txn_id', 'date', 'account_id', 'amount', 'currency']].to_dict('records')}")
    print("\nHand check, realized gain on all 2026 sales (average cost, USD cost basis):")
    for r in s.itertuples():
        print(f"  {r.txn_id} {r.account_id} {r.security_id}: {r.proceeds:,.2f} x {r.fx:.4f} = {r.proceeds_usd:,.2f} USD, "
              f"minus {r.units:g} x {r.avg_cost_usd:.6f} USD average cost = {r.gain_usd:,.2f} USD "
              f"(local gain {r.gain:,.2f} x {r.fx:.4f} = {r.gain_at_sale_fx_usd:,.2f})")
    print(f"  total = {s.gain_usd.sum():,.2f} USD ({s.gain_at_sale_fx_usd.sum():,.2f} at sale-date FX)")


if __name__ == "__main__":
    expected, extra = compute()
    OUT.write_text(json.dumps(expected, indent=2, default=float) + "\n")
    print(f"wrote {OUT.name} ({len(expected)} answers)\n")
    report(expected, extra)
