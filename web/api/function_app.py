"""
SWA managed API — Phase 1 wiring (read-only from blob storage).

Routes:
  GET  /api/dates             list YYYY-MM-DD from daily-reports/
  GET  /api/report/{date}     download daily-reports/{date}.md (text/markdown)
  GET  /api/trades/{date}     download daily-trades/{date}.json, merge approvals
  GET  /api/snapshot/{date}   download daily-snapshots/{date}.json
  GET  /api/executions/{date} download daily-executions/{date}.json or []
  POST /api/trades/{date}/approve  write approvals/{date}.json (status=approved)
  POST /api/trades/{date}/reject   write approvals/{date}.json (status=rejected)
  GET  /api/me                echo SWA client principal

Phase 2 will add executor invocation in approve handler using FUNC_MASTER_KEY.

Auth: SWA enforces role=owner on /api/* via staticwebapp.config.json. The
x-ms-client-principal header is auto-injected by SWA.

Storage: STORAGE_CONNECTION_STRING app setting.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import socket
from datetime import datetime, timezone
from threading import Lock

import azure.functions as func
import learning_github
import easygrid  # noqa: E402
from azure.core.exceptions import ResourceNotFoundError
from azure.data.tables import TableServiceClient
from azure.storage.blob import BlobServiceClient

try:  # urllib is stdlib, but keep import isolated so module load is clean
    from urllib import request as urlrequest
    from urllib import error as urlerror
except Exception:  # pragma: no cover
    urlrequest = None
    urlerror = None

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)
log = logging.getLogger("pfauto.web.api")

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# ── blob client (lazy, cached) ────────────────────────────────────────────────
_blob_lock = Lock()
_blob_client: BlobServiceClient | None = None


def _blobs() -> BlobServiceClient:
    global _blob_client
    if _blob_client is None:
        with _blob_lock:
            if _blob_client is None:
                conn = os.environ.get("STORAGE_CONNECTION_STRING")
                if not conn:
                    raise RuntimeError("STORAGE_CONNECTION_STRING app setting is not set")
                _blob_client = BlobServiceClient.from_connection_string(conn)
    return _blob_client


# ── table client (lazy, cached) — Learning Loop reads/writes only ────────────
_table_lock = Lock()
_table_client: TableServiceClient | None = None


def _tables() -> TableServiceClient:
    global _table_client
    if _table_client is None:
        with _table_lock:
            if _table_client is None:
                conn = os.environ.get("STORAGE_CONNECTION_STRING")
                if not conn:
                    raise RuntimeError("STORAGE_CONNECTION_STRING app setting is not set")
                _table_client = TableServiceClient.from_connection_string(conn)
    return _table_client


# ── helpers ───────────────────────────────────────────────────────────────────
def _json(body, status: int = 200) -> func.HttpResponse:
    return func.HttpResponse(
        body=json.dumps(body), status_code=status, mimetype="application/json"
    )


def _err(msg: str, status: int = 400) -> func.HttpResponse:
    return _json({"error": msg}, status=status)


def _valid_date(d: str | None) -> bool:
    return bool(d and _DATE_RE.match(d))


def _client_principal(req: func.HttpRequest) -> dict | None:
    raw = req.headers.get("x-ms-client-principal")
    if not raw:
        return None
    try:
        return json.loads(base64.b64decode(raw).decode("utf-8"))
    except Exception:
        return None


def _download_text(container: str, name: str) -> str | None:
    try:
        blob = _blobs().get_blob_client(container, name)
        return blob.download_blob().readall().decode("utf-8")
    except ResourceNotFoundError:
        return None


def _download_json(container: str, name: str):
    text = _download_text(container, name)
    if text is None:
        return None
    return json.loads(text)


def _upload_json(container: str, name: str, body) -> None:
    container_client = _blobs().get_container_client(container)
    try:
        container_client.create_container()
    except Exception:
        pass  # already exists
    blob = container_client.get_blob_client(name)
    blob.upload_blob(json.dumps(body, indent=2).encode("utf-8"), overwrite=True)


def _normalize_trade(t: dict) -> dict:
    """Map analyzer schema (side/symbol/order_type) to UI schema (action/ticker)."""
    side = t.get("side") or t.get("action")
    symbol = t.get("symbol") or t.get("ticker")
    return {
        **t,
        "action": (side or "").upper(),
        "ticker": symbol,
        # Quantity / confidence / limit_price / rationale already match UI fields.
    }


def _merge_decisions(trades: list[dict], approvals: dict | None) -> list[dict]:
    """Apply approval decisions onto trade records by id."""
    by_id: dict = {}
    if approvals:
        by_id = {d.get("id"): d for d in approvals.get("decisions", []) if d.get("id")}
    out: list[dict] = []
    for raw in trades:
        t = _normalize_trade(raw)
        d = by_id.get(t.get("id"))
        if d:
            t["status"] = d.get("status", "pending")
            t["decided_by"] = d.get("user")
            t["decided_at"] = d.get("ts")
        else:
            t.setdefault("status", "pending")
        out.append(t)
    return out


def _record_decisions(date_str: str, ids: list[str], status: str, principal: dict | None) -> dict:
    """Read approvals/{date}.json, upsert decisions for ids, write back."""
    existing = _download_json("approvals", f"{date_str}.json") or {
        "date": date_str, "decisions": []
    }
    by_id = {d.get("id"): d for d in existing.get("decisions", []) if d.get("id")}
    user = (principal or {}).get("userDetails")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for tid in ids:
        by_id[tid] = {"id": tid, "status": status, "user": user, "ts": now}
    existing["decisions"] = list(by_id.values())
    existing["updated_at"] = now
    _upload_json("approvals", f"{date_str}.json", existing)
    return existing


# ── routes ────────────────────────────────────────────────────────────────────
@app.route(route="dates", methods=["GET"])
def dates(req: func.HttpRequest) -> func.HttpResponse:
    try:
        container = _blobs().get_container_client("daily-reports")
        names: list[str] = []
        for b in container.list_blobs():
            stem = b.name.rsplit(".", 1)[0]
            if _DATE_RE.match(stem):
                names.append(stem)
        names.sort(reverse=True)
        return _json(names[:60])
    except ResourceNotFoundError:
        return _json([])
    except Exception as e:
        log.exception("dates failed")
        return _err(str(e), status=500)


@app.route(route="report/{date}", methods=["GET"])
def report(req: func.HttpRequest) -> func.HttpResponse:
    d = req.route_params.get("date")
    if not _valid_date(d):
        return _err("invalid date", status=400)
    try:
        md = _download_text("daily-reports", f"{d}.md")
        if md is None:
            return func.HttpResponse(
                body=f"# No report for {d}\n", status_code=404, mimetype="text/markdown"
            )
        return func.HttpResponse(body=md, status_code=200, mimetype="text/markdown")
    except Exception as e:
        log.exception("report failed")
        return _err(str(e), status=500)


@app.route(route="trades/{date}", methods=["GET"])
def trades(req: func.HttpRequest) -> func.HttpResponse:
    d = req.route_params.get("date")
    if not _valid_date(d):
        return _err("invalid date", status=400)
    try:
        raw = _download_json("daily-trades", f"{d}.json")
        if raw is None:
            return _json([])
        # Analyzer may write either a bare list or {"trades": [...]}
        if isinstance(raw, dict):
            items = raw.get("trades") or raw.get("recommendations") or []
        else:
            items = raw
        if not isinstance(items, list):
            items = []
        approvals = _download_json("approvals", f"{d}.json")
        return _json(_merge_decisions(items, approvals))
    except Exception as e:
        log.exception("trades failed")
        return _err(str(e), status=500)


@app.route(route="snapshot/{date}", methods=["GET"])
def snapshot(req: func.HttpRequest) -> func.HttpResponse:
    d = req.route_params.get("date")
    if not _valid_date(d):
        return _err("invalid date", status=400)
    try:
        snap = _download_json("daily-snapshots", f"{d}.json")
        if snap is None:
            return _json({}, status=404)
        return _json(snap)
    except Exception as e:
        log.exception("snapshot failed")
        return _err(str(e), status=500)


@app.route(route="executions/{date}", methods=["GET"])
def executions(req: func.HttpRequest) -> func.HttpResponse:
    d = req.route_params.get("date")
    if not _valid_date(d):
        return _err("invalid date", status=400)
    try:
        body = _download_json("daily-executions", f"{d}.json")
        return _json(body if body is not None else [])
    except Exception as e:
        log.exception("executions failed")
        return _err(str(e), status=500)


def _decide(req: func.HttpRequest, status: str) -> func.HttpResponse:
    d = req.route_params.get("date")
    if not _valid_date(d):
        return _err("invalid date", status=400)
    principal = _client_principal(req)
    try:
        body = req.get_json() or {}
    except ValueError:
        body = {}
    ids = [str(i) for i in (body.get("ids") or []) if i]
    if not ids:
        return _err("no ids provided", status=400)
    try:
        record = _record_decisions(d, ids, status, principal)
        log.info(
            "decision date=%s status=%s ids=%s user=%s",
            d, status, ids, principal and principal.get("userDetails"),
        )
        return _json({"status": status, "ids": ids, "approvals": record})
    except Exception as e:
        log.exception("decision failed")
        return _err(str(e), status=500)


def _invoke_executor(date_str: str | None) -> tuple[dict | None, str | None]:
    """POST to func-pfauto executor; returns (result, error). Both None if not configured."""
    if not date_str:
        return None, "missing date"
    host = (
        os.environ.get("FUNCTION_APP_HOST")
        or (os.environ.get("FUNCTION_APP_NAME") and f"{os.environ['FUNCTION_APP_NAME']}.azurewebsites.net")
        or "func-pfauto.azurewebsites.net"
    )
    key = os.environ.get("FUNC_MASTER_KEY")
    if not key:
        log.warning("FUNC_MASTER_KEY not set — skipping executor invocation")
        return None, None
    if urlrequest is None:
        return None, "urllib unavailable"
    url = f"https://{host}/api/executor"
    payload = json.dumps({"date": date_str}).encode("utf-8")
    req = urlrequest.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-functions-key": key,
        },
    )
    try:
        with urlrequest.urlopen(req, timeout=60) as resp:
            text = resp.read().decode("utf-8")
            return json.loads(text), None
    except urlerror.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8")
        except Exception:
            pass
        log.exception("executor HTTP %s: %s", e.code, body)
        return None, f"executor http {e.code}: {body or e.reason}"
    except Exception as e:  # noqa: BLE001
        log.exception("executor invocation failed")
        return None, str(e)


@app.route(route="trades/{date}/approve", methods=["POST"])
def approve(req: func.HttpRequest) -> func.HttpResponse:
    """Record approval, then invoke func-pfauto executor (Phase 2)."""
    resp = _decide(req, "approved")
    if resp.status_code != 200:
        return resp
    d = req.route_params.get("date")
    exec_result, exec_err = _invoke_executor(d)
    if exec_result is None and exec_err is None:
        # Executor not configured — return approval-only response.
        return resp
    payload = json.loads(resp.get_body().decode("utf-8"))
    payload["execution"] = exec_result
    if exec_err:
        payload["execution_error"] = exec_err
    return _json(payload)


@app.route(route="trades/{date}/reject", methods=["POST"])
def reject(req: func.HttpRequest) -> func.HttpResponse:
    return _decide(req, "rejected")


@app.route(route="me", methods=["GET"])
def me(req: func.HttpRequest) -> func.HttpResponse:
    return _json({"clientPrincipal": _client_principal(req)})


# ── Learning Loop (FOLLOWUPS #13/#32, docs/specs/Learning_Loop_v1.0.md) ──────
# Proposer != approver: nothing here can apply a change directly — Approve
# opens a GitHub PR (learning_github.py) that a human must merge. All three
# routes sit behind the platform's mandatory owner-role auth (staticwebapp.
# config.json); POST routes additionally require the `owner` role on the
# principal, optionally pinned tighter to a specific SWA user id via
# OWNER_USER_ID (defense in depth, spec §7 — see _owner_ok).

_LEARNING_PROPOSALS_TABLE = "LearningProposals"
_LEARNING_CYCLES_TABLE = "LearningCycles"
_PR_RECONCILE_CACHE_SECONDS = 600  # spec §8 point 3: cache >= 10 min


def _learning_phase() -> int:
    try:
        return int(os.environ.get("LEARNING_PHASE", "1"))
    except ValueError:
        return 1


def _owner_ok(principal: dict | None) -> bool:
    """Baseline: the authenticated principal must hold the `owner` role — the
    same invitation-only role the platform's route rules already enforce
    (staticwebapp.config.json). Optionally pinned tighter: if `OWNER_USER_ID`
    is set, the principal's SWA `userId` must also match it exactly.

    NOTE: on SWA's built-in AAD provider, `x-ms-client-principal.userId` is an
    OPAQUE SWA-GENERATED HASH, not the Entra object id — the two are unrelated
    identifiers. Capture the real value from `/.auth/me` AFTER signing in, not
    from Entra/az CLI (fixed 2026-07-12 after that exact mistake shipped in
    PR #23 as `OWNER_OBJECT_ID`, which would have denied everyone, including
    the real owner, since no request's `userId` could ever equal an Entra OID)."""
    if not principal:
        return False
    if "owner" not in (principal.get("userRoles") or []):
        return False
    pin = os.environ.get("OWNER_USER_ID")
    if pin:
        return principal.get("userId") == pin
    return True


def _proposal_from_row(row: dict) -> dict:
    """A LearningProposals table row -> the proposal shape `learning_github` expects.

    2026-12-04 fix: every Approve since phase 3 went live crashed with KeyError 'id'
    (AMD-2026-11-27, -2, -3 on 11-30 and 12-04) — the reviewer stores the proposal id
    only as RowKey, and `evidence` / `falsifier_check` as JSON strings, while
    `approve_proposal` reads `proposal['id']` and joins `evidence` as a list (a JSON
    string would be joined character by character into the PR body). The table row
    itself is not modified; this is a read-side view.
    """
    p = {k: v for k, v in dict(row).items() if not str(k).startswith(("odata", "_"))}
    p["id"] = row.get("RowKey") or row.get("id")
    for key, empty in (("evidence", []), ("falsifier_check", None)):
        val = p.get(key)
        if isinstance(val, str):
            try:
                p[key] = json.loads(val) if val else empty
            except ValueError:
                p[key] = [val] if key == "evidence" else None
    return p


def _find_proposal(table, proposal_id: str) -> dict | None:
    """Look up a proposal by RowKey alone (a query, not a point read) — the
    caller only has the id, not the PartitionKey (year-month of its cycle)."""
    rows = list(table.query_entities(f"RowKey eq '{proposal_id}'"))
    return dict(rows[0]) if rows else None


def _write_amendment_history(proposal: dict) -> None:
    """OverrideHistory row, layer amendment (spec §9) — grading hooks null until review_by, when the
    collector's mechanical grader (src/learning/grader.py, FOLLOWUPS #38) stamps them."""
    table = _tables().get_table_client("OverrideHistory")
    cycle = str(proposal.get("cycle") or "")
    table.upsert_entity({
        "PartitionKey": cycle[:7] or "unknown",
        "RowKey": f"AMD-{proposal.get('RowKey') or proposal.get('id')}",
        "recommended_at": cycle,
        "layer": "amendment",
        "proposal_id": proposal.get("RowKey") or proposal.get("id"),
        "sleeve": proposal.get("target_file", ""),
        "falsifier": (proposal.get("falsifier") or "")[:32000],
        # FOLLOWUPS #38: the structured check (JSON string) the collector's amendment grader evaluates at
        # review_by. Empty for a pre-2026-11-27 proposal -> graded "ungradable" (human re-review decides).
        "falsifier_check": proposal.get("falsifier_check") or "",
        "review_by": proposal.get("review_by", ""),
        "outcome_status": "",
        "resolved_correct": None,
    })


def _reconcile_approved_prs() -> None:
    """Lazily flip `approved` proposals to `applied` once their PR merges
    (no webhook in v1 — checked opportunistically on every GET, cached per
    row so we don't hammer the GitHub API)."""
    try:
        table = _tables().get_table_client(_LEARNING_PROPOSALS_TABLE)
        rows = list(table.query_entities("status eq 'approved'"))
    except Exception:
        log.exception("learning: could not query approved proposals for reconciliation")
        return
    now = datetime.now(timezone.utc)
    for row in rows:
        last_checked = row.get("pr_last_checked")
        if last_checked:
            try:
                if (now - datetime.fromisoformat(last_checked)).total_seconds() < _PR_RECONCILE_CACHE_SECONDS:
                    continue
            except ValueError:
                pass
        pr_number = row.get("pr_number")
        if not pr_number:
            continue
        try:
            merged = learning_github.is_pr_merged(int(pr_number))
        except Exception:
            log.exception("learning: PR state check failed for %s", row.get("RowKey"))
            continue
        row["pr_last_checked"] = now.isoformat()
        if merged:
            row["status"] = "applied"
            row["applied_at"] = now.isoformat()
            try:
                _write_amendment_history(row)
            except Exception:
                log.exception("learning: OverrideHistory amendment write failed for %s", row.get("RowKey"))
        try:
            table.upsert_entity(row)
        except Exception:
            log.exception("learning: reconciliation upsert failed for %s", row.get("RowKey"))


@app.route(route="learning/proposals", methods=["GET"])
def learning_proposals(req: func.HttpRequest) -> func.HttpResponse:
    try:
        _reconcile_approved_prs()
    except Exception:
        log.exception("learning: reconciliation pass failed (non-fatal)")
    try:
        prop_table = _tables().get_table_client(_LEARNING_PROPOSALS_TABLE)
        rows = [dict(e) for e in prop_table.list_entities()]
        cyc_table = _tables().get_table_client(_LEARNING_CYCLES_TABLE)
        cycles = sorted(
            (dict(e) for e in cyc_table.list_entities()),
            key=lambda c: str(c.get("RowKey", "")), reverse=True,
        )
    except Exception as e:
        log.exception("learning_proposals failed")
        return _err(str(e), status=500)
    pending = [r for r in rows if r.get("status") == "pending"]
    history = [r for r in rows if r.get("status") != "pending"]
    return _json({
        "phase": _learning_phase(),
        "pending": pending,
        "history": history,
        "cycles": cycles[:12],
        "last_cycle": cycles[0] if cycles else None,
    })


_FEEDBACK_BLOCKS = ("performance", "track_record", "override_record", "quadrant_performance")
_AMENDMENT_FIELDS = ("proposal_id", "recommended_at", "sleeve", "falsifier", "falsifier_check", "review_by",
                     "outcome_status", "resolved_correct", "metric_value", "metric_baseline", "grade_note",
                     "graded_at")


def _learning_feedback_payload(snap: dict | None, snap_date: str | None, amendment_rows: list) -> dict:
    """Pure body of GET /api/learning/feedback: the daily self-grading blocks from the latest snapshot
    (echoed, never recomputed) plus every Learning Loop amendment row with its mechanical grade."""
    snap = snap or {}
    blocks = {k: (snap.get(k) if isinstance(snap.get(k), dict) else None) for k in _FEEDBACK_BLOCKS}
    amendments = []
    for r in amendment_rows or []:
        if not isinstance(r, dict) or r.get("layer") != "amendment":
            continue
        a = {f: r.get(f) for f in _AMENDMENT_FIELDS}
        a["id"] = r.get("RowKey")
        if isinstance(a.get("falsifier_check"), str) and a["falsifier_check"]:
            try:
                a["falsifier_check"] = json.loads(a["falsifier_check"])
            except ValueError:
                pass
        amendments.append(a)
    amendments.sort(key=lambda a: str(a.get("recommended_at") or ""), reverse=True)
    graded = [a for a in amendments if a.get("outcome_status") in ("resolved_correct", "resolved_wrong")]
    return {
        "as_of": snap_date,
        **blocks,
        "amendments": amendments,
        "amendment_grades": {
            "applied": len(amendments),
            "graded": len(graded),
            "passed": sum(1 for a in graded if a["outcome_status"] == "resolved_correct"),
            "failed": sum(1 for a in graded if a["outcome_status"] == "resolved_wrong"),
            "ungradable": sum(1 for a in amendments if a.get("outcome_status") == "ungradable"),
        },
    }


@app.route(route="learning/feedback", methods=["GET"])
def learning_feedback(req: func.HttpRequest) -> func.HttpResponse:
    """Improvement tab's read-only data: daily feedback blocks + amendment grades. Kept separate from
    /api/learning/proposals because every page's nav check calls that one; this reads a full snapshot."""
    try:
        snap_date, snap = _latest_snapshot()
    except Exception:  # noqa: BLE001
        log.exception("learning_feedback: snapshot read failed (non-fatal)")
        snap_date, snap = None, None
    try:
        rows = [dict(e) for e in _tables().get_table_client("OverrideHistory")
                .query_entities("layer eq 'amendment'")]
    except Exception:  # noqa: BLE001
        log.exception("learning_feedback: amendment read failed (non-fatal)")
        rows = []
    return _json(_learning_feedback_payload(snap, snap_date, rows))


@app.route(route="learning/decision", methods=["POST"])
def learning_decision(req: func.HttpRequest) -> func.HttpResponse:
    if _learning_phase() < 3:
        return _err("decisions are not open yet (LEARNING_PHASE < 3)", status=409)
    principal = _client_principal(req)
    if not _owner_ok(principal):
        return _err("forbidden", status=403)
    try:
        body = req.get_json() or {}
    except ValueError:
        body = {}
    proposal_id = body.get("id")
    decision = body.get("decision")
    reason = body.get("reason")
    if not proposal_id or decision not in ("approve", "reject"):
        return _err("body must be {id, decision: approve|reject, reason?}", status=400)
    if decision == "reject" and not (reason and str(reason).strip()):
        return _err("reason is required on reject", status=400)

    table = _tables().get_table_client(_LEARNING_PROPOSALS_TABLE)
    try:
        row = _find_proposal(table, proposal_id)
    except Exception as e:
        log.exception("learning_decision lookup failed")
        return _err(str(e), status=500)
    if row is None:
        return _err(f"no such proposal: {proposal_id}", status=404)
    if row.get("status") != "pending":
        return _err(f"proposal {proposal_id} is not pending (status={row.get('status')})", status=409)

    now = datetime.now(timezone.utc).isoformat()
    user = (principal or {}).get("userDetails")

    if decision == "reject":
        row["status"] = "rejected"
        row["decision"] = "reject"
        row["decision_reason"] = str(reason)
        row["decided_at"] = now
        row["decided_by"] = user or ""
        table.upsert_entity(row)
        return _json({"id": proposal_id, "status": "rejected"})

    try:
        result = learning_github.approve_proposal(_proposal_from_row(row))
    except Exception as e:  # noqa: BLE001
        log.exception("learning approve failed for %s", proposal_id)
        return _err(f"approve failed: {e}", status=500)

    row["decision"] = "approve"
    row["decided_at"] = now
    row["decided_by"] = user or ""
    if result.get("status") == "stale":
        row["status"] = "stale"
        row["decision_reason"] = result.get("reason", "diff no longer applies to current master")
        table.upsert_entity(row)
        return _json({"id": proposal_id, "status": "stale", "reason": result.get("reason")})

    row["status"] = "approved"
    row["pr_url"] = result.get("pr_url", "")
    row["pr_number"] = result.get("pr_number")
    table.upsert_entity(row)
    return _json({"id": proposal_id, "status": "approved", "pr_url": result.get("pr_url")})


def _invoke_learning_run(date_str: str | None) -> tuple[dict | None, str | None]:
    """POST to func-pfauto's learning_run trigger (mirrors _invoke_executor).

    SWA managed-function requests are capped at 45s by the platform, but a
    reviewer cycle's Foundry call can run well past that. A client-side
    timeout here does NOT mean the cycle failed — func-pfauto keeps running
    independently — so it is reported as "started", not an error.
    """
    host = (
        os.environ.get("FUNCTION_APP_HOST")
        or (os.environ.get("FUNCTION_APP_NAME") and f"{os.environ['FUNCTION_APP_NAME']}.azurewebsites.net")
        or "func-pfauto.azurewebsites.net"
    )
    key = os.environ.get("FUNC_MASTER_KEY")
    if not key:
        return None, "FUNC_MASTER_KEY not set"
    if urlrequest is None:
        return None, "urllib unavailable"
    url = f"https://{host}/api/learning_run"
    payload = json.dumps({"date": date_str} if date_str else {}).encode("utf-8")
    req = urlrequest.Request(
        url, data=payload, method="POST",
        headers={"Content-Type": "application/json", "x-functions-key": key},
    )
    try:
        with urlrequest.urlopen(req, timeout=35) as resp:
            return json.loads(resp.read().decode("utf-8")), None
    except socket.timeout:
        return {"status": "started", "note": "still running in the background — check back shortly"}, None
    except urlerror.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8")
        except Exception:
            pass
        return None, f"learning_run http {e.code}: {body or e.reason}"
    except Exception as e:  # noqa: BLE001
        return None, str(e)


@app.route(route="learning/run", methods=["POST"])
def learning_run_proxy(req: func.HttpRequest) -> func.HttpResponse:
    if _learning_phase() < 2:
        return _err("manual run is not available yet (LEARNING_PHASE < 2)", status=409)
    principal = _client_principal(req)
    if not _owner_ok(principal):
        return _err("forbidden", status=403)
    try:
        body = req.get_json() or {}
    except ValueError:
        body = {}
    result, error = _invoke_learning_run(body.get("date"))
    if result is None:
        return _err(error or "learning run invocation failed", status=502)
    return _json(result)


# ── performance: portfolio vs S&P 500 time series ─────────────────────────────
_WINDOW_DAYS = {
    "YTD": None,  # special-cased below
    "3M":  93,
    "6M":  186,
    "1Y":  366,
    "2Y":  732,
    "3Y":  1098,
    "ALL": None,
}


def _quadrant_series(points: list[dict], quadrant_map: dict) -> tuple[list[dict], list[dict], dict]:
    """Equal-weight buy-and-hold index (window start = 100) per quadrant basket.

    Pure over the cache points (each carrying `closes`: {ticker: close}, and
    optionally its own `quadrant_map`). Returns `(rows, coverage, meta)`:
    `rows[i][q]` is the index value or `None`; `coverage[i][q]` is
    `{members_priced, members_expected}`; `meta` is the ONE-TIME
    `quadrant_index_meta` block (`membership_basis` + per-quadrant
    `members_used`/`members_dropped`/`window_start`).

    2026-08-21 measurement-integrity cycle, Task A — three defects fixed, all
    of which previously biased basket returns UPWARD:

    A1 — a member lacking a price at the window's FIRST point is excluded
    from that window's index ENTIRELY (never based-in retroactively once it
    happens to appear later — the old behavior let a late-appearing ticker
    enter at 100 without bearing the window's earlier drawdown). The member
    set is therefore FIXED for the whole window, decided once from the first
    point. A quadrant left with fewer than 2 usable members is `None` for
    every point in the window — a one-name "basket" is not a basket.

    A2 — the window prefers the first point's OWN recorded `quadrant_map`
    (stamped by the collector at that day's effective role-selection
    resolution) over `quadrant_map` (today's CURRENT config, passed in as
    the fallback). Applying today's post-switch roster to yesterday's index
    is a look-ahead biased toward whichever incumbent is currently winning.
    `meta["membership_basis"]` is `"as_of"` when the first point carried its
    own map, `"current_map_applied_retroactively"` when it didn't (the point
    predates this feature — deliberately NOT backfilled by re-deriving from
    a roster file; fallback + disclosure is the correct answer for history
    that never recorded its own membership).

    A3 — the member set is fixed (by A1), so a day missing ANY fixed member
    gaps the WHOLE quadrant that day (`None`), never a partial average over
    the remaining members — the old behavior silently changed the divisor
    day to day, so a strong performer's temporary absence produced a dip
    and snap-back that was a pure artifact of coverage, not performance.
    """
    if not points:
        return [], [], {}

    first = points[0]
    first_closes = first.get("closes") or {}
    own_map = first.get("quadrant_map")
    effective_map = own_map if isinstance(own_map, dict) else (quadrant_map or {})
    membership_basis = "as_of" if isinstance(own_map, dict) else "current_map_applied_retroactively"

    used_by_q: dict[str, list[str]] = {}
    bases: dict[str, float] = {}
    meta: dict = {"membership_basis": membership_basis}
    for q, members in effective_map.items():
        used = [t for t in members if first_closes.get(t)]
        dropped = [t for t in members if t not in used]
        for t in used:
            bases[t] = float(first_closes[t])
        used_by_q[q] = used
        meta[q] = {
            "members_used": used,
            "members_dropped": dropped,
            "window_start": first.get("date"),
        }

    rows: list[dict] = []
    coverage: list[dict] = []
    for p in points:
        closes = p.get("closes") or {}
        row: dict = {}
        cov_row: dict = {}
        for q, used in used_by_q.items():
            priced = [t for t in used if closes.get(t)]
            cov_row[q] = {"members_priced": len(priced), "members_expected": len(used)}
            if len(used) < 2 or len(priced) < len(used):
                row[q] = None
            else:
                vals = [float(closes[t]) / bases[t] * 100.0 for t in used]
                row[q] = round(sum(vals) / len(vals), 3)
        rows.append(row)
        coverage.append(cov_row)
    return rows, coverage, meta


def _sleeve_series(points: list[dict]) -> list[dict]:
    """Flex sleeve contribution, cumulative from the WINDOW START (Flex Sleeve
    Performance Ledger Task D) — deliberately NOT normalized to a start=100
    buy-and-hold index like portfolio/spy/quadrants. The sleeve is
    intermittently deployed and flat much of the time; indexing it the same
    way would render simply opening a position as a "return" and make the
    line meaningless. Each point is
    ``{sleeve_contribution_pp, sleeve_trade_count}`` — both None (a gap, never
    interpolated) whenever that day's mark or equity basis is unavailable.

    ``points`` are rows from ``flex-ledger/equity-series.json`` already
    filtered to the window (same cutoff as the portfolio/SPY series).
    """
    base_pp: float | None = None
    base_trades: int | None = None
    out: list[dict] = []
    for p in points:
        equity = p.get("total_equity")
        realized = p.get("cumulative_realized_usd")
        unrealized = p.get("unrealized_usd")
        trades_to_date = p.get("closed_trades_to_date")

        contribution = None
        if equity and realized is not None and unrealized is not None:
            raw_pp = (realized + unrealized) / equity * 100.0
            if base_pp is None:
                base_pp = raw_pp
            contribution = round(raw_pp - base_pp, 4)

        trade_count = None
        if trades_to_date is not None:
            if base_trades is None:
                base_trades = trades_to_date
            trade_count = trades_to_date - base_trades

        out.append({"sleeve_contribution_pp": contribution, "sleeve_trade_count": trade_count})
    return out


def _attach_sleeve_equity(payload: dict, cutoff_str: str) -> list | None:
    """Best-effort attach of the flex sleeve panel data to a performance
    response, mutating ``payload["series"]`` in place. An absent/malformed
    blob must yield the response UNCHANGED (Task D) — the existing chart's
    datasets must never break because this feature isn't populated yet, so
    every failure mode here degrades to simply not adding the fields.

    Returns the RAW equity-series points (every date, unfiltered) when they
    were read, else None, so the per-ticker trades block can look up the
    sleeve's equity on a trade's close date without a second blob read.
    """
    payload["sleeve_available"] = False
    payload["sleeve_closed_trade_count_total"] = 0
    try:
        raw = _download_json("flex-ledger", "equity-series.json")
        if not isinstance(raw, list) or not raw:
            return None
        pts = [p for p in raw if isinstance(p, dict) and (p.get("date") or "") >= cutoff_str]
        if not pts:
            return None
        sleeve_rows = _sleeve_series(pts)
        by_date = {p["date"]: row for p, row in zip(pts, sleeve_rows)}
        for pt in payload.get("series") or []:
            row = by_date.get(pt.get("date"))
            if row:
                pt["sleeve_contribution_pp"] = row["sleeve_contribution_pp"]
                pt["sleeve_trade_count"] = row["sleeve_trade_count"]
        payload["sleeve_available"] = True
        payload["sleeve_closed_trade_count_total"] = int(raw[-1].get("closed_trades_to_date") or 0)
        return raw
    except Exception:  # noqa: BLE001
        log.exception("sleeve series attach failed (non-fatal)")
        payload["sleeve_available"] = False
        payload["sleeve_closed_trade_count_total"] = 0
        return None


def _num(v) -> float | None:
    """A finite float, else None. The blobs are written by our own engine, but this page never trusts a blob to be well-formed."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _sleeve_trade_row(t: dict, equity_by_date: dict) -> dict | None:
    """One closed trade from ``flex-ledger/closed-trades.json`` as the page shows it.

    ``pnl_usd`` is the engine's own figure (None, never fabricated, when a fill price was unknown). ``cost_usd`` is the entry price times the
    shares actually SOLD, the same basis the engine used for ``pnl_usd``, so ``return_pct = pnl_usd / cost_usd`` is a return on the capital that
    was put at risk in THIS trade. ``contribution_pp`` is the trade's P&L as a share of the sleeve account's equity on its close date.
    """
    sym = str(t.get("symbol") or "").strip().upper()
    if not sym:
        return None
    fills = [f for f in (t.get("fills") or []) if isinstance(f, dict)]
    qty_sold = sum(_num(f.get("qty")) or 0.0 for f in fills)
    priced = bool(fills) and all(_num(f.get("price")) is not None for f in fills)
    exit_price = (sum((_num(f["qty"]) or 0.0) * _num(f["price"]) for f in fills) / qty_sold) if priced and qty_sold > 0 else None
    entry_price = _num(t.get("entry_price"))
    cost = entry_price * qty_sold if entry_price is not None and qty_sold > 0 else None
    pnl = _num(t.get("pnl_usd"))
    ret = pnl / cost * 100.0 if pnl is not None and cost else None
    equity = equity_by_date.get(t.get("closed_date"))
    contribution = pnl / equity * 100.0 if pnl is not None and equity else None
    return {
        "trade_id": t.get("trade_id"), "symbol": sym, "entry_date": t.get("entry_date"), "closed_date": t.get("closed_date"),
        "holding_days": t.get("holding_days"), "exit_reason": t.get("exit_reason"),
        "qty": round(qty_sold, 6) if qty_sold else None,
        "entry_price": entry_price, "exit_price": round(exit_price, 4) if exit_price is not None else None,
        "cost_usd": round(cost, 2) if cost is not None else None,
        "pnl_usd": round(pnl, 2) if pnl is not None else None, "return_pct": round(ret, 3) if ret is not None else None,
        "contribution_pp": round(contribution, 4) if contribution is not None else None,
        "pnl_unavailable_reason": t.get("pnl_unavailable_reason"), "r_multiple": _num(t.get("r_multiple")),
    }


def _sleeve_trades(closed: list, ledger: dict, equity_points: list | None = None) -> dict:
    """The Flex sleeve's trades by ticker: every closed trade, every position still open, and a per-ticker roll-up.

    * ``gain_pct`` (per ticker and in total) = total realised P&L / total cost of the shares sold. It is never an average of trade returns and is
      never annualised. A trade whose P&L the engine could not determine is COUNTED (``pnl_unavailable``) but adds to neither P&L nor capital.
    * An open position carries no P&L here: this API holds no live prices (the sleeve's unrealised P&L is inside the chart line, not per ticker).
    * Deliberately NO win rate, Sharpe or other skill statistic (the sleeve panel's standing rule: the sample is far too small).
    """
    eq = {p.get("date"): _num(p.get("total_equity")) for p in (equity_points or []) if isinstance(p, dict) and p.get("date")}
    trades = [r for r in (_sleeve_trade_row(t, eq) for t in (closed or []) if isinstance(t, dict)) if r]
    trades.sort(key=lambda r: (r["closed_date"] or "", r["entry_date"] or "", r["symbol"]))
    open_rows = []
    for key, row in sorted((ledger or {}).items()):
        if not isinstance(row, dict):
            continue
        qty = _num(row.get("qty_current"))
        if qty is None:
            qty = _num(row.get("qty_initial"))
        open_rows.append({"symbol": str(row.get("symbol") or key).upper(), "entry_date": row.get("entry_date"),
                          "entry_price": _num(row.get("entry_price")), "qty": qty, "path": row.get("path"), "scaled_out": bool(row.get("scaled_out"))})
    by: dict[str, dict] = {}

    def slot(sym: str) -> dict:
        return by.setdefault(sym, {"symbol": sym, "closed_trades": 0, "pnl_usd": None, "capital_usd": None, "gain_pct": None,
                                   "contribution_pp": None, "pnl_unavailable": 0, "open": False, "last_date": None})

    for r in trades:
        b = slot(r["symbol"])
        b["closed_trades"] += 1
        if r["pnl_usd"] is not None and r["cost_usd"]:
            b["pnl_usd"] = (b["pnl_usd"] or 0.0) + r["pnl_usd"]
            b["capital_usd"] = (b["capital_usd"] or 0.0) + r["cost_usd"]
            if r["contribution_pp"] is not None:
                b["contribution_pp"] = (b["contribution_pp"] or 0.0) + r["contribution_pp"]
        else:
            b["pnl_unavailable"] += 1
        b["last_date"] = max(filter(None, [b["last_date"], r["closed_date"], r["entry_date"]]), default=None)
    for o in open_rows:
        b = slot(o["symbol"])
        b["open"] = True
        b["last_date"] = max(filter(None, [b["last_date"], o["entry_date"]]), default=None)
    for b in by.values():
        if b["pnl_usd"] is not None:
            b["pnl_usd"] = round(b["pnl_usd"], 2)
            b["capital_usd"] = round(b["capital_usd"], 2)
            b["gain_pct"] = round(b["pnl_usd"] / b["capital_usd"] * 100.0, 3) if b["capital_usd"] else None
        if b["contribution_pp"] is not None:
            b["contribution_pp"] = round(b["contribution_pp"], 4)
    by_symbol = sorted(by.values(), key=lambda b: (b["last_date"] or "", b["symbol"]), reverse=True)
    priced = [r for r in trades if r["pnl_usd"] is not None and r["cost_usd"]]
    pnl_total = sum(r["pnl_usd"] for r in priced)
    capital_total = sum(r["cost_usd"] for r in priced)
    contrib = [r["contribution_pp"] for r in priced if r["contribution_pp"] is not None]
    return {"trades": trades, "open": open_rows, "by_symbol": by_symbol,
            "totals": {"closed_trades": len(trades), "open_positions": len(open_rows),
                       "pnl_usd": round(pnl_total, 2) if priced else None, "capital_usd": round(capital_total, 2) if priced else None,
                       "gain_pct": round(pnl_total / capital_total * 100.0, 3) if capital_total else None,
                       "contribution_pp": round(sum(contrib), 4) if contrib else None, "pnl_unavailable": len(trades) - len(priced)}}


def _attach_sleeve_trades(payload: dict, equity_raw: list | None) -> None:
    """Best-effort attach of ``sleeve_trades`` (the per-ticker view). Independent of the equity series: a missing or malformed blob leaves
    ``{"available": False}`` and every other field of the response untouched."""
    payload["sleeve_trades"] = {"available": False}
    try:
        closed = _download_json("flex-ledger", "closed-trades.json")
        ledger = _download_json("flex-ledger", "ledger.json")
        built = _sleeve_trades(closed if isinstance(closed, list) else [], ledger if isinstance(ledger, dict) else {}, equity_raw)
        if built["trades"] or built["open"]:
            payload["sleeve_trades"] = {"available": True, **built}
    except Exception:  # noqa: BLE001
        log.exception("sleeve trades attach failed (non-fatal)")
        payload["sleeve_trades"] = {"available": False}


def _attach_sleeve_series(payload: dict, cutoff_str: str) -> None:
    """Attach the Flex sleeve panel's data: the windowed contribution line (``_attach_sleeve_equity``) and the per-ticker trades view
    (``_attach_sleeve_trades``). Each degrades independently and neither can raise."""
    raw = _attach_sleeve_equity(payload, cutoff_str)
    _attach_sleeve_trades(payload, raw)


def _attach_quadrant_accountability(payload: dict, snap: dict | None) -> None:
    """Best-effort attach of the regime-call accountability scorecard
    (`quadrant_performance`, PR #42 Task E) to a performance response.
    Mirrors the `_attach_sleeve_series` contract exactly: an absent/malformed
    block must yield the response UNCHANGED except `quadrant_accountability`
    itself degrading to `{"available": False}` — never an exception, never a
    fabricated value. Echoes only — never recomputes an excess or a suspect
    flag; this API has no access to `risk-limits.json` (a separate
    deployment) so it cannot re-derive thresholds even if it wanted to.

    `trailing_window_sessions` is DISCOVERED from the bucket's own key names
    (`trailing_excess_pp_{N}` / `favored_sessions_{N}`) rather than hardcoded,
    so a future change to `risk-limits.json:quadrant_performance.
    trailing_window_sessions` does not silently blank this panel. The
    per-bucket output normalizes those dynamically-named keys to fixed names
    (`trailing_excess_pp` / `favored_sessions`) — the discovered `N` is
    surfaced once at the top level (`trailing_window_sessions`) for the
    renderer's copy (e.g. "8/20 sessions favored").
    """
    payload["quadrant_accountability"] = {"available": False}
    try:
        qp = (snap or {}).get("quadrant_performance") or {}
        buckets_in = qp.get("buckets")
        if not qp.get("available") or not isinstance(buckets_in, dict):
            return

        trailing_n: str | None = None
        for b in buckets_in.values():
            if not isinstance(b, dict):
                continue
            for k in b:
                if k.startswith("trailing_excess_pp_") and k[len("trailing_excess_pp_"):].isdigit():
                    trailing_n = k[len("trailing_excess_pp_"):]
                    break
            if trailing_n:
                break
        if trailing_n is None:
            return

        buckets_out: dict = {}
        for q, b in buckets_in.items():
            if not isinstance(b, dict):
                continue
            buckets_out[q] = {
                "cumulative_favored_excess_pp": b.get("cumulative_favored_excess_pp"),
                "trailing_excess_pp": b.get(f"trailing_excess_pp_{trailing_n}"),
                "favored_sessions": b.get(f"favored_sessions_{trailing_n}"),
                "favored_streak": b.get("favored_streak"),
                "suspect": bool(b.get("suspect")),
                "suspect_path": b.get("suspect_path"),
            }
        if not buckets_out:
            return

        payload["quadrant_accountability"] = {
            "available": True,
            "as_of": qp.get("as_of"),
            "trailing_window_sessions": int(trailing_n),
            "buckets": buckets_out,
        }
    except Exception:  # noqa: BLE001
        log.exception("quadrant accountability attach failed (non-fatal)")
        payload["quadrant_accountability"] = {"available": False}


_MACRO_AXIS_KEYS = ("direction", "confidence", "confidence_damped", "basis", "as_of", "stance",
                    "bridge_disagreement_score")


def _attach_macro_inputs(payload: dict, snap: dict | None) -> None:
    """Best-effort attach of the latest snapshot's Data-Freshness table (the collector's
    deterministic ``freshness`` block, the same one the daily report quotes verbatim) for the
    Performance tab's Overview. Same contract as ``_attach_quadrant_accountability``: an absent or
    malformed block degrades ``macro_inputs`` to ``{"available": False}`` and never raises.

    Echo only: value / as_of / days_stale / stale / convention / threshold_days come straight from
    ``freshness``; the prior-day comparison comes from ``series_deltas`` (absent -> None); the name
    and unit from ``macro.series_meta``. Nothing is re-derived here -- re-deriving GDPNow's as-of
    date is exactly the flip-flop the deterministic block exists to prevent. The three axis blocks
    are reduced to a few summary fields for the panel's header."""
    payload["macro_inputs"] = {"available": False}
    try:
        snap = snap or {}
        fr = snap.get("freshness") or {}
        fseries = fr.get("series")
        if not fr.get("available") or not isinstance(fseries, dict) or not fseries:
            return
        sd = snap.get("series_deltas") or {}
        dseries = (sd.get("series") or {}) if sd.get("available") else {}
        meta = ((snap.get("macro") or {}).get("series_meta")) or {}
        rows = []
        for sid, f in fseries.items():
            if not isinstance(f, dict):
                continue
            d = dseries.get(sid) if isinstance(dseries.get(sid), dict) else {}
            m = meta.get(sid) if isinstance(meta.get(sid), dict) else {}
            rows.append({
                "id": sid,
                "name": m.get("name"),
                "unit": m.get("unit"),
                "value": f.get("value"),
                "as_of": f.get("as_of"),
                "days_stale": f.get("days_stale"),
                "stale": f.get("stale"),
                "convention": f.get("convention"),
                "threshold_days": f.get("threshold_days"),
                "prior_value": d.get("prior_value"),
                "delta": d.get("delta"),
                "new_print": d.get("new_print"),
            })
        axes = {}
        for k in ("growth_axis", "inflation_axis", "policy_axis"):
            a = snap.get(k)
            if isinstance(a, dict):
                axes[k] = {f: a.get(f) for f in _MACRO_AXIS_KEYS if f in a}
        payload["macro_inputs"] = {
            "available": True,
            "prior_date": sd.get("prior_date") if sd.get("available") else None,
            "series": rows,
            "axes": axes,
        }
    except Exception:  # noqa: BLE001
        log.exception("macro inputs attach failed (non-fatal)")
        payload["macro_inputs"] = {"available": False}


def _pct_of(v):
    """A bucket figure as a plain number: the blocks carry either a bare % or a {total_pct|pct} dict."""
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    if isinstance(v, dict):
        for k in ("total_pct", "pct", "pct_of_equity"):
            x = v.get(k)
            if isinstance(x, (int, float)) and not isinstance(x, bool):
                return x
    return None


def _attach_quadrant_roster(payload: dict, snap: dict | None) -> None:
    """Best-effort attach of the quadrant -> ticker roster for the Performance tab (the report's
    "Mapping our core roles to quadrants" list, plus Table A/B figures). Never raises; anything
    missing degrades to ``{"available": False}`` or a ``None`` cell.

    Membership: ``quadrant_config.quadrants`` (published by the collector from QUADRANT_CONCENTRATE,
    i.e. each role's CONFIG ``selected``) with the snapshot's ``role_selection`` applied, so a role
    whose ``effective_selected`` differs (an auto-switched incumbent) shows the ticker actually
    traded, flagged with the config pick it replaced. ``roster_basis`` says which applied.
    Figures are echoed: ``quadrant_allocation.buckets`` (Table A Current),
    ``reference_weights.by_quadrant`` (Table A Reference), ``functional_coverage.quadrants``
    (Table B, not additive). Nothing is re-summed here."""
    payload["quadrant_roster"] = {"available": False}
    try:
        snap = snap or {}
        qmap = ((payload.get("quadrant_config") or {}).get("quadrants")) or {}
        if not isinstance(qmap, dict) or not qmap:
            return
        roles = ((snap.get("role_selection") or {}).get("roles")) or []
        by_selected = {}
        for r in roles if isinstance(roles, list) else []:
            if isinstance(r, dict) and r.get("selected"):
                by_selected[str(r["selected"]).upper()] = r
        qa = snap.get("quadrant_allocation") or {}
        buckets = (qa.get("buckets") or {}) if qa.get("available", True) else {}
        ref = ((snap.get("reference_weights") or {}).get("by_quadrant")) or {}
        fc = snap.get("functional_coverage") or {}
        fcq = (fc.get("quadrants") or {}) if fc.get("available", True) else {}

        def held_map(q):
            names = ((fcq.get(q) or {}).get("names")) or []
            return {str(n.get("ticker")).upper(): n.get("pct") for n in names if isinstance(n, dict)}

        any_role = False
        quads = {}
        for q in ("Q1", "Q2", "Q3", "Q4"):
            held = held_map(q)
            members = []
            for t in qmap.get(q) or []:
                t = str(t).upper()
                r = by_selected.get(t)
                eff = str(r.get("effective_selected") or t).upper() if r else t
                any_role = any_role or bool(r)
                members.append({
                    "ticker": eff,
                    "role": r.get("role_id") if r else None,
                    "switched_from": t if eff != t else None,
                    "held_pct": held.get(eff),
                })
            quads[q] = {
                "members": members,
                "current_pct": _pct_of(buckets.get(q)),
                "reference_pct": _pct_of(ref.get(q)),
                "coverage_pct": _pct_of(fcq.get(q)),
            }
        extras = {}
        for k, label in (("intl", "Intl (rotation-governed)"), ("cash_sleeve", "Cash sleeve (cash + SGOV)")):
            cur, rp = _pct_of(buckets.get(k)), _pct_of(ref.get(k))
            if cur is not None or rp is not None:
                extras[k] = {"label": label, "current_pct": cur, "reference_pct": rp}
        payload["quadrant_roster"] = {
            "available": True,
            "as_of": (payload.get("quadrant_config") or {}).get("as_of"),
            "roster_basis": "effective" if any_role else "config",
            "quadrants": quads,
            "extras": extras,
        }
    except Exception:  # noqa: BLE001
        log.exception("quadrant roster attach failed (non-fatal)")
        payload["quadrant_roster"] = {"available": False}


def _holdings_from(positions: list, balances: dict, prices: dict) -> list[dict]:
    """Current holdings valuation rows (shared by the cache + legacy paths)."""
    holdings = []
    total_mv = (balances or {}).get("netMv") or sum(
        (p.get("market_value") or 0) for p in positions
    )
    for p in positions:
        cost = p.get("cost_basis")
        mv   = p.get("market_value")
        tg   = p.get("total_gain")
        tg_pct = (tg / cost * 100) if (cost and tg is not None) else None
        holdings.append({
            "ticker": p.get("ticker"),
            "quantity": p.get("quantity"),
            "cost_basis": cost,
            "market_value": mv,
            "last_price": ((prices or {}).get(p.get("ticker")) or {}).get("c"),
            "total_gain": tg,
            "total_gain_pct": round(tg_pct, 2) if tg_pct is not None else None,
            "weight_pct": round((mv / total_mv * 100), 2) if (mv and total_mv) else None,
            "dividends_gain": None,  # TODO: requires FMP dividend history
        })
    holdings.sort(key=lambda h: -(h.get("market_value") or 0))
    return holdings


def _latest_snapshot():
    """(date, snapshot) for the most recent daily snapshot; (None, None) if none."""
    container = _blobs().get_container_client("daily-snapshots")
    names = []
    for b in container.list_blobs():
        stem = b.name.rsplit(".", 1)[0]
        if _DATE_RE.match(stem):
            names.append(stem)
    for d in sorted(names, reverse=True):
        snap = _download_json("daily-snapshots", f"{d}.json")
        if snap:
            return d, snap
    return None, None


@app.route(route="performance", methods=["GET"])
def performance(req: func.HttpRequest) -> func.HttpResponse:
    """Return time series for portfolio total value and SPY close, plus current
    holdings valuations. Query param: window=YTD|3M|6M|1Y|2Y|3Y|ALL (default 1Y).
    """
    from datetime import date, timedelta

    window = (req.params.get("window") or "1Y").upper()
    if window not in _WINDOW_DAYS:
        return _err(f"invalid window (use {list(_WINDOW_DAYS)})", 400)

    today = date.today()
    if window == "YTD":
        cutoff = date(today.year, 1, 1)
    elif window == "ALL":
        cutoff = date(1900, 1, 1)
    else:
        cutoff = today - timedelta(days=_WINDOW_DAYS[window])
    cutoff_str = cutoff.isoformat()

    try:
        # ── Fast path: the collector-owned compact cache (one small blob read
        # instead of one ~1.2 MB snapshot download per day in the window). Also
        # the only path that serves the quadrant-basket series + regime bands.
        cache = _download_json("performance", "equity-series.json")
        if isinstance(cache, list) and cache:
            qcfg = _download_json("performance", "quadrant-config.json") or {}
            pts = [p for p in cache if (p.get("date") or "") >= cutoff_str]
            series = [{
                "date": p.get("date"),
                "portfolio_value": p.get("equity"),
                "spy_close": p.get("spy_close"),
                "favored_bucket": p.get("favored_bucket") or [],
                "lean": p.get("lean"),
                # Task D (2026-08-21 measurement-integrity cycle): `_perf_point`
                # has always written `cash_pct` -- nothing downstream ever read
                # it (grep across web/ returned zero hits) even though cash is
                # a deliberate strategic position in this book. Absent -> None,
                # no exception (mirrors every other field here).
                "cash_pct": p.get("cash_pct"),
            } for p in pts]
            if series:
                p0 = series[0]["portfolio_value"]
                s0 = series[0]["spy_close"]
                for pt in series:
                    pt["portfolio_norm"] = (
                        round((pt["portfolio_value"] / p0) * 100, 3)
                        if p0 and pt["portfolio_value"] else None
                    )
                    pt["spy_norm"] = (
                        round((pt["spy_close"] / s0) * 100, 3)
                        if s0 and pt["spy_close"] else None
                    )
            qmap = qcfg.get("quadrants") or {}
            quadrant_index_meta = None
            if qmap:
                rows, coverage, quadrant_index_meta = _quadrant_series(pts, qmap)
                for pt, row, cov in zip(series, rows, coverage):
                    pt["quadrants"] = row
                    pt["quadrant_coverage"] = cov

            latest_date, snap = _latest_snapshot()
            pf = (snap or {}).get("portfolio") or {}
            balances = pf.get("balances") or {}
            holdings = _holdings_from(
                pf.get("positions") or [], balances, (snap or {}).get("prices") or {}
            )
            payload = {
                "window": window,
                "cutoff": cutoff_str,
                "as_of": latest_date,
                "series": series,
                "holdings": holdings,
                "balances": balances,
                "quadrant_config": qcfg or None,
                "quadrant_index_meta": quadrant_index_meta,
            }
            _attach_sleeve_series(payload, cutoff_str)
            _attach_quadrant_accountability(payload, snap)
            _attach_macro_inputs(payload, snap)
            _attach_quadrant_roster(payload, snap)
            return _json(payload)

        # ── Legacy fallback (cache not yet populated): full snapshot scan.
        container = _blobs().get_container_client("daily-snapshots")
        # List all snapshot blob names (cheap; metadata only).
        all_names = []
        for b in container.list_blobs():
            stem = b.name.rsplit(".", 1)[0]
            if _DATE_RE.match(stem) and stem >= cutoff_str:
                all_names.append(stem)
        all_names.sort()

        series = []
        latest_positions = []
        latest_balances = {}
        latest_prices = {}
        latest_date = None

        for d in all_names:
            snap = _download_json("daily-snapshots", f"{d}.json")
            if not snap:
                continue
            pf = snap.get("portfolio") or {}
            bal = pf.get("balances") or {}
            prices = snap.get("prices") or {}
            spy = (prices.get("SPY") or {}).get("c")
            # Performance basis = Alpaca paper-account EQUITY (cash + position
            # market value), NOT balances.totalAccountValue. `tav` was sourced
            # inconsistently across snapshots: a static config-fallback value
            # (~$44,195) on days before the paper account was funded, then the
            # live value (~$99K) after — which rendered as a fake +124% step.
            # Requiring paper_account.equity also makes the series begin on the
            # first funded/trading day (the account was seeded 2026-05-26), so
            # the chart starts when buying began rather than at a placeholder.
            # With no external cash flows into the paper account, normalized
            # equity %-change is the true (time-weighted) return vs SPY.
            equity = (snap.get("paper_account") or {}).get("equity")
            if equity is not None and spy is not None:
                series.append({
                    "date": d,
                    "portfolio_value": round(float(equity), 2),
                    "spy_close": round(float(spy), 4),
                })
            latest_date = d
            latest_positions = pf.get("positions") or latest_positions
            latest_balances  = bal or latest_balances
            latest_prices    = prices or latest_prices

        # Normalize both series to 100 at first point for chart comparability.
        if series:
            p0 = series[0]["portfolio_value"]
            s0 = series[0]["spy_close"]
            for pt in series:
                pt["portfolio_norm"] = round((pt["portfolio_value"] / p0) * 100, 3) if p0 else None
                pt["spy_norm"]       = round((pt["spy_close"] / s0) * 100, 3) if s0 else None

        holdings = _holdings_from(latest_positions, latest_balances, latest_prices)

        payload = {
            "window": window,
            "cutoff": cutoff_str,
            "as_of": latest_date,
            "series": series,
            "holdings": holdings,
            "balances": latest_balances,
        }
        _attach_sleeve_series(payload, cutoff_str)
        _attach_quadrant_accountability(payload, snap if all_names else None)
        _attach_macro_inputs(payload, snap if all_names else None)
        _attach_quadrant_roster(payload, snap if all_names else None)  # no quadrant_config here -> unavailable
        return _json(payload)
    except Exception as e:
        log.exception("performance failed")
        return _err(str(e), status=500)


# ============================================================================ EasyGrid (the C5 paper account)
# Views over the C5 engine's own blobs (web/api/easygrid.py computes every displayed value). The SWA never touches the C5 account.
# The ONE write path is the Controls card: it may write only c5-state/kill-switch.json and c5-state/realign-request.json, and it does
# so through two blob-scoped SAS URLs (C5_KILL_SWITCH_SAS_URL / C5_REALIGN_SAS_URL, injected from Key Vault at deploy time), so the
# credential itself cannot reach any other blob. SWA managed functions have no managed identity, which rules out an RBAC role here.

_EG_WRITE_TARGETS = {"kill_switch": "C5_KILL_SWITCH_SAS_URL", "realign": "C5_REALIGN_SAS_URL"}


def _easygrid_states() -> list[dict]:
    out = []
    try:
        for b in _blobs().get_container_client("c5-state").list_blobs():
            stem = b.name.rsplit(".", 1)[0]
            if (len(stem) == 6 and stem.isdigit()) or (stem[:2] in ("PT", "RA") and stem[2:].isdigit()):
                doc = _download_json("c5-state", b.name)
                if isinstance(doc, dict):
                    out.append(doc)
    except ResourceNotFoundError:
        return []
    return out


def _easygrid_blob(container: str, name: str, default=None):
    try:
        v = _download_json(container, name)
    except Exception:  # noqa: BLE001
        log.exception("easygrid blob %s/%s unreadable", container, name)
        return default
    return default if v is None else v


def _easygrid_log() -> list[dict]:
    text = _download_text("c5-state", "kill-switch-log.jsonl") or ""
    out = []
    for line in text.splitlines():
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


def _easygrid_write(which: str, doc: dict) -> None:
    """Write one of the two control documents through its own blob-scoped SAS URL. Nothing else can be written from here."""
    from azure.storage.blob import BlobClient
    url = os.environ.get(_EG_WRITE_TARGETS[which])            # KeyError for anything but the two allowed targets
    if not url:
        raise RuntimeError(f"{_EG_WRITE_TARGETS[which]} is not configured")
    BlobClient.from_blob_url(url).upload_blob(json.dumps(doc, indent=2).encode("utf-8"), overwrite=True)


@app.route(route="easygrid/summary", methods=["GET"])
def easygrid_summary(req: func.HttpRequest) -> func.HttpResponse:
    try:
        return _json(easygrid.summary(_easygrid_states(), _easygrid_blob("c5-equity-series", "series.json", []),
                                      _easygrid_blob("performance", "equity-series.json", []), _easygrid_blob("c5-state", "health.json"),
                                      _easygrid_blob("c5-ledger", "ledger.json"), _easygrid_blob("c5-state", "dry-run.json")))
    except Exception as e:  # noqa: BLE001
        log.exception("easygrid summary failed")
        return _err(str(e), status=500)


@app.route(route="easygrid/series", methods=["GET"])
def easygrid_series(req: func.HttpRequest) -> func.HttpResponse:
    try:
        return _json(easygrid.growth(_easygrid_states(), _easygrid_blob("c5-equity-series", "series.json", []),
                                     _easygrid_blob("performance", "equity-series.json", []), req.params.get("range") or "since_start"))
    except Exception as e:  # noqa: BLE001
        log.exception("easygrid series failed")
        return _err(str(e), status=500)


@app.route(route="easygrid/decisions", methods=["GET"])
def easygrid_decisions(req: func.HttpRequest) -> func.HttpResponse:
    try:
        return _json(easygrid.decisions(_easygrid_states()))
    except Exception as e:  # noqa: BLE001
        log.exception("easygrid decisions failed")
        return _err(str(e), status=500)


@app.route(route="easygrid/criteria", methods=["GET"])
def easygrid_criteria(req: func.HttpRequest) -> func.HttpResponse:
    try:
        return _json(easygrid.criteria(_easygrid_states(), _easygrid_blob("c5-state", "preview.json"), _easygrid_blob("c5-state", "dry-run.json")))
    except Exception as e:  # noqa: BLE001
        log.exception("easygrid criteria failed")
        return _err(str(e), status=500)


@app.route(route="easygrid/controls", methods=["GET", "POST"])
def easygrid_controls(req: func.HttpRequest) -> func.HttpResponse:
    principal = _client_principal(req)
    admin_ids = os.environ.get("EASYGRID_ADMIN_IDS", "")
    current = _easygrid_blob("c5-state", "kill-switch.json")
    if req.method == "GET":
        try:
            return _json(easygrid.controls_view(current, _easygrid_log(), easygrid.is_admin(principal, admin_ids),
                                                _easygrid_blob("c5-state", "realign-request.json")))
        except Exception as e:  # noqa: BLE001
            log.exception("easygrid controls read failed")
            return _err(str(e), status=500)
    try:
        body = req.get_json()
    except ValueError:
        body = None
    status, error, writes = easygrid.validate_control(principal, admin_ids, dict(req.headers), req.method, body, current)
    if error:
        log.warning("easygrid control rejected (%s): %s", status, error)
        return _err(error, status=status)
    try:
        for which in ("realign", "kill_switch"):              # the request first, so a resume never lands without its re-align
            if which in writes:
                _easygrid_write(which, writes[which])
    except Exception as e:  # noqa: BLE001
        log.exception("easygrid control write failed")
        return _err(f"write failed: {type(e).__name__}", status=500)
    log.info("easygrid control applied: %s by %s", (body or {}).get("action"), (principal or {}).get("userId"))
    return _json({"ok": True, "written": sorted(writes), "state": (writes.get("kill_switch") or current or {}).get("state")})
