# Flex Sleeve v2: Earnings Drift (A) + Trend Pullback (B), design and pre-registration draft

**Status: DRAFT, not locked.** Written 2026-12-17. Nothing here is built, backtested or deployed. The numbers in §4–§6 are
*starting values for the backtest*, not results. This file becomes a locked pre-registration (ORB Phase 2 style: "nothing below may
change after the first real run") only after Jorge signs off §10 (open decisions), at which point its first commit SHA is recorded in
every backtest run header.

**Replaces:** the Flex catalyst engine (`docs/specs/Flex_Catalyst_Engine_v1.0.md`). The ORB Phase 0 retirement
(`docs/runbooks/ORB_Phase0_Flex_Shutdown.md`) is **called off** for the sleeve slot, not for the old engine: the catalyst engine stays
tripped (`flex-ledger/kill-switch.json`, `manual_retirement_orb`) and is never re-enabled. v2 is a new engine with its own ledger,
kill switch and client-id prefixes.

---

## 1. Why the v1 catalyst engine is not being revived

| v1 property | Evidence | Consequence for v2 |
|---|---|---|
| LLM-nominated news catalysts, entered one session after the collector saw them | `src/flex/config.py` conviction-path note: the lag "consumes essentially the whole holding period" (FOLLOWUPS #107) | Price rules select; the LLM only **vetoes** (§5.4) |
| +2.0% / −1.5% bracket, 2-day time stop | Inside normal 2-day noise for liquid names | Exits are signal-based (bounce, trend, drift), stops are disaster-only |
| 15-min ticks on the free IEX feed | Too slow and thin for a news edge | Both strategies are **daily-bar**, decided after the settled close, executed in the near-close window (the C5 pattern) |
| ~11 trades in ~3 months at a 25% sleeve | Kill switch needs ≥ 20 graded trades; hit rate 0.20 on 5 graded (portal, 2026-12-17) | Smaller sleeve, higher trade count, evidence in ~2 months (§7) |
| Overrides of the deterministic reference lose | Learning Loop override record: re-risk win rate 0.37 (n=646) vs de-risk 0.49 (n=374), FOLLOWUPS AMD-2026-11-27-2 | LLM is a filter, never an originator |

## 2. Sleeve structure

| Item | Value | Note |
|---|---|---|
| Sleeve capital | **10% of account equity**, split A 5% / B 5% | Down from v1's 25% hard cap (`risk-limits.json` `flex_sleeve_cap_pct` soft 15 / hard 25 stays the outer limit) |
| Account | The Core paper account (shared with Core) | Same as v1. Separation via `flex/separation.py` `flex_separation_set` extended with v2 holdings, so Core never trades a v2 name and v2 never buys a Core holding |
| Client order ids | `FXA-<yyyymmdd>-<side>-<symbol>` (A), `FXB-…` (B) | New prefixes; never `FLEXC-` / `flex-` / `FLEXD-`, so v1 flat-check attribution stays clean |
| Ledgers | `flexv2-ledger/a.json`, `flexv2-ledger/b.json`, closed trades `flexv2-ledger/closed-trades.json` | New blobs in `stpfautoprod`, RG `rg-portfolio-automation-prod` |
| Cadence | One **decision tick** after the settled close (close + 20 min, `c5.schedule.SETTLE_AFTER_CLOSE`), one **execution tick** in the next session's near-close window (`c5.schedule.in_submit_window`, close −20 to −2 min) | Reuse `c5/schedule.py`; the same "exactly one 15-min tick in the window" property is tested there |
| Orders | Plain market DAY orders, sells first, **buys only after sells fill** | Reuse the C5 fix of 2026-12-16 (`c5/handler.py` `_await_sell_fills`); the 2026-12-01 buying-power rejection must not recur |
| Data | Alpaca daily bars, `feed="sip"`, `adjustment="all"` for signals, `"raw"` for order sizing | Same as C5. **Verified** for SPY/SSO/BIL (production) and the 14 ETFs (§9 V1, 2026-12-17); a 500-symbol batch is not yet timed. Request ≥ 14 calendar months per call: 300 calendar days returned only 209 sessions, barely enough for SMA200 |

## 3. Universe (shared by A and B)

| Set | Members | Refresh |
|---|---|---|
| ETFs | ~~XLF, XLE, XLV, XLP, XLI, XLB, SPY, QQQ~~ are **Core pool members** (blocked by `flex_separation_set`, verified 2026-12-17, §9 V5). Allowed: **XLK, XLY, XLU, XLRE, XLC, IWM**. Replacements for the blocked eight to be chosen (non-pool equivalents, e.g. equal-weight or other-issuer sector funds), each checked against the separation set | Static |
| Stocks | Large caps: S&P 500 members. **Live:** State Street's daily SPY holdings file (free, no key; ticker + sector + weight), with the current Wikipedia list as fallback. **Backtest:** month-end snapshots of the Wikipedia list from its page history (MediaWiki API, `oldid` revisions), which gives point-in-time membership. Sources verified 2026-12-17 (§9 V3) | Live: daily. Backtest: monthly |
| Filters (stocks) | Price ≥ $10; 20-day median dollar volume ≥ $50M; not a Core holding; not held by the other v2 strategy | Daily |

**Survivorship bias:** a backtest on *today's* S&P 500 list overstates results (it omits names that collapsed and left the index).
The backtest uses point-in-time membership from Wikipedia's monthly revision snapshots (§9 V3). Known limits, to be handled in the
build: (1) Wikipedia is volunteer-maintained, not S&P's official record; an occasional wrong date only skews the backtest slightly and
cannot affect live trading, which uses the SPY holdings file. (2) Renamed tickers (e.g. FB → META) need a mapping table so membership
matches Alpaca's bar history. (3) Alpaca serves bars for all 102 names removed 2021–2025, including acquired ones up to their last
trading day (§9 V7, verified 2026-12-17), so removed names stay in the backtest.

---

## 4. Strategy A: Post-earnings drift

**Thesis:** after a genuine earnings surprise that the market *confirms* with a strong, held reaction, large caps tend to keep drifting
in that direction for weeks (post-earnings announcement drift, a long-documented anomaly). Long only.

### 4.1 Timing
Earnings come before the open (BMO) or after the close (AMC). The **event session** is the first regular session that trades on the
news: the same day for BMO, the next day for AMC. We do **not** trade the release moment: the first 30–60 minutes are the most volatile,
pre/after-hours liquidity is thin, and the 15-min tick plus a free feed cannot compete there. Entry is in the event session's
near-close window, after the market has given its verdict.

Data: FMP earnings calendar (already called daily by the collector, `fmp.get_earnings_calendar`) for date, EPS/revenue estimate and
actual. **FMP has no release-time field**, and Finnhub's `hour` (bmo/amc) was blank for 104 of 161 rows (§9 V2, 2026-12-17). So the
engine **does not depend on the release time**: the event session is the first regular session that opens after FMP shows an actual for
the report and has the A2 gap against the prior close. When Finnhub supplies the hour it is shown in the portal and used as a cross-check
(a disagreement is logged and the trade is skipped). Finnhub calendar client method still to be written.

### 4.2 Entry: all four must hold on the event session

| # | Check | Starting rule |
|---|---|---|
| A1 | Surprise | EPS actual > estimate **and** revenue actual > estimate |
| A2 | Market confirms | Gap (open vs prior close) ≥ max(3%, 1.5 × ATR(14)%) **and** event-session return beats SPY's |
| A3 | Gap held | Close > open **and** close in the top third of the session's range (estimated from the bar at the submit tick, confirmed at the settled close) |
| A4 | Participation | Volume ≥ 2 × 20-day average volume |

**"Strong earnings, stock falls" is handled by A2/A3, by design:** the trigger is the *market's reaction*, not the reported numbers.
A beat that sells off (guidance cut, whisper number, "sell the news") fails A2 or A3 and is never traded. The price already contains
the expectation we cannot see.

A5 (LLM veto, §5.4 applies): veto if guidance was lowered, the beat came from one-offs (tax, asset sale, accounting change), or the
release carries a material negative (restatement, investigation, executive departure).

### 4.3 Exits

| Exit | Rule |
|---|---|
| Failure | Close below the event session's low |
| Trail | From session 10 on: close below the 20-day SMA |
| Time | Session 40 |
| Disaster | Resting stop at entry − 2.5 × ATR(14) (§6 L3) |
| News | LLM holding re-check returns veto-level news (§5.4) → exit at the next near-close window |

---

## 5. Strategy B: Trend pullback

**Thesis:** liquid instruments in a long-term uptrend tend to recover short, sharp pullbacks within days. Many small wins; the risk is a
market-wide decline where dips keep dipping (§6). Long only.

### 5.1 Daily scan (every settled close, whole universe)
For each symbol, from ≥ 300 calendar days of adjusted daily bars (≥ 200 sessions; fewer → skipped and logged, never estimated; last bar
not from the last session → skipped and logged):

| Measure | Definition |
|---|---|
| SMA200 | Mean of the last 200 adjusted closes |
| RSI(2) | Wilder RSI over 2 sessions |
| Down streak | Consecutive lower closes, and their total % decline |
| SMA5 | Mean of the last 5 closes (exit reference) |
| Gap | Largest single-session open-vs-prior-close drop inside the streak, in ATR(14) units |

### 5.2 States (persisted per symbol, shown in the portal)
`not_eligible` (close ≤ SMA200) → `watching` (close > SMA200, no dip) → `signal` → `held (day N of 7)` → `exited (reason)`.

### 5.3 Entry rules

| # | Check | Starting rule |
|---|---|---|
| B1 | Uptrend | Close > SMA200 |
| B2 | Dip | RSI(2) < 10 **or** ≥ 3 lower closes totalling ≥ 1.5 × ATR(14)% |
| B3 | Ordinary dip, not an event | No single-session gap down > 2 × ATR(14) inside the streak (a news-sized gap is skipped, not bought) |
| B4 | No earnings inside the hold | Stocks: next earnings date not within the next 7 sessions |
| B5 | LLM veto (stocks only) | §5.4 |
| B6 | Still valid at execution | Next session's near-close: close-so-far still > SMA200 |

**Ranking (open, §10 item 6).** When more candidates pass B1–B6 than L2 allows (≤ 3 new per day), a fixed rule picks which ones are
bought. The 2026-12-17 full scan produced **28 raw signals out of 500** on one broad sell-off day (§9 V1), so this is the normal case on
weak days, not an edge case. The rule must be fixed before the first backtest run and never tuned on its results.

### 5.4 The LLM "why is it dipping?" check (shared with A5 and both holding re-checks)

**One batched call per decision tick**, covering every A/B candidate and every held stock. Cap: 1 call per day, plus at most one
repair retry, so at most 2 calls a day (consistent with Jorge's cost rule of 2026-11: "3 tries if the run failed, not too many").

Inputs per symbol, all from feeds already in use: last 7 days of news (Finnhub `get_company_news`, FMP `get_stock_news`), recent SEC
filings (`fmp.get_sec_filings`, 8-K material events), analyst rating changes (FMP), next earnings date, and, **computed by code, not the
LLM**, the stock's dip vs its sector ETF and vs SPY (market-wide vs company-specific).

Output (strict JSON, validated; citations required):

| Category | Verdict |
|---|---|
| `market_wide` | allow |
| `sector_rotation` | allow |
| `no_material_news` | allow |
| `company_negative` (guidance cut, downgrade, lawsuit, regulatory, fraud, executive exit) | **veto** |
| `unclear` | **veto** |

Rules: the LLM **can only block**; it never adds a candidate or changes a size. Invalid output, timeout or outage → **stocks skip the
day, ETFs proceed** (ETFs have no company news). Every veto is recorded with its cited headlines and **shadow-tracked** (§8.2).

### 5.5 Exits (B)

| Exit | Rule |
|---|---|
| Bounce | Close > SMA5 |
| Time | Session 7 |
| Trend break | Close < SMA200 × 0.97 |
| Disaster | Resting stop at entry − 2.5 × ATR(14) (§6 L3) |
| News | Holding re-check veto (§5.4) |

---

## 6. Downside protection (both strategies)

| Layer | Risk | Starting rule |
|---|---|---|
| L1 Market regime | Buying dips in a falling market | No **new** B entries while SPY close < SPY SMA200 or VIX close > 30. A entries continue (a confirmed beat in a weak market is still information), at half size. Held positions keep normal exits |
| L2 Entry pacing | Filling every slot on day 1 of a crash | ≤ 3 new entries per day per strategy; ≤ 8 open positions per strategy; ≤ 2 per GICS sector |
| L3 Disaster stop | Single-name collapse, overnight gaps | Resting Alpaca stop at entry − 2.5 × ATR(14). Wide on purpose (dip-buying is hurt by tight stops). Client id `FXA-…-stop-…` / `FXB-…-stop-…` so it is attributable (the v1 flat check flags unattributed resting stops) |
| L4 Trend break | A dip that becomes a downtrend | §4.3 / §5.5 |
| L5 Sleeve kill switch | The strategy not working | Per strategy. Fast arm: sleeve drawdown ≥ 8% of that strategy's capital. Slow arm: hit rate < 50% (B) / < 40% (A) after ≥ 30 closed trades. Sticky; **cleared from a portal Pause/Resume control** (owner role + typed confirmation, the EasyGrid Controls pattern), never by a hand-edited blob |
| L6 Sizing | One name dominating | Risk 0.5% of the strategy's capital per trade: shares = floor(0.005 × capital ÷ (2.5 × ATR)), capped at 20% of the strategy's capital per name |

**Known trade-off (L1):** the best rebounds often follow panic, when VIX is high. The backtest reports L1 on and off (§7.3), so the cost
of the protection is a measured number, not an assumption.

---

## 7. Backtest and go/no-go (to be locked)

### 7.1 Data and window
SIP daily bars, `adjustment="all"`. Window **2021-01-04 → 2025-12-31** (includes the 2022 bear market). 2026 is held out and never read
by the go/no-go run. Costs: 2¢/share per side slippage, $0 commission (Alpaca). Fills at the session close (the near-close window is
~15 min before; the difference is a reported sensitivity, §7.3).

The LLM veto **cannot be backtested honestly** (the model has seen the future). The go/no-go is judged **without** it; the veto earns its
place live via shadow tracking (§8.2).

### 7.2 Go/no-go (per strategy, primary variant, mechanical)
GO only if, net of costs: profit factor ≥ 1.3 **and** max drawdown ≤ 15% of strategy capital **and** net P&L > 0 in at least 4 of the
5 calendar years **and** ≥ 100 trades over the window. Anything else is NO-GO for that strategy; A and B are judged independently.

### 7.3 Reported sensitivities (never enter the verdict)
ETFs only / stocks only; L1 off; slippage 0, 1, 5¢; entry at next open instead of near-close; B3 off; B4 off (B); A1 relaxed to EPS only (A).
One change at a time. No parameter sweeps.

### 7.4 Live go-live gate
After a GO: paper-live for **60 sessions or 30 closed trades per strategy, whichever is later**, before any capital or rule change.

---

## 8. AI feedback loop: how the sleeve improves itself

Built **on the existing Learning Loop** (`src/learning/`, monthly reviewer on Foundry `claude-sonnet-4-6`, proposals →
`LearningProposals` → portal Improvement tab → Approve opens a GitHub PR → Jorge merges). No second loop, no second approval path.

### 8.1 What gets recorded (every trade, every veto, every skip)
A **trade journal** row per decision in `flexv2-journal/<yyyymm>.jsonl`:

| Field | Purpose |
|---|---|
| strategy, symbol, decision date, rule values (RSI2, SMA200 gap, gap ATR, A1–A4 values) | What the rules saw |
| LLM category, verdict, cited headlines | What the AI said |
| market regime at entry (SPY vs SMA200, VIX) | Context |
| outcome: exit reason, holding days, return, return vs SPY | What happened |
| **for skips and vetoes:** the hypothetical outcome had the trade been taken | Shadow ledger (§8.2) |

### 8.2 Shadow tracking (the honest test of the AI and every filter)
Every candidate removed by a filter (LLM veto, B3 gap, B4 earnings, L1 regime, L2 pacing) is followed to the exit it *would* have had,
with the same rules. Monthly the reviewer sees, per filter: trades removed, their hypothetical hit rate and P&L vs the trades kept.
A filter whose removed trades **outperform** the kept ones is costing money. That is the one question a backtest cannot answer for the
LLM veto.

### 8.3 What the monthly review may propose
Inputs to the existing reviewer bundle (`learning/bundle.py`), added as a `flexv2` block: journal summary, shadow-ledger table,
kill-switch state, per-rule hit rates, regime breakdown.

| Allowed proposal | Bound |
|---|---|
| Retune a starting value (§4–§6) | Only within a band declared in the locked pre-registration (e.g. RSI2 threshold 5–15, A2 gap 2–5%) |
| Turn a filter on/off | Only with shadow evidence over ≥ 30 affected candidates |
| Change the LLM veto prompt/categories | Class 1 (prompt file), reviewed like today's project-instructions changes |
| Add a new rule or strategy | Class 3 only: a written proposal (`docs/specs/proposals/`), never code |

### 8.4 Guardrails against the loop overfitting
1. **Human approval for every change**, as today (Approve → PR → merge). Nothing auto-applies.
2. **One change per strategy per review cycle**, so an effect can be attributed.
3. **Minimum evidence:** no parameter proposal before 30 closed trades in that strategy; each proposal must carry a `falsifier_check`
   (the existing contract), graded by `learning/grader.py` at its `review_by` date.
4. **A change to a locked rule restarts the go-live clock** (§7.4) for that strategy. The pre-registration is amended by a new file,
   never edited.
5. **Cost:** stays inside the existing monthly budget (1 reviewer call, ≤ 3 per cycle). The daily veto call (§5.4) is the only new
   recurring LLM cost.

---

## 9. Verifications needed before locking (read-only)

| # | What | How | Status |
|---|---|---|---|
| V1 | Alpaca returns ≥ 300 days of SIP daily bars for ~500 symbols in a few paged requests within the tick's time budget | `scripts/probe_flexv2_data.py` (14 ETFs) and a one-off scratch script (503 stocks), 2026-12-17 | **Done.** 14 ETFs: 0.8 s. **503 S&P 500 tickers** from the SPY holdings file: all returned, **11.4 s, 16 HTTP calls** (100 symbols per call, paged), last session 2026-12-17, median 298 sessions for a 430-calendar-day request. 3 recent listings had < 200 sessions (FDXF 140, HONA 130, VYLR 55) and are skipped by the scan. Raw B scan that day, before B3–B6 and L1: 247 not_eligible, 225 watching, **28 signal**; 252 above SMA200 |
| V2 | FMP earnings calendar fields (date, EPS/revenue estimate + actual, **time**), Finnhub `calendar/earnings` `hour` field | `scripts/probe_flexv2_data.py`, 2026-12-17 | **Done, with a finding.** FMP: 475 rows, fields `date, epsActual, epsEstimated, revenueActual, revenueEstimated, symbol, lastUpdated`; **no time field**; 174 rows had an EPS estimate, 112 had both revenue figures. Finnhub: 161 rows, `hour` = bmo 27, amc 30, blank 104. Design changed so timing is inferred (§4.1) |
| V3 | Point-in-time S&P 500 membership available | Probe + one-off scratch checks, 2026-12-17 (reports in `C:\Script-Info\FlexV2-DataChecks\`) | **Done, via free sources.** Paid feeds blocked on current plans: FMP `sp500-constituent` and `historical-sp500-constituent` (402), FMP `etf/holdings` for SPY and IVV (402), Finnhub `index/constituents` and `index/historical-constituents` (403). iShares IVV CSV returns an HTML page to scripts (unusable). **Working:** State Street SPY daily holdings xlsx (503 tickers as of 2026-12-16, with sector and weight); Wikipedia current list (503, with sector and date added); Wikipedia page revisions via the MediaWiki API give the list as of any date (505 at 2020-12-31, 503 at 2023-06-19, 501 at 2025-12-23, 503 at 2026-06-26). The current Wikipedia page no longer carries the changes table; old revisions do (400 changes back to 1976 in the 2026-06 revision) |
| V4 | VIX daily close source (FRED `VIXCLS`, the collector's FredApiKey) | `scripts/probe_flexv2_data.py`, 2026-12-17 | **Done.** Works; latest 23.77 for 2026-12-16 (FRED lags one day, acceptable for an after-close decision) |
| V7 | Alpaca still serves SIP bars for S&P 500 names delisted 2021–2025 (acquired or bankrupt), so the backtest keeps them | Year-end Wikipedia snapshots 2020-12-31 → 2025-12-23 (505, 505, 503, 503, 503, 501 members); every name in an earlier snapshot but not the last; bars 2021-01-01 → 2025-12-31, 2026-12-17 | **Done: full coverage.** 102 removed names, **102 with bars**, 0 without. 49 stop before 2025-12 (acquisitions trade to their last day, e.g. TIF 2021-01-06, XLNX 2022-02-11, TWTR 2022-10-27); 53 still trade (dropped from the index, not delisted). Some "removed" names are **renames** (ANTM → ELV, BLL → BALL, COG → CTRA, WLTW → WTW, HFC → DINO, NLOK → GEN, FBHS → FBIN, VIAC → PARA): Alpaca keeps the old ticker's bars under the old ticker, so the backtest needs an old→new ticker map to join them (§3). Year-end snapshots miss names added and removed within one year; the backtest uses monthly snapshots. Wikipedia's API rate-limits (HTTP 429): fetch with a descriptive User-Agent, ≥ 2 s spacing and Retry-After backoff |
| V5 | Resting v2 stops survive alongside the Core book | Code read, 2026-12-17 | **Done, with two findings.** (1) 8 of the 14 planned ETFs are Core pool members and are blocked (§3). (2) Separation is **one-directional**: `flex_separation_set` stops flex from touching Core names, and Core buys are limited to `CORE_ROSTER` (`shared/trade_validation.py` V1), but Core's executor `_cancel_conflicting_orders` (`executor/handler.py:306`) cancels **every** open order on any symbol it trades, including sells. **Requirement:** v2 holdings must be excluded from the Core book in the collector exactly as v1 flex holdings are, so Core never proposes a sell of a v2 name and never cancels a v2 disaster stop. Test it explicitly in the build |
| V6 | Local `scripts/backtest/` (untracked) can be reused or must be rebuilt | Read, 2026-12-17 | **Done: must be built.** The folder holds only `.price_cache/*.csv` (date + close, 1993 → 2026-10-02, ~40 Core-era symbols) and no code. Close-only data cannot compute ATR, gaps, range position or volume; the backtest needs full OHLCV SIP bars |

Probe notes: `scripts/probe_flexv2_data.py` is read-only, reads keys from `kv-pfauto-prod` with the signed-in az identity and never
prints them; output goes to `C:\Script-Info\FlexV2-DataChecks\`. `AlpacaClient.get_bars` pages at most 20 × 10,000 bars per call, so
the probe batches 100 symbols per call. Market state on the 2026-12-17 run, for context only: SPY 1.98% **below** its SMA200, so the
L1 regime rule would have blocked B and halved A that day; no ETF had a pullback signal.

## 10. Open decisions (Jorge)

1. Sleeve size: 10% total (5% + 5%) as proposed, or other.
2. ~~Stock universe~~ **Decided 2026-12-17:** S&P 500, live list from the State Street SPY holdings file, backtest membership from
   Wikipedia revision snapshots; no FMP upgrade (§3, §9 V3).
3. L1 for A: half size in a weak market (proposed) or no entries.
4. Go/no-go thresholds in §7.2.
5. Whether DayTrade Lab code/settings are removed now (ORB Phase 0 Part B, minus the Flex v1 removal) or left dormant.
6. **B ranking rule** when candidates exceed L2 (§5.3). Options: most oversold first (lowest RSI(2)), strongest trend first (highest
   % above SMA200), or deepest dip in ATR units. Must be fixed before the first backtest run.
7. A ranking rule for the same case: biggest EPS surprise first, or biggest gap in ATR units.

## 11. Portal: Flex tab (rebuilt)

Design rule: every number the engine acts on is visible, with the reason next to it. Jorge should be able to answer "what does it
hold, why, what will it do next, and is it working?" without App Insights. All views read blobs written by the engine (the EasyGrid
pattern: `web/api/easygrid.py` reads, `web/easygrid.js` renders); the only write path is the Controls card.

### 11.1 Status strip (top of the tab, always visible)

| Item | Shows |
|---|---|
| Strategy state ×2 | A / B: `active` · `paused` · `kill switch tripped (reason, since)` |
| Market regime | SPY vs its SMA200 (% gap), VIX close, L1 verdict: "B entries allowed" / "B entries blocked" / "A half size" |
| Sleeve capital | A and B: capital, invested, cash, open positions n / 8 |
| Last decision tick / next execution window | Timestamps, plus what the next window will do ("buy 2, sell 1") |
| Data health | Bars ✓/✗ (symbols missing), earnings feed ✓/✗, VIX ✓/✗, LLM check ✓/✗ (stocks skipped today if ✗) |
| Alerts | Red banner for `ORDER SET INCOMPLETE`, holding/ledger mismatch, kill-switch trip (same lines the email alert fires on) |

### 11.2 Controls card (owner role + typed confirmation, the EasyGrid Controls pattern)
Pause / Resume per strategy; clear a kill-switch trip (shows the trip metrics and requires the typed phrase); every change logged
with who/when/why to `flexv2-state/control-log.jsonl` and listed under the card. No other write exists.

### 11.3 Holdings (both strategies)
Symbol · strategy · type (ETF/stock) · sector · entry date · **day N of max (7 / 40)** · entry price · last close · P&L $ and % ·
disaster stop level · **distance to each exit trigger** (B: SMA5, SMA200 × 0.97; A: event-session low, SMA20 after day 10) ·
last AI re-check (category + date, headline links).

### 11.4 Pullback scanner (B)
One row per universe symbol, filterable by state (`signal`, `held`, `watching`, `not_eligible`, `skipped`):
close · SMA200 · % above/below · RSI(2) · down streak (days, %) · largest gap in ATR · next earnings date · state · **skip reason**
(B3 gap / B4 earnings / L1 regime / L2 pacing / AI veto) · AI category and cited headlines for today's candidates.

### 11.5 Earnings board (A)
- **Upcoming:** universe names reporting in the next 5 sessions, date, BMO/AMC, consensus EPS and revenue.
- **Today's event sessions:** one row per name that reported, with the A1–A4 checklist (each ✓/✗ with its value: surprise %,
  gap %, close position in range, volume ×), AI verdict, and the action ("enter near close" / "skipped: A2 failed").

### 11.6 Orders and executions
Today's and recent orders: client id, side, qty planned vs sent, status, fill price, slippage vs close, and the sell-then-buy outcome
(sell filled in N s / not filled → buy not sent).

### 11.7 Closed trades
Same columns as today's Flex Trades table, plus strategy, exit reason (bounce / time / trend break / failure / trail / disaster stop /
news exit), holding days, return vs SPY over the same days.

### 11.8 Performance and the go-live gate
Per strategy: equity curve vs SPY, closed trades, hit rate, profit factor, average win / average loss, max drawdown; **kill-switch
gauges** (drawdown % of the 8% limit; hit rate vs floor with n / 30); **go-live progress** (sessions n / 60, trades n / 30, §7.4);
backtest expectation vs live, side by side (the pre-registered numbers from §7).

### 11.9 AI panel
- **Veto log:** symbol, date, category, cited headlines (links), what the trade did afterwards (shadow outcome).
- **Shadow ledger (§8.2):** per filter (AI veto, B3, B4, L1, L2): candidates removed, their hypothetical hit rate and P&L vs the kept
  trades, verdict "filter helping / costing / not enough data (n < 30)".
- **Cost:** LLM calls today / this month vs cap.
- **Learning Loop:** open proposals that target Flex v2, with a link to the Improvement tab.

## 12. Build order (after lock)

1. V1–V6 verifications.
2. Backtest (§7), report, go/no-go per strategy.
3. Engine: `src/flexv2/` (scan, states, LLM veto, orders reusing C5 schedule + sell-then-buy), timers, ledgers, separation-set extension.
4. Portal: Flex tab rebuilt per §11 (status strip, controls, holdings, scanner, earnings board, orders, closed trades, performance
   and go-live gate, AI panel).
5. Alerts: extend `infra/modules/alerts.bicep` with `FXA/FXB ORDER SET INCOMPLETE` and kill-switch trips.
6. Learning Loop bundle `flexv2` block (§8.3).
7. Paper-live gate (§7.4).
