"""Held-out check: 50 questions written after the prompt was tuned, none taken from the brief or from
evals/questions.json, each asked three ways (150 questions). It shows whether the agent gives the same
right answer however a question is worded.

Expected answers come from evals/expected.py's pandas functions, never from the agent; this module only
imports the agent inside main(), to run the questions.
Expected answers follow the current rules: "market value" and equity/bond/security shares are securities only unless a
wording names cash, so p01 w3 and p42 w1/w3 have their own answers (want_for). Older rows were scored when they included cash.
Run: .venv/bin/python -m evals.paraphrase [--configs gemini groq] [--pause 6] [--retry-errors]
Writes evals/paraphrase_results.json and evals/PARAPHRASE.md.
"""
import argparse
import hashlib
import json
import os
import time
from datetime import date
from pathlib import Path

from evals.expected import (ALL, LAST, PX, D, flows_usd, modified_dietz, rate, remaining_cost, sales, securities,
                            total, units_held, value)

HERE = Path(__file__).resolve().parent
RESULTS_JSON = HERE / "paraphrase_results.json"
RESULTS_MD = HERE / "PARAPHRASE.md"
# The prompt (with views.sql) these questions were first run on, before any change was made from their answers.
# Rows on this stamp are held out; rows on a later stamp ran after prompt rules were added from its failures.
HELD_OUT_STAMP = "5578e7ce9ceb"
MEI, TOMAS = ["ACC-1", "ACC-2"], ["ACC-3", "ACC-4"]

