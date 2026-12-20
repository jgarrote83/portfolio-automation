# Flex v3: Trend-following with a ratcheting trailing stop, test plan and pre-registration draft

**Status: LOCKED 2026-12-19.** All §7 checks passed (P1b and P3 under the rules recorded there, decided before any strategy return existed) and Jorge signed off §9 on 2026-12-18. The SHA of the commit that changed this line is the lock reference. Draft written 2026-12-18 on branch `docs/flex-sleeve-v2-design`, before any data for this study is fetched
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
| **F (final, run once)** | 2016-01-04 → last settled session before the run; **first possible entry 2017-01-12** (Alpaca history starts 2016-01-04 and the 260-session warm-up is not back-filled from another source; decided 2026-12-19). G1/G2/CPI/SPY are measured from 2017-01-12 | One run of the selected version, and of T2; G1, G2, G4 | E-F ETFs + S&P 500 point-in-time | Alpaca SIP daily bars, `adjustment="all"` (verified 2026-12-17/18) |

Rules for the windows:
- Window F is **never read** until window D's selection is recorded in the run header. The code refuses F dates in D mode (no override).
- Window F was partly seen for a different strategy (Flex v2 B used 2021–2026); it has not been used for trend-following. Disclosed.
- Lookbacks need ≥ 260 prior sessions: data is fetched from 1997-06-01 (D) and 2016-01-04 (F, the start of Alpaca history). An instrument enters the universe only
  once it has 260 sessions of its own history; never back-filled.
- **Spin-off rule for window F stocks ( decided 2026-12-19, before any result):** Alpaca `adjustment="all"` does not adjust
  for spin-offs (XLF on 2016-09-19 shows an 18% one-day "crash"). Before the run, every stock day where Alpaca's daily move exceeds
  10% (either direction) **and** differs from Yahoo's adjusted daily move for the same symbol by more than 5 points is flagged. For
  flagged days Yahoo's adjusted return replaces Alpaca's (the price level is rebuilt from it), and the full list is written to the run
  output. Where Yahoo has no data for the symbol, the day is left as Alpaca shows it and counted as unresolved.
- **The local cache `scripts/backtest/.price_cache/` is NOT used**: checked 2026-12-18, it holds **raw** closes (SPY 2010-01-04 =
  113.33, the unadjusted print), so dividends are missing and splits appear as crashes (QQQ split 2:1 in 2000). Close-only also means no
  true ATR.

## 3. Universes (fixed now)

**E-D, window D (16 ETFs; each joins after its own 260 sessions):** SPY, QQQ, IWM, MDY; XLB, XLE, XLF, XLI, XLK, XLP, XLU, XLV, XLY;
EFA, EWJ; TLT, IEF; GLD. (QQQ, sector SPDRs and MDY have 1999 data; IWM 2000, EFA 2001, TLT/IEF 2002, GLD 2004.) This list mixes
equities, bonds and gold so the method can hold non-equity trends in a weak equity decade.

**Live-tradability caveat:** 12 of the 18 are blocked for flex by `flex_separation_set` (42 symbols, checked 2026-12-18, §7 P7):
SPY, QQQ, XLF, XLE, XLV, XLP, XLI, XLB **and GLD, TLT, IEF, EWJ** (the draft assumed only the first eight). Window D tests the
**method**; it does not claim those exact ETFs are tradable.

**E-F, window F ETFs (10):** IWM, MDY, XLK, XLU, XLY, EFA, plus four same-market substitutes for the blocked non-equity and Japan funds
(approved by Jorge 2026-12-18), none in `flex_separation_set`:

| Blocked | Substitute | Same exposure | Note |
|---|---|---|---|
| GLD | SGOL | Physical gold | Listed 2009 |
| TLT | VGLT | Long-term US Treasuries | Listed 2009 |
| IEF | VGIT | Intermediate US Treasuries | Listed 2009 |
| EWJ | BBJP | Japan equities, unhedged | Listed 2018-06; joins window F only after its own 260 sessions (§2 rule). DXJ was not chosen: it is currency-hedged, a different exposure |

Each substitute's coverage and agreement with its original is recorded in §7 P7. Re-checked against `flex_separation_set` at lock.

