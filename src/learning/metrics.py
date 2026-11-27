"""Gradable metrics for the Learning Loop's meta-loop (spec §9, FOLLOWUPS #38).

An amendment is only self-improving if something checks, at its `review_by` date, whether it did what it
claimed. The v1 `falsifier` was free text, so nothing could grade it. A class 1-2 proposal now also carries
a structured ``falsifier_check``::

    {"metric": "track_record.horizons.30d.hit_rate", "comparator": "lt", "threshold": 0.5,
     "baseline": 0.42}

meaning "the amendment FAILED if, at review_by, track_record.horizons.30d.hit_rate < 0.5". ``metric`` is a
dotted path into the daily snapshot, restricted to the feedback blocks the collector already computes every
day (``METRIC_ROOTS``), and it must resolve to a number in the latest snapshot when the proposal is made --
the reviewer is handed that menu (``gradable_metrics``) with current values, which become the baseline.

Pure functions only (no I/O): used by learning.bundle (menu), learning.schema (validation) and
learning.grader (the daily stamp).
"""
from __future__ import annotations

METRIC_ROOTS = ("performance", "track_record", "override_record", "quadrant_performance")
COMPARATORS = {
    "lt": lambda v, t: v < t,
    "lte": lambda v, t: v <= t,
    "gt": lambda v, t: v > t,
    "gte": lambda v, t: v >= t,
}
COMPARATOR_WORDS = {"lt": "<", "lte": "≤", "gt": ">", "gte": "≥"}
# Leaves that are numeric but are not outcomes to test against (dates as numbers, config echoes, counts that
# only ever grow). Excluded from the menu so a falsifier can't be "trade count < 500".
_EXCLUDED_LEAVES = ("days_live", "sample_size", "trailing_window_sessions", "fill_count")
_MAX_MENU = 400


def _is_num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _walk(prefix: str, node, out: dict) -> None:
    if len(out) >= _MAX_MENU:
        return
    if _is_num(node):
        if prefix.rsplit(".", 1)[-1] not in _EXCLUDED_LEAVES:
            out[prefix] = node
        return
    if isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str) and k and "." not in k:
                _walk(f"{prefix}.{k}", v, out)


def gradable_metrics(snapshot: dict | None) -> dict[str, float]:
    """{dotted_path: current numeric value} for every numeric leaf under METRIC_ROOTS. Lists are not
    descended (their order is not stable, so a path into one would not mean the same thing next month)."""
    out: dict[str, float] = {}
    for root in METRIC_ROOTS:
        block = (snapshot or {}).get(root)
        if isinstance(block, dict) and block.get("available", True) is not False:
            _walk(root, block, out)
    return out


def resolve_metric(snapshot: dict | None, path: str):
    """The numeric value at ``path`` in ``snapshot``, or None (missing / non-numeric / outside roots)."""
    if not isinstance(path, str) or path.split(".", 1)[0] not in METRIC_ROOTS:
        return None
    node = snapshot or {}
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node if _is_num(node) else None


def check_errors(check, menu: dict | None = None) -> list[str]:
    """Structural validation of a falsifier_check. With ``menu`` (the bundle's gradable_metrics), the metric
    must also be one that resolves today."""
    if not isinstance(check, dict):
        return ["falsifier_check must be an object {metric, comparator, threshold}"]
    errs = []
    metric = check.get("metric")
    if not isinstance(metric, str) or metric.split(".", 1)[0] not in METRIC_ROOTS:
        errs.append(f"falsifier_check.metric must be a dotted path under one of {METRIC_ROOTS}")
    elif menu is not None and metric not in menu:
        errs.append(f"falsifier_check.metric {metric!r} is not in this cycle's gradable_metrics menu")
    if check.get("comparator") not in COMPARATORS:
        errs.append(f"falsifier_check.comparator must be one of {sorted(COMPARATORS)}")
    if not _is_num(check.get("threshold")):
        errs.append("falsifier_check.threshold must be a number")
    if "baseline" in check and check["baseline"] is not None and not _is_num(check["baseline"]):
        errs.append("falsifier_check.baseline must be a number when given")
    return errs


def falsifier_fired(check: dict, value: float) -> bool:
    """True when the amendment failed its own test (``value <comparator> threshold``)."""
    return bool(COMPARATORS[check["comparator"]](value, check["threshold"]))


def describe(check: dict | None) -> str:
    if not isinstance(check, dict) or not check.get("metric"):
        return ""
    return f"fails if {check['metric']} {COMPARATOR_WORDS.get(check.get('comparator'), '?')} {check.get('threshold')}"
