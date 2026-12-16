"""C5 / EasyGrid engine (src/c5/): decision parity with c5.signals, month-ends (half-days, holidays), the strict prior-day credit rule,
order sequencing and idempotency, reconcile, fail-closed on every missing input, the kill switch, the disabled switch, the full
first-enable -> execute -> verify flow on a fake C5 account, and the independence source scan."""
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from c5 import decision as dec  # noqa: E402
from c5 import handler as H  # noqa: E402
from c5 import orders as ords  # noqa: E402
from c5 import schedule as sch  # noqa: E402
from c5 import signals  # noqa: E402

ET = sch.ET
HOLIDAYS = {date(2025, 12, 25), date(2026, 1, 1), date(2026, 4, 3), date(2026, 5, 25), date(2026, 8, 31)}   # 2026-08-31 (Mon) made a holiday on purpose
HALF_DAYS = {date(2025, 11, 28): "13:00", date(2026, 7, 31): "13:00"}


def calendar_rows(start=date(2025, 1, 1), end=date(2026, 12, 31)):
    rows, d = [], start
    while d <= end:
        if d.weekday() < 5 and d not in HOLIDAYS:
            rows.append({"date": d.isoformat(), "open": "09:30", "close": HALF_DAYS.get(d, "16:00")})
        d += timedelta(days=1)
    return rows


SS = sch.sessions(calendar_rows())


# --- schedule -------------------------------------------------------------------------------------------------------------

def test_month_end_handles_half_days_and_holidays():
    assert sch.is_month_end(SS, date(2025, 11, 28))                      # a half-day month-end
    assert sch.is_month_end(SS, date(2026, 8, 28)) and not sch.session_on(SS, date(2026, 8, 31))   # Friday, because Monday 08-31 is a holiday
    assert not sch.is_month_end(SS, date(2026, 8, 27)) and not sch.is_month_end(SS, date(2026, 8, 29))
    half, full = sch.session_on(SS, date(2025, 11, 28)), sch.session_on(SS, date(2026, 6, 1))
    assert (sch.submit_opens(half), sch.submit_deadline(half)) == (datetime(2025, 11, 28, 12, 40, tzinfo=ET), datetime(2025, 11, 28, 12, 58, tzinfo=ET))
    assert (sch.submit_opens(full), sch.submit_deadline(full)) == (datetime(2026, 6, 1, 15, 40, tzinfo=ET), datetime(2026, 6, 1, 15, 58, tzinfo=ET))


def test_exactly_one_15_minute_tick_falls_in_each_sessions_submit_window():
    for d, want in [(date(2026, 6, 1), (15, 45)), (date(2025, 11, 28), (12, 45))]:   # a full day, a half-day
        s = sch.session_on(SS, d)
        ticks = [datetime(d.year, d.month, d.day, h, m, tzinfo=ET) for h in range(24) for m in (0, 15, 30, 45)]
        hits = [(t.hour, t.minute) for t in ticks if sch.in_submit_window(s, t)]
        assert hits == [want]
        assert sch.in_submit_window(s, datetime(d.year, d.month, d.day, *want, 40, tzinfo=ET))      # a tick that fires late still lands


def test_last_completed_month_end_waits_for_the_settled_close():
    s = sch.session_on(SS, date(2026, 6, 30))
    assert sch.last_completed_month_end(SS, s.close + timedelta(minutes=5)).day == date(2026, 5, 29)
    assert sch.last_completed_month_end(SS, s.close + timedelta(minutes=25)).day == date(2026, 6, 30)


def test_a_calendar_that_ends_too_soon_refuses_to_guess():
    with pytest.raises(ValueError):
        sch.is_month_end(sch.sessions(calendar_rows(end=date(2026, 6, 30))), date(2026, 6, 30))


# --- decision -------------------------------------------------------------------------------------------------------------

def closes(start=100.0, step=0.1):
    return {s.day: start + i * step for i, s in enumerate(SS)}


def baa(level=2.0, slope=0.0):
    out, d, i = [], date(2025, 1, 1), 0
    while d <= date(2026, 12, 31):
        if d.weekday() < 5:
            out.append((d, level + slope * i))
            i += 1
        d += timedelta(days=1)
    return out


def test_decision_matches_signals_on_fixed_inputs():
    c, b = closes(), baa(slope=-0.001)
    got = dec.decide(date(2026, 6, 30), c, SS, b)
    me = [c[s.day] for s in sch.month_ends_until(SS, date(2026, 6, 30))][-10:]
    cv = [v for _, v, _ in dec.credit_series(b, SS, date(2026, 6, 30))]
    assert got["trend"]["ok"] == signals.trend_healthy(me) is True
    assert got["credit"]["ok"] == signals.credit_calm(cv) is True
    assert got["holding"] == signals.holding(True, True) == "2X" and got["target"] == "SSO"
    worse = dec.decide(date(2026, 6, 30), closes(start=300, step=-0.1), SS, baa(slope=0.001))
    assert (worse["trend"]["ok"], worse["credit"]["ok"], worse["target"]) == (False, False, "BIL")


def test_credit_uses_only_values_dated_strictly_before_each_day():
    b = [(d, 9.0 if d == date(2026, 6, 30) else 2.0) for d, _ in baa()]
    cs = dec.credit_series(b, SS, date(2026, 6, 30))
    assert cs[-1][1] == 2.0 and cs[-1][2] == date(2026, 6, 29)        # the 9.0 printed ON the decision day is never used
    assert signals.credit_value_before([date(2026, 6, 29), date(2026, 6, 30)], [1.0, 9.0], date(2026, 6, 30)) == (1.0, date(2026, 6, 29))


