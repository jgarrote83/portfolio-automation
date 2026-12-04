"""2026-11-30 NEE incident fixes in src/flex/handler.py.

1. `_exit_sell`: an exit sell rejected with Alpaca's insufficient-qty 403 cancels
   the orders reserving the shares (only when they are flex's own) and retries once.
2. STEP 0: a position missing at the broker is only closed when broker FILL
   activity shows the sale; otherwise the row is kept (unmanaged) and re-checked,
   and a failed positions/orders read skips the tick instead of closing everything.

Run: PYTHONPATH=src pytest tests/test_flex_exit_holds_unconfirmed_close.py
"""
import os
import sys

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import flex.handler as handler  # noqa: E402
import flex.trades as trades_mod  # noqa: E402
from flex.ledger import new_entry  # noqa: E402
from flex.reconcile import reconcile_ledger  # noqa: E402

TODAY = "2026-11-04"


class _Resp:
    def __init__(self, status_code, body):
        self.status_code = status_code
        self._body = body

    def json(self):
        return self._body


def _qty_403(related):
    return requests.HTTPError(response=_Resp(403, {
        "available": "0", "code": 40310000, "existing_qty": "75", "held_for_orders": "75",
        "message": "insufficient qty available for order (requested: 75, available: 0)",
        "related_orders": related, "symbol": "NEE",
    }))


class _Stub:
    """Alpaca double. `fail_first` = exceptions raised by the first N submits."""

    def __init__(self, fail_first=(), orders=None, activities=None, positions=None,
                 open_orders=None, read_fails=False, activities_fail=False):
        self.fail_first = list(fail_first)
        self.orders = orders or {}            # id -> order dict for get_order
        self.activities = activities or []
        self.positions = positions or []
        self.open_orders = open_orders or []
        self.read_fails = read_fails
        self.activities_fail = activities_fail
        self.submitted, self.cancelled = [], []

    def submit_order(self, symbol, qty, side, **kw):
        if self.fail_first:
            raise self.fail_first.pop(0)
        oid = f"sell-{len(self.submitted) + 1}"
        self.submitted.append({"id": oid, "symbol": symbol, "qty": qty, "side": side, **kw})
        return {"id": oid, "status": "accepted", "qty": str(qty)}

    def cancel_order(self, oid):
        self.cancelled.append(oid)
        self.orders.setdefault(oid, {"id": oid})["status"] = "canceled"

    def get_order(self, oid):
        return self.orders.get(oid, {"id": oid, "status": "new", "filled_avg_price": None})

    def get_activities(self, activity_type="FILL", after=None, until=None, page_size=100):
        if self.activities_fail:
            raise RuntimeError("activities down")
        return self.activities

    def list_positions(self):
        if self.read_fails:
            raise RuntimeError("positions down")
        return self.positions

    def list_orders(self, status="open", limit=200):
        return self.open_orders

    def get_clock(self):
        return {"is_open": False}


def _entry(**kw):
    e = new_entry("NEE", 77.25, "2026-10-09", 74.0, 75, order_ids=["own-stop"],
                  trade_id="FLEX-2026-10-09-NEE-t")
    e.update(kw)
    return e


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)


# --- fix 1: _exit_sell ---------------------------------------------------------

def test_exit_sell_cancels_own_ledger_order_and_retries():
    c = _Stub(fail_first=[_qty_403(["own-stop"])])
    order = handler._exit_sell(c, _entry(), "NEE", 75, TODAY, "tstop")
    assert c.cancelled == ["own-stop"]
    assert order["id"] == "sell-1" and len(c.submitted) == 1


def test_exit_sell_cancels_untracked_flexc_order_and_retries():
    """The real NEE case: the holding order was NOT on the ledger row."""
    c = _Stub(fail_first=[_qty_403(["29a492d3"])],
              orders={"29a492d3": {"id": "29a492d3", "status": "new",
                                   "client_order_id": "FLEXC-2026-11-03-NEE-rep-8532c6"}})
    handler._exit_sell(c, _entry(order_ids=[]), "NEE", 75, TODAY, "tstop")
    assert c.cancelled == ["29a492d3"]
    assert len(c.submitted) == 1


