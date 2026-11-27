"""web/api/function_app.py's `_attach_quadrant_roster` — the Performance tab's quadrant -> ticker table.

Membership comes from the published quadrant_config (config `selected`) with the snapshot's
role_selection applied (auto-switched incumbent shown, flagged). Table A/B figures are echoed,
never re-summed. Anything missing degrades, never raises.

Run: PYTHONPATH=src;web/api pytest tests/test_quadrant_roster_api.py
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "web", "api"))

import function_app  # noqa: E402


def _payload():
    return {"quadrant_config": {"as_of": "2026-11-27", "quadrants": {
        "Q1": ["SPY", "QQQ", "SMH"], "Q2": ["XLI", "VDE"], "Q3": ["GLD", "VDE"], "Q4": ["TLT", "GLD"]}}}


def _snap(**over):
    s = {
        "role_selection": {"roles": [
            {"role_id": "us_anchor", "selected": "SPY", "effective_selected": "SPY"},
            {"role_id": "semis", "selected": "SMH", "effective_selected": "SOXX"},
            {"role_id": "energy", "selected": "VDE", "effective_selected": "VDE"},
            {"role_id": "gold", "selected": "GLD", "effective_selected": "GLD"},
        ]},
        "quadrant_allocation": {"available": True, "buckets": {"Q1": 10.0, "Q4": 40.5, "cash_sleeve": 30.0, "intl": 5.0}},
        "reference_weights": {"by_quadrant": {"Q1": 12.0, "Q4": 45.0, "cash_sleeve": 25.0}},
        "functional_coverage": {"available": True, "quadrants": {
            "Q3": {"total_pct": 20.0, "names": [{"ticker": "GLD", "pct": 12.0}, {"ticker": "VDE", "pct": 8.0}]},
            "Q4": {"total_pct": 52.5, "names": [{"ticker": "GLD", "pct": 12.0}, {"ticker": "TLT", "pct": 40.5}]},
        }},
    }
    s.update(over)
    return s


def _m(p, q, t):
    return next(m for m in p["quadrant_roster"]["quadrants"][q]["members"] if m["ticker"] == t)


def test_effective_incumbent_replaces_config_pick():
    p = _payload()
    function_app._attach_quadrant_roster(p, _snap())
    qr = p["quadrant_roster"]
    assert qr["available"] is True and qr["roster_basis"] == "effective"
    soxx = _m(p, "Q1", "SOXX")
    assert soxx["switched_from"] == "SMH" and soxx["role"] == "semis"
    assert all(m["ticker"] != "SMH" for m in qr["quadrants"]["Q1"]["members"])
    assert _m(p, "Q1", "SPY")["switched_from"] is None


def test_figures_echoed_and_held_pct_per_quadrant():
    p = _payload()
    function_app._attach_quadrant_roster(p, _snap())
    q4 = p["quadrant_roster"]["quadrants"]["Q4"]
    assert (q4["current_pct"], q4["reference_pct"], q4["coverage_pct"]) == (40.5, 45.0, 52.5)
    assert _m(p, "Q4", "TLT")["held_pct"] == 40.5
    assert _m(p, "Q2", "VDE")["held_pct"] is None  # Q2 coverage block absent -> None, not borrowed from Q3
    assert _m(p, "Q3", "VDE")["held_pct"] == 8.0
    q2 = p["quadrant_roster"]["quadrants"]["Q2"]
    assert q2["current_pct"] is None and q2["coverage_pct"] is None


def test_extras_rows():
    p = _payload()
    function_app._attach_quadrant_roster(p, _snap())
    ex = p["quadrant_roster"]["extras"]
    assert ex["cash_sleeve"]["current_pct"] == 30.0 and ex["cash_sleeve"]["reference_pct"] == 25.0
    assert ex["intl"]["current_pct"] == 5.0 and ex["intl"]["reference_pct"] is None


def test_no_role_selection_falls_back_to_config():
    p = _payload()
    function_app._attach_quadrant_roster(p, _snap(role_selection=None))
    qr = p["quadrant_roster"]
    assert qr["roster_basis"] == "config"
    assert [m["ticker"] for m in qr["quadrants"]["Q1"]["members"]] == ["SPY", "QQQ", "SMH"]


def test_degrades_without_config_or_on_garbage():
    for payload, snap in (({}, _snap()), ({"quadrant_config": {"quadrants": {}}}, _snap()),
                          ({"quadrant_config": {"quadrants": "x"}}, None)):
        function_app._attach_quadrant_roster(payload, snap)
        assert payload["quadrant_roster"] == {"available": False}


def test_dict_shaped_bucket_values_accepted():
    p = _payload()
    snap = _snap(reference_weights={"by_quadrant": {"Q1": {"total_pct": 7.5}}})
    function_app._attach_quadrant_roster(p, snap)
    assert p["quadrant_roster"]["quadrants"]["Q1"]["reference_pct"] == 7.5
