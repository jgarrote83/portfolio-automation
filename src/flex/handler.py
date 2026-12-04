"""Intraday catalyst Flex engine — orchestration (thin glue).

Runs every ~15 minutes (gated by ``FLEX_ENABLED`` in function_app + the market
clock here). All decision logic lives in the pure modules (`reconcile`, `entry`,
`exit_state`, `indicators`); this module only fetches broker/market state, calls
them in the mandatory order, issues idempotent orders, and persists state.

Order of operations (mandatory): STEP 0 reconcile FIRST → clock gate → read
nominations → fetch bars → manage held names → enter (morning window
only) → persist flex-state / flex-decisions / flex-executions / ledger.

``dry_run=True`` computes and persists the would-do state but places no orders.
"""
from __future__ import annotations

import logging
import uuid
from datetime import date, datetime, timedelta, timezone

from flex import trades as flex_trades
from flex.config import load_flex_config
from flex.entry import build_conviction_entry, build_flex_entry
from flex.exit_state import build_flex_exit_state
from flex.killswitch import evaluate_kill_switch
from flex.ledger import new_entry, read_ledger, write_ledger
from flex.reconcile import reconcile_ledger
from flex.separation import flex_separation_set
from shared.clients.alpaca import AlpacaClient
from shared.keyvault import load_secrets
from shared.storage import (
    append_jsonl_blob,
    read_json_blob,
    read_trades,
    upsert_entity,
    write_json_blob,
)

logger = logging.getLogger(__name__)

_ET = "America/New_York"
_FLEX_COUNT_CAP = 10  # ≤ 10 flex tickers (matches the doctrine)