**Stocks, window F only:** S&P 500 point-in-time (monthly Wikipedia revision snapshots, method of Flex v2 §9 V3; 2016-01 → 2026-12
cached, §7 P2), price ≥ $10, 20-day median dollar volume ≥ $50M. Stock data before 2016 is not available from
Alpaca, so stocks are judged on window F alone. **Stocks in `flex_separation_set` are excluded** (the same live rule as the ETFs).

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
| P1 | `yfinance` adjusted OHLC for E-D from 1997-06 is complete (no gaps > 3 sessions), and its 2016–2025 daily returns match Alpaca `adjustment="all"` within 0.05% per day on ≥ 99% of days | **P1a PASS** (2026-12-18: all 18 complete, no gaps). **P1b FAIL** (2026-12-18): only 3 of 18 reach ≥ 99% (QQQ, TLT, IEF); range XLF 87.8% → IEF 99.96%; worst single day XLF 18.4%. **Diagnosis** (same day): not dividends (only 0–22 of the mismatch days per ETF are within a session of an ex-date). The mismatches are single-day close prints that differ and reverse the next day, clustered in March 2020 and on quarterly expiry days (e.g. 2016-03-18): Alpaca's SIP daily close is not always the exchange's official closing-auction price that Yahoo uses. Over 2016–2025 the cumulative returns agree within 4 points on 17 of 18 (e.g. SPY 296% vs 300%, IWM 154.7% vs 154.7%). **Exception XLF: 190% vs 248%**. On 2016-09-19 XLF paid out its real-estate holdings as a special distribution when XLRE was split off. Yahoo adjusts for it; Alpaca `adjustment="all"` shows it as an 18% price drop. Implication: Alpaca may also miss spin-offs in stocks (window F). **Rule changed after seeing the data (Jorge, 2026-12-19):** P1b passes when each ETF's 2016–2025 total return agrees within 5 points between sources, known corporate events named. **Result: PASS** (17 of 18 within 4 points; XLF fails only because of the named 2016-09-19 XLRE spin-off). No series mixes sources: window D uses Yahoo only, window F uses Alpaca only, with the stock spin-off rule in §2 |
| P2 | Wikipedia monthly S&P 500 snapshots 2016-01 → 2020-12 fetched (2021-01 → 2026-12 already cached 2026-12-18) | **PASS** (2026-12-18): 132 months, 501–505 members each. Feb–Apr 2019 revisions put the company name first; ticker column now chosen by header |
| P3 | FRED `CPIAUCSL` and `DTB3` cover 1997-06 → today | Keyless CSV refused (403); FRED API 2026-12-18: `DTB3` 1997-01-02 → 2026-12-17, max gap 4 days (PASS). `CPIAUCSL` 1997-01 → 2026-11, but **one month blank (61-day gap; the October 2025 CPI that was never published during the 2025 government shutdown)**, so the literal ≤ 31-day rule fails. **Decided 2026-12-19: that month is filled by linear interpolation** (only the CPI start and end values feed the CPI CAGR). **PASS** with that fill |
| P4 | Alpaca price-only bars (`adjustment="split"`) for the S&P 500 point-in-time set, for D3 | **PASS** (2026-12-18): 755 of 764 symbols; no bars for BHGE, BLL, CBG, FI, JEC, MMC, PKI, UA.C, WLTW (renamed/delisted tickers) |
| P5 | Dividend history ≥ 5 years before 2016 (Alpaca corporate actions or `yfinance` dividends) and TTM diluted EPS (SEC XBRL company facts) for D1–D6; record coverage % | Alpaca corporate actions start **2016-01-04** (no pre-2016 history: 608 S&P symbols with dividends, 20,727 rows), so the 5-year lookbacks need `yfinance` dividends for 2011–2015. `yfinance` re-run 2026-12-18 on the corrected list: 764 symbols, 508 with dividend rows, 256 with none (non-payers and delisted names, which Yahoo drops), 0 failures, **376 with history before 2011-02**. Consequence: a payer missing from Yahoo cannot show the 5-year record that D2/D4 need until Alpaca alone holds 5 years (2021-01). So T2 under-includes delisted payers in 2017–2020, a survivorship tilt that is stated, not fixed. SEC XBRL diluted EPS (run 2026-12-19): 754 of 764 symbols have the concept (no CIK: UA.C; no `EarningsPerShareDiluted`: 9), 667 back to 2012; annual (340–380-day) EPS rows per fiscal year 2016–2025: 606–640 companies. **PASS** |
| P6 | Whether Alpaca **paper** accounts credit cash dividends (affects the paper-live read of T2) | **PASS** (2026-12-18): paper account shows DIV activities (SGOV, TLT, IEF on 2026-11-05) |
| P7 | E-F ETFs re-checked against `flex_separation_set` at lock | **FAIL as drafted** (2026-12-18): GLD, TLT, IEF, EWJ also blocked. Fixed by the §3 substitutes. **Re-check PASS** (2026-12-18, 42-symbol blocked set): none of the 10 E-F ETFs is blocked. Daily-return correlation of each substitute with its original over 2016–2025: SGOL/GLD 0.992, VGLT/TLT 0.993, VGIT/IEF 0.975, BBJP/EWJ 0.995. **Alpaca bars begin 2016-01-04 for every symbol** (a request from 2015-01-01 returns nothing earlier; BBJP from 2018-06-21) |