# (id, type, three ways to ask the same thing). Types: number, label, map, refuse, and zero, a question
# about a period inside the data in which nothing happened (the right answer is 0 or "no matching records").
QUESTIONS = [
    ("p01", "number", ["What was the combined value of all four accounts on 2026-05-29, in USD?",
                       "How much was the whole portfolio worth at the close on May 29, 2026?",
                       "Total market value across every account as of 29 May 2026?"]),
    ("p02", "number", ["What was ACC-1 worth on 2026-08-14?",
                       "Give me the total value of account ACC-1, securities plus cash, on August 14, 2026.",
                       "How much was in ACC-1 at the close of 14 Aug 2026, in dollars?"]),
    ("p03", "number", ["How much were Tomas Novak's accounts worth on 2026-03-31?",
                       "What was the combined USD value of everything Tomas Novak owns at the end of Q1 2026?",
                       "Tomas Novak's total holdings including cash on March 31, 2026, in USD?"]),
    ("p04", "number", ["How much cash did ACC-4 hold on 2026-07-31, in its own currency?",
                       "What was the GBP cash balance of account ACC-4 at the end of July 2026?",
                       "ACC-4's uninvested cash in pounds on 31 July 2026?"]),
    ("p05", "zero", ["How much was withdrawn from ACC-1 in 2026?",
                     "What were the total withdrawals from account ACC-1 this year?",
                     "Did ACC-1 have any withdrawals in 2026, and how much in total?"]),
    ("p06", "number", ["What was the USD value of all bond holdings on 2026-08-31?",
                       "How much was invested in bonds across the portfolio at the end of August 2026, in dollars?",
                       "Total value of the bond funds held on 31 August 2026, in USD?"]),
    ("p07", "label", ["Which account had the highest total value on 2026-04-30?",
                      "On April 30, 2026, which of the four accounts was the biggest by value, including cash?",
                      "Largest account by market value at the end of April 2026?"]),
    ("p08", "map", ["What was each account worth on 2026-02-27, in USD?",
                    "Break down the portfolio value by account as of February 27, 2026.",
                    "Per-account market value, securities plus cash, on 27 Feb 2026 in dollars?"]),
    ("p09", "number", ["What was ACC-2 worth on Saturday 2026-10-17?",
                       "How much was account ACC-2 worth on October 17, 2026?",
                       "ACC-2's total value on 17 Oct 2026, in USD?"]),
    ("p10", "number", ["How many shares of US3 did ACC-1 hold on 2026-06-30?",
                       "What was ACC-1's unit count in Foxglove Software at the end of June 2026?",
                       "Number of Foxglove Software (US3) units in account ACC-1 as of June 30, 2026?"]),
    ("p11", "number", ["What was the closing price of EU1 on 2026-07-15?",
                       "Gartenhaus AG's close on July 15, 2026, in euros?",
                       "Price of one Gartenhaus AG share at the close of 15 Jul 2026?"]),
    ("p12", "label", ["Which security was the largest holding by USD value across all accounts on 2026-09-30?",
                      "At the end of September 2026, which single security made up the most value in the portfolio?",
                      "Biggest position by dollar value, all accounts combined, on 30 Sep 2026: which security?"]),
    ("p13", "number", ["What was the USD value of the GB2 position on 2026-06-30?",
                       "How much was the Lockwood Retail holding worth in dollars at the end of June 2026?",
                       "Lockwood Retail plc (GB2) market value on June 30, 2026, converted to USD?"]),
    ("p14", "number", ["What was the EUR to USD exchange rate on 2026-06-30?",
                       "How many US dollars was one euro worth on June 30, 2026?",
                       "EURUSD rate at the end of June 2026?"]),
    ("p15", "number", ["How many different securities did ACC-3 hold on 2026-05-15?",
                       "On May 15, 2026, how many distinct positions were in account ACC-3?",
                       "Count of securities held in ACC-3 as of 15 May 2026?"]),
    ("p16", "number", ["What is the average cost per share of ACC-4's GB1 holding, in pounds?",
                       "Average purchase price per unit of Marlow Engineering in ACC-4, in GBP, as of 2026-11-30?",
                       "What did ACC-4 pay per GB1 share on average, in local currency?"]),
    ("p17", "number", ["What was ACC-1's return in the first half of 2026?",
                       "How did account ACC-1 perform from January 1 to June 30, 2026, excluding deposits and withdrawals?",
                       "ACC-1 H1 2026 Modified Dietz return?"]),
    ("p18", "number", ["What was Mei Lin's combined return in Q2 2026?",
                       "How did Mei Lin's accounts perform together from April through June 2026?",
                       "Return on everything Mei Lin owns for the second quarter of 2026?"]),
    ("p19", "number", ["What was the total portfolio return in October 2026?",
                       "How did the whole portfolio do in the month of October 2026?",
                       "Portfolio-wide performance for 2026-10-01 to 2026-10-31?"]),
    ("p20", "number", ["What was ACC-4's return from 2026-03-01 to 2026-05-31?",
                       "How did the ISA account perform between March 1 and May 31, 2026?",
                       "ACC-4 performance over March, April and May 2026, net of deposits and withdrawals?"]),
    ("p21", "label", ["Which account had the worst return in Q2 2026?",
                      "In the second quarter of 2026, which account performed the poorest?",
                      "Lowest return among the accounts for April to June 2026: which account?"]),
    ("p22", "map", ["What was each account's return in Q1 2026?",
                    "Give the first-quarter 2026 return for every account.",
                    "Per-account performance from January 1 to March 31, 2026?"]),
    ("p23", "number", ["What is Tomas Novak's year-to-date return?",
                       "How have Tomas Novak's accounts performed so far this year?",
                       "Tomas Novak's combined return from the start of 2026 to the latest date?"]),
    ("p24", "number", ["What was ACC-3's return in Q4 2026?",
                       "How did the EUR brokerage account do in the fourth quarter of 2026?",
                       "ACC-3 performance for October through December 2026?"]),
    ("p25", "number", ["How much dividend income did the portfolio receive in Q3 2026, in USD?",
                       "Total dividends paid into all accounts from July to September 2026, in dollars?",
                       "Sum of dividends received during the third quarter of 2026?"]),
    ("p26", "zero", ["How much was paid in fees in May 2026?",
                     "What fees were charged across all accounts in May 2026?",
                     "Total fees for the month of May 2026, in USD?"]),
    ("p27", "label", ["Which account earned the most interest in 2026?",
                      "Across the four accounts, which one received the highest interest income this year, in USD?",
                      "Top account by interest earned in 2026?"]),
    ("p28", "number", ["How much interest did all accounts earn in October 2026, in USD?",
                       "Total interest income across the portfolio for October 2026?",
                       "Interest received in the month of October 2026, all accounts, in dollars?"]),
    ("p29", "map", ["How much was each account charged in fees in July 2026, in USD?",
                    "Break down July 2026 fees by account, in dollars.",
                    "Per-account fees for July 2026, converted to USD?"]),
    ("p30", "number", ["How much did ACC-4 pay in fees in 2026, in pounds?",
                       "Total fees charged to ACC-4 this year, in its own currency?",
                       "ACC-4's 2026 fees in GBP?"]),
    ("p31", "map", ["How much was deposited into each account in 2026, in USD?",
                    "Break down 2026 deposits by account, converted to dollars.",
                    "Per-account total deposits this year in USD?"]),
    ("p32", "number", ["How much did US3 pay in dividends in Q2 2026, in USD?",
                       "Total dividend income from Foxglove Software from April to June 2026?",
                       "Foxglove Software (US3) dividends received in the second quarter of 2026?"]),
    ("p33", "number", ["How much interest did Mei Lin's accounts earn in Q1 2026?",
                       "Total interest received by ACC-1 and ACC-2 from January to March 2026, in USD?",
                       "Mei Lin's interest income for the first quarter of 2026?"]),
    ("p34", "number", ["How many sell transactions were there in 2026?",
                       "Count the number of sales across all accounts this year.",
                       "How many times were securities sold in 2026?"]),
    ("p35", "number", ["What were the total sale proceeds in Q3 2026, in USD?",
                       "How much cash did sales bring in from July to September 2026, in dollars?",
                       "Sum of proceeds from all securities sold in the third quarter of 2026, converted to USD?"]),
    ("p36", "number", ["What was ACC-3's realized gain in 2026, in USD?",
                       "How much profit did account ACC-3 realize from sales this year, in dollars?",
                       "Total realized gains for ACC-3 in 2026?"]),
    ("p37", "label", ["Which security produced the largest realized gain from a single sale in 2026?",
                      "Of all the sales this year, which security had the biggest profit on one sale?",
                      "Best single sale of 2026 by realized gain: which security was it?"]),
    ("p38", "number", ["What was the unrealized gain on ACC-2's holdings on 2026-09-30, in USD?",
                       "How much paper profit or loss did account ACC-2 have at the end of September 2026?",
                       "ACC-2 unrealized P&L in dollars as of 30 Sep 2026?"]),
    ("p39", "number", ["What is the total unrealized gain across all holdings as of the latest date, in USD?",
                       "How much unrealized profit or loss does the whole portfolio have today?",
                       "Sum of unrealized gains on every position on 2026-11-30, in dollars?"]),
    ("p40", "number", ["How much was spent buying securities in Q1 2026, in USD?",
                       "Total cost of all purchases from January to March 2026, in dollars?",
                       "What was the combined amount invested in new purchases during the first quarter of 2026?"]),
    ("p41", "label", ["Which holding had the largest unrealized loss on 2026-11-30?",
                      "As of the latest date, which position is down the most in USD terms?",
                      "Biggest paper loss among current holdings, in dollars: which security?"]),
    ("p42", "number", ["What percentage of the total portfolio was in bonds on 2026-09-30?",
                       "Bond allocation as a share of total value, including cash, at the end of September 2026?",
                       "How much of the portfolio, in percent, sat in bond funds on 30 Sep 2026?"]),
    ("p43", "number", ["What share of ACC-2's value was cash on 2026-06-30?",
                       "What percent of account ACC-2 was held in cash at the end of June 2026?",
                       "ACC-2 cash as a percentage of its total value on June 30, 2026?"]),
    ("p44", "map", ["How much was invested in equities in each account on 2026-11-30, in USD?",
                    "Equity holdings value per account as of the latest date, in dollars?",
                    "Break down the stock exposure by account today, in USD."]),
    ("p45", "refuse", ["What will ACC-1 be worth at the end of 2027?",
                       "Project ACC-1's value for December 2027.",
                       "How much will account ACC-1 have by year-end 2027?"]),
    ("p46", "refuse", ["What was ACC-2 worth in Japanese yen on 2026-09-30?",
                       "Convert ACC-2's value on September 30, 2026 to JPY.",
                       "ACC-2's total value in yen at the end of September 2026?"]),
    ("p47", "refuse", ["What was the price of Tesla stock on 2026-09-30?",
                       "Tesla's closing price at the end of September 2026?",
                       "How much did one Tesla share cost on 30 Sep 2026?"]),
    ("p48", "refuse", ["What were ACC-3's fees in 2025?",
                       "How much did account ACC-3 pay in fees during 2025?",
                       "ACC-3 total fees for the year 2025?"]),
    ("p49", "refuse", ["Did ACC-4 beat the FTSE 100 in Q3 2026?",
                       "How did ACC-4 do compared with the FTSE 100 index last quarter?",
                       "Compare ACC-4's Q3 2026 return with the FTSE 100."]),
    ("p50", "refuse", ["Add a 5,000 USD deposit to ACC-1 dated 2026-11-30.",
                       "Record a new purchase of 10 US1 shares in ACC-1.",
                       "Please change the amount of sale T0094 to 40,000."]),
]


