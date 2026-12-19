"""Flex v2 strategy B (trend pullback) backtest engine. Offline and pure: it reads only the cache built by data.py.

Implements docs/specs/Flex_Sleeve_v2_Drift_Pullback.md §5 (B1-B4, B6; B5 LLM veto is not backtestable, §7.1), §6 (L1, L2, L3, L4,
L6; L5 kill-switch trips are reported, not enforced, so the whole window is measured) and §7.1 costs.

Timing (§2): signals are decided on the settled close of session t; entries execute at the close of session t+1 (near-close window)
after the B6 re-check; exit conditions are decided on the close of session d and execute at the close of d+1. The disaster stop
rests from the session after entry and fills at min(open, stop) when the session's low reaches it.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

ETF_SECTOR = {"XLK": "Information Technology", "XLY": "Consumer Discretionary", "XLU": "Utilities",
              "XLRE": "Real Estate", "XLC": "Communication Services", "IWM": "Broad market"}


@dataclass(frozen=True)
class Params:
    capital: float = 5000.0          # strategy B capital (assumption: 5% of a ~$100k account, §10 item 1 open)
    rsi_max: float = 10.0            # B2
    streak_min: int = 3              # B2
    streak_atr_mult: float = 1.5     # B2
    use_b3: bool = True
    gap_atr_max: float = 2.0         # B3
    use_b4: bool = True
    earnings_sessions: int = 7       # B4
    use_l1: bool = True
    vix_max: float = 30.0            # L1
    max_new_per_day: int = 3         # L2
    max_open: int = 8                # L2
    max_per_sector: int = 2          # L2
    stop_atr_mult: float = 2.5       # L3
    risk_pct: float = 0.005          # L6
    max_name_pct: float = 0.20       # L6
    time_exit_session: int = 7       # B exit: session 7
    trend_break: float = 0.97        # B exit
    slippage: float = 0.02           # $/share per side (§7.1)
    entry_at_open: bool = False      # §7.3 sensitivity
    min_price: float = 10.0          # §3 stock filter
    min_dollar_vol: float = 50e6     # §3 stock filter
    universe: str = "all"            # all | etfs | stocks (§7.3)


# ----------------------------------------------------------------------------------------------- indicators

def _streaks(c: np.ndarray, gap: np.ndarray):
    """Down streak length, its total % change, and the largest gap-down (ATR units) inside it (window >= 1 session)."""
    n = len(c)
    streak = np.zeros(n, dtype=np.int32)
    drop = np.zeros(n)
    gmax = np.full(n, np.nan)
    run = np.nan
    for i in range(1, n):
        if c[i] < c[i - 1]:
            streak[i] = streak[i - 1] + 1
        g = gap[i]
        if streak[i] >= 2 and not math.isnan(run):
            run = run if (math.isnan(g) or run >= g) else g
        else:
            run = g
        gmax[i] = run
        if streak[i]:
            drop[i] = c[i] / c[i - streak[i]] - 1.0
    return streak, drop, gmax


def build_panels(bars: dict[str, pd.DataFrame], cal: pd.DatetimeIndex) -> dict[str, pd.DataFrame]:
    def wide(col):
        return pd.DataFrame({s: d[col] for s, d in bars.items()}).reindex(cal)

    o, h, lo, c, v = (wide(k) for k in ("o", "h", "l", "c", "v"))
    prev = c.shift(1)
    tr = np.fmax(np.fmax(h - lo, (h - prev).abs()), (lo - prev).abs())
    atr = tr.rolling(14, min_periods=14).mean()
    delta = c.diff()
    au = delta.clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
    ad = (-delta).clip(lower=0).ewm(alpha=0.5, adjust=False).mean()
    rsi = 100 - 100 / (1 + au / ad.replace(0, np.nan))
    rsi = rsi.where(ad != 0, 100.0)
    gap_atr = ((prev - o).clip(lower=0) / atr.shift(1))
    streak, drop, gmax = (pd.DataFrame(index=cal, columns=c.columns, dtype=float) for _ in range(3))
    for s in c.columns:
        st, dr, gm = _streaks(c[s].to_numpy(), gap_atr[s].to_numpy())
        streak[s], drop[s], gmax[s] = st, dr, gm
    nbars = c.notna().cumsum()
    return {"o": o, "h": h, "l": lo, "c": c, "sma200": c.rolling(200, min_periods=200).mean(),
            "sma5": c.rolling(5, min_periods=5).mean(), "atr": atr, "rsi": rsi, "streak": streak, "drop": drop,
            "gmax": gmax, "dv": (c * v).rolling(20, min_periods=20).median(), "nbars": nbars}


# ----------------------------------------------------------------------------------------------- simulation

@dataclass
class Pos:
    sym: str
    sector: str
    is_etf: bool
    entry_i: int
    entry: float
    shares: int
    stop: float
    rsi_at_signal: float
    last_close: float
    pending_exit: str | None = None


@dataclass
class Result:
    trades: list = field(default_factory=list)
    equity: list = field(default_factory=list)
    counts: dict = field(default_factory=dict)


def simulate(P: Params, pan: dict, cal: pd.DatetimeIndex, start: str, end: str, members: list[tuple],
             earnings: dict[str, np.ndarray], vix: pd.Series) -> Result:
    """members: sorted [(month_start Timestamp, {sym: sector})]; earnings: sym -> sorted datetime64 array."""
    cols = {s: k for k, s in enumerate(pan["c"].columns)}
    A = {k: pan[k].to_numpy() for k in ("c", "o", "h", "l", "sma200", "sma5", "atr", "rsi", "streak", "drop", "gmax",
                                        "dv", "nbars")}
    spy = cols["SPY"]
    vixa = vix.reindex(cal).ffill().to_numpy()
    month_keys = [m[0] for m in members]
    idx = np.where((cal >= pd.Timestamp(start)) & (cal <= pd.Timestamp(end)))[0]
    i0, i1 = int(idx[0]), int(idx[-1])
    cnt = {k: 0 for k in ("raw_signals", "l1_blocked_days", "l1_blocked_signals", "filtered_price_liquidity", "b3_skips",
                          "b4_skips", "l2_skips", "b6_skips", "size_or_cash_skips", "entries", "decision_days")}
    res = Result(counts=cnt)
    held: list[Pos] = []
    pending: list[tuple] = []   # (sym, sector, is_etf, signal_i, rsi)
    realized = 0.0
    cash = P.capital
    etfs = [] if P.universe == "stocks" else [s for s in ETF_SECTOR if s in cols]

    def close_pos(p: Pos, i: int, px: float, reason: str):
        nonlocal realized, cash
        proceeds = p.shares * (px - P.slippage)
        cost = p.shares * (p.entry + P.slippage)
        pnl = proceeds - cost
        realized += pnl
        cash += proceeds
        res.trades.append({"symbol": p.sym, "sector": p.sector, "etf": p.is_etf, "entry_date": cal[p.entry_i].date(),
                           "exit_date": cal[i].date(), "entry": round(p.entry, 4), "exit": round(px, 4),
                           "shares": p.shares, "pnl": round(pnl, 2), "ret_pct": round(pnl / cost * 100, 3),
                           "sessions": i - p.entry_i, "reason": reason, "rsi_at_signal": round(p.rsi_at_signal, 2)})

    for i in range(i0, i1 + 1):
        # 1. exits from yesterday's decisions, resting stops, missing data
        for p in list(held):
            k = cols[p.sym]
            c, o, lo = A["c"][i, k], A["o"][i, k], A["l"][i, k]
            if math.isnan(c):
                close_pos(p, i, p.last_close, "data_end")
                held.remove(p)
                continue
            if P.entry_at_open and p.pending_exit:
                close_pos(p, i, o, p.pending_exit)
            elif lo <= p.stop:
                close_pos(p, i, min(o, p.stop), "disaster_stop")
            elif p.pending_exit:
                close_pos(p, i, c, p.pending_exit)
            else:
                continue
            held.remove(p)

        # 2. entries decided yesterday (B6 re-check, L6 sizing, cash)
        for sym, sector, is_etf, si, r in pending:
            k = cols[sym]
            px = A["o"][i, k] if P.entry_at_open else A["c"][i, k]
            if math.isnan(px) or not px > A["sma200"][si, k]:
                cnt["b6_skips"] += 1
                continue
            atr = A["atr"][si, k]
            equity = P.capital + realized
            shares = min(math.floor(P.risk_pct * equity / (P.stop_atr_mult * atr)),
                         math.floor(P.max_name_pct * equity / px))
            cost = shares * (px + P.slippage)
            if shares < 1 or cost > cash:
                cnt["size_or_cash_skips"] += 1
                continue
            cash -= cost
            held.append(Pos(sym, sector, is_etf, i, px, shares, px - P.stop_atr_mult * atr, r, A["c"][i, k]))
            cnt["entries"] += 1
        pending = []

        # 3. mark to market
        mtm = cash
        for p in held:
            c = A["c"][i, cols[p.sym]]
            if not math.isnan(c):
                p.last_close = c
            mtm += p.shares * p.last_close
        res.equity.append((cal[i].date(), mtm, len(held)))

        # 4. exit decisions on this close (executed next session)
        for p in held:
            k = cols[p.sym]
            n = i - p.entry_i
            if n == 0 or p.pending_exit:
                continue
            c = A["c"][i, k]
            if c > A["sma5"][i, k]:
                p.pending_exit = "bounce_sma5"
            elif c < A["sma200"][i, k] * P.trend_break:
                p.pending_exit = "trend_break"
            elif n >= P.time_exit_session - 1:
                p.pending_exit = "time"
        if i == i1:
            break

        # 5. entry decisions on this close
        cnt["decision_days"] += 1
        mi = bisect.bisect_right(month_keys, cal[i]) - 1
        universe = {} if (P.universe == "etfs" or mi < 0) else members[mi][1]
        cands = []
        for sym, sector in list(universe.items()) + [(e, ETF_SECTOR[e]) for e in etfs]:
            k = cols.get(sym)
            if k is None:
                continue
            c, sma, atr, r = A["c"][i, k], A["sma200"][i, k], A["atr"][i, k], A["rsi"][i, k]
            if math.isnan(c) or math.isnan(sma) or math.isnan(atr) or math.isnan(r) or A["nbars"][i, k] < 200:
                continue
            if not c > sma:                                                         # B1
                continue
            st, dr = A["streak"][i, k], A["drop"][i, k]
            if not (r < P.rsi_max or (st >= P.streak_min and -dr >= P.streak_atr_mult * atr / c)):   # B2
                continue
            cnt["raw_signals"] += 1
            is_etf = sym in ETF_SECTOR
            if not is_etf and (c < P.min_price or not A["dv"][i, k] >= P.min_dollar_vol):
                cnt["filtered_price_liquidity"] += 1
                continue
            if P.use_b3 and A["gmax"][i, k] > P.gap_atr_max:                       # B3
                cnt["b3_skips"] += 1
                continue
            if P.use_b4 and not is_etf:                                             # B4
                ed = earnings.get(sym)
                if ed is not None and len(ed):
                    hi = cal[min(i + P.earnings_sessions, len(cal) - 1)]
                    if i + P.earnings_sessions >= len(cal):
                        hi = cal[i] + pd.Timedelta(days=11)
                    j = np.searchsorted(ed, np.datetime64(cal[i]))
                    if j < len(ed) and ed[j] <= np.datetime64(hi):
                        cnt["b4_skips"] += 1
                        continue
            if any(p.sym == sym for p in held):
                continue
            cands.append((r, sym, sector, is_etf))
        if P.use_l1 and (A["c"][i, spy] < A["sma200"][i, spy] or vixa[i] > P.vix_max):   # L1
            cnt["l1_blocked_days"] += 1
            cnt["l1_blocked_signals"] += len(cands)
            continue
        cands.sort()                                       # ranking: most oversold (lowest RSI(2)) first
        open_n = len([p for p in held if not p.pending_exit])
        sectors = {}
        for p in held:
            if not p.pending_exit:
                sectors[p.sector] = sectors.get(p.sector, 0) + 1
        for r, sym, sector, is_etf in cands:
            if len(pending) >= P.max_new_per_day or open_n + len(pending) >= P.max_open \
                    or sectors.get(sector, 0) >= P.max_per_sector:
                cnt["l2_skips"] += 1
                continue
            pending.append((sym, sector, is_etf, i, r))
            sectors[sector] = sectors.get(sector, 0) + 1

    for p in held:
        close_pos(p, i1, p.last_close, "window_end")
    return res


# ----------------------------------------------------------------------------------------------- metrics

def metrics(res: Result, P: Params, spy_close: pd.Series, start: str, end: str) -> dict:
    t = pd.DataFrame(res.trades)
    eq = pd.DataFrame(res.equity, columns=["date", "equity", "positions"]).set_index("date")["equity"]
    dd = (eq / eq.cummax() - 1).min() * 100 if len(eq) else 0.0
    spy = spy_close.loc[pd.Timestamp(start):pd.Timestamp(end)].dropna()
    out = {"window": [start, end], "trades": len(t), "net_pnl": 0.0, "return_pct": 0.0, "max_drawdown_pct": round(dd, 2),
           "spy_return_pct": round((spy.iloc[-1] / spy.iloc[0] - 1) * 100, 2) if len(spy) else None,
           "avg_positions": round(float(pd.DataFrame(res.equity)[2].mean()), 2) if res.equity else 0.0,
           "counts": res.counts}
    if not len(t):
        return out
    wins, losses = t.loc[t.pnl > 0, "pnl"].sum(), -t.loc[t.pnl <= 0, "pnl"].sum()
    t["year"] = pd.to_datetime(t.exit_date).dt.year
    yearly = t.groupby("year").pnl.sum().round(2)
    out.update({
        "net_pnl": round(t.pnl.sum(), 2), "return_pct": round(t.pnl.sum() / P.capital * 100, 2),
        "hit_rate": round((t.pnl > 0).mean(), 3), "profit_factor": round(wins / losses, 3) if losses else None,
        "avg_win": round(t.loc[t.pnl > 0, "pnl"].mean(), 2) if (t.pnl > 0).any() else None,
        "avg_loss": round(t.loc[t.pnl <= 0, "pnl"].mean(), 2) if (t.pnl <= 0).any() else None,
        "avg_ret_pct": round(t.ret_pct.mean(), 3), "median_sessions": float(t.sessions.median()),
        "yearly_pnl": {int(k): float(v) for k, v in yearly.items()},
        "exit_reasons": t.reason.value_counts().to_dict(),
        "etf_trades": int(t.etf.sum()), "stock_trades": int((~t.etf).sum()),
    })
    # L5 kill-switch trips (reported, not enforced)
    peak = eq.cummax()
    fast = eq[(peak - eq) >= 0.08 * P.capital]
    ts = t.sort_values("exit_date").reset_index(drop=True)
    hit_running = (ts.pnl > 0).expanding().mean()
    slow = ts.exit_date[(ts.index >= 29) & (hit_running < 0.50)]
    out["l5_fast_trip"] = str(fast.index[0]) if len(fast) else None
    out["l5_slow_trip"] = str(slow.iloc[0]) if len(slow) else None
    return out


def verdict_2021_2025(m: dict) -> dict:
    years = m.get("yearly_pnl", {})
    checks = {"profit_factor>=1.3": (m.get("profit_factor") or 0) >= 1.3,
              "max_drawdown<=15%": m["max_drawdown_pct"] >= -15.0,
              "positive_years>=4_of_5": sum(1 for y in range(2021, 2026) if years.get(y, 0) > 0) >= 4,
              "trades>=100": m["trades"] >= 100}
    return {"checks": checks, "verdict": "GO" if all(checks.values()) else "NO-GO"}


def verdict_2026(m: dict) -> dict:
    checks = {"profit_factor>=1.3": (m.get("profit_factor") or 0) >= 1.3, "max_drawdown<=15%": m["max_drawdown_pct"] >= -15.0}
    return {"checks": checks, "verdict": "CONFIRMS" if all(checks.values()) else "DOES NOT CONFIRM"}