@pytest.mark.parametrize("kind", ["no_month_end_close", "stale_credit", "no_credit", "short_history"])
def test_decide_fails_closed(kind):
    c, b = closes(), baa()
    if kind == "no_month_end_close":
        del c[date(2026, 5, 29)]
    elif kind == "stale_credit":
        b = [(d, v) for d, v in b if d < date(2026, 6, 15)]
    elif kind == "no_credit":
        b = []
    elif kind == "short_history":
        c = {d: v for d, v in c.items() if d >= date(2026, 1, 1)}
    with pytest.raises(dec.MissingInput):
        dec.decide(date(2026, 6, 30), c, SS, b)


def test_preview_is_labelled_as_a_preview():
    p = dec.preview(date(2026, 7, 15), closes(), SS, baa())
    assert p["kind"] == "preview" and p["note"] == "If the month ended today (preview, not a decision)."


# --- orders ---------------------------------------------------------------------------------------------------------------

def test_plan_sells_first_whole_shares_and_session_keyed_ids():
    tag = ords.session_tag(date(2026, 7, 6))
    o = ords.plan({"SPY": 150.0, "BIL": 3.0}, "SSO", 100_000.0, 99.0, tag)
    assert [x["side"] for x in o] == ["sell", "sell", "buy"]
    assert o[-1] == {"symbol": "SSO", "side": "buy", "qty": int(100_000 * 0.995 // 99), "type": "market", "time_in_force": "day",
                     "client_order_id": "C5-20260706-buy-SSO"}
    assert {x["client_order_id"] for x in o} == {"C5-20260706-sell-BIL", "C5-20260706-sell-SPY", "C5-20260706-buy-SSO"}
    assert ords.plan({"SSO": 1005.0}, "SSO", 100_000.0, 99.0, tag) == []      # already at target: no order


def test_reconcile_and_verify():
    assert ords.reconcile({"SSO": 10.0}, {"holdings": {"SSO": 10}}) == []
    assert ords.reconcile({"SSO": 10.0, "SPY": 1.0}, {"holdings": {"SSO": 9}}) == [
        {"symbol": "SPY", "account": 1.0, "ledger": 0.0}, {"symbol": "SSO", "account": 10.0, "ledger": 9.0}]
    assert ords.holds_target({"SSO": 10.0}, "SSO") and not ords.holds_target({"SSO": 10.0, "SPY": 1.0}, "SSO")


# --- the engine on a fake C5 account --------------------------------------------------------------------------------------

def duplicate_id_error():
    r = requests.Response()
    r.status_code = 422
    r._content = b'{"code":40010001,"message":"client_order_id must be unique"}'
    return requests.HTTPError("422 Client Error", response=r)


class FakeAlpaca:
    def __init__(self, positions=None, equity=100_000.0, fail=None):
        self.positions, self.equity, self.fail = dict(positions or {}), equity, fail or set()
        self.submitted, self.orders, self.clock_open = [], [], True
        self.cancelled, self.attempts, self.known_ids = [], [], set()   # known_ids: ids Alpaca has but list_orders does not return
        self.lookups = []
        self.submit_error = None                   # an exception every submit raises WITHOUT placing the order (a genuine failure)
        self.cancel_takes_effect = True             # False: Alpaca accepts the cancel, but the order stays live (the race)
        self.sells_fill = True                      # a polled market SELL fills (real ones do within seconds); False: it never does
        self.buying_power = None                    # None: equity (proceeds available once the sell fills); a number: that value
        self.buy_needs_buying_power = False         # True: a buy costing more than buying power is rejected (403 40310000)
        self.polls = 0

    def get_clock(self):
        if "clock" in self.fail:
            raise RuntimeError("clock down")
        return {"is_open": self.clock_open}

    def get_calendar(self, start, end):
        return [] if "calendar" in self.fail else calendar_rows()

    def get_bars(self, symbols, timeframe, start, end, feed="iex", adjustment="raw"):
        assert feed == "sip" and timeframe == "1Day"
        if "bars" in self.fail:
            return {}
        syms = [symbols] if isinstance(symbols, str) else symbols
        cut = datetime.fromisoformat(end).date()
        base = {"SPY": 100.0, "SSO": 50.0, "BIL": 91.0}
        def stamp(d):                                                   # Alpaca stamps a daily bar at New York midnight, in UTC
            return datetime(d.year, d.month, d.day, tzinfo=ET).astimezone(sch.ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {s: [{"t": stamp(d), "c": base.get(s, 10.0) + i * 0.1} for i, d in enumerate(x.day for x in SS) if d <= cut] for s in syms}

    def get_account(self):
        bp = self.equity if self.buying_power is None else self.buying_power
        return {"equity": str(self.equity), "cash": "1000.0", "buying_power": str(bp)}

    def list_positions(self):
        return [{"symbol": s, "qty": str(q)} for s, q in self.positions.items()]

    def list_orders(self, status="open"):
        return [o for o in self.orders if ords.is_open(o)] if status == "open" else list(self.orders)

    def cancel_order(self, order_id):
        self.cancelled.append(order_id)
        for o in self.orders:
            if o["id"] == order_id and self.cancel_takes_effect:
                o["status"] = "canceled"

    def get_order(self, order_id):
        o = next(o for o in self.orders if o["id"] == order_id)
        if o.get("side") == "sell" and o["status"] == "accepted" and self.sells_fill:
            self.polls += 1
            o["status"] = "filled"
        return dict(o)

    def get_order_by_client_id(self, client_order_id):
        self.lookups.append(client_order_id)
        if client_order_id in self.known_ids:
            return {"id": f"known-{client_order_id}", "client_order_id": client_order_id, "status": "accepted"}
        return next((dict(o) for o in self.orders if o["client_order_id"] == client_order_id), None)

    def submit_order(self, symbol, qty, side, order_type, time_in_force, client_order_id):
        assert order_type == "market" and time_in_force == "day"          # plain market DAY order (was cls)
        self.attempts.append(client_order_id)
        if self.submit_error is not None:
            raise self.submit_error
        if client_order_id in self.known_ids or any(o["client_order_id"] == client_order_id for o in self.orders):
            raise duplicate_id_error()                                  # what Alpaca does with a reused client_order_id
        if side == "buy" and self.buy_needs_buying_power:
            bp = self.equity if self.buying_power is None else self.buying_power
            if qty * 80.0 > bp:                                         # rough cost check (fake SSO trades ~90 by 2026-08)
                r = requests.Response()
                r.status_code = 403
                r._content = b'{"code":40310000,"message":"insufficient buying power"}'
                raise requests.HTTPError("403 Client Error", response=r)
        self.submitted.append((side, symbol, qty, client_order_id))
        o = {"id": f"id-{len(self.orders)}", "client_order_id": client_order_id, "status": "accepted", "symbol": symbol, "side": side}
        self.orders.append(o)
        return o


def make(alpaca, now, enabled=True, store=None, fred=None, fred_fail=False):
    store = store if store is not None else {}

    def fred_fn(a, b):
        if fred_fail:
            raise dec.MissingInput("FRED down")
        return fred if fred is not None else baa()
    def append(c, n, rec):
        store.setdefault((c, n), []).append(rec)
    return H.Deps(alpaca=alpaca, fred=fred_fn, read=lambda c, n: store.get((c, n)), write=lambda c, n, o: store.__setitem__((c, n), o),
                  list_names=lambda c: [n for (cc, n) in store if cc == c], now=lambda: now, enabled=enabled,
                  append=append, read_lines=lambda c, n: list(store.get((c, n)) or [])), store


def at(d, hh, mm):
    return datetime(d.year, d.month, d.day, hh, mm, tzinfo=ET)


def test_full_flow_first_enable_execute_verify():
    a = FakeAlpaca(positions={})
    deps, store = make(a, at(date(2026, 7, 6), 10, 0))                # Monday 2026-07-06, market open, morning
    h = H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert st["first_enable"] and st["decision_date"] == "2026-06-30" and st["status"] == "decided"
    assert a.submitted == [] and h["error"] is None                   # the morning only decides: orders wait for the near-close window
    deps.now = lambda: at(date(2026, 7, 6), 15, 45)                   # the one tick inside [15:40, 15:58)
    H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert st["status"] == "submitted" and [x[0] for x in a.submitted] == ["buy"] and a.submitted[0][1] == st["decision"]["target"]
    # a second tick inside the window submits nothing new (idempotent)
    deps.now = lambda: at(date(2026, 7, 6), 15, 50)
    H.tick(deps)
    assert len(a.submitted) == 1
    # after the settled close: the position is there -> executed, ledger written, series appended, preview written
    a.positions = {st["decision"]["target"]: float(a.submitted[0][2])}
    a.orders[0].update({"status": "filled", "filled_avg_price": "125.0", "filled_qty": str(a.submitted[0][2])})
    deps.now = lambda: at(date(2026, 7, 6), 16, 30)
    h = H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert st["status"] == "executed" and store[("c5-ledger", "ledger.json")]["holdings"] == a.positions
    assert h["reconcile"] == "ok" and h["holding_mismatch"] is None             # the verify tick itself: "Positions match ledger: Yes"
    assert store[("c5-equity-series", "series.json")][-1]["date"] == "2026-07-06"
    assert store[("c5-state", "preview.json")]["kind"] == "preview"


def test_month_end_decision_then_next_session_execution_sells_first():
    store = {}
    a = FakeAlpaca(positions={"SPY": 900.0})
    store[("c5-ledger", "ledger.json")] = {"holdings": {"SPY": 900.0}}
    store[("c5-state", "202606.json")] = {"month": "202606", "status": "executed", "decision": {"target": "SPY"}}
    deps, store = make(a, at(date(2026, 7, 31), 13, 25), store=store)     # half-day month-end, settled after 13:20
    H.tick(deps)
    st = store[("c5-state", "202607.json")]
    assert st["status"] == "decided" and st["execution_date"] == "2026-08-03" and a.submitted == []
    deps.now = lambda: at(date(2026, 8, 3), 9, 45)
    H.tick(deps)
    assert a.submitted == []                                           # not before the near-close window
    deps.now = lambda: at(date(2026, 8, 3), 15, 45)
    H.tick(deps)
    assert st["decision"]["target"] == "SSO"                           # rising SPY, flat credit (<= its average) -> both healthy
    assert [(x[0], x[1]) for x in a.submitted] == [("sell", "SPY"), ("buy", "SSO")]       # sells first
    assert [x[3] for x in a.submitted] == ["C5-20260803-sell-SPY", "C5-20260803-buy-SSO"]       # keyed on the execution session


# --- sells fill before the buy (2026-12-01: SSO sold, SPY buy rejected for buying power, account left in cash) ----------------

def _switch_day(a, monkeypatch, clock_step=0.0):
    """A held SPY book, the 2026-07-31 decision (SSO) recorded, now at 2026-08-03's submit tick. No real sleeping."""
    t = {"now": 0.0}
    def clock():
        t["now"] += clock_step
        return t["now"]
    monkeypatch.setattr(H, "_sleep", lambda s: None)
    monkeypatch.setattr(H, "_clock", clock)
    store = {("c5-ledger", "ledger.json"): {"holdings": {"SPY": 900.0}},
             ("c5-state", "202606.json"): {"month": "202606", "status": "executed", "decision": {"target": "SPY"}}}
    deps, store = make(a, at(date(2026, 7, 31), 13, 25), store=store)
    H.tick(deps)
    deps.now = lambda: at(date(2026, 8, 3), 15, 45)
    return deps, store


def test_buy_is_sent_only_after_the_sell_has_filled(monkeypatch, caplog):
    a = FakeAlpaca(positions={"SPY": 900.0})
    a.buy_needs_buying_power = True
    deps, store = _switch_day(a, monkeypatch)
    seen = []
    real_submit = a.submit_order
    def submit(symbol, qty, side, **kw):
        seen.append((side, [o["status"] for o in a.orders]))
        return real_submit(symbol, qty, side, **kw)
    a.submit_order = submit
    H.tick(deps)
    st = store[("c5-state", "202607.json")]
    assert [(x[0], x[1]) for x in a.submitted] == [("sell", "SPY"), ("buy", "SSO")]
    assert seen[1] == ("buy", ["filled"])                              # the sell had FILLED when the buy went out
    assert st["status"] == "submitted" and "incomplete" not in st
    assert "ORDER SET INCOMPLETE" not in caplog.text


def test_sell_that_never_fills_sends_no_buy_and_logs_incomplete(monkeypatch, caplog):
    a = FakeAlpaca(positions={"SPY": 900.0})
    a.sells_fill = False
    deps, store = _switch_day(a, monkeypatch, clock_step=10.0)          # each clock read advances 10s: the 60s wait expires
    H.tick(deps)
    st = store[("c5-state", "202607.json")]
    assert [(x[0], x[1]) for x in a.submitted] == [("sell", "SPY")]
    assert st["orders"][-1]["status"] == "not_sent" and "not filled" in st["orders"][-1]["note"]
    assert st["incomplete"] and "C5 ORDER SET INCOMPLETE" in caplog.text


def test_buy_is_sized_to_buying_power_and_a_big_shortfall_is_an_error(monkeypatch, caplog):
    a = FakeAlpaca(positions={"SPY": 900.0})
    a.buying_power = 1716.44                                           # the 2026-12-01 value: proceeds not available
    deps, store = _switch_day(a, monkeypatch)
    H.tick(deps)
    st = store[("c5-state", "202607.json")]
    buy = st["orders"][-1]
    assert buy["side"] == "buy" and buy["qty"] < buy["planned_qty"]
    assert buy["qty"] * 50 <= 1716.44                                  # never more than the buying power covers (SSO ~50+ in the fake)
    assert st["incomplete"] and "C5 ORDER SET INCOMPLETE" in caplog.text


def test_buy_only_switch_from_cash_needs_no_wait(monkeypatch):
    a = FakeAlpaca(positions={})
    deps, store = _switch_day(a, monkeypatch)
    H.tick(deps)
    assert [x[0] for x in a.submitted] == ["buy"] and a.polls == 0


@pytest.mark.parametrize("fail", ["clock", "calendar", "bars", "fred"])
def test_every_missing_input_fails_closed(fail):
    a = FakeAlpaca(fail={fail} - {"fred"})
    deps, store = make(a, at(date(2026, 7, 6), 10, 0), fred_fail=(fail == "fred"))
    h = H.tick(deps)
    assert a.submitted == [] and h["error"] and ("c5-state", "health.json") in store


def test_legacy_tripped_kill_switch_reads_as_paused_and_blocks_orders():
    a = FakeAlpaca()
    deps, store = make(a, at(date(2026, 7, 6), 10, 0), store={("c5-state", "kill-switch.json"): {"tripped": True}})
    h = H.tick(deps)
    assert a.submitted == [] and h["kill_switch"] is True and h["control"] == "paused"


def test_disabled_never_trades_and_refreshes_the_dry_run():
    a = FakeAlpaca()
    deps, store = make(a, at(date(2026, 7, 6), 10, 0), enabled=False)
    H.tick(deps)
    assert a.submitted == [] and store[("c5-state", "dry-run.json")]["note"].startswith("dry run")
    assert not any(n.startswith("2026") for (c, n) in store if c == "c5-state")
    H.tick(deps)                                                        # within the hour: no refetch
    assert a.submitted == []


def test_no_orders_after_the_submit_window_closes():
    a = FakeAlpaca()
    deps, store = make(a, at(date(2026, 7, 6), 15, 59))                 # past 15:58: today's window is gone
    H.tick(deps)
    assert a.submitted == [] and store[("c5-state", "202606.json")]["execution_date"] == "2026-07-07"


def test_a_missed_window_tick_executes_in_the_next_sessions_window_as_late():
    a = FakeAlpaca()
    deps, store = make(a, at(date(2026, 7, 6), 10, 0))
    H.tick(deps)                                                        # decided for 07-06; the 15:45 tick never runs that day
    deps.now = lambda: at(date(2026, 7, 7), 10, 0)
    H.tick(deps)
    assert a.submitted == []
    deps.now = lambda: at(date(2026, 7, 7), 15, 45)
    H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert len(a.submitted) == 1 and a.submitted[0][3] == "C5-20260707-buy-SSO" and st["late"] is True


def test_reconcile_mismatch_is_reported():
    a = FakeAlpaca(positions={"SSO": 5.0})
    deps, store = make(a, at(date(2026, 7, 8), 11, 0), store={("c5-ledger", "ledger.json"): {"holdings": {"SSO": 6.0}},
                                                             ("c5-state", "202606.json"): {"month": "202606", "status": "executed"}})
    h = H.tick(deps)
    assert h["reconcile"] == {"mismatches": [{"symbol": "SSO", "account": 5.0, "ledger": 6.0}]}


def test_enabled_defaults_to_false(monkeypatch):
    monkeypatch.delenv("C5_ENABLED", raising=False)
    assert H.enabled() is False
    monkeypatch.setenv("C5_ENABLED", "true")
    assert H.enabled() is True
    bicep = (ROOT / "infra" / "modules" / "functionapp.bicep").read_text(encoding="utf-8")
    assert re.search(r"name: 'C5_ENABLED',\s+value: 'true'", bicep)                 # Jorge enabled C5 on 2026-10-18 (in Bicep, not az)
    assert "secrets/Alpaca-Easygrid-API-Key/" in bicep and "secrets/Alpaca-Easygrid-API-Secret/" in bicep


# --- independence (source scan) -------------------------------------------------------------------------------------------

def test_c5_never_touches_core_and_core_never_imports_c5():
    c5_src = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "src" / "c5").glob("*.py"))
    for forbidden in ("AlpacaApiKey", "AlpacaApiSecret", "load_secrets", "daily-trades", "daily-executions", "daily-snapshots", "flex-ledger",
                      "performance/", "TradeHistory", "PortfolioHistory", "from executor", "from collector", "from analyzer", "from flex", "import executor"):
        assert forbidden not in c5_src, forbidden
    mods = set(re.findall(r"^\s*(?:from|import) ([a-z_][\w.]*)", c5_src, re.M))
    mods = {m for m in mods if not m.startswith("c5")}
    assert mods <= {"__future__", "logging", "os", "dataclasses", "datetime", "typing", "math", "time", "bisect", "collections.abc", "zoneinfo", "requests",
                    "azure.identity", "azure.keyvault.secrets", "shared", "shared.clients.alpaca"}, mods
    core = [p for p in (ROOT / "src").rglob("*.py") if "c5" not in p.parts and p.name != "function_app.py"]
    for p in core:
        assert not re.search(r"^\s*(from|import) c5\b", p.read_text(encoding="utf-8"), re.M), p
    fa = (ROOT / "src" / "function_app.py").read_text(encoding="utf-8")
    assert "C5_ALPACA_KEY_ID" not in fa and "AlpacaApiKey" not in fa.split("def c5_tick")[1].split("@app")[0]


