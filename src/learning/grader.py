"""Mechanical amendment grader — the Learning Loop grading itself (spec §9, FOLLOWUPS #38).

Every merged class 1-2 amendment has an OverrideHistory row (layer ``amendment``) written by web/api with its
``falsifier_check`` and ``review_by``. Once ``review_by`` has passed, the collector's daily run calls
``stamp_amendment_outcomes`` with that day's freshly built snapshot; it reads the check's metric from the
snapshot and stamps the row, so the next monthly cycle's bundle (which already carries every OverrideHistory
layer) sees the grade and the forced re-review (§9) is backed by a number, not only judgment:

- ``resolved_correct`` — falsifier did not fire (the amendment passed its own test)
- ``resolved_wrong``   — falsifier fired (the reviewer must revert or explicitly re-justify it)
- ``ungradable``       — no falsifier_check (pre-2026-11-27 amendment), or the metric never resolved within
  ``_GRACE_DAYS`` of review_by (a block can be unavailable for a day; that alone must not fail a grade)

The grade is evaluated on the first collector run ON OR AFTER review_by — never earlier — and is write-once.
"""
from __future__ import annotations

import json
import logging
from datetime import date

from learning.metrics import describe, falsifier_fired, resolve_metric

logger = logging.getLogger(__name__)

_GRACE_DAYS = 7


def _parse_check(row: dict):
    raw = row.get("falsifier_check")
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            v = json.loads(raw)
            return v if isinstance(v, dict) else None
        except ValueError:
            return None
    return None


def grade_amendment(row: dict, snapshot: dict, today: date) -> dict | None:
    """The fields to stamp onto one amendment row, or None when it is not due / already graded / should be
    retried tomorrow. Pure."""
    if row.get("layer") != "amendment" or row.get("outcome_status"):
        return None
    try:
        review_by = date.fromisoformat(str(row.get("review_by") or "")[:10])
    except ValueError:
        return {"outcome_status": "ungradable", "grade_note": "review_by missing or not a date",
                "graded_at": today.isoformat()}
    if today < review_by:
        return None
    check = _parse_check(row)
    if not check or not check.get("metric") or check.get("comparator") not in ("lt", "lte", "gt", "gte"):
        return {"outcome_status": "ungradable", "resolved_correct": None,
                "grade_note": "no structured falsifier_check (free-text falsifier only); human re-review decides",
                "graded_at": today.isoformat()}
    value = resolve_metric(snapshot, check["metric"])
    if value is None:
        if (today - review_by).days < _GRACE_DAYS:
            return None  # retry on the next run
        return {"outcome_status": "ungradable", "resolved_correct": None,
                "grade_note": f"{check['metric']} did not resolve within {_GRACE_DAYS} days of review_by",
                "graded_at": today.isoformat()}
    fired = falsifier_fired(check, value)
    baseline = check.get("baseline")
    return {
        "outcome_status": "resolved_wrong" if fired else "resolved_correct",
        "resolved_correct": not fired,
        "metric_value": value,
        "metric_baseline": baseline if isinstance(baseline, (int, float)) else None,
        "grade_note": f"{describe(check)}; observed {value}" + (f" (baseline {baseline})" if baseline is not None else ""),
        "graded_at": today.isoformat(),
    }


def stamp_amendment_outcomes(snapshot: dict, today: date, query, upsert) -> int:
    """Grade every due amendment row. ``query(table, filter)`` / ``upsert(table, entity)`` are
    shared.storage.query_entities / upsert_entity (injected so this stays testable). Returns rows stamped.
    Never raises for a single bad row."""
    rows = query("OverrideHistory", "layer eq 'amendment'")
    stamped = 0
    for row in rows:
        try:
            fields = grade_amendment(row, snapshot, today)
        except Exception:  # noqa: BLE001
            logger.exception("amendment grader: row %s failed to grade", row.get("RowKey"))
            continue
        if not fields:
            continue
        upsert("OverrideHistory", {"PartitionKey": row["PartitionKey"], "RowKey": row["RowKey"], **fields})
        stamped += 1
        logger.info("amendment %s graded %s", row.get("RowKey"), fields["outcome_status"])
    return stamped