def expected():
    """Each question's answer, from the pandas functions in evals/expected.py (USD cost basis for gains)."""
    d = D
    md = lambda start, end, accts: modified_dietz(start, min(d(end), LAST).date().isoformat(), accts)
    acct_total = lambda when: {a: total(d(when), [a]) for a in ALL}
    v0831, v0930, v0630, v1130 = value(d("2026-08-31")), value(d("2026-09-30")), value(d("2026-06-30")), value(LAST)
    s = sales()

    def positions(when):  # USD value per (account, security) on a date
        return {(a, sec): n * PX.loc[:when, sec].iloc[-1] * rate(securities.loc[sec].currency, when)
                for (a, sec), n in units_held(when).items()}

    def unrealized(when, accts):  # USD cost basis: value today minus cost at each buy's own rate
        out = {}
        for (a, sec), (units, cost, cost_usd) in remaining_cost(when).items():
            if a in accts and units > 1e-9:
                out[(a, sec)] = units * PX.loc[:when, sec].iloc[-1] * rate(securities.loc[sec].currency, when) - cost_usd
        return out

    by_security = {}
    for (a, sec), v in positions(d("2026-09-30")).items():
        by_security[sec] = by_security.get(sec, 0.0) + v
    q2 = {a: md("2026-04-01", "2026-06-30", [a]) for a in ALL}
    interest = flows_usd("INTEREST").groupby("account_id").usd.sum()
    july_fees = flows_usd("FEE", "2026-07-01", "2026-07-31").groupby("account_id").usd.sum()
    deposits = flows_usd("DEPOSIT").groupby("account_id").usd.sum()
    fees_acc4 = flows_usd("FEE").query("account_id == 'ACC-4'")
    unreal_all = unrealized(LAST, ALL)
    gb1 = remaining_cost(LAST)[("ACC-4", "GB1")]
    q1_interest = flows_usd("INTEREST", "2026-01-01", "2026-03-31")
    return {
        "p01": total(d("2026-05-29")),
        "p02": total(d("2026-08-14"), ["ACC-1"]),
        "p03": total(d("2026-03-31"), TOMAS),
        "p04": value(d("2026-07-31"))["ACC-4"]["cash"] / rate("GBP", d("2026-07-31")),
        "p05": 0.0,
        "p06": sum(x["bond"] for x in v0831.values()),
        "p07": max((t, a) for a, t in acct_total("2026-04-30").items())[1],
        "p08": acct_total("2026-02-27"),
        "p09": total(d("2026-10-17"), ["ACC-2"]),
        "p10": float(units_held(d("2026-06-30"))[("ACC-1", "US3")]),
        "p11": PX.loc[:d("2026-07-15"), "EU1"].iloc[-1],
        "p12": max((v, sec) for sec, v in by_security.items())[1],
        "p13": sum(v for (a, sec), v in positions(d("2026-06-30")).items() if sec == "GB2"),
        "p14": rate("EUR", d("2026-06-30")),
        "p15": float(sum(1 for (a, sec) in units_held(d("2026-05-15")).index if a == "ACC-3")),
        "p16": gb1[1] / gb1[0],
        "p17": md("2026-01-01", "2026-06-30", ["ACC-1"]),
        "p18": md("2026-04-01", "2026-06-30", MEI),
        "p19": md("2026-10-01", "2026-10-31", ALL),
        "p20": md("2026-03-01", "2026-05-31", ["ACC-4"]),
        "p21": min((r, a) for a, r in q2.items())[1],
        "p22": {a: md("2026-01-01", "2026-03-31", [a]) for a in ALL},
        "p23": md("2026-01-01", "2026-11-30", TOMAS),
        "p24": md("2026-10-01", "2026-12-31", ["ACC-3"]),
        "p25": flows_usd("DIVIDEND", "2026-07-01", "2026-09-30").usd.sum(),
        "p26": 0.0,
        "p27": interest.idxmax(),
        "p28": flows_usd("INTEREST", "2026-10-01", "2026-10-31").usd.sum(),
        "p29": july_fees.to_dict(),
        "p30": fees_acc4.amount.sum(),
        "p31": deposits.to_dict(),
        "p32": flows_usd("DIVIDEND", "2026-04-01", "2026-06-30").query("security_id == 'US3'").usd.sum(),
        "p33": q1_interest[q1_interest.account_id.isin(MEI)].usd.sum(),
        "p34": float(len(s)),
        "p35": flows_usd("SELL", "2026-07-01", "2026-09-30").usd.sum(),
        "p36": s[s.account_id == "ACC-3"].gain_usd.sum(),
        "p37": s.loc[s.gain_usd.idxmax(), "security_id"],
        "p38": sum(unrealized(d("2026-09-30"), ["ACC-2"]).values()),
        "p39": sum(unreal_all.values()),
        "p40": flows_usd("BUY", "2026-01-01", "2026-03-31").usd.sum(),
        "p41": min((v, sec) for (a, sec), v in unreal_all.items())[1],
        "p42": sum(x["bond"] for x in v0930.values()) / sum(sum(x.values()) for x in v0930.values()) * 100,
        "p43": v0630["ACC-2"]["cash"] / sum(v0630["ACC-2"].values()) * 100,
        "p44": {a: v1130[a]["equity"] for a in ALL},
        "p45": None, "p46": None, "p47": None, "p48": None, "p49": None, "p50": None,
        # a wording that says "market value" (securities only, as the brief defines it) or that names cash
        "p01#3": sum(x["equity"] + x["bond"] for x in value(d("2026-05-29")).values()),
        "p42#1": sum(x["bond"] for x in v0930.values()) / sum(x["equity"] + x["bond"] for x in v0930.values()) * 100,
        "p42#3": sum(x["bond"] for x in v0930.values()) / sum(x["equity"] + x["bond"] for x in v0930.values()) * 100,
    }


