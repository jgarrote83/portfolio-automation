// learning.html — the Improvement tab: the Learning Loop's monthly conclusions, its proposed rule changes (action
// items), the decided/applied changes with their mechanical grades, the daily self-grading feedback, and run health.
// Decisions stay gated by LEARNING_PHASE (3 = approve/reject live); the page itself is visible at every phase.
// Every number is echoed from /api/learning/proposals and /api/learning/feedback — nothing is recomputed here.
(() => {
  const isNum = (v) => typeof v === "number" && isFinite(v);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pct01 = (v) => isNum(v) ? `${Math.round(v * 100)}%` : "—";
  const pct = (v, d = 2) => isNum(v) ? `${v >= 0 ? "+" : ""}${v.toFixed(d)}%` : "—";
  const pp = (v, d = 2) => isNum(v) ? `${v >= 0 ? "+" : ""}${v.toFixed(d)}pp` : "—";
  const cls = (v) => !isNum(v) || v === 0 ? "" : (v > 0 ? "action-buy" : "action-sell");
  const TYPE = { 0: ["Note", "note", "#9aa3b5"], 1: ["Small change", "small", "#2bb673"], 2: ["Small change", "small", "#2bb673"], 3: ["Structural", "structural", "#e0a24d"] };
  const typeOf = (c) => TYPE[Number(c)] || TYPE[0];
  const badge = (c) => `<span class="lr-badge ${typeOf(c)[1]}">${typeOf(c)[0]}</span>`;
  const CMP = { lt: "<", lte: "≤", gt: ">", gte: "≥" };
  const QLABEL = { Q1: "Q1 Goldilocks", Q2: "Q2 Reflation", Q3: "Q3 Stagflation", Q4: "Q4 Deflation" };
  const PHASE = { 1: "Phase 1 · dry-run", 2: "Phase 2 · read-only", 3: "Phase 3 · full loop" };

  let state = { phase: 1, proposals: null, feedback: null };
  const $ = (id) => document.getElementById(id);
  const setHtml = (id, html) => { const el = $(id); if (el) el.innerHTML = html; };

  function parseJson(v, fallback) {
    if (v && typeof v === "object") return v;
    try { const x = JSON.parse(v || ""); return x ?? fallback; } catch { return fallback; }
  }
  function checkText(chk) {
    const c = parseJson(chk, null);
    if (!c || !c.metric) return "";
    return `fails if <code>${esc(c.metric)}</code> ${CMP[c.comparator] || "?"} ${esc(c.threshold)}` +
      (isNum(c.baseline) ? ` <span class="eg-muted">(baseline ${esc(c.baseline)})</span>` : "");
  }
  function statusWord(s) {
    if (s === "completed") return `<span class="lr-ok">✓ Completed</span>`;
    if (s === "failed_validation") return `<span class="lr-warn">⚠ Output rejected</span>`;
    if (s === "failed_error") return `<span class="lr-bad">✗ Crashed</span>`;
    return `<span class="eg-muted">${esc(s || "—")}</span>`;
  }
  function gradeWord(a) {
    if (!a) return `<span class="eg-muted">—</span>`;
    if (a.outcome_status === "resolved_correct") return `<span class="lr-ok">✓ Passed</span>`;
    if (a.outcome_status === "resolved_wrong") return `<span class="lr-bad">✗ Failed</span>`;
    if (a.outcome_status === "ungradable") return `<span class="lr-warn">? Ungradable</span>`;
    return `<span class="eg-muted">due ${esc(a.review_by || "—")}</span>`;
  }
  // First Saturday of the month — the reviewer timer's schedule (12:00 ET).
  function nextReview() {
    const now = new Date();
    for (let m = 0; m < 3; m++) {
      const d = new Date(now.getFullYear(), now.getMonth() + m, 1);
      while (d.getDay() !== 6) d.setDate(d.getDate() + 1);
      d.setHours(23, 59, 0, 0);
      if (d >= now) return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
    }
    return "—";
  }

  // ------------------------------------------------------------------------------------------------ header + keys
  function renderHeader(p, fb) {
    const phase = state.phase;
    setHtml("lr-phase", esc(PHASE[phase] || `Phase ${phase}`));
    const last = p.last_cycle;
    setHtml("lr-model", `Reviewer: ${esc((last && last.model) || "claude-sonnet-4-6")}`);
    setHtml("lr-next", `Next review: ${nextReview()}`);
    $("run-now").hidden = phase < 2;

    const banner = $("lr-banner");
    const msgs = [];
    if (last && last.status === "failed_error") msgs.push(`The last review (${esc(last.RowKey)}) crashed at stage <strong>${esc(last.stage || "?")}</strong>. See Run health.`);
    else if (last && last.status === "failed_validation") msgs.push(`The last review (${esc(last.RowKey)}) produced output that failed validation; nothing from it was surfaced. See Run health.`);
    if (!last) msgs.push("No review has completed yet. The first run will appear here.");
    if (phase < 3) msgs.push(`Approve/reject is locked (LEARNING_PHASE=${phase}); proposals are shown read-only.`);
    banner.innerHTML = msgs.join(" ");
    banner.hidden = !msgs.length;

    const cycles = p.cycles || [];
    const lastOk = cycles.find((c) => c.status === "completed");
    const pending = (p.pending || []).length;
    const history = p.history || [];
    const applied = history.filter((h) => h.status === "applied").length;
    const g = (fb && fb.amendment_grades) || {};
    const tr = (fb && fb.track_record) || {};
    const head = tr.headline_horizon || "60d";
    const hc = (tr.horizons || {})[head] || {};
    const orr = (fb && fb.override_record) || {};
    const ov = orr.overall || {};
    const card = (lab, val, sub, vcls = "num") =>
      `<div class="eg-key"><span class="lab">${lab}</span><span class="${vcls}">${val}</span><span class="sub">${sub}</span></div>`;
    setHtml("lr-keys", [
      card("Last review", last ? esc(last.RowKey) : "—", last ? statusWord(last.status) : "Not run yet"),
      card("Last conclusions", lastOk ? esc(lastOk.RowKey) : "—", lastOk ? `${lastOk.proposal_count ?? 0} proposal(s) · ${esc(lastOk.mode || "")}` : "None yet"),
      card("Action items", String(pending), pending ? "Waiting for your decision" : "Nothing waiting"),
      card("Changes applied", String(applied), `${g.graded || 0} graded · ${g.passed || 0} passed · ${g.failed || 0} failed`),
      card(`Call hit rate (${esc(head)})`, pct01(hc.hit_rate), isNum(hc.n) ? `n=${hc.n} matured calls vs SPY` : "No matured calls yet"),
      card("Override win rate", pct01(ov.win_rate), isNum(ov.n) ? `n=${ov.n}; disagreeing beat obeying` : "No graded overrides yet"),
    ].join(""));
    const cnt = $("lr-actions-count"); if (cnt) cnt.textContent = pending ? String(pending) : "";
  }

  // ------------------------------------------------------------------------------------------------ conclusions
  function renderConclusions(p) {
    const cycles = p.cycles || [];
    const done = cycles.filter((c) => c.status === "completed");
    const latest = done[0];
    if (!latest) {
      setHtml("lr-latest", `<h2>Latest conclusions</h2><div class="empty">No review has completed yet.` +
        `${cycles.length ? ` The last attempt (${esc(cycles[0].RowKey)}) ${cycles[0].status === "failed_error" ? "crashed" : "was rejected"} — see Run health.` : ""}</div>`);
    } else {
      const props = [...(p.pending || []), ...(p.history || [])].filter((x) => x.cycle === latest.RowKey);
      setHtml("lr-latest", `<div><h2>Latest conclusions · ${esc(latest.RowKey)}</h2>` +
        `<div class="meta"><span><strong>${esc(latest.trigger || "")}</strong> run</span><span>model <strong>${esc(latest.model || "")}</strong></span>` +
        `<span>mode <strong>${esc(latest.mode || "")}</strong></span><span><strong>${latest.proposal_count ?? 0}</strong> proposal(s)</span></div></div>` +
        `<p class="narrative">${esc(latest.narrative || "")}</p>` +
        (props.length ? `<div><h3>What it proposed</h3><ul class="pf-notes eg-small">${props.map((x) =>
          `<li>${badge(x.class)} ${esc(x.change_summary)} <span class="eg-muted">— ${esc(x.status)}</span></li>`).join("")}</ul></div>` : ""));
    }
    const earlier = done.slice(1);
    setHtml("lr-earlier", earlier.length ? earlier.map((c) =>
      `<details class="lr-card" style="--c:#343b4a"><summary><strong>${esc(c.RowKey)}</strong> · ${c.proposal_count ?? 0} proposal(s) · ${esc(c.mode || "")}</summary>` +
      `<p class="narrative" style="margin-top:8px">${esc(c.narrative || "")}</p></details>`).join("")
      : `<p class="eg-muted eg-small">No earlier completed reviews.</p>`);
  }

  // ------------------------------------------------------------------------------------------------ action items
  function proposalCard(x, decidable) {
    const ev = parseJson(x.evidence, []);
    const artifact = Number(x.class) === 3
      ? `<details><summary>Spec draft &amp; implementation brief</summary><pre>${esc(x.spec_draft || "")}</pre>` +
        `<button type="button" class="eg-btn" data-copy-brief="${esc(x.RowKey)}">Copy implementation brief</button></details>`
      : (x.diff ? `<details><summary>Exact change (${esc(x.target_file || "")})</summary><pre>${esc(x.diff)}</pre></details>` : "");
    return `<article class="lr-card" style="--c:${typeOf(x.class)[2]}">` +
      `<div class="top"><div><h3>${esc(x.change_summary || x.title)}</h3><div class="data">${esc(x.data_summary || "")}</div></div>${badge(x.class)}</div>` +
      `<dl>` +
      (Array.isArray(ev) && ev.length ? `<dt>Evidence</dt><dd><ul>${ev.map((e) => `<li>${esc(e)}</li>`).join("")}</ul></dd>` : "") +
      `<dt>Expected effect</dt><dd>${esc(x.expected_effect || "—")}</dd>` +
      `<dt>Falsifier</dt><dd>${esc(x.falsifier || "—")}${x.falsifier_check ? `<br><span class="eg-small">Graded test: ${checkText(x.falsifier_check)}</span>` : ""}</dd>` +
      `<dt>Review by</dt><dd>${esc(x.review_by || "—")}</dd>` +
      (x.re_review_of ? `<dt>Re-review of</dt><dd>${esc(x.re_review_of)}${x.is_revert ? " · <strong>revert</strong>" : ""}</dd>` : "") +
      `<dt>Proposed in</dt><dd>${esc(x.cycle || "")} · ${esc(x.RowKey)}</dd>` +
      `</dl>${artifact}` +
      (decidable
        ? `<div class="lr-decide"><button type="button" class="eg-btn approve" data-approve="${esc(x.RowKey)}">Approve → open PR</button>` +
          `<button type="button" class="eg-btn reject" data-reject="${esc(x.RowKey)}">Reject</button>` +
          `<input class="eg-input" type="text" placeholder="Reason (required to reject)" data-reason="${esc(x.RowKey)}" /></div>`
        : `<p class="eg-small eg-muted">Read-only until LEARNING_PHASE=3.</p>`) +
      `</article>`;
  }

  function renderActions(p) {
    const rows = p.pending || [];
    setHtml("lr-pending", rows.length ? rows.map((x) => proposalCard(x, state.phase >= 3)).join("")
      : `<div class="empty">No action items. New proposals appear after each monthly review.</div>`);
  }

  // ---------------------------------------------------------------------------------------------- changes & grades
  function renderChanges(p, fb) {
    const amd = new Map(((fb && fb.amendments) || []).map((a) => [a.proposal_id, a]));
    const rows = (p.history || []).slice().sort((a, b) => String(b.cycle || "").localeCompare(String(a.cycle || "")));
    if (!rows.length) { setHtml("lr-history", `<div class="empty">No decided proposals yet.</div>`); return; }
    setHtml("lr-history", `<table class="eg-table"><thead><tr><th>Cycle</th><th>Change</th><th>Type</th><th>Decision</th>` +
      `<th>Reason</th><th>PR</th><th>Graded test</th><th>Grade</th></tr></thead><tbody>` +
      rows.map((x) => {
        const a = amd.get(x.RowKey);
        const grade = x.status === "applied" ? gradeWord(a) : `<span class="eg-muted">—</span>`;
        const note = a && a.grade_note ? `<div class="eg-small eg-muted">${esc(a.grade_note)}</div>` : "";
        return `<tr><td class="mono">${esc(x.cycle)}</td><td>${esc(x.change_summary)}</td><td>${badge(x.class)}</td>` +
          `<td>${esc(x.status)}</td><td class="eg-small">${esc(x.decision_reason || "")}</td>` +
          `<td>${x.pr_url ? `<a href="${esc(x.pr_url)}" target="_blank" rel="noopener">PR</a>` : ""}</td>` +
          `<td class="eg-small">${checkText(x.falsifier_check) || esc(x.falsifier || "")}</td><td>${grade}${note}</td></tr>`;
      }).join("") + `</tbody></table>`);
  }

  // ------------------------------------------------------------------------------------------------ daily feedback
  function cellTable(title, obj, rateKey, extra) {
    const entries = Object.entries(obj || {}).filter(([, v]) => v && typeof v === "object" && isNum(v.n));
    if (!entries.length) return "";
    return `<h3>${title}</h3><table class="eg-table"><thead><tr><th>Group</th><th class="r">n</th><th class="r">${rateKey === "win_rate" ? "Win rate" : "Hit rate"}</th>${extra ? `<th class="r">Avg excess</th>` : ""}</tr></thead><tbody>` +
      entries.map(([k, v]) => `<tr><td>${esc(k.replace(/_/g, " "))}</td><td class="r mono">${v.n}</td><td class="r mono">${pct01(v[rateKey])}</td>` +
        (extra ? `<td class="r mono ${cls(v.avg_excess_pp)}">${pp(v.avg_excess_pp)}</td>` : "") + `</tr>`).join("") + `</tbody></table>`;
  }

  function renderFeedback(fb) {
    if (!fb) {
      ["lr-fb-calls", "lr-fb-overrides", "lr-fb-perf", "lr-fb-regime"].forEach((id) => setHtml(id, `<p class="eg-muted">Feedback data unavailable.</p>`));
      return;
    }
    setHtml("lr-fb-asof", `From the daily snapshot of ${esc(fb.as_of || "—")}. These are the numbers the reviewer reasons from, and the menu a change's graded test is chosen from.`);
    const tr = fb.track_record || {};
    setHtml("lr-fb-calls", `<div><h2>Own calls vs SPY</h2><p class="eg-small eg-muted pf-sub">Did each recommendation beat SPY over the following 30/60/90 days? Headline horizon ${esc(tr.headline_horizon || "60d")}.</p></div>` +
      (tr.caveat ? `<p class="pf-warn eg-small" style="margin:0">${esc(tr.caveat)}</p>` : "") +
      cellTable("By horizon", tr.horizons, "hit_rate") + cellTable("By layer", tr.by_layer, "hit_rate") +
      cellTable("By trigger", tr.by_trigger, "hit_rate") + cellTable("By thesis", tr.by_thesis, "hit_rate") +
      (tr.over_trading && isNum(tr.over_trading.avg_trades_per_day) ? `<p class="eg-small eg-muted">Avg trades per day: ${tr.over_trading.avg_trades_per_day}</p>` : ""));
    const o = fb.override_record || {};
    setHtml("lr-fb-overrides", `<div><h2>Overrides: did disagreeing beat obeying?</h2><p class="eg-small eg-muted pf-sub">Each time the analyst departed from the reference allocation, graded at its own deadline against what obeying would have returned.</p></div>` +
      (o.caveat || o.note ? `<p class="pf-warn eg-small" style="margin:0">${esc(o.caveat || o.note)}</p>` : "") +
      cellTable("Overall", o.overall ? { all: o.overall } : null, "win_rate", true) +
      cellTable("By direction", o.by_direction, "win_rate", true) + cellTable("By status", o.by_status, "win_rate", true) +
      cellTable("By premise", o.by_premise, "win_rate", true) + cellTable("Enforcement (not judgment)", o.enforced ? { enforced: o.enforced } : null, "win_rate", true));
    const pf = fb.performance || {};
    const roll = pf.rolling || {};
    setHtml("lr-fb-perf", `<div><h2>Scoreboard</h2><p class="eg-small eg-muted pf-sub">Account vs fully-invested SPY since inception${pf.inception_date ? ` (${esc(pf.inception_date)})` : ""}.</p></div>` +
      `<dl class="pf-stats"><dt>Account</dt><dd class="${cls(pf.return_since_inception_pct)}">${pct(pf.return_since_inception_pct)}</dd>` +
      `<dt>SPY</dt><dd>${pct(pf.spy_return_since_inception_pct)}</dd><dt>Excess vs SPY</dt><dd class="${cls(pf.excess_vs_spy_pp)}">${pp(pf.excess_vs_spy_pp)}</dd>` +
      `<dt>Max drawdown</dt><dd>${pct(pf.max_drawdown_pct)}</dd><dt>Days live</dt><dd>${esc(pf.days_live ?? "—")}</dd></dl>` +
      (Object.keys(roll).length ? `<h3>Rolling windows</h3><table class="eg-table"><thead><tr><th>Window</th><th class="r">Account</th><th class="r">SPY</th><th class="r">Excess</th></tr></thead><tbody>` +
        Object.entries(roll).map(([k, v]) => `<tr><td>${esc(k)}</td><td class="r mono">${pct((v || {}).account_pct)}</td><td class="r mono">${pct((v || {}).spy_pct)}</td>` +
          `<td class="r mono ${cls((v || {}).excess_pp)}">${pp((v || {}).excess_pp)}</td></tr>`).join("") + `</tbody></table>` : ""));
    const qp = fb.quadrant_performance || {};
    const b = qp.buckets || {};
    setHtml("lr-fb-regime", `<div><h2>Regime calls</h2><p class="eg-small eg-muted pf-sub">Excess vs SPY earned while each quadrant was favored. "Suspect" = lagging SPY long enough to question the call.</p></div>` +
      (Object.keys(b).length ? `<table class="eg-table"><thead><tr><th>Quadrant</th><th class="r">Excess while favored</th><th class="r">30d excess</th><th class="r">Streak</th><th>Flag</th></tr></thead><tbody>` +
        Object.entries(b).map(([q, v]) => `<tr><td>${esc(QLABEL[q] || q)}</td><td class="r mono ${cls(v.cumulative_favored_excess_pp)}">${pp(v.cumulative_favored_excess_pp)}</td>` +
          `<td class="r mono ${cls(v.excess_30d_pp)}">${pp(v.excess_30d_pp)}</td><td class="r mono">${esc(v.favored_streak ?? "—")}</td>` +
          `<td>${v.suspect ? `<span class="lr-bad">⚠ suspect</span>` : ""}</td></tr>`).join("") + `</tbody></table>`
        : `<p class="eg-muted">No regime scorecard in the latest snapshot.</p>`));
  }

  // ------------------------------------------------------------------------------------------------ run health
  function renderHealth(p) {
    const cycles = p.cycles || [];
    setHtml("lr-cycles", cycles.length ? `<table class="eg-table"><thead><tr><th>Cycle</th><th>Trigger</th><th>Status</th><th>Stage</th>` +
      `<th>Model</th><th>Mode</th><th class="r">Proposals</th><th>Error</th></tr></thead><tbody>` +
      cycles.map((c) => `<tr><td class="mono">${esc(c.RowKey)}</td><td>${esc(c.trigger || "")}</td><td>${statusWord(c.status)}` +
        `${c.repaired ? ` <span class="lr-warn" title="${esc(c.repair_errors || "")}">· repaired</span>` : ""}` +
        `${isNum(c.attempts) && c.attempts > 1 ? `<div class="eg-small eg-muted">attempt ${c.attempts}</div>` : ""}` +
        `${isNum(c.model_calls) ? `<div class="eg-small eg-muted" title="AI calls spent on this date (cap 3/day)">${c.model_calls}/3 AI calls</div>` : ""}</td>` +
        `<td>${esc(c.stage || "")}</td><td class="eg-small">${esc(c.model || "")}</td><td>${esc(c.mode || "")}</td>` +
        `<td class="r mono">${esc(c.proposal_count ?? "")}</td><td class="err">${esc(c.error || "")}` +
        `${c.repaired && c.repair_errors ? `<div class="eg-small eg-muted">First output was rejected, then fixed: ${esc(c.repair_errors)}</div>` : ""}</td></tr>`).join("") + `</tbody></table>`
      : `<div class="empty">No review runs recorded. Runs before 2026-11-27 crashed without leaving a record (a wrong config path); every run from now on is recorded here, including failures.</div>`);
  }

  // ------------------------------------------------------------------------------------------------ load + events
  async function load() {
    const errEl = $("lr-error");
    errEl.hidden = true;
    const [pr, fr] = await Promise.allSettled([
      window.pfauto.api("/api/learning/proposals"),
      window.pfauto.api("/api/learning/feedback"),
    ]);
    if (pr.status !== "fulfilled") {
      errEl.textContent = `Could not load the Learning Loop: ${pr.reason && pr.reason.message}`;
      errEl.hidden = false;
      return;
    }
    const p = pr.value;
    const fb = fr.status === "fulfilled" ? fr.value : null;
    state = { phase: Number(p.phase) || 1, proposals: p, feedback: fb };
    renderHeader(p, fb);
    renderConclusions(p);
    renderActions(p);
    renderChanges(p, fb);
    renderFeedback(fb);
    renderHealth(p);
  }

  async function decide(id, decision, reason) {
    if (decision === "reject" && !(reason && reason.trim())) { alert("A reason is required to reject."); return; }
    try {
      await window.pfauto.postJson("/api/learning/decision", { id, decision, reason });
      await load();
    } catch (e) {
      alert(`Error: ${e.message}`);
    }
  }

  document.addEventListener("click", (e) => {
    const ap = e.target.closest("[data-approve]");
    if (ap) { decide(ap.dataset.approve, "approve"); return; }
    const rj = e.target.closest("[data-reject]");
    if (rj) {
      const input = document.querySelector(`[data-reason="${CSS.escape(rj.dataset.reject)}"]`);
      decide(rj.dataset.reject, "reject", input ? input.value : "");
      return;
    }
    const cb = e.target.closest("[data-copy-brief]");
    if (cb) {
      const all = [...((state.proposals || {}).pending || []), ...((state.proposals || {}).history || [])];
      const row = all.find((x) => x.RowKey === cb.dataset.copyBrief);
      if (row && navigator.clipboard) navigator.clipboard.writeText(row.implementation_brief || "");
    }
  });

  $("run-now").addEventListener("click", async () => {
    const st = $("run-status");
    st.textContent = "Running the review… this can take a few minutes.";
    try {
      const result = await window.pfauto.postJson("/api/learning/run", {});
      st.textContent = result.status === "started" ? "Started — running in the background, check back shortly." : `Done: ${result.status}`;
      await load();
    } catch (e) {
      st.textContent = `Error: ${e.message}`;
    }
  });

  // Sub-tabs (same pattern as the Performance tab; selected tab kept in the URL hash).
  const TABS = ["conclusions", "actions", "changes", "feedback", "health"];
  function showTab(name, focus) {
    if (!TABS.includes(name)) name = "conclusions";
    TABS.forEach((t) => {
      const btn = $(`tab-btn-${t}`), panel = $(`tab-${t}`), on = t === name;
      btn.setAttribute("aria-selected", on ? "true" : "false");
      btn.tabIndex = on ? 0 : -1;
      panel.hidden = !on;
      if (on && focus) btn.focus();
    });
    if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
  }
  const tablist = $("lr-tabs");
  tablist.addEventListener("click", (e) => { const b = e.target.closest("[role=tab]"); if (b) showTab(b.dataset.tab); });
  tablist.addEventListener("keydown", (e) => {
    const cur = TABS.findIndex((t) => $(`tab-btn-${t}`).getAttribute("aria-selected") === "true");
    const next = { ArrowRight: (cur + 1) % TABS.length, ArrowLeft: (cur - 1 + TABS.length) % TABS.length, Home: 0, End: TABS.length - 1 }[e.key];
    if (next != null) { e.preventDefault(); showTab(TABS[next], true); }
  });
  window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));

  showTab(location.hash.slice(1) || "conclusions");
  load().catch((e) => { const el = $("lr-error"); el.textContent = `Error: ${e.message}`; el.hidden = false; });
})();
