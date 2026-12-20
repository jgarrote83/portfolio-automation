"""Income portfolio backtest: benchmark 60/40, versions A, B, C, D.

Implements docs/specs/Income_Portfolio_Preregistration.md, LOCKED at d5fa7bc (2026-12-20). Reads only the local cache written by
research/income/checks.py (C:\\Script-Info\\Income-Portfolio\\cache); no network. Output: C:\\Script-Info\\Income-Portfolio\\run-<stamp>.

Usage (repo root):
    python research/income/backtest.py
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime

import numpy as np
import pandas as pd

OUT = r"C:\Script-Info\Income-Portfolio"
CACHE = os.path.join(OUT, "cache")
LOCK_SHA = "d5fa7bc"
CAPITAL = 500_000.0
START = pd.Timestamp("2007-04-02")
SECTORS = ["XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"]
FIXED24 = ["VYM", "DVY", "SDY", "SCHD", "HDV", "SPYD", "IDV", "VYMI", "VNQ", "IYR", "XLU", "PFF", "HYG", "JNK", "LQD", "EMB",
           "BKLN", "TIP", "IEF", "TLT", "QYLD", "XYLD", "JEPI", "AMLP"]
A_W = {"TIP": 0.25, "VIG": 0.40, "EFA": 0.15, "VNQ": 0.05, "GLD": 0.05}          # TB = 0.10 (the rest)
BENCH_W = {"SPY": 0.60, "AGG": 0.40}
RISKY = ["VIG", "EFA", "VNQ", "GLD"]

INTERPRETATIONS = [
    "Returns use Yahoo 'Adj Close' (distributions and splits folded in); a symbol with no bar on a session earns 0 that session.",
    "Portfolio value V is tracked in dollars per holding plus a T-bill balance TB (DTB3 rule, Core prereg item 5). Trading costs "
    "(0.05% of each ETF dollar bought or sold; T-bill moves are free) are taken from the value at each trade.",
    "Before-withdrawal returns are time-weighted (each withdrawal is added back), so I1/I4 measure the strategy, not the payout.",
    "Withdrawals: on the last session of each calendar year in the window and on the window's last session. The first (from "
    "2007-04-02) and last (to the last session) years are part years: the '+1%' becomes 1% x (days / 365.25).",
    "Withdrawal cash comes from TB first, then pro rata from the ETF holdings; the year-end rebalance (benchmark, A, B, C) follows "
    "the same session.",
    "B/C/D monthly decisions use the month-end close and are executed at the next session's close as a full reset to the targets; "
    "the start allocation comes from the decision at the last month-end before 2007-04-02. Year-end rebalances in B/C reset to the "
    "targets currently in force.",
    "Trend test: adjusted close at the month-end > mean of the 10 most recent month-end adjusted closes including it (the symbol's "
    "own month-end rows; fewer than 10 = fails).",
    "D: TTM distributions = Yahoo 'Dividends' column over the last 365 days (capital-gain distributions excluded); yield uses the "
    "price-only 'Close'; SPY's yield the same way. Price-only 3 years earlier = last 'Close' on/before t - 3 years; none = fails.",
    "D eligibility counts the symbol's own rows (>= 756), needs t >= first distribution + 12 months, and the median of the last "
    "20 rows' Close x Volume >= $5M; the symbol must have a bar on the decision session.",
    "D sensitivities top 3 / top 7 keep the 10% reserve and split 90% equally (30% / 12.86% per slot).",
    "Steady-income sensitivity: W = 2% x the year's starting value (x days/365.25 in part years), every year.",
    "Real values deflate by the CPI value for each date (last CPIAUCSL month ended >= 45 days earlier; October 2025 interpolated).",
    "I2: the longest run of consecutive month-ends (window month-ends plus the last session) with real V < $500,000 must be <= 6.",
    "Crisis close-ups: calendar 2008-2009, 2020, 2022 (time-weighted return and max drawdown inside each).",
    "The forward note in §5.1 needs today's 10-year TIPS real yield (FRED DFII10), which is not in the keyless cache; it is not "
    "computed in this run and is stated as missing.",
]


@dataclass(frozen=True)
class Cfg:
    name: str
    kind: str                       # bench | A | B | C | D
    cost: float = 0.0005
    annual_trend: bool = False
    no_gold: bool = False
    steady: bool = False
    start: pd.Timestamp = START
    d_universe: str = "rule"        # rule | fixed24
    d_top: int = 5
    d_yield: bool = True
    d_erosion: bool = True
    d_no_covered_call: bool = False
    extra: dict = field(default_factory=dict)


# ------------------------------------------------------------------------------------------------------------- data

def load():
    core = pd.read_pickle(os.path.join(CACHE, "yf_core.pkl"))
    uni = pd.read_pickle(os.path.join(CACHE, "yf_universe.pkl"))
    rule = pd.read_csv(os.path.join(CACHE, "d_universe_rule.csv"))
    snap = sorted(f for f in os.listdir(CACHE) if f.startswith("nasdaqtraded-"))[-1]
    dirx = pd.read_csv(os.path.join(CACHE, snap), sep="|", dtype=str).dropna(subset=["Symbol"])
    dtb3 = pd.read_pickle(os.path.join(CACHE, "fred_DTB3.pkl"))
    dtb3 = dtb3.assign(date=pd.to_datetime(dtb3["date"])).set_index("date")["value"]
    cpi = pd.read_pickle(os.path.join(CACHE, "fred_CPIAUCSL.pkl"))
    cpi = cpi.assign(date=pd.to_datetime(cpi["date"])).set_index("date")["value"].interpolate(limit_area="inside").dropna()
    return core, uni, rule, dirx, snap, dtb3, cpi


def tbill_rates(dtb3: pd.Series, cal: pd.DatetimeIndex) -> pd.Series:
    v = dtb3.dropna()
    out = {}
    for k in range(1, len(cal)):
        prev = cal[k - 1]
        known = v[v.index <= prev]
        if (prev - known.index[-1]).days > 7:
            raise SystemExit(f"DTB3 carry-forward > 7 days at {cal[k].date()}: no verdict.")
        out[cal[k]] = known.iloc[-1] / 100.0
    return pd.Series(out)


def cpi_series(cpi: pd.Series, days: pd.DatetimeIndex) -> pd.Series:
    avail = cpi.copy()
    avail.index = avail.index + pd.offsets.MonthEnd(0) + pd.Timedelta(days=45)
    return avail.reindex(avail.index.union(days)).ffill().reindex(days)


def month_ends(cal: pd.DatetimeIndex) -> pd.DatetimeIndex:
    return pd.DatetimeIndex(pd.Series(cal, index=cal).groupby([cal.year, cal.month]).max().values)


# ------------------------------------------------------------------------------------------------------------- signals

def trend_ok(adj: pd.Series, t: pd.Timestamp, mes: pd.DatetimeIndex) -> bool:
    own = adj.reindex(mes[mes <= t]).dropna()
    if len(own) < 10 or own.index[-1] != t:
        return False
    return bool(own.iloc[-1] > own.iloc[-10:].mean())


def mom(adj: pd.Series, t: pd.Timestamp) -> float:
    a = adj[adj.index <= t]
    if len(a) < 253:
        return np.nan
    return float(a.iloc[-22] / a.iloc[-253] - 1)


class DSignals:
    """Month-end D signals per symbol, computed once from each symbol's own rows."""

    def __init__(self, uni: dict, mes: pd.DatetimeIndex):
        """Precomputes, for every symbol, a table indexed by the calendar month-ends on which it has a bar."""
        self.tab = {}
        for s, d in uni.items():
            d = d.dropna(subset=["Close", "Adj Close"])
            if len(d) < 756:
                continue
            div = d["Dividends"].fillna(0.0)
            pos = div[div > 0]
            adj, close = d["Adj Close"], d["Close"]
            me = mes[mes.isin(d.index)]
            if len(me) == 0:
                continue
            me_adj = adj.reindex(me)
            n = pd.Series(np.arange(1, len(d) + 1), index=d.index).reindex(me)
            first_div = pos.index[0] if len(pos) else None
            div_ok = (me >= first_div + pd.DateOffset(months=12)) if first_div is not None else np.zeros(len(me), bool)
            dvol = (close * d["Volume"]).rolling(20).median().reindex(me)
            ttm = div.rolling("365D").sum().reindex(me)
            idx = np.searchsorted(close.index.values, (me - pd.DateOffset(years=3)).values, side="right") - 1
            past = np.where(idx >= 0, close.values[np.clip(idx, 0, None)], np.nan)
            mom_s = (adj.shift(21) / adj.shift(252)).reindex(me)
            self.tab[s] = pd.DataFrame({
                "elig": (n >= 756).values & np.asarray(div_ok) & (dvol >= 5e6).values,
                "yield": (ttm / close.reindex(me)).values,
                "erosion_ok": close.reindex(me).values >= past,          # NaN past -> False
                "trend_ok": (me_adj > me_adj.rolling(10).mean()).values,  # < 10 month-ends -> NaN mean -> False
                "mom": mom_s.values,
            }, index=me)

    def yield_at(self, s, t):
        return float(self.tab[s].at[t, "yield"])

    def row(self, s, t):
        """(eligible, yield, erosion_ok, trend_ok, momentum) at month-end t, or None if no bar at t."""
        x = self.tab.get(s)
        if x is None or t not in x.index:
            return None
        r = x.loc[t]
        return bool(r.elig), float(r["yield"]), bool(r.erosion_ok), bool(r.trend_ok), float(r.mom)