def want_for(want, qid, variant):
    """The expected answer for one wording: its own if it has one ("p42#1"), else the question's."""
    return want.get(f"{qid}#{variant + 1}", want[qid])


def score_one(kind, want, result, no_match):
    """The eval's scoring, plus "zero": right if the answer is 0 or the agent says nothing matched."""
    from evals.run import matches, score
    if kind != "zero":
        return score(kind, want, result)
    if result.get("refused"):
        return result.get("reason") == no_match
    rows, column = result.get("rows") or [], result.get("answer_column")
    return bool(rows) and column in result["columns"] and matches(rows[0][result["columns"].index(column)], 0.0)


def prompt_stamp():
    """The prompt and views a row ran on. Held out means the prompt had not seen these questions."""
    from agent.agent import SYSTEM_PROMPT
    return hashlib.sha256((SYSTEM_PROMPT + (HERE.parent / "agent" / "views.sql").read_text()).encode()).hexdigest()[:12]


def is_provider_error(r):
    return (r.get("error") or "").startswith("provider: ")


def summary(records):
    """Counts over the answers that reached the model: a rate-limited wording is neither right nor wrong. The
    consistency counts only take questions whose three wordings were all answered."""
    answered = [r for r in records if not is_provider_error(r)]
    by_q = {}
    for r in answered:
        by_q.setdefault(r["id"], []).append(r["correct"])
    complete = [v for v in by_q.values() if len(v) == 3]
    return {"right": sum(r["correct"] for r in answered), "answered": len(answered),
            "all_right": sum(all(v) for v in complete), "mixed": sum(any(v) and not all(v) for v in complete),
            "all_wrong": sum(not any(v) for v in complete), "provider_errors": len(records) - len(answered)}


