"""Learning Loop v1.0 — reviewer input bundle builder (spec §5).

Assembles the monthly reviewer's input bundle: daily reports, capture-fine
TradeHistory rows, all-layer OverrideHistory, live config fetched from GitHub
raw at master HEAD (NOT the deployed function package — a proposal diff must
apply to master, not to whatever the package was built from), open FOLLOWUPS
items, prior learning-cycle history, and the latest snapshot's performance
blocks.

Kept out of `src/collector/` deliberately (spec §5: "not the collector — keep
the daily path untouched"). Pure where possible: `_fit_reports_to_budget` and
`_split_followups_open` are pure functions over already-fetched text so they
are unit-testable without any Azure/network mocking; the I/O lives in thin
wrapper functions (`_fetch_*`) that `build_bundle` composes.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import date, timedelta

import requests

from shared.storage import (
    list_blob_names,
    list_snapshot_dates,
    query_entities,
    read_blob_bytes,
    read_json_blob,
    read_snapshot,
)

logger = logging.getLogger(__name__)

from learning.metrics import gradable_metrics  # noqa: E402

_GITHUB_OWNER = "jgarrote83"
_GITHUB_REPO = "portfolio-automation"
_GITHUB_API_BASE = f"https://api.github.com/repos/{_GITHUB_OWNER}/{_GITHUB_REPO}"
_GITHUB_RAW_BASE = f"https://raw.githubusercontent.com/{_GITHUB_OWNER}/{_GITHUB_REPO}/master"
_GITHUB_TIMEOUT_SECONDS = 15
# GitHub token for READS (app setting, a Key Vault reference to the same `github-learning-pat` secret the SWA
# uses). Anonymous GitHub API calls are capped at 60/hour PER SOURCE IP, and func-pfauto's outbound IPs are
# shared Azure egress, so other tenants exhaust that quota: the 2026-12-05 (timer) and 2026-12-14 (manual, 3
# attempts) cycles all died at bundle_build with 429 on /commits/master before any model call. Authenticated
# calls get a per-token 5,000/hour quota. Optional: unset or rejected (401, e.g. expired PAT) falls back to
# anonymous, so a token problem is never worse than the pre-token behaviour.
_GITHUB_TOKEN_ENV = "GITHUB_READ_TOKEN"


def _github_get(url: str, session: requests.Session | None = None, accept: str | None = None) -> requests.Response:
    """GET with the read token when configured; on 401 retry once anonymously. Raises on any other HTTP error."""
    http = session or requests
    base = {"Accept": accept} if accept else {}
    token = (os.environ.get(_GITHUB_TOKEN_ENV) or "").strip()
    if token and not token.startswith("@Microsoft.KeyVault"):  # unresolved KV reference = no usable token
        resp = http.get(url, headers={**base, "Authorization": f"Bearer {token}"}, timeout=_GITHUB_TIMEOUT_SECONDS)
        if resp.status_code != 401:
            resp.raise_for_status()
            return resp
        logger.warning("learning bundle: %s rejected (401) — expired or revoked? Retrying anonymously.",
                       _GITHUB_TOKEN_ENV)
    resp = http.get(url, headers=base, timeout=_GITHUB_TIMEOUT_SECONDS)
    resp.raise_for_status()
    return resp

# Live config the reviewer reasons against — same set as the class 1-2 target-file
# allowlist (schema.py) plus FOLLOWUPS.md, which is reference-only (never a diff target).
LIVE_CONFIG_FILES = (
    "src/config/project-instructions.md",
    "src/config/risk-limits.json",
    "src/config/sleeve-roles.json",
)
# flex-candidates.json was listed here (as "config/flex-candidates.json", a path that never existed — the
# file is src/config/) until 2026-11-27. The bad path 404'd in fetch_live_config, so EVERY monthly cycle
# since launch crashed before reaching the model. Removed rather than corrected per ORB Phase 0 decision
# R6 (Flex is being retired; ORB config does not join the allowlist).
FOLLOWUPS_PATH = "FOLLOWUPS.md"

_TRAILING_REPORT_DAYS = 35
_DEFAULT_BUNDLE_MAX_TOKENS = 150_000
# Spec §5: "Estimate tokens as chars/4."
_CHARS_PER_TOKEN = 4

_OVERRIDE_HISTORY_LAYERS = (
    "override", "sleeve_switch", "intl_leader_rotation", "regime_suspect", "amendment",
)

_LEARNING_CONTAINER = "learning"
_LEARNING_PROPOSALS_TABLE = "LearningProposals"


def _estimate_tokens(text: str) -> int:
    """Spec §5's estimator: chars / 4. Never used as a real tokenizer — a
    deliberately conservative, dependency-free approximation."""
    return len(text or "") // _CHARS_PER_TOKEN


# ---------------------------------------------------------------------------
# Pure: budget truncation (unit-testable with no I/O)
# ---------------------------------------------------------------------------

def _fit_reports_to_budget(
    reports: list[tuple[str, str]], fixed_tokens: int, max_tokens: int,
) -> tuple[list[tuple[str, str]], dict]:
    """Drop the OLDEST daily reports first until the bundle fits `max_tokens`.

    `reports` is `[(date, markdown), ...]` sorted ASCENDING (oldest first) —
    the caller guarantees this ordering so "drop oldest" is simply popping
    index 0. `fixed_tokens` is the estimated cost of everything that must
    NEVER drop (TradeHistory, OverrideHistory, live config, FOLLOWUPS,
    learning history, performance blocks) — reports are the only truncatable
    section. Returns (kept_reports, stats) — stats always reflects what
    actually happened, even when nothing was dropped.
    """
    kept = list(reports)
    dropped: list[tuple[str, str]] = []

    def _total() -> int:
        return fixed_tokens + sum(_estimate_tokens(md) for _, md in kept)

    while kept and _total() > max_tokens:
        dropped.append(kept.pop(0))

    stats = {
        "fixed_tokens_est": fixed_tokens,
        "reports_total": len(reports),
        "reports_kept": len(kept),
        "reports_dropped": len(dropped),
        "dropped_dates": [d for d, _ in dropped],
        "total_tokens_est": _total(),
        "max_tokens": max_tokens,
        "over_budget": _total() > max_tokens,
    }
    return kept, stats


def _split_followups_open(text: str) -> str:
    """Everything between the `## Open` and `## Done` headings (open items
    only) — the reviewer never sees the Done section. Falls back to the full
    text if either heading is missing (fail open, not silently empty)."""
    open_idx = text.find("\n## Open")
    done_idx = text.find("\n## Done")
    if open_idx == -1 or done_idx == -1 or done_idx <= open_idx:
        return text
    return text[open_idx:done_idx].strip()


# ---------------------------------------------------------------------------
# I/O wrappers (thin — mocked out in tests)
# ---------------------------------------------------------------------------

def fetch_master_sha(session: requests.Session | None = None) -> str:
    """Current master HEAD commit SHA via the GitHub API (public repo, no auth
    needed for reads). Recorded as `diff_base_sha` — proposal diffs must apply
    cleanly against the config fetched at this exact SHA."""
    resp = _github_get(f"{_GITHUB_API_BASE}/commits/master", session, accept="application/vnd.github+json")
    return resp.json()["sha"]


def fetch_live_config(session: requests.Session | None = None) -> dict[str, str]:
    """{path: content} for the 4 allowlisted config files, from GitHub raw at
    master HEAD — deliberately NOT the deployed function package (spec §5)."""
    out: dict[str, str] = {}
    for path in LIVE_CONFIG_FILES:
        out[path] = _github_get(f"{_GITHUB_RAW_BASE}/{path}", session).text
    return out


def fetch_followups_open(session: requests.Session | None = None) -> str:
    """FOLLOWUPS.md's open items only, from GitHub raw at master HEAD."""
    return _split_followups_open(_github_get(f"{_GITHUB_RAW_BASE}/{FOLLOWUPS_PATH}", session).text)