# ------------------------------------------------------------------------------------------------------------- targets

def targets(cfg: Cfg, t: pd.Timestamp, ctx) -> tuple[dict, dict]:
    """Target weights (ETFs only; the rest is T-bills) decided at month-end t, plus a decision log."""
    if cfg.kind == "bench":
        return dict(BENCH_W), {}
    base = dict(A_W)
    if cfg.no_gold:
        base["TIP"] += base.pop("GLD")
    if cfg.kind == "A":
        return base, {}
    adj = ctx["adj"]
    if cfg.kind in ("B", "C"):
        w, log = {}, {}
        for s, x in base.items():
            if s == "VIG" and cfg.kind == "C":
                x = 0.20
            if s in RISKY:
                ok = trend_ok(adj[s], t, ctx["mes"])
                log[s] = ok
                if ok:
                    w[s] = x
            else:
                w[s] = x
        if cfg.kind == "C":
            cand = [(s, mom(adj[s], t)) for s in SECTORS if trend_ok(adj[s], t, ctx["mes"])]
            cand = sorted([c for c in cand if np.isfinite(c[1])], key=lambda c: (-c[1], c[0]))[:3]
            for s, _ in cand:
                w[s] = 0.20 / 3
            log["sectors"] = [s for s, _ in cand]
        return w, log
    # D
    sig, groups = ctx["dsig"], ctx["groups"]
    spy_y = sig.yield_at("SPY", t)
    pool = FIXED24 if cfg.d_universe == "fixed24" else ctx["rule_syms"]
    q = []
    for s in pool:
        if cfg.d_no_covered_call and groups.get(s) == "covered_call":
            continue
        r = sig.row(s, t)
        if r is None:
            continue
        elig, y, ero, tr, m = r
        if not elig or not tr or not np.isfinite(m):
            continue
        if cfg.d_yield and not y > spy_y:
            continue
        if cfg.d_erosion and not ero:
            continue
        q.append((s, m))
    q.sort(key=lambda c: (-c[1], c[0]))
    picked, per_group = [], {}
    for s, _ in q:
        g = groups.get(s, "us_income")
        if per_group.get(g, 0) >= 2:
            continue
        picked.append(s)
        per_group[g] = per_group.get(g, 0) + 1
        if len(picked) == cfg.d_top:
            break
    slot = 0.90 / cfg.d_top
    return {s: slot for s in picked}, {"qualified": len(q), "picked": picked, "groups": [groups.get(s) for s in picked],
                                       "spy_yield": round(spy_y, 4)}