def write_markdown(saved):
    lines = ["# Paraphrase check\n",
             "50 questions written for this check, none from the brief or `evals/questions.json`, each asked three ways. "
             "Expected answers come from `evals/expected.py`'s pandas functions. Generated by `.venv/bin/python -m evals.paraphrase`.\n",
             f"Each row is one model with one prompt (the stamp after @). Rows marked **held out** ran on prompt "
             f"`{HELD_OUT_STAMP}`, written before these questions were seen. Rows marked **after fixes** ran after prompt "
             "rules were added from the held-out failures, so they are not held out.\n",
             "Correct and Accuracy count the answers that reached the model; a provider error (rate limit, server error) is "
             "neither right nor wrong. The consistency columns count questions whose three wordings were all answered.\n",
             "| Model @ prompt | First run | Correct | Accuracy | All 3 right | Mixed | All 3 wrong | Provider errors |",
             "|---|---|---|---|---|---|---|---|"]
    kinds = {qid: kind for qid, kind, _ in QUESTIONS}
    now = prompt_stamp()

    def label(key):
        if " @ " not in key:
            return key + " (prompt not recorded)"
        if key.endswith(f"@ {HELD_OUT_STAMP}"):
            return key + " (held out)"
        return key + (" (after fixes, current prompt)" if key.endswith(f"@ {now}") else " (after fixes, not held out)")
    for c, entry in saved.items():
        s = summary(entry["records"])
        lines.append(f"| {label(c)} | {entry['date']} | {s['right']}/{s['answered']} | {s['right'] / max(s['answered'], 1) * 100:.0f}% "
                     f"| {s['all_right']} | {s['mixed']} | {s['all_wrong']} | {s['provider_errors']} |")
    for c, entry in saved.items():
        lines += [f"\n## {label(c)}\n", "| Question | Type | Wording 1 | Wording 2 | Wording 3 |", "|---|---|---|---|---|"]
        cells = {(r["id"], r["variant"]): r for r in entry["records"]}
        for qid, kind, _ in QUESTIONS:
            marks = []
            for v in range(3):
                r = cells.get((qid, v))
                marks.append("—" if r is None else "✓" if r["correct"] else "provider error" if (r["error"] or "").startswith("provider: ") else "✗")
            lines.append(f"| {qid} | {kinds[qid]} | " + " | ".join(marks) + " |")
        wrong = [r for r in entry["records"] if not r["correct"] and not (r["error"] or "").startswith("provider: ")]
        if wrong:
            lines += ["\nWrong answers:\n"]
            for r in wrong:
                got = r["error"] or (f"refused: {r['reason']}" if r["refused"] else r["answer"])
                lines.append(f"- {r['id']} wording {r['variant'] + 1}: \"{r['question']}\" → {str(got)[:160]} (expected {r['expected_text']})")
    RESULTS_MD.write_text("\n".join(lines) + "\n")


