"""Income portfolio pre-run checks Q1-Q5 (docs/specs/Income_Portfolio_Preregistration.md §7). READ-ONLY, keyless GETs only.

Usage (repo root):
    python research/income/checks.py

Computes no strategy return. Cache and results go to C:\\Script-Info\\Income-Portfolio (never the repo).
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import time
from datetime import datetime

import pandas as pd
import requests

OUT = r"C:\Script-Info\Income-Portfolio"
CACHE = os.path.join(OUT, "cache")
FLEX_CACHE = r"C:\Script-Info\FlexV3-Backtest\cache"
START = "2006-01-01"
UNIVERSE_START = "2000-01-01"
WINDOW_START = pd.Timestamp("2007-04-02")
CORE = ["TIP", "VIG", "EFA", "VNQ", "GLD", "SPY", "AGG", "XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY"]
FIXED24 = ["VYM", "DVY", "SDY", "SCHD", "HDV", "SPYD", "IDV", "VYMI", "VNQ", "IYR", "XLU", "PFF", "HYG", "JNK", "LQD", "EMB",
           "BKLN", "TIP", "IEF", "TLT", "QYLD", "XYLD", "JEPI", "AMLP"]
DIRECTORY = "https://www.nasdaqtrader.com/dynamic/SymDir/nasdaqtraded.txt"
INCLUDE = re.compile(r"dividend|income|yield|premium|covered call|buywrite|buy-write|option|preferred|reit|real estate|utilit|"
                     r"infrastructure|mlp|midstream|pipeline|high yield|bank loan|senior loan|treasury|tips|inflation", re.I)
EXCLUDE = re.compile(r"\b(?:2x|3x|ultra|ultrashort|inverse|bear|leveraged)\b|daily|single stock|yieldmax|bitcoin|ether|crypto", re.I)
GROUPS = [
    ("covered_call", r"covered call|buywrite|buy-write|premium|option|enhanced"),
    ("treasuries_tips", r"treasury|tips|inflation|government"),
    ("real_estate", r"reit|real estate|mortgage"),
    ("preferreds", r"preferred"),
    ("credit", r"high yield|bank loan|senior loan|corporate|bond|credit|fixed income"),
    ("infra_mlp_utilities", r"infrastructure|mlp|midstream|pipeline|utilit|energy"),
    ("asia_em_income", r"asia|pacific|japan|china|india|emerging|korea|taiwan|hong kong"),
    ("intl_income", r"international|global|world|developed|ex-us|ex us|foreign|europe|eafe"),
]


def group_of(name: str) -> str:
    for g, pat in GROUPS:
        if re.search(pat, name, re.I):
            return g
    return "us_income"


def download(symbols: list[str], label: str, start: str = START) -> dict:
    """Daily OHLC, Close (split-adjusted, price-only), Adj Close (total return), Volume, Dividends per symbol."""
    import yfinance as yf
    frames = {}
    for i in range(0, len(symbols), 100):
        batch = symbols[i:i + 100]
        ymap = {s.replace(".", "-"): s for s in batch}
        df = yf.download(list(ymap), start=start, end=datetime.now().strftime("%Y-%m-%d"), auto_adjust=False, actions=True,
                         group_by="ticker", progress=False, threads=True)
        lvl0 = set(df.columns.get_level_values(0)) if len(df) else set()
        for ys, s in ymap.items():
            if ys in lvl0:
                d = df[ys].dropna(subset=["Close"])
                if len(d):
                    frames[s] = d
        print(f"  {label} {min(i + 100, len(symbols))}/{len(symbols)}")
        time.sleep(1)
    return frames


def gaps(d: pd.DataFrame, cal: pd.DatetimeIndex) -> int:
    """Longest run of consecutive SPY sessions missing from d, within d's own date range."""
    c = cal[(cal >= d.index[0]) & (cal <= d.index[-1])]
    longest = cur = 0
    for missing in ~c.isin(d.index):
        cur = cur + 1 if missing else 0
        longest = max(longest, cur)
    return longest


