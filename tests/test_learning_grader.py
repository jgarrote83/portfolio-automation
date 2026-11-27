"""FOLLOWUPS #38 (2026-11-27) — the Learning Loop grading its own amendments.

learning.metrics (menu + resolution + validation), learning.schema's falsifier_check rule, and
learning.grader (the collector's daily stamp at review_by).

Run: PYTHONPATH=src pytest tests/test_learning_grader.py
"""
import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from learning import grader, metrics  # noqa: E402
from learning.schema import validate_cycle_output  # noqa: E402

SNAP = {
    "performance": {"available": True, "days_live": 180, "excess_vs_spy_pp": -1.2,
                    "rolling": {"30d": {"account_pct": 0.5, "spy_pct": 1.1, "excess_pp": -0.6}}},
    "track_record": {"sample_size": 40, "horizons": {"30d": {"n": 40, "hit_rate": 0.45}},
                     "by_layer": {"core": {"n": 30, "hit_rate": 0.5}}},
    "override_record": {"overall": {"n": 12, "win_rate": 0.58, "avg_excess_pp": 0.3}},
    "quadrant_performance": {"available": False, "buckets": {"Q1": {"excess_30d_pp": 2.0}}},
    "prices": {"SPY": {"c": 600}},
}


# --- metrics ---------------------------------------------------------------------------------------

def test_menu_lists_numeric_leaves_under_roots_only():
    menu = metrics.gradable_metrics(SNAP)
    assert menu["track_record.horizons.30d.hit_rate"] == 0.45
    assert menu["performance.rolling.30d.excess_pp"] == -0.6
    assert menu["override_record.overall.win_rate"] == 0.58
    assert not any(k.startswith("prices") for k in menu)
    assert "performance.days_live" not in menu and "track_record.sample_size" not in menu  # excluded leaves
    assert not any(k.startswith("quadrant_performance") for k in menu)  # available: False block skipped


def test_resolve_metric():
    assert metrics.resolve_metric(SNAP, "track_record.by_layer.core.hit_rate") == 0.5
    assert metrics.resolve_metric(SNAP, "track_record.by_layer.flex.hit_rate") is None
    assert metrics.resolve_metric(SNAP, "prices.SPY.c") is None  # outside roots
    assert metrics.resolve_metric(SNAP, "performance.rolling") is None  # not numeric


def test_check_errors():
    menu = metrics.gradable_metrics(SNAP)
    ok = {"metric": "track_record.horizons.30d.hit_rate", "comparator": "lt", "threshold": 0.5, "baseline": 0.45}
    assert metrics.check_errors(ok, menu) == []
    assert metrics.check_errors({**ok, "metric": "track_record.by_layer.flex.hit_rate"}, menu)  # not on menu
    assert metrics.check_errors({**ok, "comparator": "below"}, menu)
    assert metrics.check_errors({**ok, "threshold": "0.5"}, menu)
    assert metrics.check_errors("free text", menu)
    assert metrics.check_errors({**ok, "metric": "track_record.by_layer.flex.hit_rate"}) == []  # no menu: structure only


# --- schema ----------------------------------------------------------------------------------------

_BASE = "line one\nline two\n"
_DIFF = "--- a/src/config/risk-limits.json\n+++ b/src/config/risk-limits.json\n@@ -1,2 +1,2 @@\n-line one\n+line ONE\n line two\n"


def _doc(**prop):
    p = {"id": "AMD-2026-12-05", "class": 1, "title": "t", "change_summary": "cs", "data_summary": "ds n=12",
         "target_file": "src/config/risk-limits.json", "diff": _DIFF, "evidence": ["x"], "evidence_n": 12,
         "expected_effect": "e", "falsifier": "f", "review_by": "2027-01-02"}
    p.update(prop)
    return json.dumps({"narrative": "n", "mode": "full", "proposals": [p]})


def _validate(doc, menu):
    return validate_cycle_output(doc, {"src/config/risk-limits.json": _BASE}, gradable_metrics=menu)


def test_class1_requires_check_when_menu_given():
    menu = metrics.gradable_metrics(SNAP)
    res = _validate(_doc(), menu)
    assert not res["valid"] and any("falsifier_check" in e for e in res["errors"])
    chk = {"metric": "track_record.horizons.30d.hit_rate", "comparator": "lt", "threshold": 0.5, "baseline": 0.45}
    assert _validate(_doc(falsifier_check=chk), menu)["valid"]


