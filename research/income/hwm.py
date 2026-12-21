"""Income portfolio with a high-water-mark withdrawal rule: 60/40, A, B, C.

Implements docs/specs/Income_HWM_Preregistration.md, LOCKED at 3d6f5d1 (2026-12-20). Reuses research/income/backtest.py (data,
signals, targets, metrics) unchanged; only the withdrawal rule is new. Reads only the local cache; no network.
Output: C:\\Script-Info\\Income-Portfolio\\run-hwm-<stamp>.

Usage (repo root):
    python research/income/hwm.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass, replace
from datetime import datetime

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import backtest as bt  # noqa: E402

LOCK_SHA = "3d6f5d1"
N_MONTHS = 24

INTERPRETATIONS = [
    "All interpretations of research/income/backtest.py apply (returns, costs, timing, part years, CPI, T-bills, trend tests).",
    "Protected line P starts at $500,000 on the first session and grows at each withdrawal date by (1 + pi + g x f), g = 1% "
    "(variants 0% and 2%), pi = CPI change since the previous withdrawal date, f = days/365.25 in part years else 1.",
    "W = max(0, V - P) on that session, V before withdrawal; T-bills first, then pro rata; the year-end rebalance follows.",
    "Income-floor variant: when W = 0, pay 2% x f of V, T-bills first then pro rata. The line is unchanged, so floor payments "
    "must be earned back before the next W > 0; the year-end rebalance restores the reserve weight (no separate refill step).",
    "H2 counts consecutive month-ends (plus the last session) with real V < $500,000; pass if the longest run <= 24.",
    "'Years until the first withdrawal after' a crisis year counts year-end withdrawal dates from that year's year-end (inclusive) "
    "until the first W > 0 (0 = paid at that year-end).",
]


@dataclass(frozen=True)
class H(bt.Cfg):
    line_growth: float = 0.01
    floor: bool = False


def simulate(cfg: H, ctx) -> dict:
    cal, R, rates, cpi_d = ctx["cal"], ctx["R"], ctx["rates"], ctx["cpi_d"]
    days = cal[(cal >= cfg.start) & (cal <= ctx["last"])]
    mes = ctx["mes"]
    year_last = set(pd.Series(days, index=days).groupby(days.year).max())
    year_last.add(days[-1])
    first_session = pd.Series(cal, index=cal).groupby(cal.year).min().to_dict()
    dynamic = cfg.kind in ("B", "C")
    decide_days = {m for m in mes if (not cfg.annual_trend or m.month == 12)}

    def reset(h, w, V):
        cur = {s: v for s, v in h.items() if s != "TB"}
        traded = sum(abs(w.get(s, 0.0) * V - cur.get(s, 0.0)) for s in set(cur) | set(w))
        V2 = V - cfg.cost * traded
        nh = {s: x * V2 for s, x in w.items()}
        nh["TB"] = V2 * (1 - sum(w.values()))
        return nh, traded

    def take(h, W):
        t_ = min(W, h["TB"])
        h["TB"] -= t_
        rest = W - t_
        if rest > 0:
            others = {s: v for s, v in h.items() if s != "TB"}
            tot = sum(others.values())
            for s in others:
                h[s] -= rest * others[s] / tot

    prior_me = mes[mes < days[0]][-1]
    cur_w, _ = bt.targets(cfg, prior_me if dynamic else days[0], ctx)
    h, turnover = reset({"TB": bt.CAPITAL}, cur_w, bt.CAPITAL)
    pending = None
    V_prev = sum(h.values())
    P, base_t = bt.CAPITAL, days[0]
    vals, twr, wdr, tb_share, line = [V_prev], [1.0], [], [h["TB"] / V_prev], [P]
    for k in range(1, len(days)):
        t = days[k]
        for s in h:
            if s == "TB":
                h["TB"] *= 1 + rates[t] / 252.0
            else:
                r = R.at[t, s] if s in R.columns else 0.0
                h[s] *= 1 + (r if np.isfinite(r) else 0.0)
        V = sum(h.values())
        if pending is not None:
            h, tr_ = reset(h, pending, V)
            turnover += tr_
            cur_w, pending = pending, None
            V = sum(h.values())
        W = 0.0
        if t in year_last:
            first_part = base_t == days[0] and days[0] != first_session[days[0].year]
            last_part = t == days[-1] and not (t.month == 12 and t.day >= 29)
            f = min((t - base_t).days / 365.25, 1.0) if (first_part or last_part) else 1.0
            pi = cpi_d[t] / cpi_d[base_t] - 1
            P = P * (1 + pi + cfg.line_growth * f)
            W = max(0.0, V - P)
            kind = "above_line" if W > 0 else "none"
            if W == 0 and cfg.floor:
                W, kind = min(0.02 * f * V, V), "floor"
            take(h, W)
            V = sum(h.values())
            wdr.append({"date": str(t.date()), "year": t.year, "line": round(P, 2), "value_before": round(V + W, 2),
                        "inflation": round(pi, 5), "fraction_of_year": round(f, 4), "withdrawal": round(W, 2), "kind": kind,
                        "withdrawal_start_dollars": round(W * cpi_d[days[0]] / cpi_d[t], 2)})
            if t != days[-1]:
                h, tr_ = reset(h, cur_w, V)
                turnover += tr_
                V = sum(h.values())
            base_t = t
        if dynamic and t in decide_days and t != days[-1]:
            pending, _ = bt.targets(cfg, t, ctx)
        twr.append(twr[-1] * (V + W) / V_prev)
        vals.append(V)
        tb_share.append(h["TB"] / V if V > 0 else 0.0)
        line.append(P)
        V_prev = V
    return {"days": days, "V": pd.Series(vals, index=days), "twr": pd.Series(twr, index=days), "withdrawals": wdr,
            "decisions": [], "turnover": turnover, "tb_share": pd.Series(tb_share, index=days), "line": pd.Series(line, index=days)}


def judge(res: dict, ctx) -> dict:
    e = bt.evaluate(res, ctx, None)
    rep = e["report"]
    w = pd.DataFrame(res["withdrawals"])
    paid = (w.withdrawal > 0).values
    longest_none = bt._longest(~paid)
    after = {}
    for y in (2008, 2020, 2022):
        idx = w.index[w.year >= y]
        if len(idx) == 0:
            continue
        first = next((i for i in idx if paid[i]), None)
        after[str(y)] = None if first is None else int(first - idx[0])
    gates = {
        "H1": {"pass": rep["end_value_real"] >= bt.CAPITAL, "end_real_value": rep["end_value_real"]},
        "H2": {"pass": rep["longest_month_ends_below_start_real"] <= N_MONTHS,
               "longest_month_ends_below_start_real": rep["longest_month_ends_below_start_real"]},
        "H3": {"pass": rep["real_cagr_before_withdrawals"] >= 0.03, "real_cagr_before_withdrawals": rep["real_cagr_before_withdrawals"]},
    }
    rep.update({"longest_run_of_years_without_withdrawal": longest_none, "years_until_first_withdrawal_after": after,
                "withdrawal_kinds": w.kind.value_counts().to_dict(),
                "end_line_real": round(float(res["line"].iloc[-1] * ctx["cpi_d"][res["days"][0]] / ctx["cpi_d"][res["days"][-1]]), 0)})
    return {"pass_all": all(g["pass"] for g in gates.values()), "gates": gates, "report": rep}


def run() -> int:
    ctx = bt.build_ctx()
    code = b"".join(open(os.path.join(HERE, f), "rb").read() for f in ("hwm.py", "backtest.py", "checks.py"))
    header = {"study": "Income portfolio, high-water-mark rule", "plan_lock_commit": LOCK_SHA, "repo_head": bt._git("rev-parse", "--short", "HEAD"),
              "code_sha256_hwm_backtest_checks": hashlib.sha256(code).hexdigest(),
              "code_dirty": bool(bt._git("status", "--porcelain", "--", "research/income/")),
              "window": [str(bt.START.date()), str(ctx["last"].date())], "N_months_H2": N_MONTHS,
              "disclosure": "Same window, data and portfolios as the d5fa7bc study; returns before withdrawals were known; N chosen "
                            "knowing the earlier results.", "interpretations": INTERPRETATIONS,
              "run_at": datetime.now().isoformat(timespec="seconds")}
    cands = {"60/40": H("60/40", "bench"), "A": H("A", "A"), "B": H("B", "B"), "C": H("C", "C")}
    raw, res = {}, {}
    for v, c in cands.items():
        raw[v] = simulate(c, ctx)
        res[v] = judge(raw[v], ctx)
        print(f"{v}: pass_all={res[v]['pass_all']} " + " ".join(f"{g}={'PASS' if x['pass'] else 'fail'}" for g, x in res[v]["gates"].items()))
    passing = [v for v in cands if res[v]["pass_all"]]
    if passing:
        sel = max(passing, key=lambda v: res[v]["report"]["total_withdrawn_start_dollars"])
        verdict = {"selected": sel, "passing": passing, "verdict": f"GO: {sel} (largest real withdrawals among passes); paper-live gate next",
                   "multiple_testing": "4 candidates received a verdict"}
    else:
        verdict = {"selected": None, "passing": [], "verdict": "NO-GO: no candidate passes H1-H3"}
    header["verdict"] = verdict
    print(verdict["verdict"])
    sens = {}
    for v, c in cands.items():
        for name, cfg in ((f"{v}/floor_2pct", replace(c, floor=True)), (f"{v}/line_plus_0", replace(c, line_growth=0.0)),
                          (f"{v}/line_plus_2", replace(c, line_growth=0.02)), (f"{v}/from_2016", replace(c, start=pd.Timestamp("2016-01-04")))):
            j = judge(simulate(cfg, ctx), ctx)
            r = j["report"]
            sens[name] = {"total_withdrawn_start_dollars": r["total_withdrawn_start_dollars"], "end_value_real": r["end_value_real"],
                          "longest_below_start": r["longest_month_ends_below_start_real"],
                          "years_without_withdrawal_longest": r["longest_run_of_years_without_withdrawal"],
                          "gates_would_pass": {g: x["pass"] for g, x in j["gates"].items()}}
    out = os.path.join(bt.OUT, f"run-hwm-{datetime.now():%Y%m%d-%H%M%S}")
    os.makedirs(out, exist_ok=True)
    json.dump({"header": header, "results": res, "sensitivities_reported_only": sens}, open(os.path.join(out, "summary.json"), "w"),
              indent=1, default=str)
    pd.DataFrame({**{f"{v}_V": raw[v]["V"] for v in raw}, **{f"{v}_line": raw[v]["line"] for v in raw},
                  **{f"{v}_twr": raw[v]["twr"] for v in raw}}).to_csv(os.path.join(out, "values.csv"))
    for v in raw:
        pd.DataFrame(raw[v]["withdrawals"]).to_csv(os.path.join(out, f"withdrawals_{v.replace('/', '-')}.csv"), index=False)
    print(json.dumps({"verdict": verdict, "results": res, "sensitivities": sens}, indent=1, default=str)[:20000])
    print("Output:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