def test_health_carries_the_next_decision_date():
    a = FakeAlpaca()
    deps, store = make(a, at(date(2026, 7, 6), 10, 0), enabled=False)
    h = H.tick(deps)
    assert h["next_decision_date"] == "2026-07-31"
    deps2, _ = make(FakeAlpaca(), at(date(2026, 7, 31), 16, 30), enabled=False)
    assert H.tick(deps2)["next_decision_date"] == "2026-08-28"        # 07-31 has settled; August ends on Friday 08-28


# --- portal controls: kill-switch states and re-align (engine side) -------------------------------------------------------

def control(state, at_="2026-07-07T10:00:00-04:00", reason="test"):
    return {"state": state, "changed_at": at_, "changed_by": "jorge", "reason": reason}


def running_store(target="SSO", qty=1990.0):
    """An account already running: last month executed into `target`."""
    return {("c5-ledger", "ledger.json"): {"holdings": {target: qty}},
            ("c5-state", "202606.json"): {"month": "202606", "kind": "monthly", "status": "executed", "decision": {"target": target},
                                          "created_at": "2026-07-01T10:00:00-04:00", "submitted_on": "2026-07-01", "equity_after_close": 100000.0}}


def test_paused_places_no_orders_but_still_records_the_month_end_decision():
    store = running_store()
    store[("c5-state", "kill-switch.json")] = control("paused")
    a = FakeAlpaca(positions={"SSO": 1990.0})
    deps, store = make(a, at(date(2026, 7, 31), 13, 25), store=store)          # the half-day month-end, settled
    h = H.tick(deps)
    assert store[("c5-state", "202607.json")]["status"] == "decided" and any("not executed" in x for x in h["actions"])
    deps.now = lambda: at(date(2026, 8, 3), 15, 45)                            # inside the window, but paused
    H.tick(deps)
    assert a.submitted == [] and store[("c5-state", "202607.json")]["status"] == "decided"