def run_flex_intraday(date_str: str | None = None, dry_run: bool = False) -> dict:
    cfg = load_flex_config()
    now_et = _now_et()
    today = date_str or now_et.strftime("%Y-%m-%d")
    logger.info("=== flex_intraday %s (dry_run=%s) ===", today, dry_run)

    secrets = load_secrets()
    key, secret = secrets.get("AlpacaApiKey"), secrets.get("AlpacaApiSecret")
    if not key or not secret:
        raise RuntimeError("Alpaca credentials missing from Key Vault")
    client = AlpacaClient(api_key=key, api_secret=secret)

    decisions: dict = {
        "ts": _now_utc_iso(), "date": today, "dry_run": dry_run,
        "reconcile": {}, "entries": [], "exits": [],
        "orders_issued": [], "orders_suppressed": [],
    }
    executions: list[dict] = []
    ledger = read_ledger()

    # ── STEP 0 — reconciliation FIRST (broker truth before any compute) ──────
    try:
        positions = client.list_positions()
        open_orders = client.list_orders("open", 500)
    except Exception:  # noqa: BLE001
        # 2026-11-30: this used to fall through with positions=[] — and reconcile
        # reads an empty position list as "every flex position closed at the
        # broker", recording a fill-less close for each and dropping the rows.
        # A failed read is not evidence of anything: skip the whole tick.
        logger.exception("Could not read positions/orders — tick SKIPPED, ledger left as-is")
        decisions["reconcile"] = {"skipped": "broker_read_failed"}
        _persist(today, decisions, ledger=ledger, executions=executions, market_closed=False)
        return {"status": "broker_read_failed", "date": today}

    ledger, exits_to_record, repairs, orphan_orders = reconcile_ledger(ledger, positions, open_orders)
    decisions["reconcile"] = {
        "repairs": repairs,
        "closed": [],
        "close_unconfirmed": [],
        "orphan_orders": orphan_orders,
    }
    kept_unconfirmed: set[str] = set()
    for ex in exits_to_record:
        sym, entry = ex["symbol"], ex["entry"]
        activities, confirmed = _broker_close_evidence(client, entry, sym)
        exit_reason = "stop_fill"
        if not confirmed:
            since = entry.get("close_unconfirmed_since") or today
            if _days_between(since, today) < _UNCONFIRMED_CLOSE_GRACE_DAYS:
                ledger[sym] = {**entry, "close_unconfirmed_since": since}
                kept_unconfirmed.add(sym)
                decisions["reconcile"]["close_unconfirmed"].append({"symbol": sym, "since": since})
                logger.error(
                    "%s missing from broker positions but NO broker sell fill since entry %s — "
                    "close NOT recorded; row kept (unmanaged) since %s and re-checked every tick",
                    sym, entry.get("entry_date"), since)
                continue
            # Grace exhausted: close it, honestly labelled — never as a "Stop hit".
            exit_reason = "closed_unconfirmed"
            logger.error("%s: no broker sell fill after %d days — closing as %s",
                         sym, _UNCONFIRMED_CLOSE_GRACE_DAYS, exit_reason)
        decisions["reconcile"]["closed"].append(sym)
        trade = None
        try:
            trade = _finalize_closed_trade(client, entry, sym, exit_reason, today, activities=activities)
        except Exception as cte:  # noqa: BLE001
            logger.exception("closed-trade finalize failed for %s (broker-truth path)", sym)
            _record_closed_trade_write_failure(decisions, sym, exit_reason, cte)
        _record_trade_history(
            today, sym, "sell", int(entry.get("qty_current") or 0),
            status="closed_at_broker" if confirmed else exit_reason,
            extra=_trade_history_extra(trade),
        )
    if kept_unconfirmed:
        # Their stops are still the row's own: keep them out of the orphan sweep.
        orphan_orders = [o for o in orphan_orders if o.get("symbol") not in kept_unconfirmed]
        decisions["reconcile"]["orphan_orders"] = orphan_orders
    if not dry_run:
        for rep in repairs:
            _apply_repair(client, rep, today, decisions, executions)
        _sweep_orphan_orders(client, orphan_orders, decisions)
        _repair_late_fills(client, positions, ledger, today, decisions)
    write_ledger(ledger)

    # ── STEP 1 — clock gate (closed → free no-op) ────────────────────────────
    try:
        is_open = bool(client.get_clock().get("is_open"))
    except Exception:  # noqa: BLE001
        logger.exception("Clock read failed — treating market as closed")
        is_open = False
    if not is_open:
        decisions["orders_suppressed"].append({"reason": "market_closed"})
        _persist(today, decisions, ledger=ledger, executions=executions,
                 market_closed=True)
        return {"status": "closed", "date": today, "reconcile": decisions["reconcile"]}

    # ── STEP 2 — nominations ─────────────────────────────────────────────────
    # Regime removed entirely (session 2026-09-12, B1/R1): there is no quadrant
    # to resolve, so this step is nominations only. See flex/entry.py's docstring.
    snapshot = read_json_blob("daily-snapshots", f"{today}.json") or {}
    daytrade_syms = _daytrade_ledger_symbols()
    held_syms = frozenset(str(p.get("symbol") or "").upper() for p in positions if p.get("symbol"))
    nominations = _flex_nominations(read_trades(today), held_symbols=held_syms, exclude=daytrade_syms)
    # Task B/E (2026-08-14 flex-conviction-path cycle) — the SECOND, parallel
    # nomination path: collector-computed (one-session lag, see
    # collector.handler._build_flex_conviction) rather than same-day LLM JSON,
    # since it needs the collector's own price cache for base_rate_up. Same
    # separation-set/daytrade exclusion as the catalyst path.
    # G-8 (2026-09-12): DORMANT by default — see FlexConfig.conviction_path_enabled.
    # Held conviction positions are still MANAGED to their exits below (the
    # release-driven exit and the ledger loop are untouched); only NEW conviction
    # entries are scoped out.
    conviction_candidates = (
        _flex_conviction_candidates(snapshot, held_symbols=held_syms, exclude=daytrade_syms)
        if cfg.conviction_path_enabled else {}
    )
    minutes = _session_minutes(client, today, now_et)
    # N3: minutes REMAINING in the session, for the late-entry cutoff. None when
    # the calendar is unreadable — `build_flex_entry` then applies no late bound
    # (degrades to pre-N3 behaviour) rather than silently blocking every entry.
    minutes_left = _session_minutes_remaining(client, today, now_et)
    if minutes_left is None:
        logger.warning("session minutes-to-close unavailable — late-entry cutoff not applied")
    # Flex Sleeve Performance Ledger Task B: read the funnel's catalyst_score
    # per symbol directly from the snapshot rather than trusting the model's
    # nomination JSON to echo it back — it's already reachable here.
    catalyst_lookup = _catalyst_score_lookup(snapshot)

    # ── STEP 3 — fetch bars for held ∪ nominated symbols ─────────────────────
    symbols = sorted(set(ledger) | {n["symbol"] for n in nominations} | set(conviction_candidates))
    minute_bars, daily_bars = _fetch_bars(client, symbols, today)

    equity = _equity(client)

    # ── STEP 4 — management (every in-hours tick) ────────────────────────────
    for sym in list(ledger.keys()):
        entry = ledger[sym]
        # A row kept because its broker close is unconfirmed has no visible
        # position this tick: never issue exit orders against it (a sell with
        # no shares would open a short). Reconcile clears the flag the moment
        # the position is visible again.
        if entry.get("close_unconfirmed_since"):
            decisions["exits"].append({"symbol": sym, "next_action": "close_unconfirmed"})
            continue
        # Task E release-driven exit: a conviction-path hold whose collector-
        # side hysteresis has fully released (no longer in today's active[]
        # list) exits HERE, bypassing the mechanical exit_state entirely — its
        # "shelf life" is the confirm/release hysteresis, not a calendar clock
        # (build_flex_exit_state's time_stop rule is skipped for this path;
        # see exit_state.py). A still-active conviction hold falls through to
        # the SAME mechanical stop/trail/scale-out machinery as catalyst.
        if str(entry.get("path") or "catalyst") == "conviction" and sym not in conviction_candidates:
            decisions["exits"].append({"symbol": sym, "next_action": "conviction_released"})
            if not dry_run:
                _act_on_release_exit(client, ledger, sym, today, decisions, executions)
            continue
        st = build_flex_exit_state(
            {**entry, "symbol": sym}, minute_bars.get(sym, []), daily_bars.get(sym, []), cfg, now_et,
        )
        decisions["exits"].append(st)
        if not dry_run:
            _act_on_exit(client, ledger, sym, st, today, decisions, executions)

    # ── STEP 5 — entry (morning window only) ─────────────────────────────────
    # Joint sleeve arbitration (DayTrade_Lab spec §1): the flex sleeve cap holds
    # across BOTH engines, so the lab's open notional consumes catalyst headroom.
    # S1 KILL SWITCH (2026-09-13). Evaluated AFTER management (STEP 4) and BEFORE
    # any entry, which is the whole design: a trip suppresses NEW positions while
    # existing ones are still managed to their exits normally -- never a forced
    # liquidation (a forced exit at a bad moment is its own risk, and the bracket
    # legs are already resting at the broker). Non-fatal, and it fails OPEN on the
    # evaluation (an unreadable ledger is not evidence of a blow-up) while the
    # PERSISTED sticky trip still binds through `read_kill_switch_state`.
    kill_state: dict = {}
    try:
        kill_state = evaluate_kill_switch(
            flex_trades.read_closed_trades(), equity, cfg,
            flex_trades.read_kill_switch_state(),
        )
        if kill_state.get("tripped") and kill_state.get("tripped_at") == "PENDING":
            kill_state["tripped_at"] = today
        flex_trades.write_kill_switch_state(kill_state)
    except Exception:  # noqa: BLE001
        logger.exception("kill-switch evaluation failed (non-fatal)")
    decisions["kill_switch"] = kill_state
    if kill_state.get("tripped"):
        logger.error("FLEX KILL SWITCH TRIPPED (%s) -- no new entries. %s",
                     kill_state.get("trip_reason"), kill_state.get("note"))
        decisions["orders_suppressed"].append(
            {"reason": f"kill_switch:{kill_state.get('trip_reason')}",
             "note": kill_state.get("note")})

    sleeve_used = _flex_notional(positions, ledger) \
        + _symbols_notional(positions, daytrade_syms)
    sleeve_cap_usd = cfg.sleeve_cap_pct / 100.0 * equity if equity else 0.0
    for nom in (nominations if not kill_state.get("tripped") else []):
        sym = nom["symbol"]
        if sym in ledger:
            continue
        if len(ledger) >= _FLEX_COUNT_CAP:
            decisions["orders_suppressed"].append({"symbol": sym, "reason": "flex_count_cap"})
            continue
        sleeve_room = max(0.0, sleeve_cap_usd - sleeve_used)
        cand = {"symbol": sym, "sector": _sector_for(sym, snapshot, nom)}
        e = build_flex_entry(
            cand, minute_bars.get(sym, []), daily_bars.get(sym, []),
            equity, minutes if minutes is not None else -1, cfg,
            sleeve_room_usd=sleeve_room,
            session_minutes_remaining=minutes_left,
        )
        decisions["entries"].append(e)
        if e["entry_trigger"] == "pass" and not dry_run:
            opened = _open_position(client, ledger, sym, e, nom, today, decisions, executions,
                                    catalyst_lookup.get(sym), path="catalyst")
            if opened:
                sleeve_used += e["notional_usd"]

    # Conviction-path entries — same sleeve budget/count cap, separate builder
    # (Task E) and separate cash-accommodation clamp (B5). Read once per tick:
    # a conviction entry must never drain literal cash/the cash sleeve below
    # the core floors (the M5 callback — see build_conviction_entry's docstring).
    literal_cash_usd, sgov_usd = _cash_figures(client, positions)
    for sym, conv in ({} if kill_state.get("tripped") else conviction_candidates).items():
        if sym in ledger:
            continue
        if len(ledger) >= _FLEX_COUNT_CAP:
            decisions["orders_suppressed"].append({"symbol": sym, "reason": "flex_count_cap"})
            continue
        sleeve_room = max(0.0, sleeve_cap_usd - sleeve_used)
        cand = {
            "symbol": sym, "sector": _sector_for(sym, snapshot, conv),
            "invalidation": conv.get("invalidation"),
        }
        e = build_conviction_entry(
            cand, minute_bars.get(sym, []), daily_bars.get(sym, []),
            equity, minutes if minutes is not None else -1, cfg,
            size_mult=float(conv.get("applied_size_mult") or 0.0),
            sleeve_room_usd=sleeve_room,
            literal_cash_usd=literal_cash_usd, sgov_usd=sgov_usd,
            session_minutes_remaining=minutes_left,
        )
        decisions["entries"].append(e)
        if e["entry_trigger"] == "pass" and not dry_run:
            nom_like = {**conv, "rationale": "; ".join(conv.get("evidence") or [])}
            opened = _open_position(client, ledger, sym, e, nom_like, today, decisions, executions,
                                    catalyst=None, path="conviction")
            if opened:
                sleeve_used += e["notional_usd"]
                literal_cash_usd = max(0.0, literal_cash_usd - e["notional_usd"])

    # ── STEP 6/7 — persist ───────────────────────────────────────────────────
    write_ledger(ledger)
    # Flex Sleeve Performance Ledger Task C: daily sleeve mark, upserted on
    # every in-hours tick (decision gate 1, PR body — this converges to the
    # LAST successful in-hours tick without needing to detect which tick is
    # "last"). Broker state is STEP 0's positions read (this tick's start),
    # same basis reconcile itself uses. Non-fatal — a mark failure must never
    # block ledger/state persistence.
    try:
        closed_trades = flex_trades.read_closed_trades()
        mark = flex_trades.build_sleeve_mark(today, positions, ledger, closed_trades, equity)
        flex_trades.upsert_equity_point(mark)
    except Exception:  # noqa: BLE001
        logger.exception("sleeve equity-mark write failed (non-fatal)")
    _persist(today, decisions, ledger=ledger, executions=executions, market_closed=False)
    return {
        "status": "ok", "date": today,
        "held": len(ledger), "entries_evaluated": len(decisions["entries"]),
        "orders_issued": len(decisions["orders_issued"]),
    }


