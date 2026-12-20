"""Flex v3 T2 data fetch (plan docs/specs/Flex_v3_Trend_Trailing_Stop_Preregistration.md, locked e0aa876). READ-ONLY GETs.

Usage (repo root):
    python research/flexv3/t2_data.py yf       # keyless: Yahoo adjusted closes for the S&P point-in-time set (spin-off rule, §2)
    python research/flexv3/t2_data.py alpaca   # signed-in az identity with Key Vault read on kv-pfauto-prod:
                                               # Alpaca adjustment="all" bars for the set + SPY, SPY split-only bars, splits

Cache: C:\\Script-Info\\FlexV3-Backtest\\cache (never the repo). Keys are read at runtime and never printed or written.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timedelta

import pandas as pd
import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import checks  # noqa: E402  (same folder: _alpaca_headers, _bars, CACHE)

CACHE = checks.CACHE
START = "2016-01-01"


def stock_set() -> list[str]:
    mem = json.load(open(os.path.join(CACHE, "members.json")))
    return sorted({s for k, m in mem.items() if k >= "2016-01-01" for s in m["members"]})


def run_yf() -> dict:
    import yfinance as yf
    syms = stock_set()
    closes, empty = {}, []
    for i in range(0, len(syms), 100):
        batch = syms[i:i + 100]
        ymap = {s.replace(".", "-"): s for s in batch}
        df = yf.download(list(ymap), start=START, end=datetime.now().strftime("%Y-%m-%d"), auto_adjust=True,
                         group_by="ticker", progress=False, threads=True)
        for ys, s in ymap.items():
            c = df[ys]["Close"].dropna() if ys in df.columns.get_level_values(0) else pd.Series(dtype=float)
            if c.empty:
                empty.append(s)
            else:
                closes[s] = c
        print(f"  yf {min(i + 100, len(syms))}/{len(syms)}")
        time.sleep(1)
    pd.to_pickle(closes, os.path.join(CACHE, "yf_stocks_adjusted.pkl"))
    return {"symbols": len(syms), "with_yahoo": len(closes), "no_yahoo": len(empty), "no_yahoo_list": empty[:80]}


def _splits(hdr) -> pd.DataFrame:
    rows = []
    for y in range(2016, datetime.now().year + 1):
        token = None
        while True:
            p = {"types": "forward_split,reverse_split", "start": f"{y}-01-01", "end": f"{y}-12-31", "limit": 1000}
            if token:
                p["page_token"] = token
            r = requests.get("https://data.alpaca.markets/v1/corporate-actions", params=p, headers=hdr, timeout=90)
            if r.status_code != 200:
                raise RuntimeError(f"Alpaca corporate actions HTTP {r.status_code}: {r.text[:200]}")
            j = r.json()
            ca = j.get("corporate_actions") or {}
            for kind in ("forward_splits", "reverse_splits"):
                for x in ca.get(kind, []):
                    rows.append((x.get("symbol"), x.get("ex_date"), float(x.get("new_rate")), float(x.get("old_rate")), kind))
            token = j.get("next_page_token")
            time.sleep(0.35)
            if not token:
                break
    return pd.DataFrame(rows, columns=["symbol", "ex_date", "new_rate", "old_rate", "kind"]).drop_duplicates()


def run_alpaca() -> dict:
    hdr = checks._alpaca_headers()
    end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")   # never ask for the last 15 minutes of SIP (403)
    syms = stock_set()
    t0 = time.monotonic()
    allb = checks._bars(hdr, syms + ["SPY"], START, end, "all")
    pd.to_pickle(allb, os.path.join(CACHE, "alpaca_all_stocks.pkl"))
    spy_split = checks._bars(hdr, ["SPY"], START, end, "split")
    pd.to_pickle(spy_split, os.path.join(CACHE, "alpaca_spy_split.pkl"))
    sp = _splits(hdr)
    hdr.clear()
    pd.to_pickle(sp, os.path.join(CACHE, "alpaca_splits.pkl"))
    last = pd.Series({s: f.index.max() for s, f in allb.items()})
    return {"symbols": len(syms), "with_all_bars": len(allb) - 1, "spy_last_bar": str(allb["SPY"].index.max().date()),
            "symbols_ending_before_last_session": int((last < last.max()).sum()), "splits_rows": len(sp),
            "splits_in_set": int(sp.symbol.isin(syms).sum()), "seconds": round(time.monotonic() - t0, 1)}


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what not in ("yf", "alpaca"):
        raise SystemExit("Usage: python research/flexv3/t2_data.py yf|alpaca")
    os.makedirs(CACHE, exist_ok=True)
    res = run_yf() if what == "yf" else run_alpaca()
    print(json.dumps(res, indent=1, default=str))
    print("Report:", checks._save(f"t2-data-{what}", res))
