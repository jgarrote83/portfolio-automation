"""web/api/function_app.py `_learning_feedback_payload` — the Improvement tab's daily-feedback + grades data.

Run: PYTHONPATH=src;web/api pytest tests/test_learning_feedback_api.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "web", "api"))

import function_app  # noqa: E402


def _amd(rk, recommended_at, status="", **kw):
    r = {"PartitionKey": recommended_at[:7], "RowKey": rk, "layer": "amendment", "proposal_id": rk[4:],
         "recommended_at": recommended_at, "review_by": "2027-01-02", "outcome_status": status,
         "falsifier_check": json.dumps({"metric": "track_record.horizons.30d.hit_rate", "comparator": "lt", "threshold": 0.5})}
    r.update(kw)
    return r


def test_blocks_echoed_and_non_dict_blocks_nulled():
    snap = {"performance": {"excess_vs_spy_pp": -1.0}, "track_record": "garbage", "override_record": {"sample_size": 0}}
    p = function_app._learning_feedback_payload(snap, "2026-11-26", [])
    assert p["as_of"] == "2026-11-26"
    assert p["performance"] == {"excess_vs_spy_pp": -1.0}
    assert p["track_record"] is None and p["quadrant_performance"] is None
    assert p["amendments"] == [] and p["amendment_grades"]["applied"] == 0


def test_amendments_parsed_sorted_and_counted():
    rows = [
        _amd("AMD-AMD-2026-12-05", "2026-12-05", "resolved_correct", grade_note="ok"),
        _amd("AMD-AMD-2027-01-02", "2027-01-02", "resolved_wrong"),
        _amd("AMD-AMD-2026-11-07", "2026-11-07", "ungradable", falsifier_check=""),
        _amd("AMD-AMD-2027-02-06", "2027-02-06"),
        {"RowKey": "OV-1", "layer": "override", "outcome_status": "resolved_wrong"},
    ]
    p = function_app._learning_feedback_payload({}, None, rows)
    assert [a["id"] for a in p["amendments"]] == [
        "AMD-AMD-2027-02-06", "AMD-AMD-2027-01-02", "AMD-AMD-2026-12-05", "AMD-AMD-2026-11-07"]
    assert p["amendments"][1]["falsifier_check"]["comparator"] == "lt"  # JSON string decoded
    assert p["amendment_grades"] == {"applied": 4, "graded": 2, "passed": 1, "failed": 1, "ungradable": 1}


def test_none_snapshot_is_safe():
    p = function_app._learning_feedback_payload(None, None, None)
    assert p["performance"] is None and p["amendments"] == []
