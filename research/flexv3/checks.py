"""Flex v3 pre-run checks P1-P7 (docs/specs/Flex_v3_Trend_Trailing_Stop_Preregistration.md §7). READ-ONLY, GET requests only.

Usage (repo root):
    python research/flexv3/checks.py keyless   # P1a yfinance ETFs, P2 Wikipedia 2016-2020, P3 FRED CSV, P5a yfinance dividends, P7
    python research/flexv3/checks.py alpaca    # needs Key Vault Secrets User on kv-pfauto-prod (signed-in az identity):
                                               # P1b yfinance vs Alpaca, P4 split-only bars, P5b corporate actions, P6 paper dividends
    python research/flexv3/checks.py round2    # signed-in: P3 via FRED API key, P1b diagnosis, substitute ETF coverage, P7
    python research/flexv3/checks.py p5a       # keyless: re-run yfinance dividends only
    python research/flexv3/checks.py sec      # needs SEC_USER_AGENT="<name> <email>" set by the person running it: TTM diluted EPS

Computes no strategy return of any kind. Data cache and results go to C:\\Script-Info\\FlexV3-Backtest (never the repo).
Keys are read at runtime and never printed or written.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import sys
import time
from datetime import datetime, timedelta

import pandas as pd
import requests

OUT = r"C:\Script-Info\FlexV3-Backtest"
CACHE = os.path.join(OUT, "cache")
V2_MEMBERS = r"C:\Script-Info\FlexV2-Backtest\cache\members.json"
VAULT = "https://kv-pfauto-prod.vault.azure.net/"
WIKI = "https://en.wikipedia.org/w/api.php"
UA = {"User-Agent": "FlexV3Research/1.0 (research script; python-requests)"}
E_D = ["SPY", "QQQ", "IWM", "MDY", "XLB", "XLE", "XLF", "XLI", "XLK", "XLP", "XLU", "XLV", "XLY", "EFA", "EWJ", "TLT", "IEF", "GLD"]
CORE_BLOCKED_AT_DRAFT = {"SPY", "QQQ", "XLF", "XLE", "XLV", "XLP", "XLI", "XLB"}
# P7 (2026-12-18): GLD, TLT, IEF, EWJ are Core-blocked too. Window F uses same-market substitutes not in flex_separation_set.
SUBSTITUTES = {"GLD": "SGOL", "TLT": "VGLT", "IEF": "VGIT", "EWJ": "BBJP"}
E_F = ["IWM", "MDY", "XLK", "XLU", "XLY", "EFA", "SGOL", "VGLT", "VGIT", "BBJP"]
D_START, F_START, F_END_CHECK = "1997-06-01", "2015-01-01", "2025-12-31"


def _save(name: str, obj) -> str:
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"{name}-{datetime.now():%Y%m%d-%H%M%S}.json")
    json.dump(obj, open(path, "w"), indent=1, default=str)
    return path


def _norm(s) -> str:
    return str(s).strip().upper().replace("-", ".")


# ------------------------------------------------------------------------------------------------------------- keyless

def p1a_yfinance() -> dict:
    import yfinance as yf
    df = yf.download(E_D, start=D_START, end="2026-01-01", auto_adjust=True, group_by="ticker", progress=False, threads=True)
    frames, res = {}, {}
    cal = df[("SPY", "Close")].dropna().index
    for s in E_D:
        d = df[s].dropna(how="all")
        frames[s] = d
        if d.empty:
            res[s] = {"rows": 0}
            continue
        inside = cal[(cal >= d.index.min())]
        missing = inside.difference(d["Close"].dropna().index)
        runs, run, prev = [], 0, None
        for m in missing:
            i = inside.get_loc(m)
            run = run + 1 if prev is not None and i == prev + 1 else 1
            prev = i
            runs.append(run)
        res[s] = {"first": str(d.index.min().date()), "last": str(d.index.max().date()), "rows": int(d["Close"].notna().sum()),
                  "missing_sessions": len(missing), "longest_gap": max(runs) if runs else 0,
                  "has_ohlc": all(c in d.columns for c in ("Open", "High", "Low", "Close"))}
    os.makedirs(CACHE, exist_ok=True)
    pd.to_pickle(frames, os.path.join(CACHE, "yf_etf_adjusted.pkl"))
    ok = all(r.get("rows", 0) > 0 and r["longest_gap"] <= 3 and r["has_ohlc"] for r in res.values())
    return {"pass_completeness": ok, "per_symbol": res}


def _wiki_get(params: dict) -> dict:
    for attempt in range(6):
        r = requests.get(WIKI, params=params, headers=UA, timeout=60)
        if r.status_code == 429:
            time.sleep(int(r.headers.get("retry-after") or 5) + 3 * attempt)
            continue
        r.raise_for_status()
        time.sleep(2)
        return r.json()
    raise RuntimeError("Wikipedia still rate-limiting after 6 tries")


def p2_wikipedia() -> dict:
    path = os.path.join(CACHE, "members.json")
    os.makedirs(CACHE, exist_ok=True)
    if not os.path.exists(path) and os.path.exists(V2_MEMBERS):
        shutil.copy(V2_MEMBERS, path)                 # 2021-01 .. 2026-12 already fetched on 2026-12-18
    out = json.load(open(path)) if os.path.exists(path) else {}
    months = [f"{y:04d}-{m:02d}-01" for y in range(2016, 2021) for m in range(1, 13)]
    for month in months:
        if month in out:
            continue
        q = _wiki_get({"action": "query", "prop": "revisions", "titles": "List of S&P 500 companies", "rvlimit": 1,
                       "rvstart": month + "T00:00:00Z", "rvdir": "older", "rvprop": "ids|timestamp", "format": "json"})
        rev = next(iter(q["query"]["pages"].values()))["revisions"][0]
        revid, skipped, t, col = rev["revid"], [], None, None
        for _ in range(10):
            p = _wiki_get({"action": "parse", "oldid": revid, "prop": "text", "format": "json", "formatversion": 2})
            for cand in pd.read_html(io.StringIO(p["parse"]["text"])):
                c = next((c for c in cand.columns if "sector" in str(c).lower() and "sub" not in str(c).lower()), None)
                if c is not None and len(cand) >= 480:
                    t, col = cand, c
                    break
            if t is not None:
                break
            skipped.append(revid)
            q2 = _wiki_get({"action": "query", "prop": "revisions", "revids": revid, "rvprop": "ids", "format": "json"})
            revid = next(iter(q2["query"]["pages"].values()))["revisions"][0]["parentid"]
        if t is None:
            raise RuntimeError(f"{month}: no well-formed revision within 10 steps back")
        # Ticker column by header, not position: Feb-Apr 2019 revisions put the company name first (found 2026-12-18).
        sym_col = next((c for c in t.columns if str(c).strip().lower() in ("symbol", "ticker symbol", "ticker")), t.columns[0])
        out[month] = {"revid": revid, "rev_ts": rev["timestamp"], "skipped_broken_revisions": skipped,
                      "members": {_norm(s): str(sec) for s, sec in zip(t[sym_col], t[col])}}
        print(f"  P2 {month}: {len(out[month]['members'])} members" + (f" (skipped {len(skipped)})" if skipped else ""))
        json.dump(out, open(path, "w"), indent=1)
    need = months + [f"{y:04d}-{m:02d}-01" for y in range(2021, 2027) for m in range(1, 13)]
    sizes = {k: len(out[k]["members"]) for k in need if k in out}
    named = [k for k in need if k in out and sum(" " in s for s in out[k]["members"]) > 50]
    return {"pass": all(k in out for k in need) and min(sizes.values()) >= 480 and not named, "months": len(sizes),
            "months_with_names_not_tickers": named,
            "missing_months": [k for k in need if k not in out], "size_min": min(sizes.values()), "size_max": max(sizes.values()),
            "skipped_broken": {k: out[k]["skipped_broken_revisions"] for k in need if out.get(k, {}).get("skipped_broken_revisions")}}


def p3_fred() -> dict:
    res = {}
    for sid in ("CPIAUCSL", "DTB3"):
        r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": sid, "cosd": "1997-01-01"},
                         headers=UA, timeout=60)
        if r.status_code != 200:
            res[sid] = {"status": r.status_code}
            continue
        df = pd.read_csv(io.StringIO(r.text))
        df.columns = ["date", "value"]
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        df.to_pickle(os.path.join(CACHE, f"fred_{sid}.pkl"))
        v = df.dropna()
        gaps = pd.to_datetime(v["date"]).diff().dt.days.max()
        res[sid] = {"status": 200, "first": v["date"].iloc[0], "last": v["date"].iloc[-1], "rows": len(v),
                    "blank_rows": int(df["value"].isna().sum()), "max_gap_days": int(gaps)}
    ok = all(r.get("status") == 200 and r["first"] <= "1997-06-01" for r in res.values()) \
        and res["CPIAUCSL"]["max_gap_days"] <= 31 and res["DTB3"]["max_gap_days"] <= 7
    return {"pass": ok, **res}


def p5a_yf_dividends() -> dict:
    import yfinance as yf
    mem = json.load(open(os.path.join(CACHE, "members.json")))
    syms = sorted({s for k, m in mem.items() if k >= "2016-01-01" for s in m["members"]})
    divs, empty, failed = {}, [], []
    for i, s in enumerate(syms):
        try:
            d = yf.Ticker(s.replace(".", "-")).dividends
            if d is None or d.empty:
                empty.append(s)
            else:
                divs[s] = d.tz_localize(None) if d.index.tz is not None else d
        except Exception:  # noqa: BLE001
            failed.append(s)
        if i % 100 == 99:
            print(f"  P5a dividends {i + 1}/{len(syms)}")
        time.sleep(0.25)
    pd.to_pickle(divs, os.path.join(CACHE, "yf_dividends.pkl"))
    deep = [s for s, d in divs.items() if d.index.min() <= pd.Timestamp("2011-01-31")]
    return {"symbols": len(syms), "with_dividends": len(divs), "no_dividend_rows": len(empty), "failed": len(failed),
            "failed_list": failed[:40], "with_history_before_2011_02": len(deep),
            "note": "Non-payers legitimately return no rows; failures are mostly delisted tickers (cross-check with Alpaca, P5b)."}


def p7_separation() -> dict:
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "src"))
    try:
        from flex.separation import flex_separation_set
        blocked = set(flex_separation_set())
    except Exception as e:  # noqa: BLE001
        return {"pass": False, "error": f"{type(e).__name__}: {e}"[:300]}
    hit = sorted(set(E_F) & blocked)
    return {"pass": not hit, "e_f": E_F, "e_f_blocked_now": hit, "core_blocked_in_e_d": sorted(set(E_D) & blocked),
            "draft_assumed_blocked": sorted(CORE_BLOCKED_AT_DRAFT), "substitutes": SUBSTITUTES, "blocked_set_size": len(blocked)}


# ------------------------------------------------------------------------------------------------------------- alpaca

def _alpaca_headers():
    from azure.identity import AzureCliCredential
    from azure.keyvault.secrets import SecretClient
    kv = SecretClient(vault_url=VAULT, credential=AzureCliCredential())
    return {"APCA-API-KEY-ID": kv.get_secret("AlpacaApiKey").value, "APCA-API-SECRET-KEY": kv.get_secret("AlpacaApiSecret").value}


def _bars(hdr, symbols, start, end, adjustment):
    out = {}
    for i in range(0, len(symbols), 100):
        batch, token = symbols[i:i + 100], None
        while True:
            p = {"symbols": ",".join(batch), "timeframe": "1Day", "start": start, "end": end, "limit": 10000,
                 "adjustment": adjustment, "feed": "sip"}
            if token:
                p["page_token"] = token
            r = requests.get("https://data.alpaca.markets/v2/stocks/bars", params=p, headers=hdr, timeout=90)
            if r.status_code == 429:
                time.sleep(10)
                continue
            if r.status_code != 200:
                raise RuntimeError(f"Alpaca bars HTTP {r.status_code}: {r.text[:200]}")
            j = r.json()
            for s, b in (j.get("bars") or {}).items():
                out.setdefault(s, []).extend(b)
            token = j.get("next_page_token")
            time.sleep(0.35)
            if not token:
                break
    frames = {}
    for s, b in out.items():
        df = pd.DataFrame(b)
        df["date"] = pd.to_datetime(df["t"].str[:10])
        frames[s] = df.set_index("date")[["o", "h", "l", "c", "v"]].astype(float).sort_index()
    return frames


def run_alpaca() -> dict:
    hdr = _alpaca_headers()
    res = {}
    # P1b: yfinance adjusted vs Alpaca adjusted, daily returns 2016-2025
    yf_frames = pd.read_pickle(os.path.join(CACHE, "yf_etf_adjusted.pkl"))
    al = _bars(hdr, E_D, "2015-12-01", F_END_CHECK, "all")
    per = {}
    for s in E_D:
        a = al.get(s, pd.DataFrame()).get("c")
        y = yf_frames[s]["Close"] if s in yf_frames else None
        if a is None or y is None:
            per[s] = "missing"
            continue
        j = pd.concat([a.pct_change(), y.pct_change()], axis=1, keys=["a", "y"]).loc["2016-01-04":F_END_CHECK].dropna()
        diff = (j["a"] - j["y"]).abs()
        per[s] = {"days": len(j), "share_within_0.05pct": round(float((diff <= 0.0005).mean()), 4),
                  "max_abs_diff_pct": round(float(diff.max() * 100), 3)}
    res["P1b"] = {"pass": all(isinstance(v, dict) and v["share_within_0.05pct"] >= 0.99 for v in per.values()), "per_symbol": per}
    print("  P1b done")

    # P4: split-only (price-only) bars for every symbol in the 2016-2026 point-in-time S&P 500 set
    mem = json.load(open(os.path.join(CACHE, "members.json")))
    syms = sorted({s for k, m in mem.items() if k >= "2016-01-01" for s in m["members"]})
    t0 = time.monotonic()
    # end = yesterday: the plan refuses SIP bars from the last 15 minutes, and an end of "today" asks for them (403)
    raw = _bars(hdr, syms, "2010-01-01", (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d"), "split")
    pd.to_pickle(raw, os.path.join(CACHE, "alpaca_split_only.pkl"))
    first = pd.Series({s: f.index.min() for s, f in raw.items()})
    res["P4"] = {"pass": len(raw) >= 0.97 * len(syms), "symbols": len(syms), "with_bars": len(raw),
                 "without_bars": sorted(set(syms) - set(raw))[:60], "earliest_bar": str(first.min().date()),
                 "symbols_starting_after_2016_01": int((first > pd.Timestamp("2016-01-31")).sum()),
                 "seconds": round(time.monotonic() - t0, 1)}
    print("  P4 done")

    # P5b: Alpaca corporate actions (cash dividends) coverage/depth, sampled in yearly chunks
    divs, status = [], []
    for y in range(2010, 2027):
        token = None
        while True:
            p = {"types": "cash_dividend", "start": f"{y}-01-01", "end": f"{y}-12-31", "limit": 1000}
            if token:
                p["page_token"] = token
            r = requests.get("https://data.alpaca.markets/v1/corporate-actions", params=p, headers=hdr, timeout=90)
            if r.status_code != 200:
                status.append((y, r.status_code, r.text[:120]))
                break
            j = r.json()
            for row in (j.get("corporate_actions") or {}).get("cash_dividends", []):
                divs.append((row.get("symbol"), row.get("ex_date"), row.get("rate"), row.get("special")))
            token = j.get("next_page_token")
            time.sleep(0.35)
            if not token:
                break
    cd = pd.DataFrame(divs, columns=["symbol", "ex_date", "rate", "special"])
    cd.to_pickle(os.path.join(CACHE, "alpaca_cash_dividends.pkl"))
    spx = cd[cd.symbol.isin(syms)] if len(cd) else cd
    res["P5b"] = {"errors": status[:5], "rows": len(cd), "rows_sp500_set": len(spx),
                  "earliest_ex_date": None if cd.empty else str(cd.ex_date.min()),
                  "sp500_symbols_with_dividends": int(spx.symbol.nunique()) if len(spx) else 0,
                  "rows_per_year": {} if cd.empty else cd.groupby(cd.ex_date.str[:4]).size().to_dict()}
    print("  P5b done")

    # P6: does the PAPER account show cash dividend (DIV) activities?
    r = requests.get("https://paper-api.alpaca.markets/v2/account/activities/DIV", params={"page_size": 100}, headers=hdr,
                     timeout=60)
    acts = r.json() if r.status_code == 200 else []
    res["P6"] = {"status": r.status_code, "div_activities": len(acts) if isinstance(acts, list) else None,
                 "latest": [{k: a.get(k) for k in ("date", "symbol", "net_amount", "activity_type")} for a in acts[:5]]
                 if isinstance(acts, list) else str(acts)[:150]}
    hdr.clear()
    return res


# ------------------------------------------------------------------------------------------------------------- round2

def p3_fred_api(key: str) -> dict:
    """P3 via the FRED API (the keyless CSV endpoint returned 403 to scripts on 2026-12-18)."""
    res = {}
    for sid in ("CPIAUCSL", "DTB3"):
        try:  # the key travels in the query string: never let an exception message (which quotes the URL) be printed
            r = requests.get("https://api.stlouisfed.org/fred/series/observations",
                             params={"series_id": sid, "observation_start": "1997-01-01", "file_type": "json", "api_key": key},
                             headers=UA, timeout=60)
        except requests.RequestException as e:
            res[sid] = {"status": f"request failed: {type(e).__name__}"}
            continue
        if r.status_code != 200:
            res[sid] = {"status": r.status_code}
            continue
        df = pd.DataFrame(r.json()["observations"])[["date", "value"]]
        df["value"] = pd.to_numeric(df["value"], errors="coerce")
        df.to_pickle(os.path.join(CACHE, f"fred_{sid}.pkl"))
        v = df.dropna()
        gaps = pd.to_datetime(v["date"]).diff().dt.days.max()
        res[sid] = {"status": 200, "first": v["date"].iloc[0], "last": v["date"].iloc[-1], "rows": len(v),
                    "blank_rows": int(df["value"].isna().sum()), "max_gap_days": int(gaps)}
    ok = all(r.get("status") == 200 and r["first"] <= "1997-06-01" for r in res.values()) \
        and res["CPIAUCSL"]["max_gap_days"] <= 31 and res["DTB3"]["max_gap_days"] <= 7
    return {"pass": ok, **res}


def p1b_diagnose(al: dict) -> dict:
    """Where do yfinance and Alpaca adjusted returns disagree? Ex-dividend days (+/-1 session) vs other days, and the
    2016-2025 cumulative total return from each source. Diagnosis only; P1's pass rule is unchanged."""
    import yfinance as yf
    yf_frames = pd.read_pickle(os.path.join(CACHE, "yf_etf_adjusted.pkl"))
    out = {}
    for s in E_D:
        a, y = al.get(s, pd.DataFrame()).get("c"), yf_frames[s]["Close"] if s in yf_frames else None
        if a is None or y is None:
            out[s] = "missing"
            continue
        j = pd.concat([a.pct_change(), y.pct_change()], axis=1, keys=["a", "y"]).loc["2016-01-04":F_END_CHECK].dropna()
        diff = (j["a"] - j["y"]).abs()
        d = yf.Ticker(s).dividends
        exd = set(pd.DatetimeIndex(d.index).tz_localize(None).normalize()) if len(d) else set()
        idx = list(j.index)
        near = {idx[k] for k, t in enumerate(idx) if t in exd for k in (k - 1, k, k + 1) if 0 <= k < len(idx)}
        is_near = j.index.isin(list(near))
        bad = diff > 0.0005
        ca, cy = float((1 + j["a"]).prod() - 1), float((1 + j["y"]).prod() - 1)
        out[s] = {"days": len(j), "mismatch_days": int(bad.sum()), "mismatch_on_exdiv_pm1": int((bad & is_near).sum()),
                  "share_within_excluding_exdiv_pm1": round(float((~bad[~is_near]).mean()), 4),
                  "cum_return_alpaca_pct": round(ca * 100, 2), "cum_return_yf_pct": round(cy * 100, 2),
                  "cum_gap_pct_points": round((ca - cy) * 100, 2),
                  "worst_days": {str(k.date()): round(float(v) * 100, 3) for k, v in diff.nlargest(3).items()}}
    return out


