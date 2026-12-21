# Income Sleeve — design (replaces the Flex sleeve in the Core paper account)

Status: **DRAFT for approval, 2026-12-20.** Nothing in `src/`, `infra/` or Azure changes until Jorge approves this document.
Strategy source: `docs/specs/Income_Portfolio_Preregistration.md` version C, judged under the high-water-mark rule in
`docs/specs/Income_HWM_Preregistration.md` (locked 3d6f5d1; C was the only candidate to pass H1–H3).

## 1. Decisions taken (Jorge, 2026-12-20)

| Question | Decision |
|---|---|
| Account | Inside the **Core** Alpaca paper account, in the slot the Flex sleeve occupies today (not a separate account like C5) |
| Size | Flex's hard cap: **25% of account equity**, measured once at go-live; the sleeve then floats with its own P&L |
| Cash fund | **BIL** for the study's T-bills (BIL earned 1.42%/yr vs 1.53% for 3-month T-bills, 2007–2026) |
| Year-end payout | **Record only**: the high-water-mark payout is computed and logged, nothing is sold or moved (see §6) |

## 2. Strategy (C, unchanged except fund names)

Base weights: inflation 25%, cash 10%, US dividend growers 20%, international 15%, real estate 5%, gold 5%, sector slots 20%.

- **Trend filter**, each month-end: the dividend-growers, international, real-estate and gold funds are held only while their
  total-return price is above its 10-month average; otherwise that weight goes to the cash fund. Inflation and cash are always held.
- **Sector rotation**, each month-end: of the 9 sector funds, those above their 10-month average are ranked by 12-1 month return;
  the top 3 get 6.67% each; empty slots go to the cash fund.
