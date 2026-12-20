"""Flex v3 step 3: T2, dividend quality without NAV erosion, window F, S&P 500 point-in-time stocks.

Implements docs/specs/Flex_v3_Trend_Trailing_Stop_Preregistration.md, LOCKED at e0aa876: §4.1-4.3 (rules of T), §4.5 (D1-D6),
§2 window F (Alpaca only, gap protection, spin-off rule), §3 stock universe, §5 step 3 (one run, G1/G2/G4).
Decision recorded 2026-12-19 (Jorge): all T2 filter history comes from Alpaca only (no Yahoo back-fill), so T2 trades only once
the 5-year filters can be evaluated from Alpaca data.

Usage (repo root):
    python research/flexv3/t2.py run

Reads only the local cache (C:\\Script-Info\\FlexV3-Backtest\\cache); no network. Output: C:\\Script-Info\\FlexV3-Backtest\\run-T2-<stamp>.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import sys
from dataclasses import asdict, dataclass, replace
from datetime import datetime

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "src"))
import backtest as bt  # noqa: E402

CACHE, OUT, CAPITAL, LOCK_SHA = bt.CACHE, bt.OUT, bt.CAPITAL, bt.LOCK_SHA

INTERPRETATIONS = [
    "Filter history is Alpaca-only (decision 2026-12-19). TTM dividends are complete only from 2017-01 (Alpaca dividends start "
    "2016-01-04); D2 needs 60 month-end TTM yields, so the first month T2 can hold a name is computed from the data, not chosen.",
    "Monthly universe: at the first session of each month, using data through that session's close: members of that month's "
    "Wikipedia snapshot, minus flex_separation_set, passing D1-D6. It applies to every decision in that month.",
    "Dividends: Alpaca cash dividends, split-adjusted with Alpaca forward/reverse splits whose ex-date is after the dividend's. "
    "D1/D2 TTM include specials; D4/D5 use regular (special = false) payments only.",
    "Yields use Alpaca split-only closes (price without dividend adjustment). SPY yield the same way from SPY's own dividends.",
    "D2: mean of the yields at the 60 month-ends before the evaluation month; any missing month-end price or TTM fails D2.",
    "D3: split-only close at t vs the last split-only close on/before t - 3 years; no price that far back = fail.",
    "D4: a name needs split-only history from on/before t - 5 years; any regular payment < 0.99 x the previous regular payment "
    "within (t-5y, t] = a cut. D5: regular TTM at t > regular TTM at t - 3 years.",
    "D6: as-paid (not split-adjusted) TTM cash dividends / latest annual diluted EPS (SEC XBRL, 10-K row with a 340-380-day "
    "period) filed on/before t; pass if EPS > 0 and 0 <= ratio <= 0.75. No EPS row = fail (D6-off is a reported sensitivity).",
    "Daily filters: split-only close >= $10; median of the last 20 sessions' split-only close x volume >= $50M; >= 260 own "
    "sessions. E2 ranks MOM among T2-universe names passing these daily filters that day; top 25% = rank <= ceil(n/4).",
    "Sector cap: <= 2 positions per GICS sector (sector from the month's snapshot, fixed at entry), counting held positions not "
    "flagged to exit plus same-day decisions.",
    "Gap protection: after each session a resting stop sits at (current stop - 1 x that session's ATR); if the next session's low "
    "<= it, the position exits that session at min(open, level). Applies also on the day a close-triggered exit is pending.",
    "A held name whose Alpaca bars end before the last session (acquired, delisted) is sold at its last close. No entry is "
    "executed on a symbol's last bar day; an entry whose execution session has no bar is dropped.",
    "Spin-off rule (§2): flagged days use Yahoo's adjusted return; all later bars of that symbol are rescaled by "
    "(1 + r_yahoo) / (1 + r_alpaca). Days with |move| > 10% and no Yahoo data for that day are counted as unresolved.",
    "All T rules and the T interpretations of research/flexv3/backtest.py apply (stop trigger vs previous stop, sizing at the "
    "decision close, cash-limited orders, re-entry block, 2 cents/share, T-bills on cash).",
    "Window for G1/G2/CPI/SPY: from the first session of the first month T2 can hold a name to the last settled session.",
    "Crisis close-up for this window: calendar 2022.",
]


@dataclass(frozen=True)
class P2(bt.Params):
    gap_atr: float = 1.0
    d6: bool = True


# ------------------------------------------------------------------------------------------------------------- data

def load():
    mem = json.load(open(os.path.join(CACHE, "members.json")))
    allb = pd.read_pickle(os.path.join(CACHE, "alpaca_all_stocks.pkl"))
    split = pd.read_pickle(os.path.join(CACHE, "alpaca_split_only.pkl"))
    split.update(pd.read_pickle(os.path.join(CACHE, "alpaca_spy_split.pkl")))
    yfc = pd.read_pickle(os.path.join(CACHE, "yf_stocks_adjusted.pkl"))
    cd = pd.read_pickle(os.path.join(CACHE, "alpaca_cash_dividends.pkl"))
    sp = pd.read_pickle(os.path.join(CACHE, "alpaca_splits.pkl"))
    eps = pd.read_pickle(os.path.join(CACHE, "sec_eps_diluted.pkl"))
    dtb3 = pd.read_pickle(os.path.join(CACHE, "fred_DTB3.pkl"))
    dtb3 = dtb3.assign(date=pd.to_datetime(dtb3["date"])).set_index("date")["value"]
    cpi = pd.read_pickle(os.path.join(CACHE, "fred_CPIAUCSL.pkl"))
    cpi = cpi.assign(date=pd.to_datetime(cpi["date"])).set_index("date")["value"].interpolate(limit_area="inside").dropna()
    from flex.separation import flex_separation_set
    blocked = set(flex_separation_set())
    return mem, allb, split, yfc, cd, sp, eps, dtb3, cpi, blocked


def spinoff_fix(allb: dict, yfc: dict):
    fixed, flagged, unresolved = {}, [], 0
    for s, d in allb.items():
        d = d.copy()
        ra = d["c"].pct_change()
        big = ra.abs() > 0.10
        if s == "SPY" or not big.any():
            fixed[s] = d
            continue
        y = yfc.get(s)
        ry = y.pct_change().reindex(d.index) if y is not None else pd.Series(np.nan, index=d.index)
        unresolved += int((big & ry.isna()).sum())
        flag = big & ry.notna() & ((ra - ry).abs() > 0.05)
        if flag.any():
            f = pd.Series(1.0, index=d.index)
            f[flag] = (1 + ry[flag]) / (1 + ra[flag])
            cum = f.cumprod()
            for col in ("o", "h", "l", "c"):
                d[col] = d[col] * cum
            for t in d.index[flag]:
                flagged.append({"symbol": s, "date": str(t.date()), "alpaca_move": round(float(ra[t]), 4),
                                "yahoo_move": round(float(ry[t]), 4)})
        fixed[s] = d
    return fixed, flagged, unresolved


def dividend_table(cd: pd.DataFrame, sp: pd.DataFrame, last: pd.Timestamp) -> dict:
    cd = cd.dropna(subset=["ex_date", "rate"]).copy()
    cd["ex"] = pd.to_datetime(cd["ex_date"], errors="coerce")
    cd = cd[(cd.ex.notna()) & (cd.ex <= last)].drop_duplicates(["symbol", "ex", "rate", "special"])
    sp = sp.assign(ex=pd.to_datetime(sp["ex_date"], errors="coerce")).dropna(subset=["ex"])
    out = {}
    for s, g in cd.groupby("symbol"):
        g = g.sort_values("ex")
        adj = g["rate"].astype(float).values.copy()
        for _, x in sp[sp.symbol == s].iterrows():
            adj[g.ex.values > np.datetime64(x.ex)] *= x.old_rate / x.new_rate
        out[s] = {"ex": g.ex.values, "adj": adj, "raw": g["rate"].astype(float).values, "special": g["special"].astype(bool).values}
    return out


def ttm(dv: dict | None, t: pd.Timestamp, regular=False, raw=False) -> float:
    if dv is None:
        return 0.0
    m = (dv["ex"] > np.datetime64(t - pd.Timedelta(days=365))) & (dv["ex"] <= np.datetime64(t))
    if regular:
        m &= ~dv["special"]
    return float((dv["raw"] if raw else dv["adj"])[m].sum())


def annual_eps(eps: dict, s: str, t: pd.Timestamp) -> float | None:
    d = eps.get(s)
    if d is None or not len(d):
        return None
    d = d[(d.form == "10-K")].copy()
    if d.empty:
        return None
    d["dur"] = (pd.to_datetime(d["end"]) - pd.to_datetime(d["start"])).dt.days
    d = d[(d.dur >= 340) & (d.dur <= 380) & (pd.to_datetime(d["filed"]) <= t)]
    if d.empty:
        return None
    d = d.sort_values(["end", "filed"])
    return float(d.iloc[-1]["val"])


# ------------------------------------------------------------------------------------------------------------- universe

def monthly_universe(mem, split_c, dv, eps, blocked, cal, start_month):
    """Returns {month_first_session: {symbol: sector}} for D6 on and off, plus a funnel per month."""
    spy_c = split_c["SPY"]
    month_ends = pd.Series(cal, index=cal).groupby([cal.year, cal.month]).max()
    firsts = pd.Series(cal, index=cal).groupby([cal.year, cal.month]).min()
    uni_on, uni_off, funnel = {}, {}, {}
    for t in firsts[firsts >= start_month]:
        key = f"{t.year}-{t.month:02d}-01"
        members = mem.get(key, {}).get("members", {})
        prev_me = [m for m in month_ends if m < t.replace(day=1)][-60:]
        spy_y = ttm(dv.get("SPY"), t) / spy_c.get(t, np.nan)
        f = {"members": len(members), "not_blocked": 0, "D1": 0, "D2": 0, "D3": 0, "D4": 0, "D5": 0, "D6": 0}
        on, off = {}, {}
        t3, t5 = t - pd.DateOffset(years=3), t - pd.DateOffset(years=5)
        for s, sector in members.items():
            if s in blocked:
                continue
            f["not_blocked"] += 1
            c = split_c.get(s)
            if c is None or t not in c.index:
                continue
            price, d = c[t], dv.get(s)
            y = ttm(d, t) / price
            if not y > spy_y:
                continue
            f["D1"] += 1
            if len(prev_me) < 60 or c.index[0] > prev_me[0] - pd.Timedelta(days=365):
                continue
            ys = [ttm(d, m) / c[m] if m in c.index else np.nan for m in prev_me]
            if any(not np.isfinite(v) for v in ys) or not np.mean(ys) > 0 or not y <= 2 * np.mean(ys):
                continue
            f["D2"] += 1
            past = c[c.index <= t3]
            if past.empty or price / past.iloc[-1] - 1 < 0:
                continue
            f["D3"] += 1
            if c.index[0] > t5:
                continue
            m = (d["ex"] > np.datetime64(t5)) & (d["ex"] <= np.datetime64(t)) & ~d["special"]
            reg = d["adj"][m]
            if len(reg) > 1 and (reg[1:] < 0.99 * reg[:-1]).any():
                continue
            f["D4"] += 1
            if not ttm(d, t, regular=True) > ttm(d, t3, regular=True):
                continue
            f["D5"] += 1
            off[s] = sector
            e = annual_eps(eps, s, t)
            if e is None or e <= 0 or not 0 <= ttm(d, t, raw=True) / e <= 0.75:
                continue
            f["D6"] += 1
            on[s] = sector
        uni_on[t], uni_off[t], funnel[str(t.date())] = on, off, f
    return uni_on, uni_off, funnel


def first_possible_month(cal: pd.DatetimeIndex, data_start: pd.Timestamp) -> pd.Timestamp:
    """First month whose 60 previous month-ends all have a complete Alpaca TTM dividend window."""
    me = pd.Series(cal, index=cal).groupby([cal.year, cal.month]).max()
    valid = me[me >= data_start + pd.Timedelta(days=365)]
    sixtieth = valid.iloc[59]
    return cal[cal > sixtieth][0]


# ------------------------------------------------------------------------------------------------------------- engine

def matrices(fixed: dict, split: dict, cal: pd.DatetimeIndex):
    M = {k: {} for k in ("o", "h", "l", "c", "atr", "sma200", "mom", "hh50", "nobs", "px", "dvol")}
    for s, d in fixed.items():
        if s == "SPY":
            continue
        c, h, lo = d["c"], d["h"], d["l"]
        pc = c.shift(1)
        tr = pd.concat([h - lo, (h - pc).abs(), (lo - pc).abs()], axis=1).max(axis=1)
        M["o"][s], M["h"][s], M["l"][s], M["c"][s] = d["o"], h, lo, c
        M["atr"][s], M["sma200"][s] = tr.rolling(14).mean(), c.rolling(200).mean()
        M["mom"][s], M["hh50"][s] = c.shift(21) / c.shift(252) - 1, c.rolling(50).max()
        M["nobs"][s] = pd.Series(np.arange(1, len(c) + 1), index=c.index, dtype=float)
        so = split.get(s)
        if so is not None:
            M["px"][s] = so["c"]
            M["dvol"][s] = (so["c"] * so["v"]).rolling(20).median()
    return {k: pd.DataFrame(v).reindex(cal) for k, v in M.items()}


def simulate(p: P2, M: dict, uni: dict, lastbar: dict, cal, rates, start, end):
    days = cal[(cal >= start) & (cal <= end)]
    month_end = set(pd.Series(days, index=days).groupby([days.year, days.month]).max())
    first_of = {}
    cur = None
    for t in days:
        if t in uni:
            cur = t
        first_of[t] = cur
    cff = M["c"].ffill()
    cash, pos, pend, last_exit = CAPITAL, {}, [], {}
    eq, inv, trades, notional = [], [], [], 0.0

    def close_pos(s, px, t, k, how):
        nonlocal cash, notional
        q = pos.pop(s)
        cash += q["sh"] * (px - p.slip)
        notional += q["sh"] * px
        pnl = q["sh"] * (px - p.slip) - q["sh"] * (q["px"] + p.slip)
        trades.append({"symbol": s, "sector": q["sector"], "entry": q["date"], "exit": t, "entry_px": q["px"], "exit_px": px,
                       "shares": q["sh"], "pnl": pnl, "R": pnl / (q["sh"] * q["risk"]), "hold": k - q["k"], "exit_type": how})
        last_exit[s] = k

    for k, t in enumerate(days):
        if k > 0 and p.tbills and cash > 0:
            cash += cash * rates[t] / 252.0
        o, lo, c = M["o"].loc[t], M["l"].loc[t], M["c"].loc[t]
        # A) resting gap stops (positions entered before today)
        for s in [s for s, q in pos.items() if q["k"] < k and np.isfinite(lo.get(s, np.nan)) and lo[s] <= q["gap"]]:
            close_pos(s, min(o[s], pos[s]["gap"]), t, k, "gap_stop")
        # B) close-triggered exits decided yesterday; forced exits on a symbol's last bar
        for s in list(pos):
            q = pos[s]
            if not np.isfinite(c.get(s, np.nan)):
                continue
            if q["exit_pending"]:
                close_pos(s, c[s], t, k, "trail_stop")
            elif lastbar[s] == t and t < days[-1]:
                close_pos(s, c[s], t, k, "delisted")
        # C) entries decided yesterday
        for s, e_dec, atr_dec, sector in pend:
            px = c.get(s, np.nan)
            if not np.isfinite(px) or lastbar[s] == t:
                continue
            mtm = cash + sum(q["sh"] * cff.at[t, x] for x, q in pos.items())
            sh = min(math.floor(p.risk * e_dec / (p.trail * atr_dec)), math.floor(p.cap * mtm / px),
                     math.floor(cash / (px + p.slip)))
            if sh < 1:
                continue
            cash -= sh * (px + p.slip)
            notional += sh * px
            a = M["atr"].at[t, s]
            stop = px - p.trail * a
            pos[s] = {"sh": sh, "px": px, "date": t, "k": k, "risk": p.trail * a, "stop": stop, "hc": px, "mult": p.trail,
                      "exit_pending": False, "gap": stop - p.gap_atr * a, "sector": sector}
        pend = []
        # D) close check and ratchet
        for s, q in pos.items():
            if q["k"] == k or q["exit_pending"] or not np.isfinite(c.get(s, np.nan)):
                continue
            a = M["atr"].at[t, s]
            if c[s] < q["stop"]:
                q["exit_pending"] = True
                q["gap"] = q["stop"] - p.gap_atr * a
                continue
            q["hc"] = max(q["hc"], c[s])
            if p.t1_lock and q["hc"] >= q["px"] + 3 * q["risk"]:
                q["mult"] = p.t1_trail
            q["stop"] = max(q["stop"], q["hc"] - q["mult"] * a)
            q["gap"] = q["stop"] - p.gap_atr * a
        mv = sum(q["sh"] * cff.at[t, s] for s, q in pos.items())
        equity = cash + mv
        eq.append(equity)
        inv.append(mv / equity if equity > 0 else 0.0)
        # E) decisions
        if k == len(days) - 1 or (p.month_end_only and t not in month_end) or first_of[t] is None:
            continue
        U = uni[first_of[t]]
        cand = []
        for s in U:
            if s not in M["c"].columns or not np.isfinite(c.get(s, np.nan)):
                continue
            if not (M["nobs"].at[t, s] >= 260 and M["px"].at[t, s] >= 10 and M["dvol"].at[t, s] >= 50e6):
                continue
            if not all(np.isfinite(M[x].at[t, s]) for x in ("mom", "atr", "sma200", "hh50")):
                continue
            cand.append(s)
        if not cand:
            continue
        ranked = sorted(cand, key=lambda s: (-M["mom"].at[t, s], s))
        top = set(ranked[:math.ceil(0.25 * len(ranked))])
        open_q = [q for q in pos.values() if not q["exit_pending"]]
        sec_n = pd.Series([q["sector"] for q in open_q], dtype=object).value_counts().to_dict()
        for s in ranked:
            if len(pend) >= p.max_new or len(open_q) + len(pend) >= p.max_open:
                break
            if s in pos or s not in top or not c[s] > M["sma200"].at[t, s]:
                continue
            if p.e3 and not c[s] >= M["hh50"].at[t, s]:
                continue
            if s in last_exit and k - last_exit[s] <= p.reentry_block:
                continue
            if sec_n.get(U[s], 0) >= 2:
                continue
            pend.append((s, equity, M["atr"].at[t, s], U[s]))
            sec_n[U[s]] = sec_n.get(U[s], 0) + 1
    return pd.Series(eq, index=days), pd.DataFrame(trades), pd.Series(inv, index=days), notional


# ------------------------------------------------------------------------------------------------------------- metrics

def evaluate(curve, tr, inv, notional, spy_tr, c5, cpi):
    d0, d1 = curve.index[0], curve.index[-1]
    yrs = (d1 - d0).days / 365.25
    g, s_, i_ = bt.cagr(curve), bt.cagr(spy_tr), bt.cpi_cagr(cpi, d0, d1)
    dd, sdd = bt.max_dd(curve), bt.max_dd(spy_tr)
    st = bt.trade_stats(tr)
    ann, sann = curve.resample("YE").last(), spy_tr.resample("YE").last()
    ar, sr = ann.pct_change(), sann.pct_change()
    ar.iloc[0], sr.iloc[0] = ann.iloc[0] / curve.iloc[0] - 1, sann.iloc[0] / spy_tr.iloc[0] - 1
    dr = curve.pct_change().dropna()
    a, b = pd.Timestamp("2022-01-01"), pd.Timestamp("2022-12-31")
    seg, sseg = curve[(curve.index >= a) & (curve.index <= b)], spy_tr[(spy_tr.index >= a) & (spy_tr.index <= b)]
    pre = curve[curve.index < a]
    base, sbase = (pre.iloc[-1], spy_tr[spy_tr.index < a].iloc[-1]) if len(pre) else (curve.iloc[0], spy_tr.iloc[0])
    gates = {"G1": {"pass": g >= i_ + 0.05, "cagr": round(g, 4), "cpi_cagr": round(i_, 4), "target": round(i_ + 0.05, 4)},
             "G2": {"pass": dd[0] > sdd[0], "max_dd": round(dd[0], 4), "spy_max_dd": round(sdd[0], 4)},
             "G4": {"pass": st.get("closed_trades", 0) >= 100, "closed_trades": st.get("closed_trades", 0)}}
    by_exit = tr.groupby("exit_type").agg(n=("pnl", "size"), pnl=("pnl", "sum")).round(2).to_dict("index") if len(tr) else {}
    return {"pass_all": all(x["pass"] for x in gates.values()), "gates": gates, "report": {
        "window": [str(d0.date()), str(d1.date())], "end_equity": round(curve.iloc[-1], 2), "cagr": round(g, 4),
        "cpi_cagr": round(i_, 4), "real_cagr": round((1 + g) / (1 + i_) - 1, 4), "spy_cagr": round(s_, 4),
        "c5_proxy_cagr": round(bt.cagr(c5), 4), "max_dd": dd, "spy_max_dd": sdd,
        "worst_calendar_year": {str(ar.idxmin().year): round(ar.min(), 4)},
        "exposure_avg_invested": round(float(inv.mean()), 3), "turnover_per_year": round(notional / float(curve.mean()) / yrs, 2),
        "corr_daily_with_spy": round(float(dr.corr(spy_tr.pct_change().reindex(dr.index))), 3),
        "corr_daily_with_c5_proxy": round(float(dr.corr(c5.pct_change().reindex(dr.index))), 3), **st, "exits": by_exit,
        "crisis_2022": {"return": round(seg.iloc[-1] / base - 1, 4), "max_dd": round(bt.dd_from(base, seg), 4),
                        "spy_return": round(sseg.iloc[-1] / sbase - 1, 4), "spy_max_dd": round(bt.dd_from(sbase, sseg), 4)},
        "annual": {str(y.year): {"strategy": round(ar[y], 4), "spy": round(sr[y], 4)} for y in ann.index}}}


# ------------------------------------------------------------------------------------------------------------- main

def run() -> int:
    mem, allb, split, yfc, cd, sp, eps, dtb3, cpi, blocked = load()
    cal = allb["SPY"].index
    last = cal[-1]
    fixed, flagged, unresolved = spinoff_fix(allb, yfc)
    dv = dividend_table(cd, sp, last)
    split_c = {s: d["c"] for s, d in split.items()}
    start = first_possible_month(cal, cal[0])
    uni_on, uni_off, funnel = monthly_universe(mem, split_c, dv, eps, blocked, cal, start)
    M = matrices(fixed, split, cal)
    lastbar = {s: d.index.max() for s, d in fixed.items()}
    rates, carried = bt.tbill_rates(dtb3, cal, start)
    days = cal[(cal >= start) & (cal <= last)]
    spy = fixed["SPY"]["c"]
    spy_tr = spy.reindex(days) / spy[start] * CAPITAL
    c5 = bt.c5_proxy(spy, rates, days) * CAPITAL

    code = b"".join(open(os.path.join(HERE, f), "rb").read() for f in ("t2.py", "backtest.py"))
    header = {"study": "Flex v3, step 3: T2 on window F", "plan_lock_commit": LOCK_SHA, "repo_head": bt._git("rev-parse", "--short", "HEAD"),
              "code_sha256_t2_plus_backtest": hashlib.sha256(code).hexdigest(),
              "code_dirty": bool(bt._git("status", "--porcelain", "--", "research/flexv3/t2.py", "research/flexv3/backtest.py")),
              "first_possible_session": str(start.date()), "last_session": str(last.date()), "capital": CAPITAL,
              "blocked_set_size": len(blocked), "spinoff_flagged_days": len(flagged), "spinoff_unresolved_days": unresolved,
              "dtb3_carried_forward_days": len(carried), "interpretations": INTERPRETATIONS,
              "run_at": datetime.now().isoformat(timespec="seconds")}
    p = P2("T2")
    curve, tr, inv, notional = simulate(p, M, uni_on, lastbar, cal, rates, start, last)
    res = evaluate(curve, tr, inv, notional, spy_tr, c5, cpi)
    verdict = "GO (paper-live gate §5.3 next)" if res["pass_all"] else "NO-GO for T2"
    print(f"T2: {verdict} " + " ".join(f"{g}={'PASS' if x['pass'] else 'fail'}" for g, x in res["gates"].items()))
    sens_defs = {"slippage_0c": {"slip": 0.0}, "slippage_5c": {"slip": 0.05}, "trail_2.5": {"trail": 2.5},
                 "trail_3.5": {"trail": 3.5}, "e3_off": {"e3": False}, "month_end_entries": {"month_end_only": True},
                 "tbills_off": {"tbills": False}, "d6_off": {"d6": False}}
    sens = {}
    for sn, ch in sens_defs.items():
        q = replace(p, **ch)
        c2, t2_, i2, n2 = simulate(q, M, uni_on if q.d6 else uni_off, lastbar, cal, rates, start, last)
        r = evaluate(c2, t2_, i2, n2, spy_tr, c5, cpi)
        sens[sn] = {"cagr": r["report"]["cagr"], "max_dd": r["report"]["max_dd"][0], "closed_trades": r["report"].get("closed_trades"),
                    "profit_factor": r["report"].get("profit_factor"), "gates_would_pass": {g: x["pass"] for g, x in r["gates"].items()}}
    out = os.path.join(OUT, f"run-T2-{datetime.now():%Y%m%d-%H%M%S}")
    os.makedirs(out, exist_ok=True)
    sizes = {k: len(v) for k, v in uni_on.items()}
    json.dump({"header": header, "verdict": verdict, "result": res, "sensitivities_reported_only": sens,
               "universe_size_per_month": {str(k.date()): v for k, v in sizes.items()}, "filter_funnel_per_month": funnel,
               "spinoff_flagged": flagged, "params": asdict(p)}, open(os.path.join(out, "summary.json"), "w"), indent=1, default=str)
    pd.DataFrame({"T2": curve, "SPY_TR": spy_tr, "C5_proxy": c5}).to_csv(os.path.join(out, "equity.csv"))
    tr.to_csv(os.path.join(out, "trades_T2.csv"), index=False)
    print(json.dumps({"verdict": verdict, "result": res, "sensitivities": sens,
                      "universe_size": {"min": min(sizes.values()), "median": float(np.median(list(sizes.values()))),
                                        "max": max(sizes.values())}, "spinoff_flagged": len(flagged),
                      "spinoff_unresolved": unresolved}, indent=1, default=str)[:15000])
    print("Output:", out)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] != ["run"]:
        raise SystemExit("Usage: python research/flexv3/t2.py run")
    raise SystemExit(run())