# ------------------------------------------------------------------------------------------------------------- engine

def simulate(cfg: Cfg, ctx) -> dict:
    cal, R, rates, cpi_d = ctx["cal"], ctx["R"], ctx["rates"], ctx["cpi_d"]
    days = cal[(cal >= cfg.start) & (cal <= ctx["last"])]
    mes = ctx["mes"]
    year_last = set(pd.Series(days, index=days).groupby(days.year).max())
    year_last.add(days[-1])
    first_session = pd.Series(cal, index=cal).groupby(cal.year).min().to_dict()
    dynamic = cfg.kind in ("B", "C", "D")
    decide_days = {m for m in mes if (not cfg.annual_trend or m.month == 12)}

    def reset(h, w, V):
        cur = {s: v for s, v in h.items() if s != "TB"}
        traded = sum(abs(w.get(s, 0.0) * V - cur.get(s, 0.0)) for s in set(cur) | set(w))
        cost = cfg.cost * traded
        V2 = V - cost
        nh = {s: x * V2 for s, x in w.items()}
        nh["TB"] = V2 * (1 - sum(w.values()))
        return nh, traded, cost

    prior_me = mes[mes < days[0]][-1]
    cur_w, log0 = targets(cfg, prior_me, ctx) if dynamic else targets(cfg, days[0], ctx)
    h, traded0, _ = reset({"TB": CAPITAL}, cur_w, CAPITAL)
    turnover = traded0
    decisions = [{"decided": str(prior_me.date()) if dynamic else str(days[0].date()), "targets": cur_w, **log0}]
    pending = None
    V_prev = sum(h.values())
    year_base_V, year_base_t = CAPITAL, days[0]
    vals, twr, wdr, tb_share = [V_prev], [1.0], [], [h["TB"] / V_prev]
    for k in range(1, len(days)):
        t = days[k]
        for s in h:
            if s == "TB":
                if cfg.extra.get("tbills", True):
                    h["TB"] *= 1 + rates[t] / 252.0
            else:
                r = R.at[t, s] if s in R.columns else 0.0
                h[s] *= 1 + (r if np.isfinite(r) else 0.0)
        V = sum(h.values())
        if pending is not None:
            h, tr_, _ = reset(h, pending, V)
            turnover += tr_
            cur_w, pending = pending, None
            V = sum(h.values())
        W = 0.0
        if t in year_last:
            first_part = year_base_t == days[0] and days[0] != first_session[days[0].year]
            # the data's final session is a part year unless it is the year's last trading days (Dec 29-31)
            last_part = t == days[-1] and not (t.month == 12 and t.day >= 29)
            f = min((t - year_base_t).days / 365.25, 1.0) if (first_part or last_part) else 1.0
            R_y = V / year_base_V - 1
            pi = cpi_d[t] / cpi_d[year_base_t] - 1
            W = (0.02 * f * year_base_V) if cfg.steady else max(0.0, R_y - (pi + 0.01 * f)) * year_base_V
            W = min(W, V)
            take = min(W, h["TB"])
            h["TB"] -= take
            rest = W - take
            if rest > 0:
                others = {s: v for s, v in h.items() if s != "TB"}
                tot = sum(others.values())
                for s in others:
                    h[s] -= rest * others[s] / tot
            V = sum(h.values())
            wdr.append({"date": str(t.date()), "year": t.year, "start_value": round(year_base_V, 2), "return": round(R_y, 5),
                        "inflation": round(pi, 5), "fraction_of_year": round(f, 4), "withdrawal": round(W, 2),
                        "withdrawal_start_dollars": round(W * cpi_d[days[0]] / cpi_d[t], 2)})
            if cfg.kind != "D" and t != days[-1]:
                h, tr_, _ = reset(h, cur_w, V)
                turnover += tr_
                V = sum(h.values())
            year_base_V, year_base_t = V, t
        if dynamic and t in decide_days and t != days[-1]:
            pending, lg = targets(cfg, t, ctx)
            decisions.append({"decided": str(t.date()), "targets": pending, **lg})
        twr.append(twr[-1] * (V + W) / V_prev)
        vals.append(V)
        tb_share.append(h["TB"] / V if V > 0 else 0.0)
        V_prev = V
    return {"days": days, "V": pd.Series(vals, index=days), "twr": pd.Series(twr, index=days), "withdrawals": wdr,
            "decisions": decisions, "turnover": turnover, "tb_share": pd.Series(tb_share, index=days)}


