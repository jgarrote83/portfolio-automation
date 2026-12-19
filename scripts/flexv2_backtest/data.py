"""Flex v2 backtest data cache builder. READ-ONLY against every source (GET requests only).

Usage (from the repo root):
    python scripts/flexv2_backtest/data.py wiki      # keyless: monthly S&P 500 membership + GICS sector from Wikipedia revisions
    python scripts/flexv2_backtest/data.py market    # needs Key Vault Secrets User on kv-pfauto-prod (signed-in az identity):
                                                     # Alpaca SIP daily bars, FRED VIXCLS, FMP earnings calendar history
    python scripts/flexv2_backtest/data.py edgar     # keyless; needs SEC_USER_AGENT="<name> <email>" in the environment:
                                                     # earnings dates from 8-K Item 2.02 filing dates (SEC EDGAR)

Keys are read from kv-pfauto-prod at runtime and never printed or written. Output goes to the cache directory
(default C:\\Script-Info\\FlexV2-Backtest\\cache), never into the repo.
"""
from __future__ import annotations

import argparse
import io
import json
import os
import time
from datetime import date, datetime, timedelta

import pandas as pd
import requests

DEFAULT_CACHE = r"C:\Script-Info\FlexV2-Backtest\cache"
VAULT = "https://kv-pfauto-prod.vault.azure.net/"
WIKI = "https://en.wikipedia.org/w/api.php"
UA = {"User-Agent": "FlexV2Backtest/1.0 (research script; python-requests)"}
ETFS = ["XLK", "XLY", "XLU", "XLRE", "XLC", "IWM"]
BARS_START = "2019-11-01"
FIRST_MONTH, LAST_MONTH = (2021, 1), (2026, 12)


def _months():
    y, m = FIRST_MONTH
    while (y, m) <= LAST_MONTH:
        yield f"{y:04d}-{m:02d}-01"
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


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


def _norm(sym) -> str:
    return str(sym).strip().upper().replace("-", ".")


def fetch_wiki(cache: str) -> None:
    """Membership as of the first day of each month: the last page revision before that instant."""
    path = os.path.join(cache, "members.json")
    out = json.load(open(path)) if os.path.exists(path) else {}
    for month in _months():
        if month in out:
            continue
        q = _wiki_get({"action": "query", "prop": "revisions", "titles": "List of S&P 500 companies", "rvlimit": 1,
                       "rvstart": month + "T00:00:00Z", "rvdir": "older", "rvprop": "ids|timestamp", "format": "json"})
        rev = next(iter(q["query"]["pages"].values()))["revisions"][0]
        revid, skipped = rev["revid"], []
        # A revision can be a broken edit (vandalism, half-saved table) that was later reverted. If the members table is
        # malformed or implausibly small, step back to the parent revision, up to 10 times, and record what was skipped.
        for _ in range(10):
            p = _wiki_get({"action": "parse", "oldid": revid, "prop": "text|revid", "format": "json", "formatversion": 2})
            # Pick the members table by content, not position: from late 2025 a small box precedes it on the page.
            t, sector_col = None, None
            for cand in pd.read_html(io.StringIO(p["parse"]["text"])):
                col = next((c for c in cand.columns if "sector" in str(c).lower() and "sub" not in str(c).lower()), None)
                if col is not None and len(cand) >= 480:
                    t, sector_col = cand, col
                    break
            if t is not None:
                break
            skipped.append(revid)
            q2 = _wiki_get({"action": "query", "prop": "revisions", "revids": revid, "rvprop": "ids", "format": "json"})
            revid = next(iter(q2["query"]["pages"].values()))["revisions"][0]["parentid"]
        else:
            raise RuntimeError(f"{month}: no well-formed revision within 10 steps back")
        members = {_norm(s): str(sec) for s, sec in zip(t.iloc[:, 0], t[sector_col])}
        out[month] = {"revid": revid, "rev_ts": rev["timestamp"], "skipped_broken_revisions": skipped, "members": members}
        print(f"{month}: revision {rev['timestamp'][:10]}, {len(members)} members"
              + (f" (skipped {len(skipped)} broken revision(s))" if skipped else ""))
        json.dump(out, open(path, "w"), indent=1)


def _secrets(*names: str) -> list[str]:
    from azure.identity import AzureCliCredential
    from azure.keyvault.secrets import SecretClient
    kv = SecretClient(vault_url=VAULT, credential=AzureCliCredential())
    return [kv.get_secret(n).value for n in names]