def test_paused_to_tbills_sells_to_bil_at_the_next_close_then_stops():
    store = running_store()
    store[("c5-state", "kill-switch.json")] = control("paused_to_tbills")
    a = FakeAlpaca(positions={"SSO": 1990.0})
    deps, store = make(a, at(date(2026, 7, 7), 10, 5), store=store)            # within one tick of the change: scheduled ...
    H.tick(deps)
    assert a.submitted == [] and [v for (c, n), v in store.items() if c == "c5-state" and n.startswith("PT")][0]["execution_date"] == "2026-07-07"
    deps.now = lambda: at(date(2026, 7, 7), 15, 45)                            # ... and sent in that session's near-close window
    H.tick(deps)
    assert [(x[0], x[1]) for x in a.submitted] == [("sell", "SSO"), ("buy", "BIL")]          # sells first
    assert all(x[3].startswith("C5-20260707-") for x in a.submitted)
    a.positions = {"BIL": float(a.submitted[1][2])}
    deps.now = lambda: at(date(2026, 7, 7), 16, 30)
    H.tick(deps)
    pt = [v for (c, n), v in store.items() if c == "c5-state" and n.startswith("PT")][0]
    assert pt["status"] == "executed"
    n = len(a.submitted)
    deps.now = lambda: at(date(2026, 7, 31), 16, 30)                           # a month-end passes: recorded, never executed
    H.tick(deps)
    deps.now = lambda: at(date(2026, 8, 3), 15, 45)
    H.tick(deps)
    assert len(a.submitted) == n and store[("c5-state", "202607.json")]["status"] == "decided"


