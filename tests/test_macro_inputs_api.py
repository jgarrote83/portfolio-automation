"""web/api/function_app.py's `_attach_macro_inputs` — the Performance tab's Data-Freshness table.

Same contract as `_attach_quadrant_accountability`: an absent/malformed block degrades
`macro_inputs` to `{"available": False}` and never raises; present data is echoed, never
re-derived (GDPNow's as-of date in particular must come from the `freshness` block as-is).

Run: PYTHONPATH=src;web/api pytest tests/test_macro_inputs_api.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "web", "api"))

import function_app  # noqa: E402


def _snap(**overrides) -> dict:
    snap = {
        "freshness": {"available": True, "series": {
            "GDPNOW": {"value": 2.31, "as_of": "2026-11-25", "days_stale": 2, "stale": False,
                       "convention": "vintage_date", "threshold_days": 7},
            "PCEPILFE": {"value": 127.4, "as_of": "2026-09-01", "days_stale": 87, "stale": True,
                         "convention": "observation_date", "threshold_days": 45},
        }},
        "series_deltas": {"available": True, "prior_date": "2026-11-26", "series": {
            "GDPNOW": {"prior_value": 2.10, "delta": 0.21, "new_print": True},
        }},
        "macro": {"series_meta": {"PCEPILFE": {"name": "Core PCE Price Index (ex food & energy)", "unit": "index"}}},
        "growth_axis": {"direction": "rising", "confidence": "high", "confidence_damped": 1.0,
                        "gdpnow_trajectory": [1, 2, 3]},
        "policy_axis": {"stance": "dovish"},
    }
    snap.update(overrides)
    return snap


def _row(payload, sid):
    return next(r for r in payload["macro_inputs"]["series"] if r["id"] == sid)


def test_echoes_freshness_verbatim():
    payload = {}
    function_app._attach_macro_inputs(payload, _snap())
    mi = payload["macro_inputs"]
    assert mi["available"] is True
    assert mi["prior_date"] == "2026-11-26"
    g = _row(payload, "GDPNOW")
    assert (g["value"], g["as_of"], g["days_stale"], g["stale"], g["convention"], g["threshold_days"]) == \
        (2.31, "2026-11-25", 2, False, "vintage_date", 7)
    assert (g["prior_value"], g["delta"], g["new_print"]) == (2.10, 0.21, True)


def test_name_unit_from_meta_and_missing_delta_is_none():
    payload = {}
    function_app._attach_macro_inputs(payload, _snap())
    p = _row(payload, "PCEPILFE")
    assert p["name"].startswith("Core PCE")
    assert p["unit"] == "index"
    assert p["stale"] is True
    assert p["prior_value"] is None and p["delta"] is None and p["new_print"] is None


def test_axes_reduced_to_summary_fields():
    payload = {}
    function_app._attach_macro_inputs(payload, _snap())
    axes = payload["macro_inputs"]["axes"]
    assert axes["growth_axis"] == {"direction": "rising", "confidence": "high", "confidence_damped": 1.0}
    assert axes["policy_axis"] == {"stance": "dovish"}
    assert "inflation_axis" not in axes


def test_deltas_unavailable_still_attaches_table():
    payload = {}
    function_app._attach_macro_inputs(payload, _snap(series_deltas={"available": False, "reason": "x"}))
    assert payload["macro_inputs"]["available"] is True
    assert payload["macro_inputs"]["prior_date"] is None
    assert _row(payload, "GDPNOW")["delta"] is None


def test_absent_or_unavailable_freshness_degrades():
    for snap in (None, {}, {"freshness": {"available": False}}, {"freshness": {"available": True, "series": {}}},
                 {"freshness": {"available": True, "series": "garbage"}}):
        payload = {"series": [1]}
        function_app._attach_macro_inputs(payload, snap)
        assert payload["macro_inputs"] == {"available": False}
        assert payload["series"] == [1]


def test_malformed_row_skipped_not_fatal():
    payload = {}
    snap = _snap()
    snap["freshness"]["series"]["BAD"] = "not a dict"
    function_app._attach_macro_inputs(payload, snap)
    assert payload["macro_inputs"]["available"] is True
    assert all(r["id"] != "BAD" for r in payload["macro_inputs"]["series"])
