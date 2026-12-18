# Flex v3: Trend-following with a ratcheting trailing stop, test plan and pre-registration draft

**Status: DRAFT, not locked.** Written 2026-12-18 on branch `docs/flex-sleeve-v2-design`, before any data for this study is fetched
and before any return of any strategy below exists. It becomes LOCKED at the commit that changes this status line, which happens only
after (1) the pre-run checks in §7 pass and (2) Jorge signs off §9. From that commit on, nothing above the heading "Post-run
clarification, no rule change" may change; a change means a new pre-registration file, and every window this one read is then no longer
an unseen test of the changed rule. The lock commit SHA is recorded in every run header.

Scope: research only. No Azure resource, no Alpaca order endpoint, nothing in `src/`. Code is never deployed. Outputs go to
`C:\Script-Info\FlexV3-Backtest\` (never the repo).

---

## 0. Why this study exists

Flex v2 strategy B (trend pullback, `docs/specs/Flex_Sleeve_v2_Drift_Pullback.md` §5) was backtested on 2026-12-18 with its rules fixed
before the run: **NO-GO**. 2021–2025: 1,742 trades, profit factor 1.05, +7.8% total over five years on $5,000 vs SPY +98%; 2026 hold-out:
profit factor 1.02. Diagnosis: it capped every winner at the first bounce (close > SMA5) and let losers run to a 2.5 × ATR stop, so many
small wins were erased by fewer large losses. Its best reported variant (ETFs only) reached profit factor 1.23.

This study tests the opposite payoff shape: **no profit target, a stop that only moves up**, so losses are cut early and winners run.
Jorge's framing (2026-12-18): the 2010–2025 S&P 500 run was unusual (tech-led) and may not repeat; a strategy must earn its keep in a weak
or flat decade, not only in a boom; high-dividend stocks are welcome **if there is no NAV erosion**.

## 1. Target (Jorge's, 2026-12-18) and the mechanical verdicts

"Profit factor = inflation + 5%" is read as an **annual return** target (profit factor is a win/loss ratio, not a rate). Confirmed
reading, to be signed off in §9:

| # | Criterion (net of costs; cash earns T-bills) | Applies to |
|---|---|---|
| G1 | Net CAGR ≥ CPI CAGR + 5.0 percentage points over the window | Every judged window |
| G2 | Maximum drawdown **smaller** (less negative) than SPY total return's maximum drawdown over the same window | Every judged window |
| G3 | Weak-decade test: over **2000-01-03 → 2012-12-31**, net CAGR > CPI CAGR (a positive *real* return) **and** > SPY total-return CAGR | Window D only |
| G4 | ≥ 100 closed trades in the window | Every judged window |

CPI = FRED `CPIAUCSL` (monthly, seasonally adjusted); window CPI CAGR from the last value published before the window's first and last
day. T-bills = FRED `DTB3`, accrued daily on uninvested cash exactly as `docs/specs/Core_Candidates_Preregistration.md` §2 item 5.

**Contamination disclosure (read before trusting any pass).** Market-level trend timing on the S&P 500 (10-month SMA, credit filter,
dual momentum) was already tested over 1989–2025 by `Core_Candidates_Preregistration.md` and `Core_Candidates_OOS_Preregistration.md`.
This study is a different family (multi-asset, per-position entries, per-position ratcheting stops), but **the 1999–2015 window is not
unseen for "trend works" in general**. A pass here is weaker evidence than a pass on truly fresh data, and the paper-live gate (§5.3) is
the only fully clean test.

## 2. Windows and data

| Window | Dates | Role | Universe | Data |
|---|---|---|---|---|
| **D (development/selection)** | 1999-01-04 → 2015-12-31 | Choose between T and T1 (§4); G1–G4 | ETF list E-D (§3) | `yfinance` daily adjusted OHLC (dividends and splits folded in) |
| **F (final, run once)** | 2016-01-04 → last settled session before the run | One run of the selected version, and of T2; G1, G2, G4 | E-F ETFs + S&P 500 point-in-time | Alpaca SIP daily bars, `adjustment="all"` (verified 2026-12-17/18) |

Rules for the windows:
- Window F is **never read** until window D's selection is recorded in the run header. The code refuses F dates in D mode (no override).
- Window F was partly seen for a different strategy (Flex v2 B used 2021–2026); it has not been used for trend-following. Disclosed.
- Lookbacks need ≥ 260 prior sessions: data is fetched from 1997-06-01 (D) and 2015-01-01 (F). An instrument enters the universe only
  once it has 260 sessions of its own history; never back-filled.
- **The local cache `scripts/backtest/.price_cache/` is NOT used**: checked 2026-12-18, it holds **raw** closes (SPY 2010-01-04 =
  113.33, the unadjusted print), so dividends are missing and splits appear as crashes (QQQ split 2:1 in 2000). Close-only also means no
  true ATR.

## 3. Universes (fixed now)

**E-D, window D (16 ETFs; each joins after its own 260 sessions):** SPY, QQQ, IWM, MDY; XLB, XLE, XLF, XLI, XLK, XLP, XLU, XLV, XLY;
EFA, EWJ; TLT, IEF; GLD. (QQQ, sector SPDRs and MDY have 1999 data; IWM 2000, EFA 2001, TLT/IEF 2002, GLD 2004.) This list mixes
equities, bonds and gold so the method can hold non-equity trends in a weak equity decade.

**Live-tradability caveat:** SPY, QQQ, XLF, XLE, XLV, XLP, XLI, XLB are **Core pool members** and blocked for flex
(`flex_separation_set`, verified 2026-12-17). Window D tests the **method**; it does not claim those exact ETFs are tradable.

**E-F, window F ETFs:** E-D minus the eight Core-blocked symbols = IWM, MDY, XLK, XLU, XLY, EFA, EWJ, TLT, IEF, GLD (re-checked against
`flex_separation_set` at lock, §7 P7).

**Stocks, window F only:** S&P 500 point-in-time (monthly Wikipedia revision snapshots, method of Flex v2 §9 V3; 2016-01 → 2020-12
snapshots still to be fetched, §7 P2), price ≥ $10, 20-day median dollar volume ≥ $50M. Stock data before 2016 is not available from
Alpaca, so stocks are judged on window F alone.

## 4. Strategies

All three share §4.1–§4.3; they differ only where stated. Decisions use the settled close of session t; orders execute at the close of
session t+1 (the near-close window, `c5.schedule`). Long only.

### 4.1 Shared measures
- ATR(14): mean true range of the last 14 sessions (high/low/prior close), adjusted series.
- SMA200: mean of the last 200 adjusted closes.
- MOM: 12-1 momentum = close(t−21) ÷ close(t−252) − 1 (skips the last month, the documented short-term reversal).

### 4.2 Entry (T, main version)
| # | Rule |
|---|---|
| E1 | Close > SMA200 |
| E2 | MOM ranks in the top 25% of the eligible universe that day (ETFs ranked among ETFs; stocks among stocks) |
| E3 | Close = highest close of the last 50 sessions (a fresh high, so a fading leader is not bought) |
| Rank | When candidates exceed free slots: highest MOM first, ties by symbol |
| Limits | ≤ 2 new entries per day; ≤ 8 open positions; ≤ 2 per GICS sector (stocks), ETFs each count as their own sector; no re-entry into a symbol within 10 sessions of its exit |

### 4.3 Exit: the ratcheting trailing stop (the only exit)
| Piece | Rule |
|---|---|
| Initial stop | entry price − 3.0 × ATR(14) at entry |
| Ratchet | each session: stop = max(previous stop, highest close since entry − 3.0 × ATR(14) of that session). **Never moves down** |
| Trigger | settled close < stop → exit at the next session's close |
| Gap protection (window F only, where intraday lows exist) | resting broker stop at (current stop − 1.0 × ATR); if a session's low reaches it, fill at min(open, that level) |
| No other exit | no profit target, no time limit, no trend-break exit |

**Sizing:** risk 0.5% of current strategy equity per entry: shares = floor(0.005 × equity ÷ (3.0 × ATR)), capped at 20% of equity per
name, and only if cash covers it (no margin). Uninvested cash earns `DTB3`. Capital assumption: **$5,000** (§9).
**Costs:** 2¢/share per side (as Flex v2 §7.1), $0 commission.

### 4.4 Variant T1: profit lock
Identical to T, except: once the highest close since entry ≥ entry + 3 × (initial risk per share), the ratchet multiple tightens from
3.0 to **2.0** × ATR for the rest of the trade.

### 4.5 Variant T2: dividend quality without NAV erosion (window F only, stocks only)
Identical entry/exit/sizing to T, but the stock universe is restricted each month to names that pass **all** of:

| # | Check | Rule |
|---|---|---|
| D1 | Yield | Trailing-12-month cash dividends ÷ price > SPY's trailing-12-month yield |
| D2 | Not a price-collapse yield | Yield ≤ 2 × the stock's own 5-year average yield |
| D3 | **No NAV (price) erosion** | **Price-only** return over the last 3 years ≥ 0 (split-adjusted, dividend-unadjusted series) |
| D4 | No cut | No reduction in the regular dividend per share in the last 5 years |
| D5 | Growing | Trailing-12-month dividend per share > its value 3 years earlier |
| D6 | Covered | Payout ratio (TTM dividends ÷ TTM diluted EPS) between 0 and 0.75 |

Returns include dividends (adjusted series). T2 ignores ETFs (fund NAV erosion is out of scope for v3).

## 5. Procedure and verdicts

1. **Window D** runs T and T1 (ETFs). Each gets G1–G4. **Selection:** among those passing all four, the higher net CAGR is selected. If
   neither passes: **NO-GO for v3 T/T1; window F is not run for them.**
2. **Window F** runs the selected version once (ETFs + stocks). Verdict: **GO** only if G1, G2 and G4 hold. Otherwise NO-GO.
3. **T2** runs once on window F, independently of steps 1–2 (it cannot be developed on window D: no point-in-time stock and dividend data
   there). Verdict: GO only if G1, G2 and G4 hold.
4. **Multiple testing:** up to three versions get a verdict. Record that beside any GO.
5. Report and stop. No tuning, no new variants after any result.

### 5.1 Always reported (never decide)
Per window and version: CAGR, CPI CAGR, real CAGR, max drawdown and its dates, worst calendar year, hit rate, profit factor, average
win/loss in R, median hold, exposure (average % invested), turnover, annual returns vs SPY and vs CPI + 5. Crisis close-ups: 2000–2002,
2007–2009, 2020, 2022.

**Overlap with what already runs:** correlation of daily returns with SPY, and with a C5-like proxy (SPY when above its 10-month SMA,
otherwise T-bills), per window. A flex sleeve that is just another copy of C5's exposure adds little; this is reported, not judged.

### 5.2 Reported sensitivities (one change at a time, never decide, never selected)
Slippage 0¢ and 5¢; trail multiple 2.5 and 3.5; E3 off; entries only on month-end decision days; T-bill interest on cash off; window F
ETFs-only and stocks-only; for T2, D6 off (payout data is the weakest input).

### 5.3 Paper-live gate (after any GO)
Paper-live for 60 sessions or 30 closed trades, whichever is later, before any capital or rule change (as Flex v2 §7.4). Note §7 P6:
paper dividends.

## 7. Pre-run checks (all must pass before the lock; results recorded here)

| # | Check | Status |
|---|---|---|
| P1 | `yfinance` adjusted OHLC for E-D from 1997-06 is complete (no gaps > 3 sessions), and its 2016–2025 daily returns match Alpaca `adjustment="all"` within 0.05% per day on ≥ 99% of days | Not done |
| P2 | Wikipedia monthly S&P 500 snapshots 2016-01 → 2020-12 fetched (2021-01 → 2026-12 already cached 2026-12-18) | Not done |
| P3 | FRED `CPIAUCSL` and `DTB3` cover 1997-06 → today | Not done |
| P4 | Alpaca price-only bars (`adjustment="split"`) for the S&P 500 point-in-time set, for D3 | Not done |
| P5 | Dividend history ≥ 5 years before 2016 (Alpaca corporate actions or `yfinance` dividends) and TTM diluted EPS (SEC XBRL company facts) for D1–D6; record coverage % | Not done |
| P6 | Whether Alpaca **paper** accounts credit cash dividends (affects the paper-live read of T2) | Not done |
| P7 | E-F ETFs re-checked against `flex_separation_set` at lock | Not done |

## 8. Known limitations (stated now, before results)
- Window D universe includes ETFs flex cannot trade live (§3); the method, not the instruments, is tested there.
- ETF list survivorship: E-D is chosen today from funds that still exist; failed funds of 1999–2015 are absent.
- `yfinance` is an unofficial source (the Core studies used it; P1 cross-checks it against Alpaca).
- $5,000 capital means 1–10 share positions; integer rounding and the 2¢/share cost are a larger drag than on a big account.
- Taxes are not modelled; a trend strategy realizes short-term gains.
- T2's payout data (D6) comes from XBRL filings and may be incomplete for some issuers; coverage is reported and D6-off is a sensitivity.

## 9. Sign-off needed from Jorge (then lock)
1. Target reading in §1 (annual return ≥ CPI + 5 points, drawdown smaller than SPY, positive real return and beating SPY in 2000–2012).
2. Capital assumption $5,000 (5% sleeve of a ~$100k account).
3. Window D using Core-blocked ETFs to test the method (§3 caveat).
4. The three versions T, T1, T2 as written, and nothing else.
