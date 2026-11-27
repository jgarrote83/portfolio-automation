"""Learning Loop v1.0 reviewer handler tests (src/learning/handler.py).
Pure-gate tests need no mocking; run_cycle tests mock all I/O (storage,
Foundry) via monkeypatch. Run: PYTHONPATH=src pytest tests/test_learning_handler.py
"""
import json
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import learning.handler as lh  # noqa: E402


# --- first-Saturday timer gate ------------------------------------------------------

def test_first_saturday_true_for_day_1_to_7():
    found = False
    for day in range(1, 8):
        d = date(2026, 8, day)
        if d.weekday() == 5:
            assert lh.is_first_saturday(d) is True
            found = True
    assert found  # sanity: 2026-08 does have a Saturday in the first week


def test_first_saturday_false_for_later_saturdays():
    later = [date(2026, 8, 8), date(2026, 8, 15), date(2026, 8, 22), date(2026, 8, 29)]
    for d in later:
        assert d.weekday() == 5
        assert lh.is_first_saturday(d) is False


def test_first_saturday_false_on_non_saturday():
    assert lh.is_first_saturday(date(2026, 8, 3)) is False  # a Monday


# --- skip rule: <15 trading sessions -> observation-only -----------------------------

def test_count_sessions_since_counts_reports_in_range():
    reports = [f"2026-07-{d:02d}" for d in range(1, 20)]
    n = lh.count_sessions_since("2026-07-05", date(2026, 7, 19), reports)
    assert n == 14  # 07-06 through 07-19 inclusive


def test_count_sessions_since_no_prior_cycle_never_triggers_observation_only():
    reports = ["2026-07-01"]
    n = lh.count_sessions_since(None, date(2026, 7, 19), reports)
    assert n >= lh._MIN_SESSIONS_FOR_FULL_MODE


def test_is_observation_only_below_threshold():
    reports = [f"2026-07-{d:02d}" for d in range(1, 20)]
    assert lh.is_observation_only("2026-07-18", date(2026, 7, 19), reports) is True


def test_is_observation_only_above_threshold():
    reports = [f"2026-06-{d:02d}" for d in range(1, 31)] + [f"2026-07-{d:02d}" for d in range(1, 20)]
    assert lh.is_observation_only("2026-06-01", date(2026, 7, 19), reports) is False


def test_is_observation_only_no_prior_cycle():
    assert lh.is_observation_only(None, date(2026, 7, 19), []) is False


# --- forced re-review: due amendment computation --------------------------------------

def test_due_amendment_ids_finds_past_review_by():
    history = [{"layer": "amendment", "proposal_id": "AMD-2026-06-01", "review_by": "2026-07-01"}]
    assert lh.due_amendment_ids(history, [], date(2026, 7, 19)) == ["AMD-2026-06-01"]


def test_due_amendment_ids_excludes_future_review_by():
    history = [{"layer": "amendment", "proposal_id": "AMD-2026-06-01", "review_by": "2026-08-01"}]
    assert lh.due_amendment_ids(history, [], date(2026, 7, 19)) == []


def test_due_amendment_ids_excludes_already_reviewed():
    history = [{"layer": "amendment", "proposal_id": "AMD-2026-06-01", "review_by": "2026-07-01"}]
    cycles = [{"proposals": [{"re_review_of": "AMD-2026-06-01"}]}]
    assert lh.due_amendment_ids(history, cycles, date(2026, 7, 19)) == []


def test_due_amendment_ids_ignores_non_amendment_layers():
    history = [{"layer": "override", "proposal_id": "OV-1", "review_by": "2026-07-01"}]
    assert lh.due_amendment_ids(history, [], date(2026, 7, 19)) == []


# --- run_cycle: I/O fully mocked -----------------------------------------------------

class _FakeFoundryClient:
    def __init__(self, raw_output, ready=True):
        self.raw_output = raw_output
        self.ready = ready

    def complete(self, **kwargs):
        return self.raw_output


class _FakePromptFile:
    def read_text(self, encoding=None):
        return "system prompt"


