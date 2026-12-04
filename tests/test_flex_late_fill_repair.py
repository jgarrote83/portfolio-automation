"""2026-11-30 NEE fix — fill-less closes are repaired from later broker sells.

Run: PYTHONPATH=src pytest tests/test_flex_late_fill_repair.py
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import flex.handler as handler  # noqa: E402
import flex.trades as trades_mod  # noqa: E402


def _nee_record(**kw):
    """The live 2026-11-04 NEE record's shape: Stop hit, no fills, no P&L."""
    r = {
        "trade_id": "FLEX-2026-10-09-NEE-x", "symbol": "NEE", "entry_date": "2026-10-09",
        "entry_price": 77.25, "qty_initial": 75, "initial_stop": 74.0, "risk_per_share": 3.25,
        "fills": [], "closed_date": "2026-11-04", "exit_reason": "stop_fill",
        "pnl_usd": None, "pnl_unavailable_reason": "no_fills_recorded",
    }
    r.update(kw)
    return r


def _sell(date, qty, price):
    return {"date": date, "qty": qty, "price": price}


def test_repairs_from_later_sale():
    out = trades_mod.attribute_late_sells(_nee_record(), [_sell("2026-11-09", 75, 80.0)], 0.0, "2026-12-04")
    assert out["exit_reason"] == "late_fill"
    assert out["closed_date"] == "2026-11-09"
    assert out["pnl_usd"] == round((80.0 - 77.25) * 75, 2)
    assert out["original_exit_reason"] == "stop_fill" and out["original_closed_date"] == "2026-11-04"
    assert out["trade_id"] == "FLEX-2026-10-09-NEE-x"


def test_not_repaired_while_broker_still_holds_shares():
    assert trades_mod.attribute_late_sells(_nee_record(), [_sell("2026-11-09", 75, 80.0)], 75.0, "x") is None


def test_not_repaired_until_sells_cover_full_qty():
    assert trades_mod.attribute_late_sells(_nee_record(), [_sell("2026-11-09", 40, 80.0)], 0.0, "x") is None


def test_ignores_sells_before_entry_and_after_a_later_entry():
    sells = [_sell("2026-10-08", 75, 77.09),          # the PREVIOUS NEE trade's exit
             _sell("2026-11-09", 75, 80.0),
             _sell("2026-11-20", 75, 90.0)]           # belongs to a later re-entry
    out = trades_mod.attribute_late_sells(_nee_record(), sells, 0.0, "x", later_entry_date="2026-11-15")
    assert [f["date"] for f in out["fills"]] == ["2026-11-09"]


def test_split_sale_and_oversell_trimmed_to_trade_qty():
    out = trades_mod.attribute_late_sells(
        _nee_record(), [_sell("2026-11-09", 50, 80.0), _sell("2026-11-10", 100, 82.0)], 0.0, "x")
    assert [f["qty"] for f in out["fills"]] == [50, 25]
    assert out["pnl_usd"] == round(50 * 80 + 25 * 82 - 75 * 77.25, 2)


def test_already_repaired_or_priced_records_untouched():
    assert not trades_mod.needs_late_fill_repair(_nee_record(late_fill_repaired_at="2026-12-04"))
    assert not trades_mod.needs_late_fill_repair(_nee_record(fills=[{"qty": 75, "price": 77.09}], pnl_usd=-1.5,
                                                              pnl_unavailable_reason=None))


class _Stub:
    def __init__(self, activities, fail=False):
        self.activities, self.fail, self.calls = activities, fail, 0

    def get_activities(self, activity_type="FILL", after=None, until=None, page_size=100):
        self.calls += 1
        if self.fail:
            raise RuntimeError("down")
        return self.activities


@pytest.fixture
def store(monkeypatch):
    s = {}
    monkeypatch.setattr(trades_mod, "read_json_blob", lambda c, n: s.get((c, n)))
    monkeypatch.setattr(trades_mod, "write_json_blob", lambda c, n, o: s.__setitem__((c, n), o))
    return s


def test_handler_repairs_record_in_place(store):
    good = _nee_record(trade_id="FLEX-2026-10-07-NEE-y", entry_date="2026-10-07", closed_date="2026-10-08",
                       fills=[{"date": "2026-10-08", "qty": 75, "price": 77.09}], pnl_usd=-1.5,
                       pnl_unavailable_reason=None)
    trades_mod.write_closed_trades([good, _nee_record()])
    client = _Stub([{"symbol": "NEE", "side": "sell", "qty": "75", "price": "77.09", "transaction_time": "2026-10-08T15:00Z"},
                    {"symbol": "NEE", "side": "sell", "qty": "75", "price": "80.00", "transaction_time": "2026-11-09T14:36Z"}])
    decisions = {}
    handler._repair_late_fills(client, [], {}, "2026-12-04", decisions)
    trades = trades_mod.read_closed_trades()
    assert trades[0] == good                                       # untouched
    assert trades[1]["exit_reason"] == "late_fill" and trades[1]["fills"][0]["date"] == "2026-11-09"
    assert decisions["late_fills_repaired"][0]["symbol"] == "NEE"
    # idempotent: a second tick finds nothing to do and makes no broker call
    client.calls = 0
    handler._repair_late_fills(client, [], {}, "2026-12-04", {})
    assert client.calls == 0


def test_handler_failure_is_non_fatal(store):
    trades_mod.write_closed_trades([_nee_record()])
    handler._repair_late_fills(_Stub([], fail=True), [], {}, "2026-12-04", {})
    assert trades_mod.read_closed_trades()[0]["exit_reason"] == "stop_fill"