# ---------------------------------------------------------------------------
# order actions (idempotent)
# ---------------------------------------------------------------------------

def _apply_repair(client, rep, today, decisions, executions) -> None:
    action, sym = rep.get("action"), rep.get("symbol")
    try:
        if action == "place_missing_stop":
            for oid in rep.get("cancel_order_ids", []):
                client.cancel_order(oid)
            qty = int(rep.get("qty") or 0)
            stop_price = float(rep.get("stop_price") or 0)
            if qty > 0 and stop_price > 0:
                # DAY, not GTC (session 2026-07-17, Task F3 — root-cause closure of
                # the MU incident): a stop order only triggers during regular hours
                # anyway, so DAY gives identical protection with no immortal stale
                # order surviving a ledger-row loss. It expires with the session and
                # is RE-PLACED every subsequent tick by this same repair path (STEP 0
                # runs every ~15 min; the very first in-hours tick after a DAY stop
                # expires overnight finds "no adequate resting stop" and replaces it)
                # — the tradeoff (no stop coverage on a day the flex run itself never
                # ticks) is covered by the F2 orphan sweep + the next run's repair.
                order = client.submit_order(
                    sym, qty, "sell", order_type="stop", time_in_force="day",
                    stop_price=round(stop_price, 2),
                    client_order_id=_coid(today, sym, "rep"),
                )
                _issued(decisions, executions, sym, "place_missing_stop", order)
        # resize/clear/record repairs are ledger-side only (already applied).
    except Exception as e:  # noqa: BLE001
        logger.exception("repair %s for %s failed", action, sym)
        decisions["orders_suppressed"].append({"symbol": sym, "reason": f"repair_error:{action}:{e}"})


def _is_flex_catalyst_order_id(client_order_id: str) -> bool:
    """True for a client_order_id this engine (or its pre-split predecessor)
    could have placed — the CURRENT ``FLEXC-`` prefix or the LEGACY pre-split
    ``flex-`` naming (e.g. the real 2026-07-08 MU repair stop,
    ``flex-2026-07-07-MU-rep-302e8f``, placed before the FLEXC-/FLEXD- split).
    Deliberately EXCLUDES ``FLEXD-`` (the DayTrade Lab's own namespace, a
    separate engine with its own ledger/reconciliation) and the daily
    executor's undecorated ``{date}-{trade_id}`` ids."""
    cid = client_order_id or ""
    return cid.startswith("FLEXC-") or cid.startswith("flex-")