def _patch_common(monkeypatch, raw_output):
    bundle = {
        "as_of": "2026-07-19", "diff_base_sha": "abc123",
        "daily_reports": [], "trade_history": [], "override_history": [],
        "live_config": {"src/config/risk-limits.json": "A: 1\n"},
        "followups_open": "## Open\n", "learning_history": {"cycles": [], "proposals": []},
        "performance": {}, "quadrant_performance": {},
        "bundle_stats": {"reports_kept": 0},
    }
    monkeypatch.setattr(lh, "_list_report_dates", lambda: [])
    monkeypatch.setattr(lh, "_last_completed_cycle_date", lambda: None)
    monkeypatch.setattr(lh, "build_bundle", lambda **kw: bundle)
    monkeypatch.setattr(lh, "load_secrets", lambda: {"FoundryApiKey": "fake-key"})
    monkeypatch.setattr(lh, "FoundryClient", lambda api_key, model: _FakeFoundryClient(raw_output))
    monkeypatch.setattr(lh, "_REVIEW_PROMPT_FILE", _FakePromptFile())
    monkeypatch.setattr(lh, "query_entities", lambda table, flt=None: [])

    written_blobs: dict = {}
    upserted: dict = {"LearningCycles": [], "LearningProposals": []}

    monkeypatch.setattr(lh, "write_json_blob", lambda container, name, obj: written_blobs.__setitem__((container, name), obj))
    monkeypatch.setattr(lh, "upsert_entity", lambda table, entity: upserted.setdefault(table, []).append(entity))
    return written_blobs, upserted


def test_failed_validation_cycle_preserves_raw_output_and_writes_no_proposals(monkeypatch):
    written_blobs, upserted = _patch_common(monkeypatch, raw_output="not valid json{")
    result = lh.run_cycle(trigger="manual", date_str="2026-07-19")

    assert result["status"] == "failed_validation"
    assert upserted["LearningProposals"] == []  # zero pending rows surfaced

    blob = written_blobs[("learning", "proposals/2026-07-19.json")]
    assert blob["status"] == "failed_validation"
    assert "not valid json{" in blob["raw_output"]  # both attempts kept (repair round, 2026-11-27)

    cycle_rows = upserted["LearningCycles"]
    assert len(cycle_rows) == 1
    assert cycle_rows[0]["status"] == "failed_validation"


def test_completed_cycle_writes_proposal_rows(monkeypatch):
    doc = {
        "narrative": "ok", "mode": "full",
        "proposals": [{
            "id": "AMD-2026-07-19", "class": 0, "title": "t",
            "change_summary": "cs", "data_summary": "ds n=1",
            "expected_effect": "x", "falsifier": "y", "review_by": "2027-01-01",
            "evidence": [],
        }],
    }
    written_blobs, upserted = _patch_common(monkeypatch, raw_output=json.dumps(doc))
    result = lh.run_cycle(trigger="timer", date_str="2026-07-19")

    assert result["status"] == "completed"
    assert len(upserted["LearningProposals"]) == 1
    assert upserted["LearningProposals"][0]["RowKey"] == "AMD-2026-07-19"
    assert upserted["LearningProposals"][0]["status"] == "pending"
    blob = written_blobs[("learning", "proposals/2026-07-19.json")]
    assert blob["status"] == "completed"


# --- 2026-11-27: crash visibility (every Sep-Nov 2026 cycle crashed silently in build_bundle) ----------

def test_bundle_crash_persists_failed_error_row_and_reraises(monkeypatch):
    import pytest
    written_blobs, upserted = _patch_common(monkeypatch, raw_output="{}")

    def boom(**kw):
        raise RuntimeError("404 Client Error: Not Found for url: .../config/flex-candidates.json")

    monkeypatch.setattr(lh, "build_bundle", boom)
    with pytest.raises(RuntimeError):
        lh.run_cycle(trigger="timer", date_str="2026-11-07")

    rows = upserted["LearningCycles"]
    assert len(rows) == 1
    assert rows[0]["status"] == "failed_error"
    assert rows[0]["stage"] == "bundle_build"
    assert "flex-candidates" in rows[0]["error"]
    blob = written_blobs[("learning", "proposals/2026-11-07.json")]
    assert blob["status"] == "failed_error" and blob["stage"] == "bundle_build"
    assert upserted["LearningProposals"] == []