def test_check_metric_must_be_on_menu():
    menu = metrics.gradable_metrics(SNAP)
    chk = {"metric": "track_record.by_layer.flex.hit_rate", "comparator": "lt", "threshold": 0.5}
    res = _validate(_doc(falsifier_check=chk), menu)
    assert not res["valid"] and any("menu" in e for e in res["errors"])


def test_revert_exempt_and_legacy_callers_unaffected():
    menu = metrics.gradable_metrics(SNAP)
    res = _validate(_doc(is_revert=True, re_review_of="AMD-2026-09-05"), menu)
    assert not any("falsifier_check" in e for e in res["errors"]), res["errors"]
    # without a menu (legacy caller) a missing check is not an error
    assert validate_cycle_output(_doc(), {"src/config/risk-limits.json": _BASE})["valid"]


def test_class0_needs_no_check():
    menu = metrics.gradable_metrics(SNAP)
    doc = json.dumps({"narrative": "n", "mode": "full", "proposals": [
        {"id": "AMD-2026-12-05", "class": 0, "title": "t", "change_summary": "cs", "data_summary": "ds n=1",
         "evidence": [], "expected_effect": "e", "falsifier": "f", "review_by": "2027-01-02"}]})
    assert _validate(doc, menu)["valid"]


# --- grader ----------------------------------------------------------------------------------------

def _row(**kw):
    r = {"PartitionKey": "2026-12", "RowKey": "AMD-AMD-2026-12-05", "layer": "amendment",
         "review_by": "2027-01-02", "outcome_status": "",
         "falsifier_check": json.dumps({"metric": "track_record.horizons.30d.hit_rate", "comparator": "lt",
                                        "threshold": 0.5, "baseline": 0.42})}
    r.update(kw)
    return r


def test_not_graded_before_review_by():
    assert grader.grade_amendment(_row(), SNAP, date(2027, 1, 1)) is None


def test_fired_falsifier_grades_wrong():
    g = grader.grade_amendment(_row(), SNAP, date(2027, 1, 2))  # 0.45 < 0.5 -> fired
    assert g["outcome_status"] == "resolved_wrong" and g["resolved_correct"] is False
    assert g["metric_value"] == 0.45 and g["metric_baseline"] == 0.42 and "observed 0.45" in g["grade_note"]


def test_unfired_falsifier_grades_correct():
    chk = json.dumps({"metric": "track_record.horizons.30d.hit_rate", "comparator": "lt", "threshold": 0.4})
    g = grader.grade_amendment(_row(falsifier_check=chk), SNAP, date(2027, 1, 5))
    assert g["outcome_status"] == "resolved_correct" and g["resolved_correct"] is True


def test_missing_metric_retries_then_ungradable():
    chk = json.dumps({"metric": "track_record.by_layer.flex.hit_rate", "comparator": "lt", "threshold": 0.4})
    assert grader.grade_amendment(_row(falsifier_check=chk), SNAP, date(2027, 1, 4)) is None
    g = grader.grade_amendment(_row(falsifier_check=chk), SNAP, date(2027, 1, 9))
    assert g["outcome_status"] == "ungradable"


def test_no_check_is_ungradable_and_already_graded_skipped():
    assert grader.grade_amendment(_row(falsifier_check=""), SNAP, date(2027, 1, 2))["outcome_status"] == "ungradable"
    assert grader.grade_amendment(_row(outcome_status="resolved_correct"), SNAP, date(2027, 2, 1)) is None
    assert grader.grade_amendment(_row(layer="override"), SNAP, date(2027, 2, 1)) is None


def test_stamp_writes_merge_rows_and_counts():
    rows = [_row(), _row(RowKey="AMD-future", review_by="2099-01-01"), _row(RowKey="AMD-bad", review_by="soon")]
    written = []
    n = grader.stamp_amendment_outcomes(SNAP, date(2027, 1, 2), lambda t, f: rows,
                                        lambda t, e: written.append((t, e)))
    assert n == 2
    assert {e["RowKey"] for _, e in written} == {"AMD-AMD-2026-12-05", "AMD-bad"}
    assert all(t == "OverrideHistory" and set(e) >= {"PartitionKey", "RowKey", "outcome_status"} for t, e in written)