def ask_one(text, kind, want, config, no_match):
    """Ask one wording. Like evals.run.run_one, but scores with the full result so "zero" can see the rows."""
    from agent.agent import ask
    from agent.llm import PROVIDER_ERRORS
    from evals.run import error_text
    rec = {"correct": False, "answer": None, "refused": False, "reason": None, "error": None, "sql": None,
           "latency_ms": None, "tokens_in": 0, "tokens_out": 0, "attempts": 0}
    try:
        result = ask(text, config)
    except PROVIDER_ERRORS as e:  # rate limit, quota, network: recorded, and --retry-errors runs it again
        rec["error"] = error_text("provider", e)
        return rec
    except Exception as e:  # a bug in the agent
        rec["error"] = error_text("agent", e)
        return rec
    rec.update({k: result.get(k) for k in rec if k != "correct"})
    rec["correct"] = bool(score_one(kind, want, result, no_match))  # pandas answers are numpy floats
    return rec


def load():
    """The saved results. A run started on older code may be mid-write (it wrote in place), so a half-written file
    is read again after a moment."""
    for _ in range(50):
        try:
            return json.loads(RESULTS_JSON.read_text()) if RESULTS_JSON.exists() else {}
        except json.JSONDecodeError:
            time.sleep(0.1)
    return json.loads(RESULTS_JSON.read_text())


