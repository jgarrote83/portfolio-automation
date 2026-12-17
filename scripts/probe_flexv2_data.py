"""Flex Sleeve v2 data checks V1-V4 (docs/specs/Flex_Sleeve_v2_Drift_Pullback.md section 9). READ-ONLY.

Makes GET requests only: Alpaca market data + assets (core paper key), FMP, Finnhub, FRED. Never submits, cancels or
writes anything to Alpaca or Azure. Secrets are read from Key Vault `kv-pfauto-prod` by this process with the signed-in az
identity (AzureCliCredential) and are never printed, logged or written to disk.

  V1  Alpaca SIP daily bars (adjustment=all, ~300 calendar days) for the ETFs + ~500 stocks: pages, time, bars per symbol,
      latest bar date; then the real pullback scan (SMA200, RSI(2), down streak) for today.
  V2  FMP /earnings-calendar field names (is there a release time?), Finnhub /calendar/earnings `hour` values.
  V3  FMP S&P 500 constituents, current and historical (point-in-time membership for the backtest).
  V4  FRED VIXCLS latest observations.

Run (signed in with `az login` as an identity holding Key Vault Secrets User on kv-pfauto-prod):
    $env:PYTHONPATH = "src"; python scripts/probe_flexv2_data.py
Output: console summary + JSON in C:/Script-Info/FlexV2-DataChecks/ (never inside the repo).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from flex.separation import flex_separation_set  # noqa: E402
from shared.clients.alpaca import AlpacaClient  # noqa: E402

VAULT = "https://kv-pfauto-prod.vault.azure.net/"
SECRETS = {"alpaca_key": "AlpacaApiKey", "alpaca_secret": "AlpacaApiSecret", "fmp": "FmpApiKey",
           "finnhub": "FinnhubApiKey", "fred": "FredApiKey"}
ETFS = ["XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLB", "XLU", "XLRE", "XLC", "SPY", "QQQ", "IWM"]
FMP = "https://financialmodelingprep.com/stable"


def load_secrets() -> dict[str, str]:
    from azure.identity import AzureCliCredential
    from azure.keyvault.secrets import SecretClient
    kv = SecretClient(vault_url=VAULT, credential=AzureCliCredential())
    out = {}
    for k, name in SECRETS.items():
        try:
            out[k] = kv.get_secret(name).value
        except Exception as e:  # noqa: BLE001
            print(f"  secret {name}: NOT READ ({type(e).__name__})")
    return out


def shape(rows) -> dict:
    """Field names and counts only: no values that could be large."""
    if not isinstance(rows, list):
        return {"type": type(rows).__name__}
    keys = Counter(k for r in rows if isinstance(r, dict) for k in r)
    return {"rows": len(rows), "fields": sorted(keys)}


def get(url, params=None, headers=None):
    try:
        r = requests.get(url, params=params, headers=headers, timeout=30)
        try:
            body = r.json()
        except ValueError:
            body = r.text[:200]
        return r.status_code, body
    except requests.RequestException as e:
        return None, type(e).__name__


# ---------------------------------------------------------------------------- V3 / V2
def v3_constituents(fmp_key: str) -> dict:
    res = {}
    for name, path in (("current", "/sp500-constituent"), ("historical", "/historical-sp500-constituent")):
        st, body = get(f"{FMP}{path}", {"apikey": fmp_key})
        res[name] = {"status": st, **(shape(body) if st == 200 else {"body": str(body)[:160]})}
        if st == 200 and isinstance(body, list):
            res[name]["symbols"] = [r.get("symbol") for r in body if isinstance(r, dict) and r.get("symbol")]
            if name == "historical":
                dates = sorted(str(r.get("date") or r.get("dateAdded") or "") for r in body if isinstance(r, dict))
                res[name]["date_range"] = [dates[0], dates[-1]] if dates else None
    return res


def v2_earnings(fmp_key: str, finnhub_key: str) -> dict:
    today = date.today()
    frm, to = (today - timedelta(days=7)).isoformat(), (today + timedelta(days=7)).isoformat()
    res = {}
    st, body = get(f"{FMP}/earnings-calendar", {"from": frm, "to": to, "apikey": fmp_key})
    res["fmp"] = {"status": st, **(shape(body) if st == 200 else {"body": str(body)[:160]})}
    if st == 200 and isinstance(body, list):
        f = res["fmp"]["fields"]
        res["fmp"]["has_time_field"] = [k for k in f if k.lower() in ("time", "hour", "when", "timing")]
        res["fmp"]["rows_with_actual_eps"] = sum(1 for r in body if r.get("epsActual") is not None)
        res["fmp"]["rows_with_estimate_eps"] = sum(1 for r in body if r.get("epsEstimated") is not None)
        res["fmp"]["rows_with_revenue_both"] = sum(1 for r in body if r.get("revenueActual") is not None
                                                   and r.get("revenueEstimated") is not None)
    st, body = get("https://finnhub.io/api/v1/calendar/earnings", {"from": frm, "to": to},
                   {"X-Finnhub-Token": finnhub_key})
    rows = body.get("earningsCalendar") if isinstance(body, dict) else None
    res["finnhub"] = {"status": st, **(shape(rows) if rows is not None else {"body": str(body)[:160]})}
    if rows:
        res["finnhub"]["hour_values"] = dict(Counter(str(r.get("hour")) for r in rows))
    return res


def v4_vix(fred_key: str) -> dict:
    st, body = get("https://api.stlouisfed.org/fred/series/observations",
                   {"series_id": "VIXCLS", "api_key": fred_key, "file_type": "json", "sort_order": "desc", "limit": 5})
    obs = body.get("observations") if isinstance(body, dict) else None
    return {"status": st, "latest": [(o["date"], o["value"]) for o in (obs or [])]}


# ---------------------------------------------------------------------------- V1 + scan
def rsi2(closes: list[float]) -> float | None:
    if len(closes) < 3:
        return None
    gains = losses = 0.0
    a = 1 / 2
    g = l_ = None
    for prev, cur in zip(closes, closes[1:]):
        ch = cur - prev
        up, dn = max(ch, 0.0), max(-ch, 0.0)
        if g is None:
            g, l_ = up, dn
        else:
            g, l_ = g + a * (up - g), l_ + a * (dn - l_)
    gains, losses = g, l_
    if losses == 0:
        return 100.0
    return 100 - 100 / (1 + gains / losses)


def scan_row(sym: str, bars: list[dict], last_session: str) -> dict:
    closes = [float(b["c"]) for b in bars]
    row = {"symbol": sym, "bars": len(bars), "last_bar": bars[-1]["t"][:10] if bars else None}
    if len(closes) < 200:
        return {**row, "state": "skipped: <200 bars"}
    if row["last_bar"] != last_session:
        return {**row, "state": f"skipped: stale (last bar {row['last_bar']})"}
    sma200 = sum(closes[-200:]) / 200
    streak, i = 0, len(closes) - 1
    while i > 0 and closes[i] < closes[i - 1]:
        streak, i = streak + 1, i - 1
    trs = [max(float(b["h"]) - float(b["l"]), abs(float(b["h"]) - float(p["c"])), abs(float(b["l"]) - float(p["c"])))
           for p, b in zip(bars[-15:-1], bars[-14:])]
    atr_pct = (sum(trs) / len(trs)) / closes[-1] * 100 if trs else None
    drop_pct = (closes[-1] / closes[-1 - streak] - 1) * 100 if streak else 0.0
    r2 = rsi2(closes[-60:])
    above = closes[-1] > sma200
    dip = (r2 is not None and r2 < 10) or (streak >= 3 and atr_pct and -drop_pct >= 1.5 * atr_pct)
    state = "not_eligible" if not above else ("signal" if dip else "watching")
    return {**row, "close": round(closes[-1], 2), "sma200": round(sma200, 2),
            "pct_vs_sma200": round((closes[-1] / sma200 - 1) * 100, 2), "rsi2": None if r2 is None else round(r2, 1),
            "down_streak": streak, "streak_drop_pct": round(drop_pct, 2),
            "atr14_pct": None if atr_pct is None else round(atr_pct, 2), "state": state}


def v1_bars(alpaca: AlpacaClient, symbols: list[str]) -> dict:
    end = (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()
    start = (date.today() - timedelta(days=300)).isoformat()
    cal = alpaca.get_calendar((date.today() - timedelta(days=10)).isoformat(), date.today().isoformat())
    now_et = datetime.now(timezone.utc) - timedelta(hours=5)
    sessions = [c["date"] for c in cal if c["date"] < now_et.date().isoformat()
                or (c["date"] == now_et.date().isoformat() and now_et.hour >= 17)]
    last_session = sessions[-1] if sessions else None
    out, t0, pages = {}, time.monotonic(), 0
    for i in range(0, len(symbols), 100):                       # 100 symbols per request batch
        chunk = symbols[i:i + 100]
        got = alpaca.get_bars(chunk, "1Day", start, end, feed="sip", adjustment="all")
        out.update(got)
        pages += 1
    secs = round(time.monotonic() - t0, 1)
    counts = [len(v) for v in out.values()]
    return {"requested": len(symbols), "returned": len(out), "batches": pages, "seconds": secs,
            "bars_min": min(counts) if counts else 0, "bars_max": max(counts) if counts else 0,
            "missing": sorted(set(symbols) - set(out))[:40], "last_session": last_session,
            "rows": [scan_row(s, out[s], last_session) for s in symbols if s in out]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--output-path", default=r"C:\Script-Info\FlexV2-DataChecks")
    args = ap.parse_args()
    outdir = Path(args.output_path)
    outdir.mkdir(parents=True, exist_ok=True)

    print("Reading secrets from kv-pfauto-prod (values are never printed)...")
    s = load_secrets()
    report: dict = {"run_at": datetime.now(timezone.utc).isoformat()}

    if "fmp" in s:
        print("V3 S&P 500 constituents (FMP)...")
        report["V3"] = v3_constituents(s["fmp"])
    if "fmp" in s and "finnhub" in s:
        print("V2 earnings calendars (FMP, Finnhub)...")
        report["V2"] = v2_earnings(s["fmp"], s["finnhub"])
    if "fred" in s:
        print("V4 VIX (FRED VIXCLS)...")
        report["V4"] = v4_vix(s["fred"])
    if "alpaca_key" in s and "alpaca_secret" in s:
        stocks = (report.get("V3", {}).get("current", {}).get("symbols") or [])
        sep = flex_separation_set()
        universe = ETFS + [x for x in stocks if x not in ETFS]
        print(f"V1 Alpaca SIP daily bars for {len(universe)} symbols...")
        v1 = v1_bars(AlpacaClient(s["alpaca_key"], s["alpaca_secret"]), universe)
        for r in v1["rows"]:
            r["core_collision"] = r["symbol"] in sep
        report["V1"] = v1
    s.clear()

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = outdir / f"flexv2-datachecks-{stamp}.json"
    path.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    # ---- console summary
    print("\n==== SUMMARY ====")
    for k in ("V2", "V3", "V4"):
        if k in report:
            summary = {kk: ({x: y for x, y in vv.items() if x != "symbols"} if isinstance(vv, dict) else vv)
                       for kk, vv in report[k].items()}
            print(k, json.dumps(summary, default=str)[:1500])
    if "V1" in report:
        v1 = report["V1"]
        print("V1", {k: v1[k] for k in ("requested", "returned", "batches", "seconds", "bars_min", "bars_max",
                                        "last_session")}, "missing:", v1["missing"][:10])
        states = Counter(r["state"].split(":")[0] for r in v1["rows"])
        print("   scan states:", dict(states))
        print("\nETFs:")
        for r in v1["rows"]:
            if r["symbol"] in ETFS:
                print("  ", {k: r.get(k) for k in ("symbol", "close", "sma200", "pct_vs_sma200", "rsi2", "down_streak",
                                                   "streak_drop_pct", "state", "core_collision")})
        sig = [r for r in v1["rows"] if r["state"] == "signal" and r["symbol"] not in ETFS and not r["core_collision"]]
        print(f"\nStock dip signals today (before earnings/gap/AI filters): {len(sig)}")
        for r in sorted(sig, key=lambda r: r["rsi2"] if r["rsi2"] is not None else 99)[:25]:
            print("  ", {k: r.get(k) for k in ("symbol", "close", "pct_vs_sma200", "rsi2", "down_streak",
                                               "streak_drop_pct", "atr14_pct")})
    print(f"\nFull report: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