def test_exit_sell_never_cancels_another_engines_order():
    c = _Stub(fail_first=[_qty_403(["core-1"])],
              orders={"core-1": {"id": "core-1", "status": "new", "client_order_id": "2026-11-04-T3"}})
    with pytest.raises(requests.HTTPError):
        handler._exit_sell(c, _entry(order_ids=[]), "NEE", 75, TODAY, "tstop")
    assert c.cancelled == [] and c.submitted == []


def test_exit_sell_mixed_holders_cancels_nothing():
    c = _Stub(fail_first=[_qty_403(["own-stop", "FLEXD-x"])],
              orders={"FLEXD-x": {"id": "FLEXD-x", "client_order_id": "FLEXD-2026-11-04-NEE-entry-1"}})
    with pytest.raises(requests.HTTPError):
        handler._exit_sell(c, _entry(), "NEE", 75, TODAY, "tstop")
    assert c.cancelled == []


def test_exit_sell_other_errors_propagate_untouched():
    c = _Stub(fail_first=[requests.HTTPError(response=_Resp(422, {"code": 42210000}))])
    with pytest.raises(requests.HTTPError):
        handler._exit_sell(c, _entry(), "NEE", 75, TODAY, "tstop")
    assert c.cancelled == []


def test_time_stop_goes_through_after_clearing_hold(monkeypatch):
    store = {}
    monkeypatch.setattr(trades_mod, "read_json_blob", lambda c, n: store.get((c, n)))
    monkeypatch.setattr(trades_mod, "write_json_blob", lambda c, n, o: store.__setitem__((c, n), o))
    monkeypatch.setattr(handler, "_record_trade_history", lambda *a, **k: None)
    c = _Stub(fail_first=[_qty_403(["29a492d3"])],
              orders={"29a492d3": {"id": "29a492d3", "client_order_id": "FLEXC-x"}},
              activities=[{"symbol": "NEE", "side": "buy", "qty": "75", "price": "77.25",
                           "transaction_time": "2026-10-09T14:31:00Z"}])
    ledger = {"NEE": _entry(order_ids=[])}
    decisions = {"orders_suppressed": [], "orders_issued": []}
    handler._act_on_exit(c, ledger, "NEE", {"next_action": "time_stop", "scale_out_qty": 75},
                         TODAY, decisions, [])
    assert "NEE" not in ledger
    assert decisions["orders_suppressed"] == []
    assert [o["kind"] for o in decisions["orders_issued"]] == ["time_stop"]


# --- fix 2: STEP 0 unconfirmed closes --------------------------------------------

def test_close_evidence():
    buy = {"symbol": "NEE", "side": "buy", "qty": "75", "price": "77.25", "transaction_time": "2026-10-09"}
    sell = {"symbol": "NEE", "side": "sell", "qty": "75", "price": "80", "transaction_time": "2026-11-09"}
    assert handler._broker_close_evidence(_Stub(activities=[buy]), _entry(), "NEE")[1] is False
    assert handler._broker_close_evidence(_Stub(activities=[buy, sell]), _entry(), "NEE")[1] is True
    assert handler._broker_close_evidence(_Stub(activities_fail=True), _entry(), "NEE") == (None, False)