def fetch_daily_reports(today: date, days: int = _TRAILING_REPORT_DAYS) -> list[tuple[str, str]]:
    """`[(date, markdown), ...]` for `daily-reports/*.md` in the trailing
    `days` calendar days, sorted ASCENDING (oldest first — see
    `_fit_reports_to_budget`)."""
    cutoff = (today - timedelta(days=days)).isoformat()
    names = [
        n for n in list_blob_names("daily-reports")
        if n.endswith(".md") and not n.startswith("_debug/")
    ]
    dated = [(n[:-3], n) for n in names if n[:-3] >= cutoff]
    dated.sort(key=lambda p: p[0])
    out: list[tuple[str, str]] = []
    for d, blob_name in dated:
        try:
            out.append((d, read_blob_bytes("daily-reports", blob_name).decode("utf-8")))
        except Exception:  # noqa: BLE001
            logger.warning("Learning bundle: could not read daily-reports/%s", blob_name)
    return out


def fetch_trade_history() -> list[dict]:
    """All TradeHistory rows, all columns — capture-fine (spec §5 item 2); the
    report-coarse promotion rule (`_aggregate_track_record`) does not apply
    here, so this reads the raw table rather than the collector's aggregate."""
    return query_entities("TradeHistory")


def fetch_override_history() -> list[dict]:
    """All OverrideHistory rows, every layer (override, sleeve_switch,
    intl_leader_rotation, regime_suspect, amendment) — no filtering.

    Session 2026-07-17, Task G-b: annotates each ``layer: "override"`` row with
    ``_direction_suspect`` — true for an accepted/downsized override whose
    ``declared_direction`` is empty, which is possible ONLY for a record from
    before Task E1 (2026-07-15 introduced `derive_override_direction` and started
    persisting both the derived `direction` and the model's original
    `declared_direction`; every accepted/downsized decision since then always
    populates both, even when they agree — see
    `shared/overrides.py::validate_override`). A pre-E1 accepted/downsized row's
    `direction` may be BACKWARDS (07-15 filed three de-risk holds — GLD, XLP,
    TLT — as `re_risk`, which would apply the wrong evidence bar and invert the
    sign Phase-5's counterfactual grading uses). The monthly reviewer must not
    treat a `_direction_suspect` row's `direction` / `outcome_status` as reliable
    signal without accounting for this (e.g. exclude it from any direction-based
    aggregate, or explicitly caveat it). Rejected rows are left unflagged — a
    rejected override shelters nothing, so its direction never affected any
    evidence bar or grading sign regardless of era.
    """
    rows = query_entities("OverrideHistory")
    for r in rows:
        if r.get("layer") == "override" and r.get("outcome") in ("accepted", "downsized"):
            r["_direction_suspect"] = not r.get("declared_direction")
    return rows


