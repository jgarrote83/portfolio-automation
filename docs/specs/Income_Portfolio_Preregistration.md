# Income portfolio: test plan and pre-registration draft

**Status: LOCKED 2026-12-20.** Checks Q1–Q5 passed (§7) and Jorge signed off §9. The SHA of the commit that changed this line is the lock reference. Draft written 2026-12-20 on branch `docs/income-portfolio-plan`, before any return of any version below has
been computed. It becomes LOCKED at the commit that changes this status line, which happens only after (1) the pre-run checks in §7
pass and (2) Jorge signs off §9. From then on nothing above the heading "Post-run clarification, no rule change" may change. The lock
commit SHA is written into every run header.

Scope: research only, a **hypothetical $500,000 account**. No Azure resource, no Alpaca order endpoint, nothing in `src/`; Core and
Flex are untouched. Code goes in `research/income/`; output to `C:\Script-Info\Income-Portfolio\` (never the repo). Pre-tax.

---

## 0. Why this study exists

Jorge's brief (2026-12-20): an income portfolio that **beats inflation + 3%**, with **no long-term NAV erosion** (a dip is acceptable
for up to **6 months**), where each year the portfolio keeps **inflation + 1%** and the rest is withdrawn as living income. Example
given: inflation 2%, return 6% → reinvest 3%, withdraw 3%.

Lessons carried in from earlier work, stated before any result:
- Flex v2 and v3 (`docs/specs/Flex_v3_Trend_Trailing_Stop_Preregistration.md` on branch `docs/flex-sleeve-v2-design`): trend rules cut
  drawdowns sharply but earned about inflation; momentum ranking across sector ETFs added nothing there.
- Core candidates: dual momentum US ↔ international (C3) lost to SPY over 2005–2025.
- High-yield and covered-call funds usually pay part of the distribution out of capital (price erosion), which breaks the brief, so
  this study uses a **total-return** design: hold assets that grow at least with inflation, withdraw from the total.

## 1. Targets and mechanical verdicts (proposed; §9 sign-off)

All values are **real** (deflated by CPI) unless stated. Returns are net of fund expenses (inside adjusted prices) and trading costs.

| # | Criterion | Reading |
|---|---|---|
| I1 | Real CAGR **before withdrawals** ≥ 3.0% over the window | The "inflation + 3" target |
| I2 | **No capital erosion beyond 6 months:** the real portfolio value **after withdrawals** is never below the starting $500,000 (in start-date dollars) for more than **6 consecutive month-ends** | Jorge's 6-month tolerance |
| I3 | **No long-term erosion:** real value after withdrawals at the window end ≥ $500,000 | Principal intact in real terms |
| I4 | Real CAGR before withdrawals ≥ the 60/40 benchmark's (§4.0) | It must beat the simple alternative |

Always reported, never decide: the stricter reading of I2 (months below the previous **real peak**), max drawdown nominal and real,
the longest spell below the start and below the previous peak, withdrawals per year in dollars of the start date, total withdrawn,
years with zero withdrawal, worst year, correlation with SPY.

CPI = FRED `CPIAUCSL`; the value for a date is the last observation whose month ended ≥ 45 days earlier (as Flex v3). The one
unpublished month (October 2025) is filled by linear interpolation. T-bills = FRED `DTB3` per `Core_Candidates_Preregistration.md`
§2 item 5.

## 2. Withdrawal rule (Jorge's, made exact)

On the **last session of each calendar year** (and at the window end for a part year, pro rata):
1. R = the portfolio's nominal return over the year **before** this year's withdrawal (from the previous year-end value after its
   withdrawal; the first year from the start).
2. π = CPI change over the same dates (§1 CPI rule).
3. **Withdraw W = max(0, R − (π + 1%)) × the starting value of that year.** Nothing is withdrawn when R ≤ π + 1%; there is no
   catch-up in later years.
4. Cash for W is taken from the T-bill sleeve first, then pro rata from the others; the year-end rebalance (§4) follows.

Consequence stated now: at exactly inflation + 3 the withdrawal is about 2% a year (about $10,000 on $500,000, in today's dollars),
and it is $0 in any year the portfolio returns less than inflation + 1. A steadier-income variant is reported in §5.2, never decides.

## 3. Window and data

| Item | Choice |
|---|---|
| Window | **2007-04-02 → last settled session before the run** (about 19.7 years; includes 2008, 2020, 2022) |
| Why that start | VIG (dividend growers) lists 2006-04; the 10-month trend test needs 10 completed month-ends of its own |
| Prices | `yfinance` daily adjusted closes (dividends and splits folded in), keyless. Flex v3 §7 P1 found Yahoo and Alpaca 2016–2025 total returns within 4 points on 17 of 18 ETFs |
| Rates | FRED `DTB3`, `CPIAUCSL` (cache already holds both) |
| Capital | $500,000 |
| Costs | 0.05% of each traded dollar (ETF spread estimate), no commission |

**Contamination disclosure:** 2007–2026 has been seen many times (Core candidates, Flex v3 window F, Core C1's 10-month trend rule on
SPY). This study is a different construction (multi-asset income), but a pass here is weaker evidence than a pass on fresh data; the
paper-live gate (§5.3) is the only clean test. TIPS real yields were low or negative in 2012–2021 and are near 2% today, so history
understates the TIPS sleeve's forward return; reported in §5.1, not corrected.

## 4. Versions (fixed now: four versions plus one benchmark, nothing else)

**Sleeves and target weights (used by A, B, C; D uses its own universe, §4.4):**

| Sleeve | Weight | Instrument | Role |
|---|---|---|---|
| Inflation anchor | 25% | TIP (iShares TIPS) | Inflation-linked Treasuries |
| Income reserve | 10% | T-bills (`DTB3` accrual) | Funds withdrawals; never sold in a crash |
| US dividend growth | 40% | VIG | Companies that grow dividends |
| International | 15% | EFA | Less reliance on the US |
| Real estate | 5% | VNQ | Real asset with income |
| Gold | 5% | GLD | Inflation and crisis hedge |

### 4.0 Benchmark (reported, and the I4 comparison)
60% SPY / 40% AGG, rebalanced on the last session of each year, same withdrawal rule and costs.

### 4.1 Version A: fixed mix
Target weights; rebalanced to them on the last session of each year after the withdrawal.

### 4.2 Version B: fixed mix with a trend filter
At each month-end close, each **risky sleeve** (VIG, EFA, VNQ, GLD) is held at its target weight only if its adjusted close is above
the mean of its last 10 month-end adjusted closes (including this one); otherwise that weight moves to T-bills. TIP and the reserve are
always held. All weights are reset to the resulting targets at the **next session's close**. The year-end withdrawal and rebalance of
§2 apply as in A.

### 4.3 Version C: trend filter plus sector tilt
As B, except the 40% US sleeve is split:
- 20% VIG with B's trend filter;
- 20% in the **3 sector ETFs** (XLB, XLE, XLF, XLI, XLK, XLP, XLU, XLV, XLY; 6.67% each) with the highest 12-1 momentum
  (close 21 sessions ago ÷ close 252 sessions ago − 1) among those passing the same 10-month trend test, chosen at each month-end. If
  fewer than 3 pass, the unfilled share goes to T-bills.

### 4.4 Version D: income-ETF rotation (Flex v3 T2 filters + T's trend, applied monthly to income ETFs)
Added 2026-12-20 at Jorge's request ("apply T2 to high-income ETFs and choose them by market signals and trends"), before any
result of any version exists. It carries over T2's yield test (D1) and no-price-erosion test (D3), and T's trend and momentum
ranking. T's daily ratcheting stop is **not** carried over: in Flex v3 it whipsawed and kept 60–75% in cash, so D decides monthly.

**Universe: rule-based, rebuilt every month (replaces a hand-picked list; Jorge, 2026-12-20).** A named list is a choice made with
hindsight (funds named because they did well) and misses funds launched later; the rule below finds them only if they qualified at
the time.

1. **Source list:** Nasdaq Trader's public symbol directory `nasdaqtraded.txt`, downloaded once at run time (snapshot date in the run
   header): rows with `ETF = Y` and `Test Issue = N`. A check on 2026-12-20 found 5,883 US-listed ETFs.
2. **Income name rule** (case-insensitive, on `Security Name`): include if it matches
   `dividend|income|yield|premium|covered call|buywrite|buy-write|option|preferred|reit|real estate|utilit|infrastructure|mlp|midstream|pipeline|high yield|bank loan|senior loan|treasury|tips|inflation`;
   exclude if it matches `\b(2x|3x|ultra|ultrashort|inverse|bear|leveraged)\b|daily|single stock|yieldmax|bitcoin|ether|crypto`.
   (The 2026-12-20 check, before the Treasury/TIPS words were added, kept 982 ETFs, including DIVO, IDVO, DVYA and 21 Asia or
   emerging-market dividend funds.)
3. **Group** (first match wins, in this order; used for the 2-per-group cap):

   | # | Group | Name words |
   |---|---|---|
   | 1 | Covered call / option income | covered call, buywrite, buy-write, premium, option, enhanced |
   | 2 | Treasuries and TIPS | treasury, tips, inflation, government |
   | 3 | Real estate | reit, real estate, mortgage |
   | 4 | Preferreds | preferred |
   | 5 | Credit | high yield, bank loan, senior loan, corporate, bond, credit, fixed income |
   | 6 | Infrastructure, MLP, utilities | infrastructure, mlp, midstream, pipeline, utilit, energy |
   | 7 | Asia and emerging-market equity income | asia, pacific, japan, china, india, emerging, korea, taiwan, hong kong |
   | 8 | International equity income | international, global, world, developed, ex-us, ex us, foreign, europe, eafe |
   | 9 | US equity income | everything else |

4. **Point-in-time eligibility at each month-end:** at least 756 sessions (3 years) of its own price history; at least 12 months
   since its first distribution; median of the last 20 sessions' price-only close × volume ≥ **$5 million** (an 18% position is about
   $90,000).

**Reported comparison (never decides):** the same rules on a fixed 24-ETF list (VYM, DVY, SDY, SCHD, HDV, SPYD, IDV, VYMI, VNQ, IYR,
XLU, PFF, HYG, JNK, LQD, EMB, BKLN, TIP, IEF, TLT, QYLD, XYLD, JEPI, AMLP), to show whether the wider universe helps.

**At each month-end close**, an ETF qualifies when all hold:
1. **Yield:** trailing-12-month distributions ÷ price > SPY's trailing-12-month dividend yield (same measure).
2. **No price erosion:** price-only close (split-adjusted, not distribution-adjusted) ≥ its value 3 years earlier.
3. **Trend:** adjusted close > the mean of its last 10 month-end adjusted closes (including this one).

Qualifiers are ranked by **12-1 momentum** on the adjusted close (close 21 sessions ago ÷ close 252 sessions ago − 1; ties by
symbol). The top 5 are held at **18% each**, with **at most 2 per group**; the reserve is a fixed **10% in T-bills**. Any of the 5
slots left unfilled goes to T-bills. Weights are set at the **next session's close** and drift until the next month-end. The §2
withdrawal is taken at year end from T-bills first; D has no separate year-end rebalance (the month-end reset covers it).

### 4.5 Selection
Among A, B, C and D passing **all of I1–I4**, the one with the **largest total real withdrawals** is selected (the brief's purpose is
income). If none passes: **NO-GO**, and no other mix is tried on this window.

## 5. Procedure and reporting

1. Run the benchmark, A, B, C and D once. Apply I1–I4. Select per §4.5. Report and stop; no tuning, no new versions after results.
2. Multiple testing: four versions get a verdict; record that beside any GO.

### 5.1 Always reported
Per version: real and nominal CAGR before and after withdrawals; withdrawals by year (start-date dollars) and in total; years with
zero withdrawal; real and nominal max drawdown with dates; longest spells below the start and below the previous real peak; worst
calendar year; average share in T-bills; turnover; correlation with SPY. Crisis close-ups: 2008–2009, 2020, 2022. A forward note
using today's TIPS real yield and T-bill rate in place of history for those two sleeves (labelled, never decides).

### 5.2 Reported sensitivities (one change at a time; never decide, never selected)
Annual instead of monthly trend checks (B, C); costs 0% and 0.15%; no gold (its 5% to TIP); a steady-income withdrawal rule (withdraw
2% of the year's starting real value every year, funded from the reserve); window from 2016 (Alpaca era) only. For D only: the fixed 24-ETF list (§4.4); top 3 and top 7 instead of 5; yield test off; no-price-erosion test off (shows what the erosion filter costs or saves); covered-call group removed.

### 5.3 Paper-live gate (after any GO)
Twelve months live on paper with the same rules before any real money or rule change.

## 7. Pre-run checks (all must pass before the lock; results recorded here)

| # | Check | Status |
|---|---|---|
| Q1 | `yfinance` adjusted daily closes for TIP, VIG, EFA, VNQ, GLD, SPY, AGG and the 9 sector SPDRs cover 2006-01 → last session without gaps > 3 sessions | **PASS** (2026-12-20, `yfinance` 1.7.0): all 16 run to 2026-12-18 with no missing session. VIG starts 2006-05-02, which §3 already states; the check's literal "2006-01" was a drafting slip and VIG was checked against 2006-05 |
| Q2 | VIG has ≥ 10 completed month-ends before 2007-04-02 | **PASS**: 11 |
| Q3 | `DTB3` and `CPIAUCSL` cached through the last session (refresh if not; CPI October 2025 interpolated) | **PASS**: `DTB3` to 2026-12-17 (rates for a day use the previous day's row), `CPIAUCSL` to 2026-11; October 2025 CPI blank, interpolated in the run |
| Q4 | A spot check of one sleeve's 2016–2025 total return against Alpaca `adjustment="all"` within 5 points | **PASS**: EFA 124.03% vs 124.01%, GLD equal, XLU −2.1, XLK −3.8, SPY −3.8 points |
| Q5 | D universe: directory, name rule, groups, `yfinance` data, eligibility by year | **PASS** (snapshot created 2026-12-18 18:03): 5,883 US-listed ETFs; 1,127 match the rule (US income 414, credit 163, Treasuries/TIPS 163, covered call 161, infrastructure/MLP/utilities 66, real estate 57, international 56, preferreds 29, Asia/EM 18); all 1,127 have Yahoo data; 282 are ever eligible. Eligible per year: 13 (2007), 14, 16, 26, 35, 37, 44, 53, 71, 80, 79, 104, 101, 130, 123, 153, 138, 140, 182, 239 (2026). 2007: DVY, ICF, IDGT, IDU, IEF, IYR, LQD, RWR, SHY, TIP, TLT, VNQ, XLU. A first run downloaded from 2006 only, which hid older funds' history; the universe is now fetched from 2000 |

## 8. Known limitations (stated now, before results)
- Pre-tax. In a taxable account, dividends, TIPS inflation adjustments and monthly trend switches (B, C) create yearly tax; an IRA
  avoids this. B and C trade more than A.
- TIP is a fund, not a ladder: its price falls when real yields rise (2022). A ladder held to maturity would not show that loss, so A–C
  are judged slightly harshly on the anchor sleeve.
- ETF survivorship: the instruments are chosen today from funds that still exist. D's universe especially: the directory lists only funds alive today, so income ETFs that closed or collapsed before the run are absent, which flatters D; groups come from fund names, which can mislead (the yield and price-erosion filters catch most misfits).
- D's early years have a small universe: only ETFs listed before about 2004 qualify in 2007 (3 years of history needed), so D's choices widen mainly after 2010.
- One historical path; 2007–2026 is not unseen (§3).
- The brief's rule withdraws nothing in weak years; living costs in those years must come from outside or from the §5.2 steady
  variant, which is reported, not tested.

## 9. Sign-off (given by Jorge 2026-12-20, all four items)
1. Targets I1–I4, including the I2 reading: "real value after withdrawals below the starting $500,000 for more than 6 consecutive
   month-ends" (the stricter "below the previous peak" is reported only).
2. The withdrawal rule in §2, including "no withdrawal when the return ≤ inflation + 1%, no catch-up".
3. The sleeves and weights in §4, and the four versions A, B, C, D (D's universe and rules in §4.4) plus the 60/40 benchmark, nothing else.
4. Window 2007-04-02 → last session, `yfinance` data, pre-tax, $500,000.

---

## Post-run clarification, no rule change

Points the locked text left open are listed as `INTERPRETATIONS` in `research/income/backtest.py` and in every run header (e.g. the
first and last years are part years, so their "+1%" is scaled by days/365.25; returns before withdrawals are time-weighted). The
locked name rule admits some single-stock option-income ETFs (e.g. AAPY, AAIB) whose names lack the excluded words; D never held one.

## 10. Result (run 2026-12-20, plan lock d5fa7bc)

Output `C:\Script-Info\Income-Portfolio\run-20261220-110438\`. 2007-04-02 → 2026-12-18, $500,000, CPI CAGR 2.60%. Verified
independently: every withdrawal (100 rows) matches §2 within rounding; Version A rebuilt from raw prices gives the same 6.72% nominal
CAGR; every 6th D decision (40) re-derived from raw data picks the same ETFs.

| | 60/40 | A fixed | B trend | C trend + sectors | D income-ETF rotation |
|---|---|---|---|---|---|
| Real CAGR before withdrawals (I1 ≥ 3.0%) | 5.19% | **4.01% pass** | 2.88% fail | **3.03% pass** | 0.45% fail |
| Longest run below start, month-ends (I2 ≤ 6) | 228 | 228 fail | 109 fail | 157 fail | 235 fail |
| Real value at end (I3 ≥ $500k) | $337k | $353k fail | $390k fail | $404k fail | $311k fail |
| Beats 60/40 (I4) | — | fail | fail | fail | fail |
| Withdrawn, start-date dollars | $581k | $469k | $380k | $373k | $221k |
| Years with no withdrawal | 6 of 20 | 4 | 6 | 7 | 10 |
| Max drawdown, time-weighted | −33.7% | −32.9% | −11.6% | −11.1% | −19.9% |
| 2008–2009 / 2022 (time-weighted) | −5.2% / −16.1% | −4.5% / −10.3% | +11.6% / −11.2% | +8.7% / −6.1% | −12.5% / −5.2% |

**Verdict: NO-GO.** No version passes I1–I4. Multiple testing: four versions received a verdict. Per §5 step 1: report and stop.

What the numbers say (reported, not judged):
- **The withdrawal rule is what erodes the capital.** Every portfolio, the 60/40 included, earned more than inflation + 1 before
  withdrawals, yet ended 19–38% below $500,000 in real terms. The rule takes all of a good year's gain above inflation + 1 but never
  takes back a bad year's loss, so each rebound after a loss is paid out (60/40: $0 in 2008, then $64,000 in 2009), and the losses
  stay in the portfolio for good. The §5.2 steady-income variant (2% of each year's starting value) shows the difference: A ends at
  $746k real, B at $600k and C at $617k (I3 would pass for all three), paying less in total ($208k–$222k) but in every year.
- **I2 (no more than 6 months below the start) is very hard with any stock exposure:** even B and C with the steady rule spent
  13–14 months below $500,000 after 2008.
- **The trend filter (B, C) did its job in crashes** (positive 2008–2009, drawdowns of about −11%) but cost about 1 point a year of
  return against A.
- **D (income-ETF rotation) did worst:** about 8× turnover a year, fewer than 5 qualifiers in 61 of 237 months, and −12.5% in
  2008–2009. Its sensitivities (never decide): without the price-erosion test 1.82%, on the fixed 24-ETF list 1.70%, top 3 0.16%,
  top 7 0.59%, without covered-call funds 0.09%.
- Sensitivities otherwise (never decide): costs 0%–0.15% and no gold move A–C by less than 0.4 points; from 2016 only, A reaches
  4.97% and 60/40 5.96%.