@pytest.fixture
def tick(monkeypatch):
    """run_flex_intraday wired to in-memory state; the clock is closed, so the
    tick ends right after STEP 0 (exactly the 2026-11-04 16:00 ET tick)."""
    state = {"ledger": {}, "written": [], "history": [], "store": {}}
    monkeypatch.setattr(handler, "load_secrets", lambda: {"AlpacaApiKey": "k", "AlpacaApiSecret": "s"})
    monkeypatch.setattr(handler, "read_ledger", lambda: state["ledger"])
    monkeypatch.setattr(handler, "write_ledger", lambda led: state["written"].append(dict(led)))
    monkeypatch.setattr(handler, "_persist", lambda *a, **k: None)
    monkeypatch.setattr(handler, "_record_trade_history",
                        lambda *a, **k: state["history"].append((a, k)))
    store = state["store"]
    monkeypatch.setattr(trades_mod, "read_json_blob", lambda c, n: store.get((c, n)))
    monkeypatch.setattr(trades_mod, "write_json_blob", lambda c, n, o: store.__setitem__((c, n), o))

    def run(client, ledger, date_str=TODAY):
        state["ledger"] = ledger
        monkeypatch.setattr(handler, "AlpacaClient", lambda **kw: client)
        return handler.run_flex_intraday(date_str)
    state["run"] = run
    return state


def test_broker_read_failure_skips_tick_and_keeps_ledger(tick):
    out = tick["run"](_Stub(read_fails=True), {"NEE": _entry()})
    assert out["status"] == "broker_read_failed"
    assert tick["written"] == []                       # ledger untouched
    assert trades_mod.read_closed_trades() == []


def test_missing_position_without_sell_fill_is_kept_not_closed(tick):
    """The NEE 2026-11-04 post-close tick, replayed: no position, no sell fill."""
    c = _Stub(positions=[], activities=[
        {"symbol": "NEE", "side": "buy", "qty": "75", "price": "77.25", "transaction_time": "2026-10-09"}],
        open_orders=[{"id": "own-stop", "symbol": "NEE", "side": "sell", "type": "stop",
                      "client_order_id": "FLEXC-x"}])
    out = tick["run"](c, {"NEE": _entry()})
    assert out["reconcile"]["closed"] == []
    assert out["reconcile"]["close_unconfirmed"] == [{"symbol": "NEE", "since": TODAY}]
    assert tick["written"][-1]["NEE"]["close_unconfirmed_since"] == TODAY
    assert trades_mod.read_closed_trades() == []        # no blank "Stop hit" row
    assert c.cancelled == []                            # its stop is not swept as an orphan


def test_missing_position_with_sell_fill_closes_as_stop_fill(tick):
    c = _Stub(positions=[], activities=[
        {"symbol": "NEE", "side": "buy", "qty": "75", "price": "77.25", "transaction_time": "2026-10-09"},
        {"symbol": "NEE", "side": "sell", "qty": "75", "price": "74.00", "transaction_time": "2026-11-04"}])
    out = tick["run"](c, {"NEE": _entry()})
    assert out["reconcile"]["closed"] == ["NEE"]
    trades = trades_mod.read_closed_trades()
    assert len(trades) == 1 and trades[0]["exit_reason"] == "stop_fill"
    assert trades[0]["pnl_usd"] is not None
    assert "NEE" not in tick["written"][-1]


def test_unconfirmed_past_grace_closes_honestly_labelled(tick):
    c = _Stub(positions=[], activities=[
        {"symbol": "NEE", "side": "buy", "qty": "75", "price": "77.25", "transaction_time": "2026-10-09"}])
    out = tick["run"](c, {"NEE": _entry(close_unconfirmed_since="2026-11-04")}, date_str="2026-11-12")
    assert out["reconcile"]["closed"] == ["NEE"]
    assert trades_mod.read_closed_trades()[0]["exit_reason"] == "closed_unconfirmed"


def test_reconcile_clears_flag_when_position_is_visible_again():
    ledger = {"NEE": _entry(close_unconfirmed_since="2026-11-04")}
    new, exits, _, _ = reconcile_ledger(ledger, [{"symbol": "NEE", "qty": "75"}], [])
    assert exits == []
    assert "close_unconfirmed_since" not in new["NEE"]
