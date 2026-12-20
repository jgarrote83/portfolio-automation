# Income portfolio: test plan and pre-registration draft

**Status: DRAFT, not locked.** Written 2026-12-20 on branch `docs/income-portfolio-plan`, before any return of any version below has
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

## 4. Versions (fixed now: three versions plus one benchmark, nothing else)

**Sleeves and target weights (used by A, B, C):**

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

### 4.4 Selection
Among A, B and C passing **all of I1–I4**, the one with the **largest total real withdrawals** is selected (the brief's purpose is
income). If none passes: **NO-GO**, and no other mix is tried on this window.

## 5. Procedure and reporting

1. Run the benchmark, A, B and C once. Apply I1–I4. Select per §4.4. Report and stop; no tuning, no new versions after results.
2. Multiple testing: three versions get a verdict; record that beside any GO.

### 5.1 Always reported
Per version: real and nominal CAGR before and after withdrawals; withdrawals by year (start-date dollars) and in total; years with
zero withdrawal; real and nominal max drawdown with dates; longest spells below the start and below the previous real peak; worst
calendar year; average share in T-bills; turnover; correlation with SPY. Crisis close-ups: 2008–2009, 2020, 2022. A forward note
using today's TIPS real yield and T-bill rate in place of history for those two sleeves (labelled, never decides).

### 5.2 Reported sensitivities (one change at a time; never decide, never selected)
Annual instead of monthly trend checks (B, C); costs 0% and 0.15%; no gold (its 5% to TIP); a steady-income withdrawal rule (withdraw
2% of the year's starting real value every year, funded from the reserve); window from 2016 (Alpaca era) only.

### 5.3 Paper-live gate (after any GO)
Twelve months live on paper with the same rules before any real money or rule change.

## 7. Pre-run checks (all must pass before the lock; results recorded here)

| # | Check | Status |
|---|---|---|
| Q1 | `yfinance` adjusted daily closes for TIP, VIG, EFA, VNQ, GLD, SPY, AGG and the 9 sector SPDRs cover 2006-01 → last session without gaps > 3 sessions | Not done |
| Q2 | VIG has ≥ 10 completed month-ends before 2007-04-02 | Not done |
| Q3 | `DTB3` and `CPIAUCSL` cached through the last session (refresh if not; CPI October 2025 interpolated) | Not done |
| Q4 | A spot check of one sleeve's 2016–2025 total return against Alpaca `adjustment="all"` (cached `alpaca_etf_adjusted.pkl` holds EFA, GLD, the sector SPDRs) within 5 points | Not done |

## 8. Known limitations (stated now, before results)
- Pre-tax. In a taxable account, dividends, TIPS inflation adjustments and monthly trend switches (B, C) create yearly tax; an IRA
  avoids this. B and C trade more than A.
- TIP is a fund, not a ladder: its price falls when real yields rise (2022). A ladder held to maturity would not show that loss, so A–C
  are judged slightly harshly on the anchor sleeve.
- ETF survivorship: the instruments are chosen today from funds that still exist.
- One historical path; 2007–2026 is not unseen (§3).
- The brief's rule withdraws nothing in weak years; living costs in those years must come from outside or from the §5.2 steady
  variant, which is reported, not tested.

## 9. Sign-off needed from Jorge (then lock)
1. Targets I1–I4, including the I2 reading: "real value after withdrawals below the starting $500,000 for more than 6 consecutive
   month-ends" (the stricter "below the previous peak" is reported only).
2. The withdrawal rule in §2, including "no withdrawal when the return ≤ inflation + 1%, no catch-up".
3. The sleeves and weights in §4, and the three versions A, B, C plus the 60/40 benchmark, nothing else.
4. Window 2007-04-02 → last session, `yfinance` data, pre-tax, $500,000.