def fetch_market(cache: str) -> None:
    members = json.load(open(os.path.join(cache, "members.json")))
    symbols = sorted({s for m in members.values() for s in m["members"]} | set(ETFS) | {"SPY"})
    key, secret, fmp, fred = _secrets("AlpacaApiKey", "AlpacaApiSecret", "FmpApiKey", "FredApiKey")
    hdr = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    log = {"fetched_at": datetime.now().isoformat(timespec="seconds"), "symbols_requested": len(symbols)}

    # Alpaca SIP daily bars, split/dividend adjusted
    bars: dict[str, list] = {}
    calls, t0 = 0, time.monotonic()
    for i in range(0, len(symbols), 100):
        batch, token = symbols[i:i + 100], None
        while True:
            p = {"symbols": ",".join(batch), "timeframe": "1Day", "start": BARS_START, "limit": 10000,
                 "adjustment": "all", "feed": "sip"}
            if token:
                p["page_token"] = token
            r = requests.get("https://data.alpaca.markets/v2/stocks/bars", params=p, headers=hdr, timeout=90)
            calls += 1
            if r.status_code == 429:
                time.sleep(10)
                continue
            if r.status_code != 200:
                raise RuntimeError(f"Alpaca bars HTTP {r.status_code}: {r.text[:150]}")
            j = r.json()
            for s, b in (j.get("bars") or {}).items():
                bars.setdefault(s, []).extend(b)
            token = j.get("next_page_token")
            time.sleep(0.35)
            if not token:
                break
    frames = {}
    for s, b in bars.items():
        df = pd.DataFrame(b)
        df["date"] = pd.to_datetime(df["t"].str[:10])
        frames[s] = df.set_index("date")[["o", "h", "l", "c", "v"]].astype(float).sort_index()
    pd.to_pickle(frames, os.path.join(cache, "bars.pkl"))
    log["alpaca"] = {"calls": calls, "seconds": round(time.monotonic() - t0, 1), "symbols_with_bars": len(frames),
                     "symbols_without_bars": sorted(set(symbols) - set(frames)),
                     "last_session": max(f.index.max() for f in frames.values()).strftime("%Y-%m-%d")}

    # FRED VIX close
    r = requests.get("https://api.stlouisfed.org/fred/series/observations",
                     params={"series_id": "VIXCLS", "api_key": fred, "file_type": "json", "observation_start": BARS_START},
                     timeout=60)
    log["fred_status"] = r.status_code
    obs = [(o["date"], float(o["value"])) for o in r.json().get("observations", []) if o["value"] not in (".", "")]
    pd.Series({pd.Timestamp(d): v for d, v in obs}, name="vix").to_pickle(os.path.join(cache, "vix.pkl"))
    log["vix_rows"] = len(obs)

    # FMP earnings calendar history, 30-day chunks
    rows, chunks = [], []
    d = date(2020, 12, 1)
    while d <= date(2027, 1, 31):
        e = d + timedelta(days=29)
        r = requests.get("https://financialmodelingprep.com/stable/earnings-calendar",
                         params={"from": d.isoformat(), "to": e.isoformat(), "apikey": fmp}, timeout=60)
        n = 0
        if r.status_code == 200 and isinstance(r.json(), list):
            got = [(_norm(x["symbol"]), x["date"]) for x in r.json() if x.get("symbol") and x.get("date")]
            rows += got
            n = len(got)
        chunks.append({"from": d.isoformat(), "status": r.status_code, "rows": n})
        d = e + timedelta(days=1)
        time.sleep(0.3)
    pd.DataFrame(rows, columns=["symbol", "date"]).drop_duplicates().to_pickle(os.path.join(cache, "earnings.pkl"))
    log["fmp_earnings_chunks"] = chunks
    log["fmp_earnings_rows"] = len(rows)
    key = secret = fmp = fred = None  # noqa: F841  drop references
    hdr.clear()
    json.dump(log, open(os.path.join(cache, "fetch_log.json"), "w"), indent=1)
    print(json.dumps({k: v for k, v in log.items() if k != "fmp_earnings_chunks"}, indent=1))
    bad = [c for c in chunks if c["status"] != 200 or c["rows"] < 50]
    print(f"FMP earnings chunks: {len(chunks)}, thin or failed: {len(bad)} {bad[:6]}")