def test_resume_realigns_to_the_latest_month_end_decision():
    store = running_store(target="BIL", qty=1080.0)
    store[("c5-state", "kill-switch.json")] = control("active", at_="2026-07-08T09:40:00-04:00")
    store[("c5-state", "realign-request.json")] = {"requested_at": "2026-07-08T09:40:00-04:00", "requested_by": "jorge", "reason": "resume"}
    a = FakeAlpaca(positions={"BIL": 1080.0})
    deps, store = make(a, at(date(2026, 7, 8), 9, 45), store=store)
    h = H.tick(deps)
    ra = [v for (c, n), v in store.items() if c == "c5-state" and n.startswith("RA")][0]
    assert ra["decision_date"] == "2026-06-30" and ra["decision"]["target"] == "SSO" and ra["status"] == "decided"
    assert store[("c5-state", "realign-request.json")]["cleared_at"] and h["realign_pending"] is False and a.submitted == []
    deps.now = lambda: at(date(2026, 7, 8), 15, 45)
    H.tick(deps)
    assert [(x[0], x[1]) for x in a.submitted] == [("sell", "BIL"), ("buy", "SSO")]
    deps.now = lambda: at(date(2026, 7, 8), 15, 50)
    H.tick(deps)                                                                # cleared: not honoured twice
    assert len(a.submitted) == 2