# ------------------------------------------------------------------------------------------------------------- metrics

def _cagr(s: pd.Series) -> float:
    return float((s.iloc[-1] / s.iloc[0]) ** (365.25 / (s.index[-1] - s.index[0]).days) - 1)


def _dd(s: pd.Series):
    dd = s / s.cummax() - 1
    tr = dd.idxmin()
    return round(float(dd.min()), 4), str(s[:tr].idxmax().date()), str(tr.date())


def _longest(flags) -> int:
    best = cur = 0
    for f in flags:
        cur = cur + 1 if f else 0
        best = max(best, cur)
    return best


def evaluate(res: dict, ctx, bench_real_cagr: float | None) -> dict:
    days, V, twr = res["days"], res["V"], res["twr"]
    cpi_d = ctx["cpi_d"].reindex(days)
    defl = cpi_d.iloc[0] / cpi_d
    real_V, real_twr = V * defl, twr * defl
    chk = pd.DatetimeIndex(sorted(set(days[days.isin(ctx["mes"])]) | {days[-1]}))
    rv = real_V.reindex(chk)
    below_start = _longest(rv < CAPITAL)
    below_peak = _longest(rv < rv.cummax())
    rc = _cagr(real_twr)
    w = pd.DataFrame(res["withdrawals"])
    spy = ctx["R"]["SPY"].reindex(days).fillna(0)
    dr = twr.pct_change().dropna()
    ann = twr.groupby(twr.index.year).last()
    ann_r = ann.pct_change()
    ann_r.iloc[0] = ann.iloc[0] / twr.iloc[0] - 1
    crisis = {}
    for lab, a, b in (("2008-2009", "2008-01-01", "2009-12-31"), ("2020", "2020-01-01", "2020-12-31"), ("2022", "2022-01-01", "2022-12-31")):
        seg = twr[(twr.index >= a) & (twr.index <= b)]
        pre = twr[twr.index < a]
        if len(seg) and len(pre):
            v = pd.concat([pre.iloc[-1:], seg])
            crisis[lab] = {"return": round(float(seg.iloc[-1] / pre.iloc[-1] - 1), 4), "max_dd": round(float((v / v.cummax() - 1).min()), 4)}
    gates = {
        "I1": {"pass": rc >= 0.03, "real_cagr_before_withdrawals": round(rc, 4)},
        "I2": {"pass": below_start <= 6, "longest_month_ends_below_start_real": below_start},
        "I3": {"pass": bool(real_V.iloc[-1] >= CAPITAL), "end_real_value": round(float(real_V.iloc[-1]), 0)},
    }
    if bench_real_cagr is not None:
        gates["I4"] = {"pass": rc >= bench_real_cagr, "benchmark_real_cagr": round(bench_real_cagr, 4)}
    return {"pass_all": all(g["pass"] for g in gates.values()), "gates": gates, "report": {
        "window": [str(days[0].date()), str(days[-1].date())],
        "nominal_cagr_before_withdrawals": round(_cagr(twr), 4), "real_cagr_before_withdrawals": round(rc, 4),
        "nominal_cagr_after_withdrawals": round(_cagr(V), 4), "real_cagr_after_withdrawals": round(_cagr(real_V), 4),
        "cpi_cagr": round(_cagr(cpi_d), 4), "end_value_nominal": round(float(V.iloc[-1]), 0), "end_value_real": round(float(real_V.iloc[-1]), 0),
        "total_withdrawn_nominal": round(float(w.withdrawal.sum()), 0) if len(w) else 0,
        "total_withdrawn_start_dollars": round(float(w.withdrawal_start_dollars.sum()), 0) if len(w) else 0,
        "years_with_zero_withdrawal": int((w.withdrawal == 0).sum()) if len(w) else None, "withdrawal_years": len(w),
        "withdrawals_by_year_start_dollars": {int(r.year): r.withdrawal_start_dollars for r in w.itertuples()} if len(w) else {},
        "max_dd_nominal": _dd(V), "max_dd_real": _dd(real_V), "max_dd_time_weighted": _dd(twr),
        "longest_month_ends_below_start_real": below_start, "longest_month_ends_below_prev_real_peak": below_peak,
        "worst_calendar_year_time_weighted": {str(ann_r.idxmin()): round(float(ann_r.min()), 4)},
        "avg_tbill_share": round(float(res["tb_share"].mean()), 3),
        "turnover_per_year": round(res["turnover"] / float(V.mean()) / ((days[-1] - days[0]).days / 365.25), 2),
        "corr_daily_with_spy": round(float(dr.corr(spy.reindex(dr.index))), 3), "crisis": crisis,
        "annual_time_weighted": {str(y): round(float(v), 4) for y, v in ann_r.items()},
    }}