def substitutes_check(al: dict) -> dict:
    import yfinance as yf
    yfd = yf.download(list(SUBSTITUTES.values()), start=F_START, end="2026-01-01", auto_adjust=True, group_by="ticker",
                      progress=False)
    out = {}
    for orig, sub in SUBSTITUTES.items():
        a = al.get(sub, pd.DataFrame()).get("c")
        y = yfd[sub]["Close"].dropna() if sub in yfd.columns.get_level_values(0) else None
        r = {"replaces": orig, "alpaca_first_bar": None if a is None else str(a.index.min().date()),
             "yf_first_bar": None if y is None or y.empty else str(y.index.min().date())}
        if a is not None and y is not None and not y.empty:
            j = pd.concat([a.pct_change(), y.pct_change()], axis=1, keys=["a", "y"]).loc["2016-01-04":F_END_CHECK].dropna()
            r["share_within_0.05pct_vs_yf"] = round(float(((j["a"] - j["y"]).abs() <= 0.0005).mean()), 4)
            first = a.index.min()
            r["enters_universe_after_260_sessions"] = str(a.index[min(259, len(a) - 1)].date()) if first > pd.Timestamp(F_START) \
                else "before 2016-01-04"
        o = al.get(orig, pd.DataFrame()).get("c")
        if a is not None and o is not None:
            j = pd.concat([a.pct_change(), o.pct_change()], axis=1).dropna()
            r["daily_return_correlation_with_original"] = round(float(j.corr().iloc[0, 1]), 4)
        out[sub] = r
    return out