def test_realign_is_ignored_while_paused():
    store = running_store()
    store[("c5-state", "kill-switch.json")] = control("paused")
    store[("c5-state", "realign-request.json")] = {"requested_at": "2026-07-08T09:40:00-04:00", "requested_by": "jorge", "reason": "x"}
    a = FakeAlpaca(positions={"SSO": 1990.0})
    deps, store = make(a, at(date(2026, 7, 8), 9, 45), store=store)
    h = H.tick(deps)
    assert a.submitted == [] and "re-align request ignored while paused" in h["actions"]
    assert not any(n.startswith("RA") for (c, n) in store if c == "c5-state") and not store[("c5-state", "realign-request.json")].get("cleared_at")


def test_every_control_change_is_logged_once():
    store = running_store()
    store[("c5-state", "kill-switch.json")] = control("paused")
    deps, store = make(FakeAlpaca(positions={"SSO": 1990.0}), at(date(2026, 7, 8), 9, 45), store=store)
    H.tick(deps)
    H.tick(deps)
    log = store[("c5-state", "kill-switch-log.jsonl")]
    assert [e["kind"] for e in log] == ["state"] and log[0]["state"] == "paused" and log[0]["changed_by"] == "jorge" and log[0]["reason"] == "test"
    store[("c5-state", "kill-switch.json")] = control("active", at_="2026-07-08T11:00:00-04:00")
    H.tick(deps)
    assert [e.get("state") for e in store[("c5-state", "kill-switch-log.jsonl")] if e["kind"] == "state"] == ["paused", "active"]


def test_an_unknown_control_state_fails_closed_to_paused():
    store = running_store()
    store[("c5-state", "kill-switch.json")] = {"state": "yolo", "changed_at": "t"}
    a = FakeAlpaca(positions={"SSO": 1990.0})
    deps, _ = make(a, at(date(2026, 7, 8), 9, 45), store=store)
    h = H.tick(deps)
    assert h["control"] == "paused" and "treated as paused" in h["error"] and a.submitted == []


def test_wrong_holding_raises_the_mismatch_alert_once_a_day(caplog):
    store = running_store(target="SSO")
    a = FakeAlpaca(positions={"SPY": 900.0})                                     # something changed the account
    deps, store = make(a, at(date(2026, 7, 8), 11, 0), store=store)
    with caplog.at_level("ERROR", logger="c5"):
        h = H.tick(deps)
        H.tick(deps)
    assert h["holding_mismatch"] == {"expected": "SSO", "actual": {"SPY": 900.0}}
    assert sum("C5 HOLDING MISMATCH" in r.getMessage() for r in caplog.records) == 1


def test_disabled_dry_run_reflects_a_pause_within_one_tick():
    a = FakeAlpaca(positions={"SSO": 1990.0})
    deps, store = make(a, at(date(2026, 7, 8), 9, 45), enabled=False)
    H.tick(deps)
    assert store[("c5-state", "dry-run.json")]["control"] == "active" and store[("c5-state", "dry-run.json")]["intended_orders"]
    store[("c5-state", "kill-switch.json")] = control("paused")
    deps.now = lambda: at(date(2026, 7, 8), 10, 0)                              # next tick, inside the hour
    H.tick(deps)
    dr = store[("c5-state", "dry-run.json")]
    assert dr["control"] == "paused" and dr["intended_orders"] == [] and a.submitted == []


# --- in-flight orders: re-align, duplicate ids, pause cancels (fix/c5-realign-inflight; window times since 2026-10-20) ----------

MON = date(2026, 7, 6)                                                          # a full session; submit window [15:40, 15:58)


def first_enabled():
    """First enable on MON: decided at 10:00, one market buy sent at the 15:45 tick and (in the fake) still open."""
    a = FakeAlpaca(positions={})
    deps, store = make(a, at(MON, 10, 0))
    H.tick(deps)
    assert a.submitted == []
    deps.now = lambda: at(MON, 15, 45)
    H.tick(deps)
    assert len(a.submitted) == 1 and a.submitted[0][3] == "C5-20260706-buy-SSO"
    return a, deps, store


def fill(a, i=0):
    o = a.orders[i]
    a.positions[o["symbol"]] = float(a.submitted[i][2])
    o.update({"status": "filled", "filled_avg_price": "60.0", "filled_qty": str(a.submitted[i][2])})