# ------------------------------------------------------------------------------------------------------------- main

def _git(*a) -> str:
    try:
        return subprocess.run(["git", *a], capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip()
    except Exception:  # noqa: BLE001
        return "unknown"


def build_ctx():
    core, uni, rule, dirx, snap, dtb3, cpi = load()
    cal = uni["SPY"].index
    last = cal[-1]
    syms = set(core) | set(uni)
    adj = {s: (core[s] if s in core else uni[s])["Adj Close"].dropna() for s in syms}
    R = pd.DataFrame({s: a.pct_change() for s, a in adj.items()}).reindex(cal)
    mes = month_ends(cal)
    names = dict(zip(dirx["Symbol"], dirx["Security Name"].fillna("")))
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from checks import group_of
    groups = dict(zip(rule["Symbol"], rule["group"]))
    for s in FIXED24:
        groups.setdefault(s, group_of(names.get(s, "")))
    days_all = cal[cal >= START - pd.Timedelta(days=10)]
    ctx = {"cal": cal, "last": last, "R": R, "adj": adj, "mes": mes, "rates": tbill_rates(dtb3, days_all),
           "cpi_d": cpi_series(cpi, cal), "groups": groups, "rule_syms": list(rule["Symbol"]),
           "dsig": DSignals({s: uni[s] for s in set(rule["Symbol"]) | set(FIXED24) | {"SPY"} if s in uni}, mes), "snapshot": snap}
    return ctx


def run() -> int:
    ctx = build_ctx()
    code = open(os.path.abspath(__file__), "rb").read() + open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "checks.py"), "rb").read()
    header = {"study": "Income portfolio, benchmark + A/B/C/D", "plan_lock_commit": LOCK_SHA, "repo_head": _git("rev-parse", "--short", "HEAD"),
              "code_sha256_backtest_plus_checks": hashlib.sha256(code).hexdigest(),
              "code_dirty": bool(_git("status", "--porcelain", "--", "research/income/backtest.py", "research/income/checks.py")),
              "window": [str(START.date()), str(ctx["last"].date())], "capital": CAPITAL, "directory_snapshot": ctx["snapshot"],
              "interpretations": INTERPRETATIONS, "run_at": datetime.now().isoformat(timespec="seconds")}
    versions = {"bench": Cfg("bench", "bench"), "A": Cfg("A", "A"), "B": Cfg("B", "B"), "C": Cfg("C", "C"), "D": Cfg("D", "D")}
    raw, results = {}, {}
    raw["bench"] = simulate(versions["bench"], ctx)
    results["bench"] = evaluate(raw["bench"], ctx, None)
    bench_rc = results["bench"]["report"]["real_cagr_before_withdrawals"]
    for v in ("A", "B", "C", "D"):
        raw[v] = simulate(versions[v], ctx)
        results[v] = evaluate(raw[v], ctx, bench_rc)
        g = results[v]["gates"]
        print(f"{v}: pass_all={results[v]['pass_all']} " + " ".join(f"{k}={'PASS' if x['pass'] else 'fail'}" for k, x in g.items()))
    passing = [v for v in ("A", "B", "C", "D") if results[v]["pass_all"]]
    if passing:
        sel = max(passing, key=lambda v: results[v]["report"]["total_withdrawn_start_dollars"])
        verdict = {"selected": sel, "verdict": f"GO: {sel} selected (largest real withdrawals among passes); paper-live gate §5.3 next",
                   "passing": passing, "multiple_testing": "4 versions received a verdict"}
    else:
        verdict = {"selected": None, "verdict": "NO-GO: no version passes I1-I4; no other mix is tried on this window", "passing": []}
    header["verdict"] = verdict
    print(verdict["verdict"])

    sens_defs = []
    for v in ("B", "C"):
        sens_defs.append((f"{v}/annual_trend", replace(versions[v], annual_trend=True)))
    for v in ("bench", "A", "B", "C", "D"):
        sens_defs += [(f"{v}/cost_0", replace(versions[v], cost=0.0)), (f"{v}/cost_0.15", replace(versions[v], cost=0.0015)),
                      (f"{v}/steady_2pct", replace(versions[v], steady=True)),
                      (f"{v}/from_2016", replace(versions[v], start=pd.Timestamp("2016-01-04")))]
    for v in ("A", "B", "C"):
        sens_defs.append((f"{v}/no_gold", replace(versions[v], no_gold=True)))
    sens_defs += [("D/fixed24", replace(versions["D"], d_universe="fixed24")), ("D/top3", replace(versions["D"], d_top=3)),
                  ("D/top7", replace(versions["D"], d_top=7)), ("D/yield_off", replace(versions["D"], d_yield=False)),
                  ("D/erosion_off", replace(versions["D"], d_erosion=False)),
                  ("D/no_covered_call", replace(versions["D"], d_no_covered_call=True))]
    bench2016 = None
    sens = {}
    for name, cfg in sens_defs:
        r = simulate(cfg, ctx)
        if name == "bench/from_2016":
            bench2016 = evaluate(r, ctx, None)["report"]["real_cagr_before_withdrawals"]
        ref = bench2016 if cfg.start != START and bench2016 is not None else bench_rc
        e = evaluate(r, ctx, None if cfg.kind == "bench" else ref)
        rep = e["report"]
        sens[name] = {"real_cagr_before_w": rep["real_cagr_before_withdrawals"], "total_withdrawn_start_dollars": rep["total_withdrawn_start_dollars"],
                      "end_value_real": rep["end_value_real"], "longest_below_start": rep["longest_month_ends_below_start_real"],
                      "max_dd_real": rep["max_dd_real"][0], "gates_would_pass": {k: x["pass"] for k, x in e["gates"].items()}}
        print(f"  sens {name}: {sens[name]['real_cagr_before_w']}")

    out = os.path.join(OUT, f"run-{datetime.now():%Y%m%d-%H%M%S}")
    os.makedirs(out, exist_ok=True)
    json.dump({"header": header, "results": results, "sensitivities_reported_only": sens,
               "params": {v: {k: str(x) for k, x in asdict(c).items()} for v, c in versions.items()}},
              open(os.path.join(out, "summary.json"), "w"), indent=1, default=str)
    pd.DataFrame({**{f"{v}_V": raw[v]["V"] for v in raw}, **{f"{v}_twr": raw[v]["twr"] for v in raw}}).to_csv(os.path.join(out, "values.csv"))
    for v in raw:
        pd.DataFrame(raw[v]["withdrawals"]).to_csv(os.path.join(out, f"withdrawals_{v}.csv"), index=False)
        json.dump(raw[v]["decisions"], open(os.path.join(out, f"decisions_{v}.json"), "w"), indent=0, default=str)
    print(json.dumps({"verdict": verdict, "results": results}, indent=1, default=str)[:20000])
    print("Output:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