def main() -> int:
    os.makedirs(CACHE, exist_ok=True)
    res = {"run_at": datetime.now().isoformat(timespec="seconds")}
    import yfinance as yf
    res["yfinance_version"] = yf.__version__

    # Q1 / Q2: core instruments
    core = download(CORE, "core")
    pd.to_pickle(core, os.path.join(CACHE, "yf_core.pkl"))
    cal = core["SPY"].index
    res["last_session"] = str(cal[-1].date())
    q1 = {s: ({"first": str(d.index[0].date()), "last": str(d.index[-1].date()), "max_gap_sessions": gaps(d, cal)}
              if s in core else "missing") for s, d in ((s, core.get(s)) for s in CORE)}
    res["Q1"] = {"pass": all(isinstance(v, dict) and v["first"] <= ("2006-05-31" if s == "VIG" else "2006-01-31") and v["last"] == res["last_session"]
                             and v["max_gap_sessions"] <= 3 for s, v in q1.items()), "per_symbol": q1,
                 "note": "VIG lists 2006-05 (plan §3); its start is checked against 2006-05, the others against 2006-01."}
    vig = core["VIG"]["Adj Close"]
    me = vig.groupby([vig.index.year, vig.index.month]).tail(1)
    complete = me[(me.index < WINDOW_START) & (me.index > vig.index[0] + pd.offsets.MonthEnd(0) - pd.Timedelta(days=1))]
    res["Q2"] = {"pass": len(complete) >= 10, "vig_first": str(vig.index[0].date()), "completed_month_ends_before_start": len(complete)}

    # Q3: FRED from the Flex v3 cache (copied); keyless CSV returns 403, the API needs a sign-in
    q3 = {}
    for sid in ("DTB3", "CPIAUCSL"):
        src = os.path.join(FLEX_CACHE, f"fred_{sid}.pkl")
        shutil.copy(src, os.path.join(CACHE, f"fred_{sid}.pkl"))
        x = pd.read_pickle(src)
        v = x.dropna()
        q3[sid] = {"first": v["date"].iloc[0], "last": v["date"].iloc[-1], "blank_rows": int(x["value"].isna().sum()),
                   "blank_dates_after_2006": x[(x["value"].isna()) & (x["date"] >= START)]["date"].tolist()[-5:]}
    last = pd.Timestamp(res["last_session"])
    dtb3_ok = pd.Timestamp(q3["DTB3"]["last"]) >= last - pd.Timedelta(days=7)
    cpi_ok = pd.Timestamp(q3["CPIAUCSL"]["last"]) + pd.offsets.MonthEnd(0) + pd.Timedelta(days=45) >= last - pd.Timedelta(days=31)
    res["Q3"] = {"pass": bool(dtb3_ok and cpi_ok), **q3,
                 "note": "CPI October 2025 (never published) is interpolated in the run, per §1."}

    # Q4: Yahoo vs Alpaca total return 2016-2025 for sleeves held in the Flex v3 Alpaca cache
    al = pd.read_pickle(os.path.join(FLEX_CACHE, "alpaca_etf_adjusted.pkl"))
    q4 = {}
    for s in ("EFA", "GLD", "XLU", "XLK", "SPY"):
        a = al[s]["c"].loc["2016-01-04":"2025-12-31"]
        y = core[s]["Adj Close"].loc["2016-01-04":"2025-12-31"]
        ra, ry = a.iloc[-1] / a.iloc[0] - 1, y.iloc[-1] / y.iloc[0] - 1
        q4[s] = {"alpaca_pct": round(ra * 100, 2), "yahoo_pct": round(ry * 100, 2), "gap_points": round((ra - ry) * 100, 2)}
    res["Q4"] = {"pass": all(abs(v["gap_points"]) <= 5 for v in q4.values()), "per_symbol": q4}

    # Q5: rule-based D universe
    r = requests.get(DIRECTORY, headers={"User-Agent": "IncomeResearch/1.0 (research script; python-requests)"}, timeout=60)
    r.raise_for_status()
    snap = os.path.join(CACHE, f"nasdaqtraded-{datetime.now():%Y%m%d}.txt")
    open(snap, "w", encoding="utf-8").write(r.text)
    dirx = pd.read_csv(io.StringIO(r.text), sep="|", dtype=str).dropna(subset=["Symbol"])
    created = next((ln for ln in r.text.splitlines()[-2:] if "File Creation Time" in ln), "")
    etf = dirx[(dirx["ETF"] == "Y") & (dirx["Test Issue"] == "N")]
    names = etf["Security Name"].fillna("")
    uni = etf[names.str.contains(INCLUDE) & ~names.str.contains(EXCLUDE)].copy()
    uni["group"] = uni["Security Name"].map(group_of)
    uni[["Symbol", "Security Name", "group"]].to_csv(os.path.join(CACHE, "d_universe_rule.csv"), index=False)
    syms = sorted(set(uni["Symbol"]) | set(FIXED24) | {"SPY"})
    frames = download(syms, "universe", UNIVERSE_START)  # full own history: 3-year rules need prices from 2004 on
    pd.to_pickle(frames, os.path.join(CACHE, "yf_universe.pkl"))
    me_dates = cal[cal >= WINDOW_START].to_series().groupby([cal[cal >= WINDOW_START].year, cal[cal >= WINDOW_START].month]).max()
    elig_by_year, ever = {}, set()
    for s, d in frames.items():
        if s == "SPY" and s not in set(uni["Symbol"]):
            continue
        divs = d["Dividends"][d["Dividends"] > 0]
        if divs.empty:
            continue
        first_div = divs.index[0]
        dvol = (d["Close"] * d["Volume"]).rolling(20).median()
        n = pd.Series(range(1, len(d) + 1), index=d.index)
        for t in me_dates:
            if t not in d.index:
                continue
            if n[t] >= 756 and t >= first_div + pd.DateOffset(months=12) and dvol[t] >= 5e6:
                elig_by_year.setdefault(t.year, set()).add(s)
                ever.add(s)
    gmap = dict(zip(uni["Symbol"], uni["group"]))
    res["Q5"] = {
        "directory_snapshot": snap, "directory_file_creation": created.strip(), "us_listed_etfs": len(etf),
        "rule_matches": len(uni), "per_group": uni["group"].value_counts().to_dict(),
        "examples_in_rule": {s: gmap.get(s) for s in ("DIVO", "IDVO", "DVYA", "SCHD", "JEPI", "TLT", "TIP", "PFF", "VNQ")},
        "with_yahoo_data": sum(1 for s in uni["Symbol"] if s in frames), "no_yahoo_data": sum(1 for s in uni["Symbol"] if s not in frames),
        "fixed24_missing": [s for s in FIXED24 if s not in frames],
        "ever_eligible": len(ever), "ever_eligible_per_group": pd.Series([gmap.get(s, "fixed24_only") for s in ever]).value_counts().to_dict(),
        "eligible_count_by_year": {y: len(v) for y, v in sorted(elig_by_year.items())},
        "eligible_in_2007_sample": sorted(elig_by_year.get(2007, set()))[:40],
    }
    res["Q5"]["pass"] = bool(res["Q5"]["ever_eligible"] >= 10 and not res["Q5"]["fixed24_missing"]
                             and min(res["Q5"]["eligible_count_by_year"].values()) >= 5)
    path = os.path.join(OUT, f"checks-{datetime.now():%Y%m%d-%H%M%S}.json")
    json.dump(res, open(path, "w"), indent=1, default=str)
    print(json.dumps(res, indent=1, default=str)[:12000])
    print("Report:", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