def test_model_crash_records_stage_and_bundle_stats(monkeypatch):
    import pytest
    written_blobs, upserted = _patch_common(monkeypatch, raw_output="{}")
    monkeypatch.setattr(lh, "FoundryClient", lambda api_key, model: _FakeFoundryClient("{}", ready=False))
    with pytest.raises(RuntimeError):
        lh.run_cycle(trigger="manual", date_str="2026-11-07")
    assert upserted["LearningCycles"][0]["stage"] == "model_call"
    assert written_blobs[("learning", "proposals/2026-11-07.json")]["bundle_stats"] == {"reports_kept": 0}


def test_failure_record_write_failing_still_reraises_original(monkeypatch):
    import pytest
    _patch_common(monkeypatch, raw_output="{}")
    monkeypatch.setattr(lh, "build_bundle", lambda **kw: (_ for _ in ()).throw(ValueError("orig")))
    monkeypatch.setattr(lh, "write_json_blob", lambda *a, **k: (_ for _ in ()).throw(OSError("storage down")))
    with pytest.raises(ValueError, match="orig"):
        lh.run_cycle(trigger="timer", date_str="2026-11-07")


def test_already_ran_today_is_a_model_call_budget(monkeypatch):
    def rows(*rs):
        monkeypatch.setattr(lh, "query_entities", lambda table, flt=None: list(rs))
    rows({"RowKey": "2026-11-27", "status": "failed_error"})  # crashed before the model: 0 calls
    assert lh.already_ran_today("2026-11-27") is False
    rows({"RowKey": "2026-11-27", "status": "failed_validation"})  # legacy row = 1 call
    assert lh.already_ran_today("2026-11-27") is False
    rows({"RowKey": "2026-11-27", "status": "failed_validation", "attempts": 2, "model_calls": 3})
    assert lh.already_ran_today("2026-11-27") is True
    rows({"RowKey": "2026-11-27", "status": "completed", "model_calls": 1})
    assert lh.already_ran_today("2026-11-27") is True
    rows()
    assert lh.already_ran_today("2026-11-27") is False


def test_every_live_config_and_allowlist_path_exists_in_repo():
    """The guard that would have caught the 2026-07 → 2026-11 outage: the reviewer fetches these paths
    from GitHub raw with raise_for_status, so one non-existent path crashes every cycle."""
    from learning.bundle import LIVE_CONFIG_FILES
    from learning.schema import TARGET_FILE_ALLOWLIST
    root = os.path.join(os.path.dirname(__file__), "..")
    for path in set(LIVE_CONFIG_FILES) | set(TARGET_FILE_ALLOWLIST):
        assert os.path.isfile(os.path.join(root, path)), f"{path} does not exist in the repo"
    assert set(LIVE_CONFIG_FILES) == set(TARGET_FILE_ALLOWLIST)


# --- 2026-11-27: one repair round (the first working cycle failed on mechanically fixable errors) ---------

class _SeqClient:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.ready = True

    def complete(self, **kwargs):
        self.calls.append(kwargs)
        return self.outputs.pop(0)


def _valid_doc():
    return json.dumps({"narrative": "ok", "mode": "full", "proposals": [{
        "id": "AMD-2026-11-27", "class": 0, "title": "t", "change_summary": "cs", "data_summary": "ds n=1",
        "expected_effect": "x", "falsifier": "y", "review_by": "2027-01-01", "evidence": []}]})


def _patch_seq(monkeypatch, outputs, prior_rows=()):
    written, upserted = _patch_common(monkeypatch, raw_output="unused")
    client = _SeqClient(outputs)
    monkeypatch.setattr(lh, "FoundryClient", lambda api_key, model: client)
    monkeypatch.setattr(lh, "query_entities", lambda table, flt=None: list(prior_rows))
    return written, upserted, client