def _sweep_orphan_orders(client, orphan_orders: list[dict], decisions: dict) -> None:
    """Cancel any resting order this engine could have placed for a symbol its
    ledger no longer tracks (session 2026-07-17, Task F2 — root-cause closure of
    the MU incident: a repair/entry stop orphaned when the ledger lost its row
    locked the position as broker collateral for 8+ sessions, invisible and
    unmanaged, until the daily executor's `_cancel_conflicting_orders` collided
    with it days later).

    Scoped to `_is_flex_catalyst_order_id` OR `engine_owned` (§8.2) — this is
    load-bearing: a
    daily-executor resting order or a DayTrade Lab (`FLEXD-`) order must NEVER be
    touched by this sweep; each is a different engine's own state. Best-effort:
    a cancel failure is logged and never raised — a sweep miss is caught by
    `_apply_repair`'s no-naked-long stop replacement next tick, and by the daily
    executor's own `_cancel_conflicting_orders` as the final backstop.
    """
    for o in orphan_orders or []:
        cid = str(o.get("client_order_id") or "")
        # §8.2 (2026-09-12): a bracket/OTO CHILD LEG carries a broker-assigned
        # UUID client_order_id, not `FLEXC-` (verified live). `engine_owned` is
        # set by `reconcile_ledger` when the order id came out of a ledger row
        # closed this tick — provably ours, so it is swept even though the
        # client-order-id test fails. The strict scoping doctrine is intact: a
        # daily-executor or DayTrade (`FLEXD-`) order is never engine_owned and
        # never matches the prefix, so it is still never touched.
        if not (_is_flex_catalyst_order_id(cid) or o.get("engine_owned")):
            continue
        oid = o.get("id")
        if not oid:
            continue
        try:
            client.cancel_order(oid)
            decisions.setdefault("orphan_orders_cancelled", []).append(
                {"symbol": o.get("symbol"), "client_order_id": cid, "order_id": oid},
            )
            logger.warning(
                "orphan order swept: %s (%s) for %s — ledger no longer tracks this symbol",
                oid, cid, o.get("symbol"),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("orphan order sweep: cancel %s (%s) failed: %s", oid, cid, e)


def _act_on_exit(client, ledger, sym, st, today, decisions, executions) -> None:
    action = st.get("next_action")
    entry = ledger.get(sym)
    if entry is None or action in ("hold", "unknown", "stopped"):
        if action in ("hold", "unknown"):
            decisions["orders_suppressed"].append(
                {"symbol": sym, "reason": f"no_action:{action}"})
        return
    try:
        if action == "time_stop":
            qty = int(st.get("scale_out_qty") or entry.get("qty_current") or 0)
            _cancel_stops(client, entry)
            if qty > 0:
                order = _exit_sell(client, entry, sym, qty, today, "tstop")
                _issued(decisions, executions, sym, "time_stop", order)
                fill_price = _order_fill_price(client, order.get("id"))
                extra_fill = {"date": today, "qty": qty, "price": fill_price, "reason": "time_stop"}
                trade = None
                try:
                    trade = _finalize_closed_trade(
                        client, entry, sym, "time_stop", today, extra_fill=extra_fill)
                except Exception as cte:  # noqa: BLE001
                    logger.exception("closed-trade finalize failed for %s (time_stop)", sym)
                    _record_closed_trade_write_failure(decisions, sym, "time_stop", cte)
                _record_trade_history(today, sym, "sell", qty, status="time_stop",
                                      extra=_trade_history_extra(trade))
            ledger.pop(sym, None)

        elif action == "scale_out":
            qty = int(st.get("scale_out_qty") or 0)
            if qty > 0:
                order = _exit_sell(client, entry, sym, qty, today, "scale")
                _issued(decisions, executions, sym, "scale_out", order)
                fill_price = _order_fill_price(client, order.get("id"))
                entry.setdefault("fills", []).append(
                    {"date": today, "qty": qty, "price": fill_price, "reason": "scale_out"})
                _record_trade_history(today, sym, "sell", qty, status="scale_out",
                                      extra=_trade_history_extra_partial(qty, fill_price))
                entry["qty_current"] = int(entry.get("qty_current") or 0) - qty
                entry["scaled_out"] = True
            # Move the stop to breakeven on the remainder.
            _replace_stop(client, entry, float(st.get("target_stop") or entry["current_stop"]),
                          today, sym, decisions, executions)

        elif action == "trail":
            _replace_stop(client, entry, float(st.get("target_stop") or entry["current_stop"]),
                          today, sym, decisions, executions)
    except Exception as e:  # noqa: BLE001
        logger.exception("exit action %s for %s failed", action, sym)
        decisions["orders_suppressed"].append({"symbol": sym, "reason": f"exit_error:{action}:{e}"})


def _open_position(client, ledger, sym, e, nom, today, decisions, executions, catalyst=None,
                    path: str = "catalyst") -> bool:
    qty = int(e["size_shares"])
    stop_price = round(float(e["stop_price"]), 2)
    take_profit_price = e.get("take_profit_price")
    try:
        if take_profit_price:
            # N2 (session 2026-09-12) — NATIVE OCO BRACKET: entry buy + a resting
            # take-profit LIMIT + a resting protective STOP, OCO'd so a fill on
            # one cancels the other. This is the architectural win the fixed
            # profile buys: the old design could not take profit at a price
            # (`trailing_stop` cannot be a bracket leg), so the spec settled for
            # an engine-managed pair with ~15-minute exit resolution
            # (Flex_Catalyst_Engine_v1.0 §10.1: "A first-target hit and reversal
            # inside a 15-min bucket can be missed"). With no trailing leg BOTH
            # exits now rest at the broker and fill CONTINUOUSLY — a +2% limit
            # fills whenever the price is touched, not on the next tick.
            #
            # The no-naked-long invariant is UNCHANGED: the stop is a bracket
            # child that arms on fill, exactly as the OTO stop did.
            order = client.submit_order(
                sym, qty, "buy", order_type="market", time_in_force="day",
                order_class="bracket",
                take_profit={"limit_price": round(float(take_profit_price), 2)},
                stop_loss={"stop_price": stop_price},
                client_order_id=_coid(today, sym, "entry"))
            _issued(decisions, executions, sym, "entry_bracket", order)
        else:
            # Defensive fallback: a builder that produced no take-profit level
            # still gets its protective stop. Never enter naked because the
            # profit leg is missing.
            logger.warning("%s: no take_profit_price — falling back to OTO entry", sym)
            order = client.submit_order(
                sym, qty, "buy", order_type="market", time_in_force="day",
                order_class="oto", stop_loss={"stop_price": stop_price},
                client_order_id=_coid(today, sym, "entry"))
            _issued(decisions, executions, sym, "entry_oto", order)
    except Exception as ex:  # noqa: BLE001
        logger.exception("Bracket entry for %s failed", sym)
        decisions["orders_suppressed"].append({"symbol": sym, "reason": f"entry_error:{ex}"})
        return False

    legs = order.get("legs") or []
    # Track BOTH child legs: the stop (so the no-naked-long repair path can see
    # it) and the take-profit limit (so a cancel/replace never orphans it).
    stop_ids = [str(leg.get("id")) for leg in legs
                if str(leg.get("type", "")).startswith("stop")
                or str(leg.get("type", "")) == "limit"]
    catalyst = catalyst or {}
    ledger[sym] = new_entry(
        sym, float(e["entry_price"]), today, stop_price, qty,
        order_ids=[str(order.get("id"))] + stop_ids,
        catalyst_score=catalyst.get("score"),
        score_components=catalyst.get("components"),
        nomination_thesis=nom.get("rationale") or "",
        path=path,
    )
    # Persist the ledger IMMEDIATELY on entry (defensive — MU orphan incident). The
    # tick otherwise only writes the ledger at end-of-STEP-6; a crash/timeout after
    # this fill but before that write left a broker position with no ledger row, and
    # reconcile never re-adopts broker orphans, so it went invisible with no exit.
    try:
        write_ledger(ledger)
    except Exception:  # noqa: BLE001
        logger.exception("ledger persist-on-entry for %s failed", sym)
    _record_trade_history(today, sym, "buy", qty, status="submitted", extra=_enums(nom, e))
    return True


def _replace_stop(client, entry, new_stop, today, sym, decisions, executions) -> None:
    new_stop = round(float(new_stop), 2)
    qty = int(entry.get("qty_current") or 0)
    if qty <= 0:
        return
    try:
        _cancel_stops(client, entry)
        # DAY, not GTC — same Task F3 rationale as the repair stop above: the
        # no-naked-long check in `reconcile_ledger` re-places a missing/inadequate
        # stop every in-hours tick, so a DAY trail/breakeven stop that expires
        # overnight is simply replaced fresh the next session.
        order = client.submit_order(
            sym, qty, "sell", order_type="stop", time_in_force="day",
            stop_price=new_stop, client_order_id=_coid(today, sym, "stop"))
        _issued(decisions, executions, sym, "stop_replace", order)
        entry["current_stop"] = new_stop
        entry["order_ids"] = [str(order.get("id"))]
    except Exception as e:  # noqa: BLE001
        logger.exception("stop replace for %s failed", sym)
        decisions["orders_suppressed"].append({"symbol": sym, "reason": f"stop_error:{e}"})


def _cancel_stops(client, entry) -> None:
    for oid in (entry.get("order_ids") or []):
        try:
            client.cancel_order(oid)
        except Exception:  # noqa: BLE001
            logger.warning("cancel stop %s failed", oid)


# Alpaca's "insufficient qty available for order" 403 — the shares exist but are
# reserved (`held_for_orders`) by the order ids it lists in `related_orders`.
_ALPACA_INSUFFICIENT_QTY = 40310000
_CANCEL_SETTLE_POLLS = 6          # × _CANCEL_SETTLE_SLEEP_S ≈ 3 s max per exit
_CANCEL_SETTLE_SLEEP_S = 0.5
_ORDER_FINAL = ("canceled", "filled", "expired", "rejected", "done_for_day")


def _orders_holding_shares(exc: Exception) -> list[str]:
    """The `related_orders` of an Alpaca insufficient-qty 403, else []."""
    resp = getattr(exc, "response", None)
    if resp is None or getattr(resp, "status_code", None) != 403:
        return []
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(body, dict) or body.get("code") != _ALPACA_INSUFFICIENT_QTY:
        return []
    return [str(i) for i in (body.get("related_orders") or []) if i]


def _is_own_order(client, entry: dict, order_id: str) -> bool:
    """True only for an order this engine provably placed: an id on the ledger
    row, or a `FLEXC-`/`flex-` client_order_id. A core-executor, C5 or DayTrade
    (`FLEXD-`) order is never ours — same scoping doctrine as the orphan sweep."""
    if order_id in {str(i) for i in (entry.get("order_ids") or [])}:
        return True
    try:
        o = client.get_order(order_id)
    except Exception:  # noqa: BLE001
        logger.warning("ownership lookup for order %s failed", order_id)
        return False
    return _is_flex_catalyst_order_id(str(o.get("client_order_id") or ""))


def _await_final(client, order_ids: list[str]) -> None:
    """Best-effort wait until each cancelled order reports a final status, so the
    shares it reserved are released before the retry. Never raises."""
    import time
    pending = list(order_ids)
    for _ in range(_CANCEL_SETTLE_POLLS):
        still = []
        for oid in pending:
            try:
                if str(client.get_order(oid).get("status") or "").lower() not in _ORDER_FINAL:
                    still.append(oid)
            except Exception:  # noqa: BLE001
                still.append(oid)
        pending = still
        if not pending:
            return
        time.sleep(_CANCEL_SETTLE_SLEEP_S)


def _exit_sell(client, entry: dict, sym: str, qty: int, today: str, kind: str) -> dict:
    """Market DAY sell for a flex exit (time stop, scale-out, conviction release).

    2026-11-30 fix (NEE incident): on 2026-11-04 NEE's time-stop sell was rejected
    every tick all afternoon with a 403 "insufficient qty available (requested 75,
    available 0)" — all 75 shares were reserved by order 29a492d3…, which was not
    on the ledger row, so `_cancel_stops` never cancelled it. The exit never went
    through. Now, on that specific 403, every order Alpaca names as holding the
    shares is cancelled IF it is provably flex's own (`_is_own_order`), and the
    sell is retried once. If ANY holding order belongs to another engine, nothing
    is cancelled and the original error is re-raised (logged loudly): flex never
    touches another engine's orders.
    """
    def _submit() -> dict:
        return client.submit_order(
            sym, qty, "sell", order_type="market", time_in_force="day",
            client_order_id=_coid(today, sym, kind))

    try:
        return _submit()
    except Exception as e:  # noqa: BLE001
        holding = _orders_holding_shares(e)
        if not holding:
            raise
        foreign = [oid for oid in holding if not _is_own_order(client, entry, oid)]
        if foreign:
            logger.error(
                "%s %s blocked: shares reserved by order(s) %s that flex did not place — "
                "not cancelling another engine's order; needs a human", sym, kind, foreign)
            raise
        for oid in holding:
            client.cancel_order(oid)
        _await_final(client, holding)
        logger.warning(
            "%s %s: cancelled flex's own order(s) %s that reserved the shares; retrying the sell",
            sym, kind, holding)
        return _submit()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _issued(decisions, executions, symbol, kind, order) -> None:
    rec = {
        "symbol": symbol, "kind": kind,
        "alpaca_order_id": order.get("id"),
        "alpaca_status": order.get("status"),
        "qty": order.get("qty"),
    }
    decisions["orders_issued"].append(rec)
    executions.append({**rec, "submitted_at": _now_utc_iso()})


def _flex_nominations(trades_doc, held_symbols: frozenset[str] = frozenset(),
                      exclude: frozenset[str] = frozenset()) -> list[dict]:
    """Nominations minus the flex separation set and ``exclude`` (the DayTrade
    Lab's open symbols — three-way separation, DayTrade_Lab spec §1).

    The separation set (`flex_separation_set`) is derived from the LIVE role config
    plus legacy-exit doctrine (decision D3), not a stale fixed roster — so every
    current pool member is blocked while re-enterable legacy names (INTC/MCK/PPA/
    EUAD) are nominatable once flat."""
    if not isinstance(trades_doc, dict):
        return []
    separation = flex_separation_set(frozenset(held_symbols))
    noms = trades_doc.get("flex_nominations") or []
    out = []
    for n in noms:
        if isinstance(n, dict) and n.get("symbol"):
            sym = str(n["symbol"]).upper()
            if sym not in separation and sym not in exclude:
                out.append({**n, "symbol": sym})
    return out


def _flex_conviction_candidates(
    snapshot: dict, held_symbols: frozenset[str] = frozenset(),
    exclude: frozenset[str] = frozenset(),
) -> dict[str, dict]:
    """Task B/E — today's ACTIVE flex-conviction nominations, read from the
    collector's same-day `flex_conviction` snapshot block (already
    hysteresis-confirmed, capped, calibrated — see
    `collector.handler._build_flex_conviction`). Same separation-set/exclude
    filtering as `_flex_nominations`; keyed by symbol (not a list) since this
    dict doubles as BOTH the entry candidate set (STEP 5) and the release-
    exit membership check (STEP 4) — a symbol's absence here IS the release
    signal for an already-held conviction position."""
    fc = snapshot.get("flex_conviction") or {}
    if not isinstance(fc, dict) or not fc.get("enabled"):
        return {}
    separation = flex_separation_set(frozenset(held_symbols))
    out: dict[str, dict] = {}
    for c in fc.get("active") or []:
        if not isinstance(c, dict) or not c.get("symbol"):
            continue
        sym = str(c["symbol"]).upper()
        if sym not in separation and sym not in exclude:
            out[sym] = c
    return out


def _cash_figures(client, positions: list[dict]) -> tuple[float, float]:
    """B5 — literal cash (Alpaca `cash`) and SGOV notional (from the SAME
    already-fetched `positions` list, zero extra calls for that half) — the
    two live inputs the cash-accommodation clamp checks a conviction entry
    against. Never raises; a read failure degrades to (0.0, 0.0) — the
    clamp then fails closed (zero room) rather than silently skipping the
    check on an error."""
    try:
        cash = float(client.get_account().get("cash") or 0)
    except Exception:  # noqa: BLE001
        logger.exception("cash read failed")
        cash = 0.0
    sgov = 0.0
    for p in positions or ():
        if str(p.get("symbol") or "").upper() == "SGOV":
            try:
                sgov = float(p.get("market_value") or 0)
            except (TypeError, ValueError):
                sgov = 0.0
            break
    return cash, sgov


def _act_on_release_exit(client, ledger, sym, today, decisions, executions) -> None:
    """Task E — full-qty market exit for a conviction-path hold whose
    collector-side hysteresis has released (mirrors the `time_stop` branch of
    `_act_on_exit` exactly, since it's the same mechanical action — sell the
    remainder, cancel stops, finalize — only the TRIGGER differs: hysteresis
    release rather than a calendar clock)."""
    entry = ledger.get(sym)
    if entry is None:
        return
    qty = int(entry.get("qty_current") or 0)
    try:
        _cancel_stops(client, entry)
        if qty > 0:
            order = _exit_sell(client, entry, sym, qty, today, "release")
            _issued(decisions, executions, sym, "conviction_released", order)
            fill_price = _order_fill_price(client, order.get("id"))
            extra_fill = {"date": today, "qty": qty, "price": fill_price, "reason": "conviction_released"}
            trade = None
            try:
                trade = _finalize_closed_trade(
                    client, entry, sym, "conviction_released", today, extra_fill=extra_fill)
            except Exception as cte:  # noqa: BLE001
                logger.exception("closed-trade finalize failed for %s (conviction_released)", sym)
                _record_closed_trade_write_failure(decisions, sym, "conviction_released", cte)
            _record_trade_history(today, sym, "sell", qty, status="conviction_released",
                                  extra=_trade_history_extra(trade))
        ledger.pop(sym, None)
    except Exception as e:  # noqa: BLE001
        logger.exception("release exit for %s failed", sym)
        decisions["orders_suppressed"].append({"symbol": sym, "reason": f"release_error:{e}"})


def _daytrade_ledger_symbols() -> frozenset[str]:
    """The DayTrade Lab's open symbols (blob read only — no daytrade import)."""
    data = read_json_blob("daytrade-ledger", "ledger.json")
    return frozenset(data.keys()) if isinstance(data, dict) else frozenset()


def _catalyst_score_lookup(snapshot: dict) -> dict[str, dict]:
    """symbol -> {"score":, "components":} from the collector's
    `catalyst_screen` ledger (catalyst-sleeve-funnel PR), so a flex entry
    carries the SAME score the discovery/ranking pipeline computed for it —
    read directly from the snapshot rather than trusting the model's
    nomination JSON to echo it back verbatim (Flex Sleeve Performance Ledger
    Task B: "if the funnel PR's components aren't reachable from
    _open_position, plumb them through the nomination" — they ARE reachable
    here, so no plumbing through the nomination is needed)."""
    cs = snapshot.get("catalyst_screen") or {}
    out: dict[str, dict] = {}
    for row in cs.get("ledger") or ():
        sym = str(row.get("symbol") or "").upper()
        if sym:
            out[sym] = {"score": row.get("score"), "components": row.get("components")}
    return out


def _order_fill_price(client, order_id) -> float | None:
    """Best-effort ACTUAL fill price for a just-submitted order — never the
    intended/modeled price ("reconciliation is broker truth"). None if the
    order hasn't confirmed a fill yet; the caller must not fabricate a
    fallback — an unpriced fill flows through to a null `pnl_usd` rather
    than a guessed one."""
    try:
        o = client.get_order(order_id)
        price = o.get("filled_avg_price")
        return float(price) if price is not None else None
    except Exception:  # noqa: BLE001
        logger.warning("fill-price lookup for order %s failed", order_id)
        return None


def _record_closed_trade_write_failure(decisions, symbol, exit_reason, error) -> None:
    """Surface a `_finalize_closed_trade` failure into the run's `decisions`
    dict (PR #37 pre-merge correction, Task 2) — swallowing the exception at
    the call site stays correct (bookkeeping must never block or corrupt an
    order action), but a persistent write failure dropping closed trades
    silently while the sleeve keeps trading would understate the performance
    curve with nothing anywhere surfacing it. Lands in the persisted
    flex-decisions blob (visible to the daily report), not just Azure logs.
    Visibility only — no retry, no dead-letter queue; recovery is a separate
    decision.
    """
    decisions.setdefault("closed_trade_write_failures", []).append({
        "symbol": symbol, "exit_reason": exit_reason, "error": str(error),
    })


_UNCONFIRMED_CLOSE_GRACE_DAYS = 7   # calendar days a fill-less "position gone" row is kept
_LATE_FILL_LOOKBACK_DAYS = 90       # fill-less closes older than this are left alone


def _repair_late_fills(client, positions: list[dict], ledger: dict, today: str, decisions: dict) -> None:
    """Attach the real broker sale to closed trades recorded with no sell fill.

    2026-11-30 NEE fix: the 2026-11-04 NEE record ("Stop hit", no exit, no P&L)
    was written while the broker still held the 75 shares; they were sold later
    (~2026-11-09) by another path, so the sleeve's realised P&L silently omits
    that trade. Each tick, every such record from the last 90 days whose symbol
    the broker no longer holds is matched to the broker sell fills since its
    entry (`flex_trades.attribute_late_sells`) and rewritten in place once the
    sells cover its full quantity. Bookkeeping only — never places an order.
    Non-fatal: any failure is logged and retried next tick.
    """
    try:
        closed = flex_trades.read_closed_trades()
        cutoff = (date.fromisoformat(today) - timedelta(days=_LATE_FILL_LOOKBACK_DAYS)).isoformat()
        todo = [t for t in closed if flex_trades.needs_late_fill_repair(t)
                and str(t.get("closed_date") or "") >= cutoff and t.get("symbol")]
        if not todo:
            return
        held = {str(p.get("symbol") or "").upper(): float(p.get("qty") or 0) for p in positions or ()}
        # Later flex entries per symbol bound each trade's sell window, so a
        # re-entry's sells are never attributed to an older trade.
        entries: dict[str, list[str]] = {}
        for t in closed:
            entries.setdefault(str(t.get("symbol") or "").upper(), []).append(str(t.get("entry_date") or ""))
        for sym, row in ledger.items():
            entries.setdefault(sym.upper(), []).append(str(row.get("entry_date") or ""))
        activities = client.get_activities("FILL", after=min(str(t.get("entry_date")) for t in todo))
        for t in todo:
            sym = str(t["symbol"]).upper()
            later = sorted(d for d in entries.get(sym, []) if d > str(t.get("entry_date") or ""))
            fixed = flex_trades.attribute_late_sells(
                t, flex_trades.fills_from_activities(activities, sym, "sell"),
                held.get(sym, 0.0), today, later_entry_date=later[0] if later else None)
            if fixed and flex_trades.replace_closed_trade(fixed):
                decisions.setdefault("late_fills_repaired", []).append(
                    {"symbol": sym, "trade_id": fixed.get("trade_id"), "pnl_usd": fixed.get("pnl_usd")})
                logger.warning("%s: fill-less close %s repaired from broker sells — pnl_usd=%s",
                               sym, fixed.get("trade_id"), fixed.get("pnl_usd"))
    except Exception:  # noqa: BLE001
        logger.exception("late-fill repair failed (non-fatal)")


def _days_between(a: str, b: str) -> int:
    try:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days
    except (TypeError, ValueError):
        return 0


def _broker_close_evidence(client, entry: dict, symbol: str) -> tuple[list[dict] | None, bool]:
    """(activities, confirmed) for a ledger row whose position is missing at the broker.

    2026-11-30 fix (NEE incident): on 2026-11-04 the post-close tick found NEE
    missing from the positions read and recorded a "Stop hit" close with no exit
    fill, then dropped the row — but the broker still held all 75 shares through
    2026-11-09. A position is only treated as closed when broker FILL activity
    shows sells since entry beyond what the row already recorded. A failed
    activity lookup is NOT confirmation. `activities` is handed to
    `_finalize_closed_trade` so it doesn't fetch twice (None = lookup failed).
    """
    try:
        activities = client.get_activities("FILL", after=entry.get("entry_date"))
    except Exception:  # noqa: BLE001
        logger.exception("fill-activity lookup for %s failed — close stays unconfirmed", symbol)
        return None, False
    sells = flex_trades.fills_from_activities(activities, symbol, "sell")
    recorded_qty = sum(float(f.get("qty") or 0) for f in (entry.get("fills") or []))
    sold_qty = sum(float(s.get("qty") or 0) for s in sells)
    return activities, sold_qty > recorded_qty + 1e-6


def _finalize_closed_trade(client, entry, symbol, exit_reason, today, extra_fill=None,
                           activities=None) -> dict | None:
    """Broker-truth trade close — the single funnel every close path routes
    through (Flex Sleeve Performance Ledger Task A). Reconciles the ledger
    row's own fill record against actual Alpaca FILL activity since entry,
    builds the closed-trade record, and writes it via the idempotent
    `flex_trades.record_closed_trade`.

    Returns the written record, or ``None`` when there is no confirmed
    broker BUY fill at all since entry — the entry-side failure path
    (nothing was ever actually bought; recording a "trade" here would
    fabricate an entry price for shares that were never bought, so nothing
    is recorded — this IS capturing the outcome, just as "no real trade
    occurred," not a silent drop).
    """
    entry_date = entry.get("entry_date") or today
    if activities is None:
        try:
            activities = client.get_activities("FILL", after=entry_date)
        except Exception:  # noqa: BLE001
            logger.exception("fill-activity lookup for %s failed", symbol)
            activities = []
    buys = flex_trades.fills_from_activities(activities, symbol, "buy")
    sells = flex_trades.fills_from_activities(activities, symbol, "sell")

    if not buys:
        logger.warning(
            "%s closed with no confirmed broker buy fill since %s — entry "
            "never filled at the broker; no closed-trade record written",
            symbol, entry_date,
        )
        return None

    broker_entry_price = round(
        sum(b["qty"] * b["price"] for b in buys) / sum(b["qty"] for b in buys), 4,
    )
    recorded = list(entry.get("fills") or [])
    # An unpriced extra_fill (get_order hadn't confirmed a fill yet at
    # submission time) must NOT be folded into `recorded` — merge_broker_fills
    # treats recorded qty as "already accounted for" and skips it, which would
    # let a null price silently shadow a real broker-confirmed one already
    # sitting in `sells`. Only a PRICED extra_fill short-circuits the broker
    # lookup; an unpriced one is left entirely to broker-truth reconciliation.
    if extra_fill is not None and extra_fill.get("price") is not None:
        recorded = recorded + [extra_fill]
    fills = flex_trades.merge_broker_fills(recorded, sells, exit_reason)

    trade = flex_trades.build_closed_trade(
        {**entry, "entry_price": broker_entry_price}, fills, exit_reason, today,
    )
    flex_trades.record_closed_trade(trade)
    return trade


def _trade_history_extra(trade: dict | None) -> dict:
    """Backfill `_record_trade_history`'s `extra={}` from a finalized closed
    trade so the TradeHistory audit trail and the closed-trade ledger agree
    (Task A) — two records that disagree are worse than one."""
    if not trade:
        return {}
    fills = trade.get("fills") or []
    priced = [f for f in fills if f.get("price") is not None]
    total_qty = sum(f.get("qty") or 0 for f in priced)
    price = None
    if priced and total_qty and len(priced) == len(fills):
        proceeds = sum((f.get("qty") or 0) * (f.get("price") or 0) for f in priced)
        price = round(proceeds / total_qty, 4)
    proceeds_usd = round(sum((f.get("qty") or 0) * (f.get("price") or 0) for f in priced), 2) \
        if priced else None
    return {
        "price": price,
        "proceeds_usd": proceeds_usd,
        "pnl_usd": trade.get("pnl_usd"),
        "trade_id": trade.get("trade_id"),
    }


def _trade_history_extra_partial(qty: int, price: float | None) -> dict:
    """Backfill for a scale_out's TradeHistory row — a partial realization,
    not yet a closed trade, so just the fill itself (Task A)."""
    if price is None:
        return {}
    return {"price": price, "proceeds_usd": round(qty * price, 2)}


def _sector_for(sym, snapshot, nom) -> str | None:
    if nom.get("sector"):
        return nom["sector"]
    for block in ("fundamentals", "flex_candidates"):
        data = snapshot.get(block) or {}
        prof = data.get(sym) if isinstance(data, dict) else None
        if isinstance(prof, dict) and prof.get("sector"):
            return prof["sector"]
    return None


def _enums(nom, e) -> dict:
    return {
        "layer": "flex",
        "flex_source": nom.get("flex_source") or "",
        "primary_trigger": nom.get("primary_trigger") or "",
        "thesis_type": nom.get("thesis_type") or "catalyst",
        "trigger_evidence": nom.get("trigger_evidence") or "",
        "catalyst_date": nom.get("catalyst_date") or "",
        "binding": e.get("binding") or "",
        "stop_loss": e.get("stop_price"),
    }


def _record_trade_history(today, symbol, side, qty, status, extra) -> None:
    try:
        upsert_entity("TradeHistory", {
            "PartitionKey": today[:7],
            "RowKey": f"FLEX-{today}-{symbol}-{side}-{uuid.uuid4().hex[:8]}",
            "symbol": symbol, "side": side, "layer": "flex",
            "status": status, "exec_qty": int(qty), "executed_at": today,
            "recommended_at": today, "engine": "flex_intraday",
            **(extra or {}),
        })
    except Exception as e:  # noqa: BLE001
        logger.warning("TradeHistory flex upsert failed for %s: %s", symbol, e)


def _fetch_bars(client, symbols, today):
    if not symbols:
        return {}, {}
    minute_bars, daily_bars = {}, {}
    try:
        minute_bars = client.get_bars(symbols, "1Min", start=f"{today}T00:00:00Z", feed="iex")
    except Exception:  # noqa: BLE001
        logger.exception("minute bars fetch failed")
    try:
        start = (date.today() - timedelta(days=90)).isoformat()
        daily_bars = client.get_bars(symbols, "1Day", start=start, feed="iex")
    except Exception:  # noqa: BLE001
        logger.exception("daily bars fetch failed")
    return minute_bars, daily_bars


def _session_minutes(client, today, now_et) -> float | None:
    try:
        cal = client.get_calendar(today, today)
        if not cal:
            return None
        oh, om = (int(x) for x in str(cal[0]["open"]).split(":"))
        open_et = now_et.replace(hour=oh, minute=om, second=0, microsecond=0)
        return (now_et - open_et).total_seconds() / 60.0
    except Exception:  # noqa: BLE001
        logger.exception("session-minutes calc failed")
        return None


def _session_minutes_remaining(client, today, now_et) -> float | None:
    """N3 — minutes until the session CLOSE, from the broker calendar's own
    `close` field. Reading the real close (not open + a hardcoded 390) is what
    makes this correct on a half-day; an early close is exactly the session where
    opening a position with no time to work is worst."""
    try:
        cal = client.get_calendar(today, today)
        if not cal:
            return None
        ch, cm = (int(x) for x in str(cal[0]["close"]).split(":"))
        close_et = now_et.replace(hour=ch, minute=cm, second=0, microsecond=0)
        return (close_et - now_et).total_seconds() / 60.0
    except Exception:  # noqa: BLE001
        logger.exception("session minutes-to-close calc failed")
        return None


def _equity(client) -> float:
    try:
        return float(client.get_account().get("equity") or 0)
    except Exception:  # noqa: BLE001
        logger.exception("equity read failed")
        return 0.0


def _flex_notional(positions, ledger) -> float:
    return _symbols_notional(positions, set(ledger))


def _symbols_notional(positions, symbols) -> float:
    total = 0.0
    for p in positions or []:
        sym = str(p.get("symbol", "")).upper()
        if sym in symbols:
            try:
                total += abs(float(p.get("market_value") or 0))
            except (TypeError, ValueError):
                pass
    return total


def _persist(today, decisions, ledger, executions, market_closed: bool = False) -> None:
    """Persist this tick's state, decisions log, and executions.

    2026-08-14 fix (flex-state stale-read incident): `flex-state/{date}.json`
    is a single blob overwritten every ~15-min tick, all 24 hours ("0 */15 * *
    * 1-5" — the clock gate, not the cron, does the real gating). Every
    trading day's LAST tick is unavoidably a post-close "market_closed" tick
    (STEP 1's early return, before entry/exit evaluation ever runs that tick)
    — so before this fix, the blob's FINAL state for ANY day was always the
    empty closed-tick stub, regardless of which day's file a reader looked
    at. The collector's own walkback (`for back in range(0, 8)`, taking the
    first EXISTING file) then found today's own empty pre-market stub at
    back=0 and never reached back far enough to see yesterday's real
    end-of-day activity — confirmed empirically: two real nominations
    (AVGO/ENTG) were evaluated 26 times each on 2026-08-11 per the
    `flex-decisions` JSONL log, yet every downstream snapshot showed
    `flex_state.entries: []` as if nothing had ever been evaluated.

    Fix, write-side only (the reader's existing walkback is already correct
    once "the file exists" becomes a meaningful signal — verified
    `read_json_blob` returns `None` on a missing blob, never raises, so the
    walkback already tolerates gaps):
    - On a market-closed tick, if today's file does not exist yet (a
      pre-market tick before this trading day has had ANY real activity),
      skip the flex-state write entirely — the file stays absent and the
      collector's walkback falls through to the PRIOR trading day's file,
      which (by this same rule) correctly holds ITS last real activity.
    - On a market-closed tick, if today's file DOES already exist (a real
      in-hours tick ran earlier today), carry its `entries`/`exits`
      forward untouched — only the administrative
      fields (`as_of`, `reconcile`, `held`) refresh every tick.
    - An in-hours tick (`market_closed is False`) is unchanged: always writes
      its own real evaluation.

    Session 2026-09-12 (B1/R1): the closed-tick sentinel was previously encoded
    as `quadrant_basis == "market_closed"` — a regime-shaped field carrying a
    non-regime meaning. Regime is gone from the sleeve, so the sentinel is now
    an explicit `market_closed` flag; the PR #40 carry-forward behaviour above
    is otherwise unchanged and still pinned by its own tests.
    """
    if market_closed:
        try:
            existing = read_json_blob("flex-state", f"{today}.json")
        except Exception:  # noqa: BLE001
            existing = None
        if existing is not None:
            flex_state = {
                **existing,
                "as_of": today,
                "reconcile": decisions.get("reconcile", {}),
                "held": sorted(ledger.keys()),
            }
            try:
                write_json_blob("flex-state", f"{today}.json", flex_state)
            except Exception:  # noqa: BLE001
                logger.exception("flex-state write failed")
        # else: no real tick has run yet today — deliberately skip the write.
    else:
        flex_state = {
            "as_of": today,
            "reconcile": decisions.get("reconcile", {}),
            "kill_switch": decisions.get("kill_switch", {}),
            "exits": decisions.get("exits", []),
            "entries": decisions.get("entries", []),
            "held": sorted(ledger.keys()),
        }
        try:
            write_json_blob("flex-state", f"{today}.json", flex_state)
        except Exception:  # noqa: BLE001
            logger.exception("flex-state write failed")

    append_jsonl_blob("flex-decisions", f"{today}.jsonl", decisions)
    if executions:
        try:
            write_json_blob("flex-executions", f"{today}.json",
                            {"date": today, "executions": executions})
        except Exception:  # noqa: BLE001
            logger.exception("flex-executions write failed")


def _coid(today, sym, kind) -> str:
    # FLEXC- namespaces catalyst-engine orders vs the DayTrade Lab's FLEXD-
    # (DayTrade_Lab spec §1). Reconcile keys on the ledger, not the prefix, so
    # pre-existing "flex-" orders remain managed.
    return f"FLEXC-{today}-{sym}-{kind}-{uuid.uuid4().hex[:6]}"[:48]


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_et() -> datetime:
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo(_ET))
    except Exception:  # noqa: BLE001
        # Fallback: UTC minus 4h ≈ EDT (only the date/window math depends on this;
        # the real session open comes from Alpaca's calendar).
        return datetime.now(timezone.utc).astimezone()