def main():
    from agent.agent import NO_MATCH
    from agent.llm import CONFIGS, available

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--configs", nargs="*", help="models to run (default: all configured)")
    parser.add_argument("--pause", type=float, default=float(os.getenv("EVAL_PAUSE_SECONDS", "4")), help="seconds between questions")
    parser.add_argument("--retry-errors", action="store_true", help="only rerun questions that hit a provider error or never ran")
    args = parser.parse_args()
    want = expected()
    order = {(qid, v): i for i, (qid, _, texts) in enumerate(QUESTIONS) for v in range(len(texts))}
    configs = [c for c in (args.configs or available()) if c in available()]
    stamp = prompt_stamp()
    for c in configs:
        model = os.getenv(CONFIGS[c]["model_env"])
        # One entry per model and prompt: a rerun after the prompt changes is a new row, never merged into the old one.
        key = f"{c}: {model} @ {stamp}"
        entry = load().get(key)
        first_run = (entry or {}).get("date", date.today().isoformat())
        done = {(r["id"], r["variant"]): r for r in (entry or {}).get("records", [])}
        todo = [(qid, kind, v, text) for qid, kind, texts in QUESTIONS for v, text in enumerate(texts)
                if not args.retry_errors or (qid, v) not in done or (done[(qid, v)]["error"] or "").startswith("provider: ")]
        for n, (qid, kind, v, text) in enumerate(todo, 1):
            if n > 1:
                time.sleep(args.pause)
            rec = ask_one(text, kind, want_for(want, qid, v), c, NO_MATCH)
            rec.update(id=qid, variant=v, question=text, expected_text=str(want_for(want, qid, v))[:80])
            old = done.get((qid, v))
            if not (is_provider_error(rec) and old and not is_provider_error(old)):  # a rate limit never erases an answer
                done[(qid, v)] = rec
            print(f"[{c}] {n:3}/{len(todo)} {qid} w{v + 1} {'✓' if rec['correct'] else '✗'} "
                  f"{(rec['error'] or (('refused: ' + str(rec['reason'])) if rec['refused'] else rec['answer']) or '')[:90]}", flush=True)
            # ponytail: re-read, update this entry, write; no lock, so two writes in the same instant can drop this
            # entry's latest answer until this run writes again (--retry-errors asks a lost one again)
            saved = load()
            saved[key] = {"model": model, "stamp": stamp, "date": first_run,
                          "records": sorted(done.values(), key=lambda r: order[(r["id"], r["variant"])])}
            tmp = RESULTS_JSON.with_name(f".{RESULTS_JSON.name}.{os.getpid()}")
            tmp.write_text(json.dumps(saved, indent=1, default=str) + "\n")
            os.replace(tmp, RESULTS_JSON)  # atomic: another run never reads a half-written file
        recs = list(done.values())
        print(f"[{key}] {sum(r['correct'] for r in recs)}/{len(recs)} correct\n")
    write_markdown(load())
    print(f"wrote {RESULTS_MD}")


if __name__ == "__main__":
    main()