def fetch_learning_history() -> dict:
    """Prior cycles' proposals/narratives (blobs) + every proposal row's
    current status/decision/reason (table) — the reviewer correlates the two
    by `id` itself rather than have this module pre-merge them."""
    cycle_names = [n for n in list_blob_names(_LEARNING_CONTAINER) if n.startswith("proposals/")]
    cycles = []
    for name in sorted(cycle_names):
        data = read_json_blob(_LEARNING_CONTAINER, name)
        if isinstance(data, dict):
            cycles.append(data)
    proposals = query_entities(_LEARNING_PROPOSALS_TABLE)
    return {"cycles": cycles, "proposals": proposals}


_PERF_BLOCK_KEYS = ("performance", "quadrant_performance", "track_record", "override_record")


def fetch_latest_performance_blocks() -> dict:
    """The feedback blocks (`performance`, `quadrant_performance`, `track_record`, `override_record`) from
    the most recent daily snapshot ({} for any that is unavailable). track_record/override_record were added
    2026-11-27: the reviewer previously saw only raw TradeHistory/OverrideHistory rows, never the collector's
    own aggregates of them, and they are the blocks a falsifier_check is graded against."""
    dates = list_snapshot_dates()
    if not dates:
        return {k: {} for k in _PERF_BLOCK_KEYS}
    try:
        snap = read_snapshot(dates[-1])
    except Exception:  # noqa: BLE001
        logger.warning("Learning bundle: could not read latest snapshot %s", dates[-1])
        return {k: {} for k in _PERF_BLOCK_KEYS}
    return {k: snap.get(k) or {} for k in _PERF_BLOCK_KEYS}


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def build_bundle(today: date | None = None, max_tokens: int | None = None) -> dict:
    """Assemble the full reviewer input bundle (spec §5).

    Non-pure (does real I/O: blob/table reads + 2 GitHub HTTP calls per config
    file). Returns a dict with the bundle sections plus `diff_base_sha` and
    `bundle_stats` (per-section token estimates + what, if anything, the
    budget trim dropped).
    """
    today = today or date.today()
    max_tokens = max_tokens if max_tokens is not None else _DEFAULT_BUNDLE_MAX_TOKENS

    diff_base_sha = fetch_master_sha()
    live_config = fetch_live_config()
    followups_open = fetch_followups_open()
    trade_history = fetch_trade_history()
    override_history = fetch_override_history()
    learning_history = fetch_learning_history()
    perf_blocks = fetch_latest_performance_blocks()
    reports = fetch_daily_reports(today)

    fixed_tokens = sum(_estimate_tokens(v) for v in live_config.values())
    fixed_tokens += _estimate_tokens(followups_open)
    fixed_tokens += _estimate_tokens(json.dumps(trade_history, default=str))
    fixed_tokens += _estimate_tokens(json.dumps(override_history, default=str))
    fixed_tokens += _estimate_tokens(json.dumps(learning_history, default=str))
    fixed_tokens += _estimate_tokens(json.dumps(perf_blocks, default=str))

    kept_reports, report_stats = _fit_reports_to_budget(reports, fixed_tokens, max_tokens)

    bundle_stats = {
        **report_stats,
        "trade_history_rows": len(trade_history),
        "override_history_rows": len(override_history),
        "learning_cycles": len(learning_history.get("cycles") or []),
        "learning_proposals": len(learning_history.get("proposals") or []),
    }

    return {
        "as_of": today.isoformat(),
        "diff_base_sha": diff_base_sha,
        "daily_reports": kept_reports,
        "trade_history": trade_history,
        "override_history": override_history,
        "live_config": live_config,
        "followups_open": followups_open,
        "learning_history": learning_history,
        "performance": perf_blocks.get("performance") or {},
        "quadrant_performance": perf_blocks.get("quadrant_performance") or {},
        "track_record": perf_blocks.get("track_record") or {},
        "override_record": perf_blocks.get("override_record") or {},
        # The menu a class 1-2 falsifier_check must pick its metric from (value today = its baseline).
        "gradable_metrics": gradable_metrics(perf_blocks),
        "bundle_stats": bundle_stats,
    }
