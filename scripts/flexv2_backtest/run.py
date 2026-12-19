"""Run the Flex v2 strategy B backtest: 2021-2025 go/no-go + §7.3 sensitivities, then the 2026 hold-out once. Offline.

Usage (from the repo root, after data.py wiki + market):
    python scripts/flexv2_backtest/run.py [--cache DIR] [--out DIR]

Output: C:\\Script-Info\\FlexV2-Backtest\\run-<stamp>\\ (report.json, report.md, trades_*.csv). Never writes into the repo.
The 2021-2025 runs are computed from data truncated at 2025-12-31, so they cannot read 2026.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from engine import Params, build_panels, metrics, simulate, verdict_2021_2025, verdict_2026  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
DOC = "docs/specs/Flex_Sleeve_v2_Drift_Pullback.md"

# Fixed before the first run (2026-12-17). Never change these after seeing results.
PRIMARY = Params()
SENSITIVITIES = {                                  # §7.3, one change at a time, reported only
    "etfs_only": dataclasses.replace(PRIMARY, universe="etfs"),
    "stocks_only": dataclasses.replace(PRIMARY, universe="stocks"),
    "l1_off": dataclasses.replace(PRIMARY, use_l1=False),
    "slippage_0c": dataclasses.replace(PRIMARY, slippage=0.0),
    "slippage_1c": dataclasses.replace(PRIMARY, slippage=0.01),
    "slippage_5c": dataclasses.replace(PRIMARY, slippage=0.05),
    "entry_next_open": dataclasses.replace(PRIMARY, entry_at_open=True),
    "b3_off": dataclasses.replace(PRIMARY, use_b3=False),
    "b4_off": dataclasses.replace(PRIMARY, use_b4=False),
}
WINDOW_MAIN = ("2021-01-04", "2025-12-31")
WINDOW_HOLDOUT_START = "2026-01-02"


def _sha(path: str) -> str:
    return hashlib.sha256(open(path, "rb").read()).hexdigest()[:16]


def _load(cache: str, earnings_file: str):
    bars = pd.read_pickle(os.path.join(cache, "bars.pkl"))
    vix = pd.read_pickle(os.path.join(cache, "vix.pkl"))
    e = pd.read_pickle(os.path.join(cache, earnings_file))
    e["date"] = pd.to_datetime(e["date"])
    earnings = {s: np.sort(g["date"].to_numpy()) for s, g in e.groupby("symbol")}
    mem = json.load(open(os.path.join(cache, "members.json")))
    members = sorted((pd.Timestamp(k), v["members"]) for k, v in mem.items())
    return bars, vix, earnings, members, json.load(open(os.path.join(cache, "fetch_log.json")))


def _run(P, bars, cut, start, end, members, earnings, vix):
    b = {s: d.loc[:cut] for s, d in bars.items()}
    b = {s: d for s, d in b.items() if len(d)}
    cal = b["SPY"].index
    pan = build_panels(b, cal)
    res = simulate(P, pan, cal, start, end, members, earnings, vix.loc[:cut])
    return res, metrics(res, P, pan["c"]["SPY"], start, end)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", default=r"C:\Script-Info\FlexV2-Backtest\cache")
    ap.add_argument("--out", default=r"C:\Script-Info\FlexV2-Backtest")
    ap.add_argument("--earnings", default="earnings_edgar.pkl",
                    help="Earnings-date file in the cache for B4 (default: SEC EDGAR 8-K Item 2.02 dates from data.py edgar)")
    ap.add_argument("--deviation-b4-off", action="store_true",
                    help="Run with B4 disabled everywhere (no point-in-time earnings dates for 2021-2025). Labelled a deviation.")
    a = ap.parse_args()
    global PRIMARY, SENSITIVITIES
    deviation = None
    if a.deviation_b4_off:
        deviation = ("B4 (no earnings within 7 sessions) DISABLED: FMP earnings history is unavailable before 2026-01 on the "
                     "current plan (HTTP 402). Every other rule is as pre-registered. Not the full design; re-run with B4 once "
                     "an earnings-date source is chosen.")
        PRIMARY = dataclasses.replace(PRIMARY, use_b4=False)
        SENSITIVITIES = {k: dataclasses.replace(v, use_b4=False) for k, v in SENSITIVITIES.items() if k != "b4_off"}
    out = os.path.join(a.out, f"run-{datetime.now():%Y%m%d-%H%M%S}")
    os.makedirs(out, exist_ok=True)
    bars, vix, earnings, members, fetch_log = _load(a.cache, a.earnings)
    repo = os.path.dirname(os.path.dirname(HERE))
    head = subprocess.run(["git", "-C", repo, "log", "-1", "--format=%H", "--", DOC], capture_output=True, text=True).stdout.strip()
    report = {"run_at": datetime.now().isoformat(timespec="seconds"), "deviation": deviation, "design_doc_commit": head,
              "engine_sha256_16": _sha(os.path.join(HERE, "engine.py")), "run_sha256_16": _sha(os.path.join(HERE, "run.py")),
              "params": dataclasses.asdict(PRIMARY), "ranking": "lowest RSI(2) first, ties by symbol",
              "data": {"last_session": fetch_log["alpaca"]["last_session"],
                       "symbols_with_bars": fetch_log["alpaca"]["symbols_with_bars"],
                       "symbols_without_bars": fetch_log["alpaca"]["symbols_without_bars"],
                       "earnings_source": "none (B4 off)" if a.deviation_b4_off else a.earnings,
                       "earnings_symbols": len(earnings), "membership_months": len(members)},
              "not_modelled": ["B5 LLM veto (not backtestable, §7.1)", "Core-holding exclusion (§3; no point-in-time Core book)",
                               "Strategy A (separate run)", "L5 kill switch is reported, not enforced"]}

    res, m = _run(PRIMARY, bars, WINDOW_MAIN[1], *WINDOW_MAIN, members, earnings, vix)
    pd.DataFrame(res.trades).to_csv(os.path.join(out, "trades_2021_2025_primary.csv"), index=False)
    report["primary_2021_2025"] = {**m, **verdict_2021_2025(m)}
    report["sensitivities_2021_2025"] = {}
    for name, P in SENSITIVITIES.items():
        _, sm = _run(P, bars, WINDOW_MAIN[1], *WINDOW_MAIN, members, earnings, vix)
        report["sensitivities_2021_2025"][name] = {k: sm.get(k) for k in ("trades", "net_pnl", "return_pct", "hit_rate",
                                                                          "profit_factor", "max_drawdown_pct", "yearly_pnl")}
        print("sensitivity", name, "done")

    last = fetch_log["alpaca"]["last_session"]
    res26, m26 = _run(PRIMARY, bars, last, WINDOW_HOLDOUT_START, last, members, earnings, vix)
    pd.DataFrame(res26.trades).to_csv(os.path.join(out, "trades_2026_holdout.csv"), index=False)
    report["holdout_2026"] = {**m26, **verdict_2026(m26)}

    json.dump(report, open(os.path.join(out, "report.json"), "w"), indent=1, default=str)
    print(json.dumps({k: report[k] for k in ("primary_2021_2025", "holdout_2026")}, indent=1, default=str))
    print(json.dumps(report["sensitivities_2021_2025"], default=str))
    print("Report:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