- **Decide** after the settled close of the last session of the month; **trade** in the next session's near-close window
  (C5's `schedule.in_submit_window`), sells first, buys only after every sell has filled.
- **High-water mark**, last session of each year: line P starts at the go-live sleeve value and grows by (1 + CPI change + 1%);
  payout W = max(0, V − P). CPI rule as in the study (last month ended ≥ 45 days earlier).

### 2.1 Fund substitutions (forced by Core's account)

Core already governs GLD and six sector funds, and TIP is a Core **legacy exit** (never re-entered; Core sells it on sight). One
account merges positions by symbol, so the sleeve must hold symbols Core never uses:

| Study | Live | Why |
|---|---|---|
| TIP | **SCHP** | TIP is in `LEGACY_EXITS` |
| T-bills | **BIL** | decision above |
| GLD | **SGOL** | GLD, IAU, GLDM are all Core pool members |
| XLB XLE XLF XLI XLK XLP XLU XLV XLY | **VAW FENY VFH VIS VGT VDC VPU VHT VCR** | XLB/XLE/XLF/XLI/XLP/XLV are Core pool members (and VDE); one family kept for consistency |
| VIG, EFA, VNQ | unchanged | not used by Core |

Re-run of C with the live funds (each substitute from its own first day, the original before it), HWM rule, 2007-04 → 2026-12:
real return 3.07% (study 3.03%), withdrawn $231k (study $225k), 20 months below start (study 20), worst real drawdown −22.3%
(study −21.6%). Exploratory check, not a new verdict.

**Collision guard (runtime):** before every decision the engine checks its whole fund list against the Core separation set
(`flex.separation.flex_separation_set` — every role pool member plus legacy exits). Any overlap → no trade, ERROR log, portal alert.
A future change to `sleeve-roles.json` that adds one of these funds to a Core pool therefore stops the sleeve instead of mixing books.

## 3. Engine: `src/income/` (modelled on C5)

C5 already solves monthly decisions, near-close submission, sell-then-buy, idempotent client ids, reconcile, kill switch,
equity series and portal pages. The Income engine copies its structure; it does **not** import `c5` (C5 is account-independent
by test, and stays so).

| Module | Role |
|---|---|
| `income/config.py` | funds, weights, lookbacks, line growth, sleeve size; `spec_version` |
| `income/signals.py` (pure) | 10-month trend, 12-1 momentum, target weights from month-end closes |
| `income/hwm.py` (pure) | line update, payout, units bookkeeping (§6) |
| `income/handler.py` (I/O) | tick: control state → reconcile → decide → submit → verify → equity series |
| `income/ledger.py` | `income-ledger/ledger.json`: the sleeve's own share counts per symbol (the Core account cannot tell them apart otherwise) |

- Timer `income_tick` every 15 min on weekdays, gated by Alpaca's clock and calendar (no market hours in cron).
- `INCOME_ENABLED` ships `false`; only Jorge flips it. Dry-run HTTP route `income` like `c5`.
- Client order ids `INC-<yyyymmdd>-<side>-<symbol>`; any submit error resolved by lookup, never retried.
- Data: daily bars from Alpaca (same client as Core); CPI from FRED (`FredApiKey`, already in KV).
- Control file `income-state/kill-switch.json`: `active` / `paused` / `paused_to_cash` (sell all to BIL), as C5.
- Fail closed: missing bars, CPI, a collision, or a ledger/broker mismatch → no trade, ERROR, holdings kept.

## 4. Core changes (the risky part)

Today Core treats **every off-roster position as Flex** (`collector._build_flex_reconciliation`) and lets band enforcement count
off-roster sell proceeds as cash. The Income sleeve's nine-plus funds are all off-roster, so without changes Core would flag them as
Flex orphans and the analyzer could propose selling them. About 80 references to `CORE_ROSTER` / `LEGACY_EXITS` exist in
`collector/handler.py` (43), `shared/trade_validation.py` (13), `shared/quadrants.py` (12), `shared/reference_execution.py` (9),
`analyzer/handler.py` (5). Plan:

1. **One source of truth:** `shared/sleeves.py` (new) exposes `income_symbols()` (from `income/config.py`) and
   `income_held()` (from `income-ledger/ledger.json`).
2. **Collector:** Income positions are removed from `portfolio.positions[]` and reported in a separate `income_sleeve` block
   (value, weights, last decision, line, payouts). Core's equity base for its own weights = account equity − Income sleeve value.
3. **Trade validator:** new rule rejects any Core or model trade in an Income symbol (fail closed).
4. **Band enforcement:** Income symbols excluded from gaps, synthesis and "off-roster proceeds".
5. **Flex reconciliation:** Income symbols excluded from the off-roster set.
6. **Analyzer prompt:** Income sleeve shown read-only; the model is told it may not trade it.
7. **Tests:** a source-scan test like C5's, plus fixtures with an Income position in the account proving Core never sells,
   trims, synthesizes against, or counts it.

Exact call sites to be confirmed during build; this list is the minimum.

## 5. Retiring Flex

- Prerequisite: **Flex holds nothing** in the account (kill switch is tripped since S1; verify flat live before go-live).
- `FLEX_ENABLED=false` in Bicep. Flex code stays in the repo for now (removal is ORB Phase 0's job, already inventoried).
- `flex_sleeve_cap_pct` stays for the DayTrade/ORB code that reads it; the Income sleeve gets its own `income_sleeve_pct = 25`.

## 6. "Record only" payout, without drifting from the study

The account never removes money, so the live sleeve keeps compounding its payouts. To still follow the study, the sleeve keeps a
**unit count** like a fund: at go-live units = value / 100. At each year-end payout W, units are reduced by W / (value per unit) —
on paper only. Reported every day:

- **Strategy value** (comparable to the study) = units × value per unit;
- **Paid out** (cumulative, nominal and in go-live dollars);
- **Account sleeve value** (what Alpaca holds, including payouts never taken).

Because per-dollar returns don't depend on size, the strategy value tracks what the study would show (except rounding to whole
shares). The line P and the 24-month test are applied to the strategy value.

## 7. Portal (follow-up on performance)

New page `income.html` (or a tab on C5's page), read from `income-equity-series/series.json`:
strategy value vs line vs start, real value, months below start (and the 24-month limit), payouts by year, current weights and the
last decision (which funds were cut by the trend filter, which sectors were picked), comparison with the backtest's expectation.

## 8. Rollout

1. Build on a branch; pytest + ruff clean; `.review/` diff and summary; no push or merge without Jorge.
2. Deploy code to `func-pfauto` in **rg-portfolio-automation-prod** only, `INCOME_ENABLED=false`; dry-run for one month-end.
3. Verify Flex flat; Jorge flips `FLEX_ENABLED=false` and `INCOME_ENABLED=true`; first decision at the next month-end
   (or immediate "align" like C5's first enable — Jorge's choice).
4. Review after 3 and 12 months. A 12-month paper run cannot prove the strategy; it proves the mechanics.

## 9. Open questions

- Go-live: align immediately, or wait for the next month-end decision?
- Core equity base: confirm Core's reference weights are already computed on equity net of the Flex sleeve (how Flex's 25% is
  carved out today), so swapping in Income changes no Core weight.
- Alerts: `ALERT_EMAIL` secret is still missing (C5 follow-up); Income errors would surface only in App Insights and the portal until then.