## 8. Known limitations (stated now, before results)
- Window D universe includes ETFs flex cannot trade live (§3); the method, not the instruments, is tested there.
- ETF list survivorship: E-D is chosen today from funds that still exist; failed funds of 1999–2015 are absent.
- `yfinance` is an unofficial source (the Core studies used it; P1 cross-checks it against Alpaca).
- $5,000 capital means 1–10 share positions; integer rounding and the 2¢/share cost are a larger drag than on a big account.
- Alpaca daily closes are SIP last-trade prints, not always the official closing-auction price (§7 P1): single-day differences of up to ~3% in stress (March 2020) that reverse the next day. Stops are judged on these closes.
- T2 under-includes delisted dividend payers in 2017–2020 (no Yahoo history, §7 P5).
- Window F trades from 2017-01-12 only: about 10 years, one full bear market (2022) and the 2020 crash.
- Taxes are not modelled; a trend strategy realizes short-term gains.
- T2's payout data (D6) comes from XBRL filings and may be incomplete for some issuers; coverage is reported and D6-off is a sensitivity.

## 9. Sign-off (given by Jorge 2026-12-18)
1. Target reading in §1 (annual return ≥ CPI + 5 points, drawdown smaller than SPY, positive real return and beating SPY in 2000–2012).
2. Capital assumption $5,000 (5% sleeve of a ~$100k account).
3. Window D using Core-blocked ETFs to test the method (§3 caveat).
4. The three versions T, T1, T2 as written, and nothing else.

---

## Post-run clarification, no rule change

Points the locked text left open, as implemented in `research/flexv3/backtest.py` (each is also written into every run header):
E2 "top 25%" = rank ≤ ceil(n/4) among symbols eligible that day; E3 ties count as a fresh high; the stop trigger compares close s
with the stop as it stood after session s−1; initial stop/risk use the entry session's ATR, sizing uses equity and ATR at the decision
close; an order cash cannot fully cover is cut to what cash covers; the open-position limit counts held positions not already flagged
to exit plus same-day decisions; no decision on a window's last session (open positions marked to market, not counted as trades); CPI
for a date = last observation whose month ended ≥ 45 days earlier; crisis close-ups for window D are calendar 2000–2002 and 2007–2009.
§3 says "16 ETFs" but lists 18; the 18 listed were used.

## 10. Step 1 result: window D (run 2026-12-19, plan lock e0aa876)

