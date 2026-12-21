# Income portfolio with a high-water-mark withdrawal rule: test plan and pre-registration draft

**Status: LOCKED 2026-12-20.** Jorge signed off §9 the same day (N = 24 months). The SHA of the commit that changed this line is the lock reference. Draft written 2026-12-20 on branch `docs/income-portfolio-plan`. It becomes LOCKED at the commit that changes
this status line, after Jorge signs off §9 (no new data is needed: the cache of `Income_Portfolio_Preregistration.md` is reused). From
then on nothing above "Post-run clarification, no rule change" may change. The lock SHA is written into every run header.

Scope: research only, hypothetical $500,000. No Azure resource, no order endpoint, nothing in `src/`. Code in `research/income/`;
output to `C:\Script-Info\Income-Portfolio\` (never the repo). Pre-tax.

---

## 0. Why this study exists, and what is already known (read first)

`Income_Portfolio_Preregistration.md` (locked d5fa7bc, result §10, 2026-12-20) was a **NO-GO**. Its main finding: Jorge's withdrawal
rule measured each year's gain from the previous year-end, so the rebound after a loss counted as a gain and was paid out while the
loss stayed. Every portfolio, 60/40 included, ended 19–38% below $500,000 in real terms. Jorge asked (2026-12-20) to keep his rule but
measure gains against a **high-water mark**.

**This is not a fresh test.** The same window (2007-04-02 → 2026-12-18), data and portfolios are reused, and their returns before
withdrawals are **already known**: real CAGR 60/40 5.19%, A 4.01%, B 2.88%, C 3.03% (D 0.45%). The withdrawal rule cannot change those
numbers. What is unknown is only how the new rule changes the capital path and the income. A pass here is descriptive evidence; the
clean test is the paper-live gate (§5.3).

## 1. The withdrawal rule (Jorge's rule, measured against a protected line)

A **protected value P** starts at $500,000 on 2007-04-02. On the last session of each calendar year (and on the window's last session,
part year):

1. π = CPI change since the previous year-end (CPI rule of the earlier plan §1).
2. **P grows by inflation + 1%:** P_new = P_prev × (1 + π + 1% × f), where f = days/365.25 for the first and last part years, else 1.
3. **Withdraw W = max(0, V − P_new)**, where V is the portfolio value that session. Nothing is withdrawn while V ≤ P_new.
4. Cash comes from T-bills first, then pro rata; the version's year-end rebalance follows (as the earlier plan §2.4).

Property, stated now: in a year that starts exactly on the line (V = P), W equals the earlier rule's withdrawal. The rules differ only
after a loss. Then the new rule pays nothing until the portfolio has climbed back above the line, which keeps growing by inflation + 1.

## 2. Portfolios (unchanged from the earlier plan, nothing else)

| Candidate | Definition |
|---|---|
| **60/40** | 60% SPY / 40% AGG, year-end rebalance (earlier plan §4.0); now a candidate, not only a benchmark |
| **A** | Fixed mix (§4.1 of the earlier plan) |
| **B** | Fixed mix with the 10-month trend filter (§4.2) |
| **C** | B plus the 3-sector momentum tilt (§4.3) |

D is not carried over: it failed on its returns before withdrawals (0.45% real), which no withdrawal rule changes.

## 3. Verdicts (proposed; §9 sign-off)

| # | Criterion |
|---|---|
| H1 | Real value after withdrawals at the window end ≥ $500,000 (principal intact) |
| H2 | Real value after withdrawals below $500,000 for no more than **24 consecutive month-ends** (N = 24, chosen by Jorge at sign-off knowing the earlier results; §9 item 2) |
| H3 | Real CAGR before withdrawals ≥ 3.0% (already known: 60/40, A, C pass; B fails; recorded, not re-decided) |

**Selection:** among candidates passing H1–H3, the largest total withdrawals in start-date dollars. If none passes: NO-GO.

Always reported (never decide): withdrawals per year (start-date dollars); the longest run of years with no withdrawal; years until
the first withdrawal after 2008, 2020 and 2022; real value path against P; everything §5.1 of the earlier plan reports.

## 4. Reported variants (one change at a time; never decide, never selected)

- **Income floor from the reserve:** in a year with W = 0, pay 2% of V from the T-bill sleeve (to live on). Later excess first refills
  the reserve to its target weight, then the normal W applies.
- Line growth of inflation + 0% and inflation + 2% instead of + 1%.
- Window from 2016 only.

## 5. Procedure

Run the four candidates once on the cached data. Apply H1–H3, select, report and stop. No tuning after results. Then, for any GO, the
paper-live gate:

### 5.3 Paper-live gate
Twelve months on paper with the selected portfolio and this rule before any real money.

## 8. Known limitations (stated now)
- Same window, data and portfolios as the NO-GO study: returns are known; only the rule is new (§0).
- A high-water mark can mean several years without income after a crash; the floor variant (§4) shows the cost of paying through it.
- Pre-tax; TIP as a fund rather than a ladder; ETF survivorship (as the earlier plan §8).

## 9. Sign-off (given by Jorge 2026-12-20: all four items, N = 24 months)
1. The rule in §1: the line starts at $500,000 and grows by inflation + 1% a year; withdraw only what is above it.
2. **N for H2.** The earlier run showed that every portfolio with stocks stayed below $500,000 well over 6 months after 2008 (even
   with steady withdrawals: B 13 months, C 14). Options: keep 6 (expect every candidate to fail H2), or set 24 or 36 months. This is
   chosen knowing the earlier results, which is disclosed in the run header.
3. Candidates 60/40, A, B, C, and dropping D.
4. Selection by largest real withdrawals among passes.

---

## Post-run clarification, no rule change

Points the locked text left open are listed as `INTERPRETATIONS` in `research/income/hwm.py` (plus those of `backtest.py`) and in every
run header; e.g. the floor variant has no separate refill step because the year-end rebalance restores the reserve weight.

## 10. Result (run 2026-12-20, plan lock 3d6f5d1)

Output `C:\Script-Info\Income-Portfolio\run-hwm-20261220-115126\`. 2007-04-02 → 2026-12-18, $500,000; the line ends at $605,415 in
2007 dollars. Verified independently from the saved values: the line and all 80 withdrawals follow §1 exactly, and the months-below-
start counts match.

| | 60/40 | A fixed | B trend | **C trend + sectors** |
|---|---|---|---|---|
| H1 real value at end ≥ $500k | $603k pass | $605k pass | $592k pass | **$605k pass** |
| H2 longest run below $500k ≤ 24 month-ends | 35 fail | 33 fail | 16 pass | **20 pass** |
| H3 real CAGR before withdrawals ≥ 3.0% (known in advance) | 5.19% pass | 4.01% pass | 2.88% fail | **3.03% pass** |
| Withdrawn, 2007 dollars | $473k | $337k | $220k | **$225k** |
| Years with no withdrawal | 10 of 20 | 9 | 10 | **9** |
| Longest run of years without withdrawal | 4 | 4 | 5 | **3** |
| Max real drawdown | −35.5% | −35.1% | −24.1% | **−21.6%** |

**Verdict: GO for C** (the only candidate passing H1–H3). Multiple testing: four candidates received a verdict. Next: the paper-live
gate (§5.3), twelve months on paper before any real money.

**Read this with the GO (reported, not judged):**
- **C passed by a hair:** H3 by 0.03 points (3.03% vs 3.00%), H2 by 4 months (20 vs 24). In the earlier study's sensitivities, costs
  of 0.15% instead of 0.05% put C at 2.82% real (fails H3); here, starting in 2016 puts C at 28 months below the start (fails H2).
- **The income is lumpy:** 9 of 20 years paid nothing (e.g. 2022–2024 in a row); 2013 and 2020 paid $57k and $53k.
- **Not fresh evidence:** C's returns before withdrawals were known before this plan was written, and N = 24 was chosen after the
  earlier results (§0, §9).
- Reported variants (never decide): C with the 2% income floor pays every year, $254k in total, ends at $558k real and 22 months below
  the start (would pass H1–H3); line + 2% gives $147k withdrawn and $711k at the end; line + 0% gives $304k and exactly $500k.