def run_round2() -> dict:
    from azure.identity import AzureCliCredential
    from azure.keyvault.secrets import SecretClient
    kv = SecretClient(vault_url=VAULT, credential=AzureCliCredential())
    res = {"P3": p3_fred_api(kv.get_secret("FredApiKey").value)}
    print(f"  P3: pass={res['P3']['pass']}")
    hdr = _alpaca_headers()
    al = _bars(hdr, sorted(set(E_D) | set(SUBSTITUTES.values())), F_START, F_END_CHECK, "all")
    hdr.clear()
    pd.to_pickle(al, os.path.join(CACHE, "alpaca_etf_adjusted.pkl"))
    res["P1b_diagnosis"] = p1b_diagnose(al)
    print("  P1b diagnosis done")
    res["substitutes"] = substitutes_check(al)
    res["P7"] = p7_separation()
    return res


# ------------------------------------------------------------------------------------------------------------- sec

def run_sec() -> dict:
    ua = (os.environ.get("SEC_USER_AGENT") or "").strip()
    if "@" not in ua:
        raise SystemExit("Set SEC_USER_AGENT to '<name> <contact email>' (SEC requires it).")
    mem = json.load(open(os.path.join(CACHE, "members.json")))
    syms = sorted({s for k, m in mem.items() if k >= "2016-01-01" for s in m["members"]})
    sess = requests.Session()
    sess.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
    # Symbol -> CIK from every 6th monthly snapshot revision (covers names that later left the index), then SEC's current list
    cik: dict[str, str] = {}
    months = sorted(k for k in mem if k >= "2016-01-01")
    for month in months[::6] + [months[-1]]:
        p = _wiki_get({"action": "parse", "oldid": mem[month]["revid"], "prop": "text", "format": "json", "formatversion": 2})
        for t in pd.read_html(io.StringIO(p["parse"]["text"])):
            col = next((c for c in t.columns if "cik" in str(c).lower()), None)
            if col is not None and len(t) >= 480:
                for s, c in zip(t.iloc[:, 0], t[col]):
                    if pd.notna(c):
                        cik.setdefault(_norm(s), f"{int(c):010d}")
                break
    tick = sess.get("https://www.sec.gov/files/company_tickers.json", timeout=60).json()
    for r in tick.values():
        cik.setdefault(_norm(r["ticker"]), f"{int(r['cik_str']):010d}")
    eps, missing, nodata = {}, [], []
    for i, s in enumerate(syms):
        c = cik.get(s)
        if not c:
            missing.append(s)
            continue
        r = sess.get(f"https://data.sec.gov/api/xbrl/companyconcept/CIK{c}/us-gaap/EarningsPerShareDiluted.json", timeout=60)
        time.sleep(0.15)
        if r.status_code != 200:
            nodata.append(s)
            continue
        rows = [u for u in r.json().get("units", {}).get("USD/shares", []) if u.get("form") in ("10-K", "10-Q")]
        eps[s] = pd.DataFrame(rows)[["start", "end", "val", "form", "filed"]] if rows else pd.DataFrame()
        if i % 100 == 99:
            print(f"  SEC EPS {i + 1}/{len(syms)}")
    pd.to_pickle(eps, os.path.join(CACHE, "sec_eps_diluted.pkl"))
    deep = [s for s, d in eps.items() if len(d) and d["end"].min() <= "2012-12-31"]
    return {"symbols": len(syms), "with_eps": len(eps), "no_cik_in_current_sec_list": len(missing),
            "no_cik_list": missing[:60], "no_eps_concept": len(nodata), "eps_history_back_to_2012": len(deep)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["keyless", "alpaca", "round2", "p5a", "sec"])
    a = ap.parse_args()
    os.makedirs(CACHE, exist_ok=True)
    if a.what == "keyless":
        res = {}
        for name, fn in (("P3", p3_fred), ("P7", p7_separation), ("P1a", p1a_yfinance), ("P2", p2_wikipedia),
                         ("P5a", p5a_yf_dividends)):
            print(f"{name} ...")
            try:
                res[name] = fn()
            except Exception as e:  # noqa: BLE001
                res[name] = {"pass": False, "error": f"{type(e).__name__}: {e}"[:300]}
            print(f"{name}: {json.dumps(res[name], default=str)[:600]}")
    elif a.what == "alpaca":
        res = run_alpaca()
    elif a.what == "round2":
        res = run_round2()
    elif a.what == "p5a":
        res = {"P5a": p5a_yf_dividends()}
    else:
        res = run_sec()
    print(json.dumps(res, indent=1, default=str)[:6000])
    print("Report:", _save(f"checks-{a.what}", res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