Output `C:\Script-Info\FlexV3-Backtest\run-D-20261219-095953\`. 1999-01-04 → 2015-12-31, $5,000, 18 ETFs, costs 2¢/share/side,
cash at T-bills. Mechanics independently re-checked on all 662 trades (limits, re-entry gap, and every exit one session after the
close that broke the recomputed stop: 0 mismatches).

| | T | T1 | SPY (total return) | C5-like proxy |
|---|---|---|---|---|
| End equity | $6,869 | $7,081 | | |
| Net CAGR | 1.89% | 2.07% | 4.90% | 7.43% |
| CPI CAGR / G1 target | 2.21% / 7.21% | same | | |
| **G1** CAGR ≥ CPI + 5 | **fail** | **fail** | | |
| Max drawdown (**G2**) | −10.9% **pass** | −10.7% **pass** | −55.2% | |
| 2000–2012 CAGR vs CPI 2.50%, SPY 1.60% (**G3**) | 2.26% **fail** | 2.55% **pass** (by 0.05 pts) | | |
| Closed trades (**G4**) | 329 **pass** | 333 **pass** | | |
| Profit factor / hit rate | 1.11 / 41% | 1.16 / 41% | | |
| Avg invested | 27.5% | 27.0% | | |
| Correlation with SPY / C5 proxy | 0.34 / 0.51 | 0.34 / 0.51 | | |

**Verdict: NO-GO for v3 T and T1. Window F is not run for them** (§5 step 1). T2 (dividend stocks, window F only) is unaffected by
this verdict and remains a separate, single run.

What the numbers say (reported, not judged): the stop did its job: drawdowns of −4% in 2000–2002 and −5% in 2007–2009 against SPY's
−48% and −55%. But the strategy sat about 73% in T-bills and earned roughly inflation; real CAGR was −0.3% (T) and −0.1% (T1). No
reported sensitivity comes near the 7.2% target: the best, E3 off, reaches 3.4% (T) and 3.3% (T1). With 0.5% risk per trade and a 3×ATR stop, a position is ~12% of
equity, and the filters rarely let more than two or three qualify at once. By ETF (T): gold +$381, health care +$210, EFA +$198;
IWM −$176, EWJ −$169, QQQ −$143.

## 11. Step 3 result: T2 on window F (run 2026-12-20, plan lock e0aa876)

Output `C:\Script-Info\FlexV3-Backtest\run-T2-20261220-095455\`, code `research/flexv3/t2.py` + `t2_data.py` (interpretations in
the run header). With all filter history from Alpaca only (Jorge, 2026-12-19), D2's 60 month-end TTM yields first exist for
January 2022, so T2 ran **2022-01-03 → 2026-12-18** (about 5 years; the §2 "from 2017-01-12" applied to T/T1, which were not run).
Spin-off rule: 78 days corrected from Yahoo; 2,023 days with a > 10% move had no Yahoo data (mostly delisted names) and were left as
Alpaca shows them. Mechanics re-checked independently on all 267 trades (limits, sector cap, membership, every gap and trail exit
recomputed: 0 mismatches).

| | T2 | SPY (total return) | C5-like proxy |
|---|---|---|---|
| End equity ($5,000 start) | $6,119 | | |
| Net CAGR | 4.16% | 10.33% | 4.53% |
| CPI CAGR / G1 target | 4.10% / 9.10% | | |
| **G1** CAGR ≥ CPI + 5 | **fail** | | |
| Max drawdown (**G2**) | −8.5% **pass** | −24.5% | |
| Closed trades (**G4**) | 267 **pass** | | |
| Profit factor / hit rate | 1.18 / 42% | | |
| Avg invested | 39.7% | | |
| 2022 / 2023 / 2024 / 2025 / 2026 | −4.2% / +6.5% / +14.8% / +2.6% / +1.9% | −18.6% / +26.2% / +24.9% / +17.7% / +7.9% | |

**Verdict: NO-GO for T2.** With T and T1 already NO-GO on window D (§10), **v3 ends with no strategy passing.** Per §5 step 5: report
and stop; no tuning, no new variants.

Reported, not judged: T2 roughly matched inflation (real CAGR +0.1%) with small drawdowns, as T/T1 did. The dividend filters left
70–133 eligible names a month (e.g. 2022-01: 503 members → D1 261 → D2 238 → D3 218 → D4 186 → D5 176 → D6 110). Exits: 152 gap
stops, 113 close-triggered trail stops, 2 delistings. Sensitivities (never decide): the highest is E3 off at 7.5% CAGR, still below the
9.1% target; slippage, trail width, T-bills off and D6 off all stay between 2.2% and 4.6%; month-end entries only 2.4%.