def test_realign_arriving_mid_window_places_no_second_order():
    a, deps, store = first_enabled()
    store[("c5-state", "kill-switch.json")] = control("active", at_="2026-07-06T15:46:00-04:00", reason="resume")
    store[("c5-state", "realign-request.json")] = {"requested_at": "2026-07-06T15:46:00-04:00", "requested_by": "jorge", "reason": "resume"}
    deps.now = lambda: at(MON, 15, 48)                                          # after submit, still inside the window, before the close
    h = H.tick(deps)
    assert len(a.submitted) == 1 and a.attempts == ["C5-20260706-buy-SSO"]       # no second order, not even an attempt
    assert any("re-align deferred" in x for x in h["actions"]) and h["realign_pending"] is True
    assert not store[("c5-state", "realign-request.json")].get("cleared_at")
    fill(a)
    deps.now = lambda: at(MON, 16, 30)                                          # the settled close verifies the first set ...
    H.tick(deps)
    assert store[("c5-state", "202606.json")]["status"] == "executed"
    assert not store[("c5-state", "realign-request.json")].get("cleared_at")    # ... and the re-align still waits for the next tick
    deps.now = lambda: at(MON, 16, 45)
    H.tick(deps)
    ra = [v for (c, n), v in store.items() if c == "c5-state" and n.startswith("RA")][0]
    assert ra["execution_date"] == "2026-07-07" and store[("c5-state", "realign-request.json")]["cleared_at"]
    deps.now = lambda: at(date(2026, 7, 7), 15, 45)                             # planned from the FILLED position: a trim, never a re-buy
    H.tick(deps)
    assert len(a.submitted) <= 2 and all(q < 20 for (_, _, q, _) in a.submitted[1:])


def test_first_enable_plus_pending_realign_on_the_same_tick_buys_exactly_once():
    store = {("c5-state", "kill-switch.json"): control("active", at_="2026-07-06T09:40:00-04:00"),
             ("c5-state", "realign-request.json"): {"requested_at": "2026-07-06T09:40:00-04:00", "requested_by": "jorge", "reason": "resume"}}
    a = FakeAlpaca(positions={})
    deps, store = make(a, at(MON, 0, 0), store=store)                           # Monday's first tick, as in production
    H.tick(deps)
    assert a.submitted == [] and store[("c5-state", "202606.json")]["status"] == "superseded"
    for hh, mm in [(9, 45), (15, 30), (15, 45), (15, 50), (16, 0)]:
        deps.now = lambda hh=hh, mm=mm: at(MON, hh, mm)
        H.tick(deps)
    assert [(s, sym, cid) for (s, sym, _, cid) in a.submitted] == [("buy", "SSO", "C5-20260706-buy-SSO")]


@pytest.mark.parametrize("error", ["duplicate_422", "timeout"])
def test_a_submit_error_whose_order_is_found_by_client_id_is_already_submitted(error, caplog):
    """FOUND: the lookup decides, whatever the error said (a 422 duplicate, or a timeout after Alpaca had accepted the order)."""
    a = FakeAlpaca(positions={})
    a.known_ids = {"C5-20260706-buy-SSO"}                                       # Alpaca has it; the order list did not show it
    if error == "timeout":
        a.submit_error = requests.Timeout("read timed out")
    deps, store = make(a, at(MON, 15, 45))
    with caplog.at_level("WARNING", logger="c5"):
        h = H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert a.attempts == ["C5-20260706-buy-SSO"] and a.lookups == ["C5-20260706-buy-SSO"] and a.submitted == []
    o = st["orders"][0]
    assert st["status"] == "submitted" and o["status"] == "already_submitted" and o["order_id"] == "known-C5-20260706-buy-SSO"
    assert h["error"] is None and not [r for r in caplog.records if r.levelname == "ERROR"]
    assert any("already submitted" in r.getMessage() for r in caplog.records if r.levelname == "WARNING")
    deps.now = lambda: at(MON, 15, 50)
    H.tick(deps)
    assert a.attempts == ["C5-20260706-buy-SSO"]                                # never retried


@pytest.mark.parametrize("error", ["duplicate_422", "server_500"])
def test_a_submit_error_whose_order_is_not_found_is_a_genuine_error_never_retried(error, caplog):
    """NOT FOUND: a genuine ERROR even when the text LOOKS like a duplicate; the 409/422 check is only a log hint."""
    a = FakeAlpaca(positions={})
    if error == "duplicate_422":
        a.submit_error = duplicate_id_error()
    else:
        r = requests.Response()
        r.status_code, r._content = 500, b"internal error"
        a.submit_error = requests.HTTPError("500 Server Error", response=r)
    deps, store = make(a, at(MON, 15, 45))
    with caplog.at_level("WARNING", logger="c5"):
        H.tick(deps)
    o = store[("c5-state", "202606.json")]["orders"][0]
    assert o["status"] == "error: HTTPError" and "not found" in o["note"] and a.lookups == ["C5-20260706-buy-SSO"]
    errors = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert errors and ("looks like a duplicate" in errors[0]) == (error == "duplicate_422")
    deps.now = lambda: at(MON, 15, 50)
    H.tick(deps)
    assert a.attempts == ["C5-20260706-buy-SSO"]                                # never retried


def test_submit_never_buys_a_symbol_with_an_open_engine_order():
    a = FakeAlpaca(positions={})
    a.orders.append({"id": "old", "client_order_id": "C5-20260702-buy-SSO", "status": "accepted", "symbol": "SSO"})
    deps, store = make(a, at(MON, 15, 45))
    H.tick(deps)
    assert a.submitted == [] and store[("c5-state", "202606.json")]["orders"][0]["status"] == "skipped_open_order"


