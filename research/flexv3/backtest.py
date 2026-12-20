"""Flex v3 backtest: trend entries + ratcheting ATR trailing stop.

Implements docs/specs/Flex_v3_Trend_Trailing_Stop_Preregistration.md, LOCKED at commit e0aa876 (2026-12-19).

Usage (repo root):
    python research/flexv3/backtest.py D      # step 1: window D (1999-01-04 -> 2015-12-31), versions T and T1, ETFs E-D

Window F is not implemented here and cannot be read by this file: D mode truncates every input at 2015-12-31 on load and
asserts it. Output goes to C:\\Script-Info\\FlexV3-Backtest\\run-D-<stamp>\\ (never the repo). READ-ONLY: no network.

Interpretations of the plan that the plan leaves open are listed in INTERPRETATIONS and written into every run header.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
from dataclasses import asdict, dataclass, replace
from datetime import datetime

import numpy as np
import pandas as pd

OUT = r"C:\Script-Info\FlexV3-Backtest"
CACHE = os.path.join(OUT, "cache")
LOCK_SHA = "e0aa876"
E_D = ["SPY", "QQQ", "IWM", "MDY", "XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY", "EFA", "EWJ", "TLT", "IEF", "GLD"]
D_START, D_END = pd.Timestamp("1999-01-04"), pd.Timestamp("2015-12-31")
G3_START, G3_END = pd.Timestamp("2000-01-03"), pd.Timestamp("2012-12-31")
CAPITAL = 5000.0

INTERPRETATIONS = [
    "E2 'top 25%': rank by MOM among symbols eligible that day (>= 260 own sessions, MOM defined); a symbol is in the top 25% "
    "when its rank (1 = highest) <= ceil(0.25 * n).",
    "E3: close_t >= max(close over the 50 sessions ending t) (ties count as a fresh high).",
    "Stop trigger: the settled close of session s is compared with the stop as it stood after session s-1; the ratchet then "
    "updates with session s (the stop never uses the close it is judged on).",
    "Initial stop and initial risk use ATR(14) of the entry session (the stop is set 'at entry'); sizing uses equity and ATR at "
    "the decision close t (known when the order is decided).",
    "Cash: if cash cannot cover the sized order, the share count is reduced to what cash covers (no margin); < 1 share = skipped.",
    "Open-position limit counts held positions not already flagged to exit, plus entries decided the same day.",
    "Re-entry block: a symbol may not be decided for entry until more than 10 sessions after its exit execution session.",
    "No decision is taken on the window's last session (it would execute outside the window); open positions are marked to "
    "market at the last close and are not counted as closed trades.",
    "Costs: 2 cents per share per side, charged to cash on each fill; $0 commission.",
    "T-bills: DTB3 rule of Core_Candidates_Preregistration.md section 2 item 5, applied to positive cash.",
    "CPI value for a date: last CPIAUCSL observation whose month ended >= 45 days before that date (release ~mid next month).",
    "Crisis close-ups for window D: calendar 2000-01-01..2002-12-31 and 2007-01-01..2009-12-31.",
    "C5-like proxy: at each month-end, SPY adjusted close > mean of the 10 most recent month-end closes (incl. that one) -> SPY "
    "from the next close, else T-bills.",
    "Section 3 says '16 ETFs' but lists 18; the 18 listed symbols are used.",
]


@dataclass(frozen=True)
class Params:
    name: str = "T"
    trail: float = 3.0           # ATR multiple for initial stop and ratchet
    t1_lock: bool = False        # T1: after +3R, ratchet multiple becomes t1_trail
    t1_trail: float = 2.0
    risk: float = 0.005
    cap: float = 0.20
    max_new: int = 2
    max_open: int = 8
    reentry_block: int = 10
    slip: float = 0.02
    e3: bool = True
    month_end_only: bool = False
    tbills: bool = True


# ------------------------------------------------------------------------------------------------------------- data

def load_d() -> tuple[dict, pd.DatetimeIndex, pd.Series, pd.DataFrame]:
    raw = pd.read_pickle(os.path.join(CACHE, "yf_etf_adjusted.pkl"))
    frames = {}
    for s in E_D:
        d = raw[s].dropna(how="all")
        d = d[d.index <= D_END]          # window F is never read in D mode
        assert d.index.max() <= D_END
        frames[s] = d
    cal = frames["SPY"].index
    dtb3 = pd.read_pickle(os.path.join(CACHE, "fred_DTB3.pkl"))
    dtb3 = dtb3.assign(date=pd.to_datetime(dtb3["date"])).set_index("date")["value"]
    dtb3 = dtb3[dtb3.index <= D_END]
    cpi = pd.read_pickle(os.path.join(CACHE, "fred_CPIAUCSL.pkl"))
    cpi = cpi.assign(date=pd.to_datetime(cpi["date"])).set_index("date")["value"].dropna()
    return frames, cal, dtb3, cpi


def indicators(frames: dict, cal: pd.DatetimeIndex) -> dict[str, pd.DataFrame]:
    """Per symbol on its own history, then aligned to the SPY calendar."""
    out = {}
    for s, d in frames.items():
        c, h, lo = d["Close"], d["High"], d["Low"]
        pc = c.shift(1)
        tr = pd.concat([h - lo, (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
        x = pd.DataFrame({
            "c": c, "atr": tr.rolling(14).mean(), "sma200": c.rolling(200).mean(),
            "mom": c.shift(21) / c.shift(252) - 1, "hh50": c.rolling(50).max(),
            "nobs": np.arange(1, len(c) + 1),
        })
        out[s] = x.reindex(cal)
    return out


def tbill_rates(dtb3: pd.Series, cal: pd.DatetimeIndex, start: pd.Timestamp) -> tuple[pd.Series, list]:
    """r_t = DTB3/100 from the latest non-blank row dated on or before the previous SPY trading day."""
    v = dtb3.dropna()
    rates, carried = {}, []
    days = cal[cal >= start]
    for t in days:
        prev = cal[cal.get_loc(t) - 1]
        known = v[v.index <= prev]
        r_date = known.index[-1]
        if pd.isna(dtb3.get(prev, np.nan)):
            carried.append(str(t.date()))
        if (prev - r_date).days > 7:
            raise SystemExit(f"DTB3 carry-forward > 7 days at {t.date()}: run stops, no verdict (Core prereg item 5).")
        rates[t] = known.iloc[-1] / 100.0
    return pd.Series(rates), carried


def cpi_at(cpi: pd.Series, t: pd.Timestamp) -> float:
    avail = cpi[(cpi.index + pd.offsets.MonthEnd(0) + pd.Timedelta(days=45)) <= t]
    return float(avail.iloc[-1])


# ------------------------------------------------------------------------------------------------------------- engine

def simulate(p: Params, ind: dict, cal: pd.DatetimeIndex, rates: pd.Series, start=D_START, end=D_END):
    days = cal[(cal >= start) & (cal <= end)]
    month_end = set(pd.Series(days, index=days).groupby([days.year, days.month]).max())
    syms = list(ind)
    C = pd.DataFrame({s: ind[s]["c"] for s in syms})
    cash, pos, pend_entry, last_exit = CAPITAL, {}, [], {}
    eq, invested, trades, notional = [], [], [], 0.0

    for k, t in enumerate(days):
        if k > 0 and p.tbills and cash > 0:
            cash += cash * rates[t] / 252.0
        row = C.loc[t]
        # 1) exits decided at the previous close
        for s in [s for s, q in pos.items() if q["exit_pending"]]:
            q = pos.pop(s)
            px = row[s]
            cash += q["sh"] * (px - p.slip)
            notional += q["sh"] * px
            pnl = q["sh"] * (px - p.slip) - q["sh"] * (q["px"] + p.slip)
            trades.append({"symbol": s, "entry": q["date"], "exit": t, "entry_px": q["px"], "exit_px": px, "shares": q["sh"],
                           "pnl": pnl, "R": pnl / (q["sh"] * q["risk"]), "hold": k - q["k"], "t1_locked": q["mult"] != p.trail})
            last_exit[s] = k
        # 2) entries decided at the previous close
        for s, e_dec, atr_dec in pend_entry:
            px = row[s]
            if not np.isfinite(px):
                continue
            mtm = cash + sum(q["sh"] * row[x] for x, q in pos.items())
            sh = math.floor(p.risk * e_dec / (p.trail * atr_dec))
            sh = min(sh, math.floor(p.cap * mtm / px), math.floor(cash / (px + p.slip)))
            if sh < 1:
                continue
            cash -= sh * (px + p.slip)
            notional += sh * px
            a = ind[s].at[t, "atr"]
            pos[s] = {"sh": sh, "px": px, "date": t, "k": k, "risk": p.trail * a, "stop": px - p.trail * a, "hc": px,
                      "mult": p.trail, "exit_pending": False}
        pend_entry = []
        # 3) stop check and ratchet for positions held before today
        for s, q in pos.items():
            if q["k"] == k or q["exit_pending"]:
                continue
            c = row[s]
            if c < q["stop"]:
                q["exit_pending"] = True
                continue
            q["hc"] = max(q["hc"], c)
            if p.t1_lock and q["hc"] >= q["px"] + 3 * q["risk"]:
                q["mult"] = p.t1_trail
            q["stop"] = max(q["stop"], q["hc"] - q["mult"] * ind[s].at[t, "atr"])
        mv = sum(q["sh"] * row[s] for s, q in pos.items())
        equity = cash + mv
        eq.append(equity)
        invested.append(mv / equity if equity > 0 else 0.0)
        # 4) entry decisions at this close (never on the last session)
        if k == len(days) - 1 or (p.month_end_only and t not in month_end):
            continue
        elig = {s: ind[s].loc[t] for s in syms
                if ind[s].at[t, "nobs"] >= 260 and np.isfinite(ind[s].at[t, "mom"]) and np.isfinite(ind[s].at[t, "atr"])}
        if not elig:
            continue
        ranked = sorted(elig, key=lambda s: (-elig[s]["mom"], s))
        top = set(ranked[:math.ceil(0.25 * len(ranked))])
        open_n = sum(1 for q in pos.values() if not q["exit_pending"])
        for s in ranked:
            if len(pend_entry) >= p.max_new or open_n + len(pend_entry) >= p.max_open:
                break
            x = elig[s]
            if s in pos or s not in top or not x["c"] > x["sma200"]:
                continue
            if p.e3 and not x["c"] >= x["hh50"]:
                continue
            if s in last_exit and k - last_exit[s] <= p.reentry_block:
                continue
            pend_entry.append((s, equity, x["atr"]))
    curve = pd.Series(eq, index=days)
    return curve, pd.DataFrame(trades), pd.Series(invested, index=days), notional


# ------------------------------------------------------------------------------------------------------------- metrics

def cagr(curve: pd.Series, a: pd.Timestamp | None = None, b: pd.Timestamp | None = None) -> float:
    """Whole curve, or a sub-period measured from the last close before a to the last close on/before b."""
    if a is None:
        t0, t1 = curve.index[0], curve.index[-1]
    else:
        t0, t1 = curve.index[curve.index < a][-1], curve.index[curve.index <= b][-1]
    return (curve[t1] / curve[t0]) ** (365.25 / (t1 - t0).days) - 1


def max_dd(curve: pd.Series) -> tuple[float, str, str]:
    dd = curve / curve.cummax() - 1
    trough = dd.idxmin()
    pk = curve[:trough].idxmax()
    return float(dd.min()), str(pk.date()), str(trough.date())


def dd_from(base: float, seg: pd.Series) -> float:
    v = np.concatenate([[base], seg.values])
    return float((v / np.maximum.accumulate(v) - 1).min())


def cpi_cagr(cpi: pd.Series, a: pd.Timestamp, b: pd.Timestamp) -> float:
    return (cpi_at(cpi, b) / cpi_at(cpi, a)) ** (365.25 / (b - a).days) - 1


def trade_stats(tr: pd.DataFrame) -> dict:
    if tr.empty:
        return {"closed_trades": 0}
    w, lo = tr[tr.pnl > 0], tr[tr.pnl <= 0]
    return {"closed_trades": len(tr), "hit_rate": round(len(w) / len(tr), 4),
            "profit_factor": round(w.pnl.sum() / -lo.pnl.sum(), 3) if lo.pnl.sum() < 0 else None,
            "avg_win_R": round(w.R.mean(), 3) if len(w) else None, "avg_loss_R": round(lo.R.mean(), 3) if len(lo) else None,
            "median_hold_sessions": float(tr.hold.median()), "net_pnl": round(tr.pnl.sum(), 2),
            "best_trade_R": round(tr.R.max(), 2), "worst_trade_R": round(tr.R.min(), 2)}


def c5_proxy(spy: pd.Series, rates: pd.Series, days: pd.DatetimeIndex) -> pd.Series:
    me = spy.groupby([spy.index.year, spy.index.month]).tail(1)
    healthy = dict(zip(me.index, me > me.rolling(10).mean()))
    ret = spy.pct_change()
    val, v, state, pending = [], 1.0, False, None
    for k, t in enumerate(days):
        if k > 0:
            v *= (1 + ret[t]) if state else (1 + rates[t] / 252.0)
        if pending is not None:          # decided at the previous month-end close, executed at this close
            state, pending = pending, None
        if t in healthy:
            pending = bool(healthy[t])
        val.append(v)
    return pd.Series(val, index=days)


def evaluate(name, curve, tr, inv, notional, spy_tr, c5, cpi, d0, d1) -> dict:
    ann = curve.resample("YE").last()
    ann_ret = ann.pct_change()
    ann_ret.iloc[0] = ann.iloc[0] / curve.iloc[0] - 1
    spy_ann = spy_tr.resample("YE").last()
    spy_ret = spy_ann.pct_change()
    spy_ret.iloc[0] = spy_ann.iloc[0] / spy_tr.iloc[0] - 1
    cpi_y = {y: (cpi_at(cpi, min(pd.Timestamp(f"{y}-12-31"), d1)) / cpi_at(cpi, max(pd.Timestamp(f"{y - 1}-12-31"), d0)) - 1)
             for y in ann.index.year}
    g_cagr, s_cagr, i_cagr = cagr(curve), cagr(spy_tr), cpi_cagr(cpi, d0, d1)
    dd, s_dd = max_dd(curve), max_dd(spy_tr)
    w3 = cagr(curve, G3_START, G3_END)
    s3 = cagr(spy_tr, G3_START, G3_END)
    i3 = cpi_cagr(cpi, curve.index[curve.index < G3_START][-1], curve.index[curve.index <= G3_END][-1])
    st = trade_stats(tr)
    dr = curve.pct_change().dropna()
    crisis = {}
    for lab, a, b in (("2000-2002", "2000-01-01", "2002-12-31"), ("2007-2009", "2007-01-01", "2009-12-31")):
        a, b = pd.Timestamp(a), pd.Timestamp(b)
        seg, sseg = curve[(curve.index >= a) & (curve.index <= b)], spy_tr[(spy_tr.index >= a) & (spy_tr.index <= b)]
        pre, spre = curve[curve.index < a].iloc[-1], spy_tr[spy_tr.index < a].iloc[-1]
        crisis[lab] = {"return": round(seg.iloc[-1] / pre - 1, 4), "max_dd": round(dd_from(pre, seg), 4),
                       "spy_return": round(sseg.iloc[-1] / spre - 1, 4), "spy_max_dd": round(dd_from(spre, sseg), 4),
                       "avg_invested": round(float(inv[seg.index].mean()), 3)}
    yrs = (d1 - d0).days / 365.25
    gates = {
        "G1": {"pass": g_cagr >= i_cagr + 0.05, "cagr": round(g_cagr, 4), "cpi_cagr": round(i_cagr, 4),
               "target": round(i_cagr + 0.05, 4)},
        "G2": {"pass": dd[0] > s_dd[0], "max_dd": round(dd[0], 4), "spy_max_dd": round(s_dd[0], 4)},
        "G3": {"pass": w3 > i3 and w3 > s3, "cagr_2000_2012": round(w3, 4), "cpi_cagr_2000_2012": round(i3, 4),
               "spy_cagr_2000_2012": round(s3, 4)},
        "G4": {"pass": st.get("closed_trades", 0) >= 100, "closed_trades": st.get("closed_trades", 0)},
    }
    return {
        "version": name, "pass_all": all(g["pass"] for g in gates.values()), "gates": gates,
        "report": {
            "start_equity": CAPITAL, "end_equity": round(curve.iloc[-1], 2), "cagr": round(g_cagr, 4),
            "cpi_cagr": round(i_cagr, 4), "real_cagr": round((1 + g_cagr) / (1 + i_cagr) - 1, 4),
            "spy_cagr": round(s_cagr, 4), "max_dd": dd, "spy_max_dd": s_dd,
            "worst_calendar_year": {str(ann_ret.idxmin().year): round(ann_ret.min(), 4)},
            "exposure_avg_invested": round(float(inv.mean()), 3),
            "turnover_per_year": round(notional / float(curve.mean()) / yrs, 2),
            "corr_daily_with_spy": round(float(dr.corr(spy_tr.pct_change().reindex(dr.index))), 3),
            "corr_daily_with_c5_proxy": round(float(dr.corr(c5.pct_change().reindex(dr.index))), 3),
            "c5_proxy_cagr": round(cagr(c5), 4), **st, "crisis": crisis,
            "annual": {str(y.year): {"strategy": round(ann_ret[y], 4), "spy": round(spy_ret[y], 4),
                                     "cpi_plus_5": round(cpi_y[y.year] + 0.05, 4)} for y in ann.index},
        },
    }


# ------------------------------------------------------------------------------------------------------------- main

def _git(*a) -> str:
    try:
        return subprocess.run(["git", *a], capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def run_d() -> int:
    frames, cal, dtb3, cpi = load_d()
    ind = indicators(frames, cal)
    rates, carried = tbill_rates(dtb3, cal, D_START)
    days = cal[(cal >= D_START) & (cal <= D_END)]
    spy_tr = frames["SPY"]["Close"].reindex(days)
    spy_tr = spy_tr / spy_tr.iloc[0] * CAPITAL
    c5 = c5_proxy(frames["SPY"]["Close"], rates, days) * CAPITAL

    me = open(os.path.abspath(__file__), "rb").read()
    header = {"study": "Flex v3, step 1: window D", "plan_lock_commit": LOCK_SHA, "repo_head": _git("rev-parse", "--short", "HEAD"),
              "code_sha256": hashlib.sha256(me).hexdigest(), "code_dirty": bool(_git("status", "--porcelain", "--", "research/flexv3/backtest.py")),
              "window": [str(D_START.date()), str(D_END.date())], "window_F_read": False, "capital": CAPITAL,
              "universe": E_D, "dtb3_carried_forward_days": len(carried), "interpretations": INTERPRETATIONS,
              "run_at": datetime.now().isoformat(timespec="seconds")}

    versions = {"T": Params("T"), "T1": Params("T1", t1_lock=True)}
    results, curves, trades_all = {}, {}, {}
    for v, p in versions.items():
        curve, tr, inv, notional = simulate(p, ind, cal, rates)
        results[v] = evaluate(v, curve, tr, inv, notional, spy_tr, c5, cpi, days[0], days[-1])
        curves[v], trades_all[v] = curve, tr
        print(f"{v}: pass_all={results[v]['pass_all']} " + " ".join(f"{g}={'PASS' if x['pass'] else 'fail'}"
                                                                    for g, x in results[v]["gates"].items()))
    passing = [v for v in versions if results[v]["pass_all"]]
    if passing:
        sel = max(passing, key=lambda v: results[v]["report"]["cagr"])
        selection = {"selected": sel, "verdict": f"{sel} selected for window F (one run)"}
    else:
        selection = {"selected": None, "verdict": "NO-GO for v3 T/T1: neither passes G1-G4 on window D; window F is not run for them."}
    header["selection"] = selection

    # Reported sensitivities (section 5.2, window-D applicable ones); never decide, never selected
    sens_defs = {"slippage_0c": {"slip": 0.0}, "slippage_5c": {"slip": 0.05}, "trail_2.5": {"trail": 2.5},
                 "trail_3.5": {"trail": 3.5}, "e3_off": {"e3": False}, "month_end_entries": {"month_end_only": True},
                 "tbills_off": {"tbills": False}}
    sens = {}
    for v, p in versions.items():
        for sn, ch in sens_defs.items():
            curve, tr, inv, notional = simulate(replace(p, **ch), ind, cal, rates)
            r = evaluate(v, curve, tr, inv, notional, spy_tr, c5, cpi, days[0], days[-1])
            sens[f"{v}/{sn}"] = {"cagr": r["report"]["cagr"], "max_dd": r["report"]["max_dd"][0],
                                 "closed_trades": r["report"].get("closed_trades"), "profit_factor": r["report"].get("profit_factor"),
                                 "gates_would_pass": {g: x["pass"] for g, x in r["gates"].items()}}
    out = os.path.join(OUT, f"run-D-{datetime.now():%Y%m%d-%H%M%S}")
    os.makedirs(out, exist_ok=True)
    json.dump({"header": header, "results": results, "sensitivities_reported_only": sens,
               "params": {v: asdict(p) for v, p in versions.items()}}, open(os.path.join(out, "summary.json"), "w"), indent=1, default=str)
    pd.DataFrame({**{v: c for v, c in curves.items()}, "SPY_TR": spy_tr, "C5_proxy": c5}).to_csv(os.path.join(out, "equity.csv"))
    for v, tr in trades_all.items():
        tr.to_csv(os.path.join(out, f"trades_{v}.csv"), index=False)
    print(json.dumps({"selection": selection, "results": results, "sensitivities": sens}, indent=1, default=str)[:20000])
    print("Output:", out)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] != "D":
        raise SystemExit("Usage: python research/flexv3/backtest.py D   (window F is not available in this file)")
    raise SystemExit(run_d())