def test_repair_round_fixes_invalid_first_output(monkeypatch):
    bad = json.dumps({"narrative": "ok", "mode": "full", "proposals": [{"id": "AMD-2026-11-27", "class": 0}]})
    written, upserted, client = _patch_seq(monkeypatch, [bad, _valid_doc()])
    result = lh.run_cycle(trigger="manual", date_str="2026-11-27")
    assert result["status"] == "completed"
    assert len(client.calls) == 2
    repair_msg = client.calls[1]["user_message"]
    assert "REPAIR ROUND" in repair_msg and "change_summary" in repair_msg and bad in repair_msg
    row = upserted["LearningCycles"][-1]
    assert row["status"] == "completed" and row["repaired"] is True and "change_summary" in row["repair_errors"]
    assert row["error"] == "" and row["stage"] == ""  # a same-day earlier failure's fields are cleared
    assert written[("learning", "proposals/2026-11-27.json")]["repaired_from_errors"]


def test_valid_first_output_makes_one_call_only(monkeypatch):
    _, upserted, client = _patch_seq(monkeypatch, [_valid_doc()])
    assert lh.run_cycle(trigger="timer", date_str="2026-11-27")["status"] == "completed"
    assert len(client.calls) == 1 and upserted["LearningCycles"][-1]["repaired"] is False


def test_second_failure_fails_cycle_with_both_error_sets(monkeypatch):
    written, upserted, client = _patch_seq(monkeypatch, ["not json{", "still not json{"])
    result = lh.run_cycle(trigger="manual", date_str="2026-11-27")
    assert result["status"] == "failed_validation" and result["errors_before_repair"]
    assert upserted["LearningProposals"] == []
    row = upserted["LearningCycles"][-1]
    assert row["status"] == "failed_validation" and "before repair" in row["error"]
    blob = written[("learning", "proposals/2026-11-27.json")]
    assert "first output" in blob["raw_output"] and "after repair" in blob["raw_output"]


def test_attempt_and_cumulative_calls_recorded(monkeypatch):
    prior = [{"RowKey": "2026-11-27", "status": "failed_validation"}]  # the real 2026-11-27 row: 1 call
    _, upserted, _ = _patch_seq(monkeypatch, [_valid_doc()], prior_rows=prior)
    lh.run_cycle(trigger="manual", date_str="2026-11-27")
    row = upserted["LearningCycles"][-1]
    assert row["attempts"] == 2 and row["model_calls"] == 2


def test_repair_skipped_when_it_would_exceed_daily_budget(monkeypatch):
    bad = json.dumps({"narrative": "ok", "mode": "full", "proposals": [{"id": "AMD-2026-11-27", "class": 0}]})
    prior = [{"RowKey": "2026-11-27", "status": "failed_validation", "attempts": 2, "model_calls": 2}]
    _, upserted, client = _patch_seq(monkeypatch, [bad, _valid_doc()], prior_rows=prior)
    result = lh.run_cycle(trigger="manual", date_str="2026-11-27")
    assert len(client.calls) == 1  # the 3rd call of the day was the first answer; no 4th (repair)
    assert result["status"] == "failed_validation" and result["repair_skipped"] == "budget"
    row = upserted["LearningCycles"][-1]
    assert row["model_calls"] == 3 and "budget" in row["error"]


def test_no_model_call_once_budget_spent(monkeypatch):
    prior = [{"RowKey": "2026-12-05", "status": "failed_validation", "attempts": 2, "model_calls": 3}]
    _, upserted, client = _patch_seq(monkeypatch, [_valid_doc()], prior_rows=prior)
    result = lh.run_cycle(trigger="timer", date_str="2026-12-05")
    assert result["status"] == "budget_exhausted" and client.calls == []
    assert upserted["LearningCycles"] == []


def test_unreadable_usage_allows_one_call_and_no_repair(monkeypatch):
    bad = json.dumps({"narrative": "ok", "mode": "full", "proposals": [{"id": "AMD-2026-11-27", "class": 0}]})
    _, _, client = _patch_seq(monkeypatch, [bad, _valid_doc()])

    def boom(table, flt=None):
        raise OSError("table down")

    monkeypatch.setattr(lh, "query_entities", boom)
    result = lh.run_cycle(trigger="manual", date_str="2026-11-27")
    assert len(client.calls) == 1 and result.get("repair_skipped") == "budget"