def paused_before_close(state, cancel_takes_effect=True):
    a, deps, store = first_enabled()
    a.cancel_takes_effect = cancel_takes_effect
    store[("c5-state", "kill-switch.json")] = control(state, at_="2026-07-06T15:47:00-04:00")
    deps.now = lambda: at(MON, 15, 48)
    h = H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert a.cancelled == ["id-0"] and st["status"] == "cancel_requested"       # accepted by Alpaca is NOT yet cancelled
    assert st["cancel_orders"] == [{"client_order_id": "C5-20260706-buy-SSO", "order_id": "id-0"}] and st["cancelled_because"] == state
    assert h["pause"] == "Pause: cancel requested, awaiting confirmation"
    return a, deps, store


@pytest.mark.parametrize("state", ["paused", "paused_to_tbills"])
def test_a_pause_before_the_close_cancels_the_open_buy_and_confirms_it(state):
    a, deps, store = paused_before_close(state)
    if state == "paused":
        assert len(a.submitted) == 1                                            # nothing new
    else:
        assert a.submitted[1][:2] == ("buy", "BIL") and a.submitted[1][3] == "C5-20260706-buy-BIL"   # straight to T-bills, not SSO+BIL
    deps.now = lambda: at(MON, 15, 52)                                          # next tick: the final status is read by id -> canceled
    h = H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert st["status"] == "cancelled" and st["pause_outcome"] == "cancel_confirmed" and h["pause"] == "Pause: cancel confirmed"
    if state == "paused_to_tbills":
        fill(a, 1)
    deps.now = lambda: at(MON, 16, 30)
    h = H.tick(deps)
    assert store[("c5-state", "202606.json")]["status"] == "cancelled" and h["holding_mismatch"] is None


def test_a_pause_after_the_market_order_already_filled_is_verified_not_cancelled():
    a, deps, store = first_enabled()
    fill(a)                                                                     # a market order fills within seconds
    store[("c5-state", "kill-switch.json")] = control("paused", at_="2026-07-06T15:47:00-04:00")
    deps.now = lambda: at(MON, 15, 48)
    h = H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert a.cancelled == [] and st["status"] == "submitted" and any("no open order" in x for x in h["actions"])
    deps.now = lambda: at(MON, 16, 30)
    h = H.tick(deps)
    assert store[("c5-state", "202606.json")]["status"] == "executed" and h["holding_mismatch"] is None and h["reconcile"] == "ok"


def test_a_cancel_that_loses_the_race_records_the_fill_as_executed(caplog):
    a, deps, store = paused_before_close("paused", cancel_takes_effect=False)
    deps.now = lambda: at(MON, 15, 52)
    H.tick(deps)
    assert store[("c5-state", "202606.json")]["status"] == "cancel_requested"   # still live before the close: wait, no alarm
    fill(a)                                                                     # it filled anyway
    deps.now = lambda: at(MON, 16, 30)
    with caplog.at_level("WARNING", logger="c5"):
        h = H.tick(deps)
    st = store[("c5-state", "202606.json")]
    assert st["status"] == "executed" and st["pause_outcome"] == "filled_before_cancel"
    assert st["fills"][0]["filled_qty"] == float(a.submitted[0][2]) and st["fills"][0]["avg_price"] == 60.0
    assert store[("c5-ledger", "ledger.json")]["holdings"] == a.positions
    assert h["holding_mismatch"] is None and h["reconcile"] == "ok" and h["error"] is None
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    assert h["pause"] == "Pause: order filled before cancel; acting next session"
    deps.now = lambda: at(MON, 16, 45)                                          # the next tick: still no mismatch
    assert H.tick(deps)["holding_mismatch"] is None and len(a.submitted) == 1


def test_a_cancel_still_pending_past_the_close_is_an_error_once_a_day(caplog):
    a, deps, store = paused_before_close("paused", cancel_takes_effect=False)
    deps.now = lambda: at(MON, 16, 30)                                          # settled close, order neither canceled nor filled
    with caplog.at_level("ERROR", logger="c5"):
        h = H.tick(deps)
        deps.now = lambda: at(MON, 16, 45)
        h2 = H.tick(deps)
    assert store[("c5-state", "202606.json")]["status"] == "cancel_requested"
    assert "not confirmed after the close" in h["error"] and "not confirmed after the close" in h2["error"]
    assert sum("not confirmed after the close" in r.getMessage() for r in caplog.records) == 1
    assert h2["pause"] == "Pause: cancel requested, awaiting confirmation"


@pytest.mark.parametrize("state", ["paused", "paused_to_tbills"])
def test_a_pause_after_the_close_does_not_cancel_and_acts_next_session(state):
    a, deps, store = first_enabled()
    store[("c5-state", "kill-switch.json")] = control(state, at_="2026-07-06T16:02:00-04:00")
    deps.now = lambda: at(MON, 16, 5)                                           # after the close, before it settles
    h = H.tick(deps)
    assert a.cancelled == [] and len(a.submitted) == 1 and store[("c5-state", "202606.json")]["status"] == "submitted"
    assert any("after the close" in x for x in h["actions"])
    assert any(e.get("action") == f"{state} after the close" for e in store[("c5-state", "kill-switch-log.jsonl")])
    if state == "paused_to_tbills":
        pt = [v for (c, n), v in store.items() if c == "c5-state" and n.startswith("PT")][0]
        assert pt["execution_date"] == "2026-07-07" and pt["status"] == "decided"
    fill(a)
    deps.now = lambda: at(MON, 16, 30)                                          # verified normally
    H.tick(deps)
    assert store[("c5-state", "202606.json")]["status"] == "executed"