def _sec_get(session: requests.Session, url: str):
    for attempt in range(5):
        r = session.get(url, timeout=60)
        time.sleep(0.15)                      # SEC fair-access limit is 10 requests/second
        if r.status_code in (429, 503):
            time.sleep(5 * (attempt + 1))
            continue
        return r
    return r


def fetch_edgar(cache: str) -> None:
    """Earnings dates = filing dates of 8-K filings carrying Item 2.02 (Results of Operations and Financial Condition).

    Needs SEC_USER_AGENT="<name> <contact email>" in the environment (SEC fair-access policy). It is sent only as the
    User-Agent header to sec.gov and never written to disk or the repo.
    """
    ua = (os.environ.get("SEC_USER_AGENT") or "").strip()
    if "@" not in ua:
        raise SystemExit("Set SEC_USER_AGENT to '<name> <contact email>' (SEC requires it).")
    members = json.load(open(os.path.join(cache, "members.json")))
    symbols = sorted({s for m in members.values() for s in m["members"]})

    # Symbol -> CIK from every 6th monthly Wikipedia revision (CIK is stable across ticker renames)
    cik: dict[str, str] = {}
    for month in list(members)[::6] + [list(members)[-1]]:
        p = _wiki_get({"action": "parse", "oldid": members[month]["revid"], "prop": "text", "format": "json",
                       "formatversion": 2})
        for t in pd.read_html(io.StringIO(p["parse"]["text"])):
            col = next((c for c in t.columns if "cik" in str(c).lower()), None)
            if col is not None and len(t) >= 480:
                for s, c in zip(t.iloc[:, 0], t[col]):
                    if pd.notna(c):
                        cik.setdefault(_norm(s), f"{int(c):010d}")
                break
    sess = requests.Session()
    sess.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
    r = _sec_get(sess, "https://www.sec.gov/files/company_tickers.json")
    if r.status_code == 200:
        for row in r.json().values():
            cik.setdefault(_norm(row["ticker"]), f"{int(row['cik_str']):010d}")
    missing_cik = [s for s in symbols if s not in cik]

    rows, stats, calls = [], {}, 0
    for c in sorted({cik[s] for s in symbols if s in cik}):
        r = _sec_get(sess, f"https://data.sec.gov/submissions/CIK{c}.json")
        calls += 1
        if r.status_code != 200:
            stats[c] = f"HTTP {r.status_code}"
            continue
        j = r.json()
        blocks = [j["filings"]["recent"]]
        for f in j["filings"].get("files", []):
            if f.get("filingTo", "9999") >= "2020-11-01":
                rr = _sec_get(sess, f"https://data.sec.gov/submissions/{f['name']}")
                calls += 1
                if rr.status_code == 200:
                    blocks.append(rr.json())
        n = 0
        for b in blocks:
            for form, items, fdate in zip(b.get("form", []), b.get("items", []), b.get("filingDate", [])):
                if form == "8-K" and "2.02" in str(items) and fdate >= "2020-11-01":
                    rows.append((c, fdate))
                    n += 1
        stats[c] = n
    by_cik = pd.DataFrame(rows, columns=["cik", "date"]).drop_duplicates()
    sym_rows = [(s, d) for s in symbols if s in cik for d in by_cik.loc[by_cik.cik == cik[s], "date"]]
    pd.DataFrame(sym_rows, columns=["symbol", "date"]).drop_duplicates().to_pickle(os.path.join(cache, "earnings_edgar.pkl"))
    counts = pd.Series({k: v for k, v in stats.items() if isinstance(v, int)})
    log = {"fetched_at": datetime.now().isoformat(timespec="seconds"), "symbols": len(symbols),
           "symbols_without_cik": missing_cik, "ciks": len(stats), "sec_calls": calls,
           "cik_errors": {k: v for k, v in stats.items() if not isinstance(v, int)},
           "item_2_02_filings": int(counts.sum()), "per_cik_median": float(counts.median()),
           "ciks_with_fewer_than_12": int((counts < 12).sum()), "symbol_date_rows": len(sym_rows)}
    json.dump(log, open(os.path.join(cache, "edgar_log.json"), "w"), indent=1)
    print(json.dumps(log, indent=1))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["wiki", "market", "edgar"])
    ap.add_argument("--cache", default=DEFAULT_CACHE)
    a = ap.parse_args()
    os.makedirs(a.cache, exist_ok=True)
    {"wiki": fetch_wiki, "market": fetch_market, "edgar": fetch_edgar}[a.what](a.cache)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
