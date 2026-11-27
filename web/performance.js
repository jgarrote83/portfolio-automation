// performance.html — portfolio + Dalio-quadrant baskets vs SPY, regime shading by favored bucket, the Flex sleeve panel and the
// holdings valuation, split into four sub-tabs (Overview / Regimes / Flex sleeve / Holdings) under a shared key-numbers strip.
// Layout and panel styling follow the EasyGrid tab (easygrid.css + performance.css). Every displayed number is either echoed from
// /api/performance or plain arithmetic over its series (returns, drawdown, session counts) — no skill statistic is computed here.
(() => {
  const isNum = (v) => typeof v === "number" && isFinite(v);
  const esc = (s) => String(s == null ? "" : s)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  const fmtMoney = (v) => !isNum(v) ? "—"
    : Number(v).toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 2 });
  const fmtMoney0 = (v) => !isNum(v) ? "—"
    : Number(v).toLocaleString(undefined, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
  const fmtPct = (v) => !isNum(v) ? "—" : `${v >= 0 ? "+" : ""}${Number(v).toFixed(2)}%`;
  const fmtPctU = (v, d = 1) => !isNum(v) ? "—" : `${Number(v).toFixed(d)}%`;
  const fmtPp = (v) => !isNum(v) ? "—" : `${v >= 0 ? "+" : ""}${Number(v).toFixed(2)}pp`;
  const fmtQty = (v) => v == null ? "" : Number(v).toLocaleString(undefined, { maximumFractionDigits: 4 });
  const cls = (v) => !isNum(v) || v === 0 ? "" : (v > 0 ? "action-buy" : "action-sell");
  const signCls = (v) => !isNum(v) || v === 0 ? "" : (v > 0 ? "pos" : "neg");

  // Quadrant identity colors — fixed per entity, validated as a set with
  // portfolio blue + SPY red against the panel surface (all ≥3:1, CVD ΔE ≥ 13).
  const QUADS = ["Q1", "Q2", "Q3", "Q4"];
  const QCOLOR = { Q1: "#199e70", Q2: "#d95926", Q3: "#c98500", Q4: "#9085e9" };
  const QTINT  = { Q1: "rgba(25,158,112,.10)", Q2: "rgba(217,89,38,.10)",
                   Q3: "rgba(201,133,0,.10)",  Q4: "rgba(144,133,233,.10)" };
  const QLABEL = { Q1: "Q1 Goldilocks", Q2: "Q2 Reflation",
                   Q3: "Q3 Stagflation", Q4: "Q4 Deflation" };
  const PF_COLOR = "#4f8cff";
  const SPY_COLOR = "#e0524d";

  // Flex sleeve panel (session 2026-08-10, Flex Sleeve Performance Ledger
  // Task E). #b8348f validated with scripts/validate_palette.js (dataviz
  // skill) against the panel surface (#161a22, dark mode) and every existing
  // series color in this file: contrast >=3:1 and CVD ΔE >=8 (a clean PASS,
  // not the 6-8 WARN band) on every pair, normal-vision ΔE >=15 on every
  // pair (well above the hard-fail floor); worst simulated-CVD pair is vs Q1
  // green at ΔE 9.5 — full details in the PR body. A muted grey substitutes
  // for it below the N=30 sample floor (never a skill/win-rate stat here).
  const SLEEVE_COLOR = "#b8348f";
  const SLEEVE_THIN_COLOR = "#5a6070";
  const SLEEVE_MIN_N = 30;
  // Trade markers on the sleeve chart. Shape carries the outcome as well as colour (triangle up = profit, down =
  // loss, circle = P&L unavailable, hollow diamond = ticker chosen), so no meaning rests on red-vs-green alone.
  const MARK_GAIN = "#2bb673";
  const MARK_LOSS = "#e0524d";
  const MARK_NEUTRAL = "#8a93a6";
  const MARK_PANEL = "#161a22";

  const GRID = "#262c38";
  const TICK = "#9aa3b5";

  let chart = null;
  let sleeveChart = null;
  let ddChart = null;
  let regimeKeys = [];  // per-point favored-bucket key, set before chart build
  let leanKeys = [];    // per-point transition-lean key, set before chart build
  let loadSeq = 0;      // ignore a slow response that a newer window click has superseded

  // ------------------------------------------------------------------------------------------------ helpers
  // Window return (%) of a series of values; null when the first or last value is missing.
  function windowReturn(series, key) {
    if (!series.length) return null;
    const a = series[0][key], b = series[series.length - 1][key];
    return isNum(a) && isNum(b) && a !== 0 ? ((b / a) - 1) * 100 : null;
  }
  // Per-point % below the running peak (<= 0), and the deepest value.
  function drawdown(series, key) {
    let peak = null, worst = null;
    const line = series.map((p) => {
      const v = p[key];
      if (!isNum(v)) return null;
      if (peak == null || v > peak) peak = v;
      const dd = (v / peak - 1) * 100;
      if (worst == null || dd < worst) worst = dd;
      return dd;
    });
    return { line, worst };
  }
  function lastWhere(series, pred) {
    for (let i = series.length - 1; i >= 0; i--) if (pred(series[i])) return series[i];
    return null;
  }
  function membersText(list) {
    if (Array.isArray(list)) return list.length ? list.map(esc).join(", ") : "—";
    if (isNum(list)) return String(list);
    return "—";
  }
  function setHtml(id, html) {
    const el = document.getElementById(id);
    if (el) el.innerHTML = html;
  }

  // ------------------------------------------------------------------------------------------------- load
  async function load(windowKey) {
    const seq = ++loadSeq;
    const errEl = document.getElementById("pf-error");
    errEl.hidden = true;
    setHtml("pf-asof", "Loading…");
    try {
      const data = await window.pfauto.api(`/api/performance?window=${encodeURIComponent(windowKey)}`);
      if (seq !== loadSeq) return;
      renderChart(data);
      renderDrawdownChart(data);
      renderSleeveChart(data);  // after renderChart -- shares its regimeKeys
      renderKeys(data);
      renderRegimeNow(data);
      renderQuadRank(data);
      renderBook(data);
      renderQuadSummary(data);
      renderQuadAccountability(data);
      renderRegimeTime(data);
      renderSleeveKeys(data);
      renderSleeveSummary(data);
      renderSleeveTrades(data);
      renderLeanLegend(data);
      renderTable(data);
      renderAlloc(data);
      renderMacro(data);
      renderQuadMap(data);
    } catch (e) {
      if (seq !== loadSeq) return;
      setHtml("pf-asof", "As of —");
      errEl.textContent = `Could not load performance data: ${e.message}`;
      errEl.hidden = false;
    }
  }

  // ------------------------------------------------------------------------------------------- key numbers
  function keyCard(label, valueHtml, sub, valueCls = "num", title = "") {
    return `<div class="eg-key"${title ? ` title="${esc(title)}"` : ""}><span class="lab">${label}</span>` +
      `<span class="${valueCls}">${valueHtml}</span><span class="sub">${sub}</span></div>`;
  }

  function renderKeys(data) {
    const series = data.series || [];
    document.getElementById("as-of").textContent = data.as_of || "—";
    setHtml("pf-asof", `As of ${esc(data.as_of || "—")} &middot; ${series.length} obs`);
    const el = document.getElementById("pf-keys");
    if (!series.length) {
      el.innerHTML = `<div class="eg-key"><span class="lab">This window</span><span class="word sm">No data</span>` +
        `<span class="sub">Nothing recorded in this window yet.</span></div>`;
      return;
    }
    const last = series[series.length - 1];
    const pfRet = windowReturn(series, "portfolio_value");
    const spyRet = windowReturn(series, "spy_close");
    const alpha = pfRet != null && spyRet != null ? pfRet - spyRet : null;
    const pfDd = drawdown(series, "portfolio_value").worst;
    const spyDd = drawdown(series, "spy_close").worst;
    const fav = lastWhere(series, (p) => p.favored_bucket && p.favored_bucket.length);
    const favQs = fav ? fav.favored_bucket.filter((q) => QLABEL[q]) : [];
    const lean = last.lean && last.lean.projected_quadrant ? last.lean : null;
    const cashPt = lastWhere(series, (p) => isNum(p.cash_pct));

    const favHtml = favQs.length
      ? favQs.map((q) => `<span><span class="pf-swatch" style="background:${QCOLOR[q]}"></span>${esc(QLABEL[q])}</span>`).join("")
      : "—";
    const leanSub = lean
      ? `Lean toward ${esc(lean.projected_quadrant)} (${esc(lean.direction || "")}, ${Math.round((lean.staged_fraction || 0) * 100)}%)` +
        (lean.inert === true ? " — gate-blocked" : (lean.inert == null ? " — deployability unknown" : ""))
      : "No transition lean";

    el.innerHTML = [
      keyCard("Portfolio", fmtPct(pfRet), `Equity ${fmtMoney0(last.portfolio_value)}`, `num ${signCls(pfRet)}`),
      keyCard("S&amp;P 500 (SPY)", fmtPct(spyRet), `SPY close ${isNum(last.spy_close) ? "$" + last.spy_close.toFixed(2) : "—"}`, `num ${signCls(spyRet)}`),
      keyCard("vs S&amp;P 500", fmtPp(alpha), alpha == null ? "—" : (alpha >= 0 ? "Ahead of SPY this window" : "Behind SPY this window"),
        `num ${signCls(alpha)}`, "Portfolio window return minus SPY window return, in percentage points"),
      keyCard("Worst drop from peak", fmtPctU(pfDd, 2), `S&amp;P 500: ${fmtPctU(spyDd, 2)}`, "num",
        "Deepest fall below the running high within this window (portfolio equity; SPY close)"),
      keyCard("Favored regime", favHtml, leanSub, "word sm pf-regime-word"),
      keyCard("Cash", cashPt ? fmtPctU(cashPt.cash_pct) : "—", cashPt ? `of equity on ${esc(cashPt.date)}` : "Not recorded", "num"),
    ].join("");
  }

  // ---------------------------------------------------------------------------------------- Overview rail
  function renderRegimeNow(data) {
    const series = data.series || [];
    const el = document.getElementById("pf-regime-now");
    if (!series.length) { el.innerHTML = `<h3>Regime now</h3><p class="eg-muted eg-small">No data in this window.</p>`; return; }
    const keyOf = (p) => (p.favored_bucket || []).join("+");
    const last = series[series.length - 1];
    const k = keyOf(last);
    let i = series.length - 1;
    while (i > 0 && keyOf(series[i - 1]) === k) i--;
    const streak = series.length - i;
    const qs = k ? k.split("+").filter((q) => QLABEL[q]) : [];
    const big = qs.length
      ? qs.map((q) => `<span><span class="pf-swatch" style="background:${QCOLOR[q]}"></span>${esc(QLABEL[q])}</span>`).join("")
      : `<span class="eg-muted">None favored</span>`;
    const lean = last.lean && last.lean.projected_quadrant ? last.lean : null;
    let leanTxt = "None";
    if (lean) {
      const state = lean.inert == null ? "deployability unknown" : (lean.inert ? "gate-blocked, not buyable" : "active");
      leanTxt = `${esc(lean.projected_quadrant)} · ${esc(lean.direction || "—")} · ${Math.round((lean.staged_fraction || 0) * 100)}% staged · ${state}`;
    }
    el.innerHTML = `<h3>Regime now</h3>` +
      `<div class="pf-regime-big">${big}</div>` +
      `<dl class="pf-stats">` +
      `<dt>Favored since</dt><dd>${esc(series[i].date)}</dd>` +
      `<dt>Sessions in a row</dt><dd>${streak}</dd>` +
      `</dl>` +
      `<div class="eg-small"><span class="eg-muted">Transition lean:</span> ${leanTxt}</div>`;
  }

  // Window return per line (portfolio, SPY, four baskets), ranked, as bars centred on zero.
  function renderQuadRank(data) {
    const el = document.getElementById("pf-quad-rank");
    const series = data.series || [];
    if (!series.length) { el.innerHTML = `<h3>This window, ranked</h3><p class="eg-muted eg-small">No data.</p>`; return; }
    const lastQ = lastWhere(series, (p) => p.quadrants);
    const rows = [
      { key: "pf", label: "Portfolio", color: PF_COLOR, ret: windowReturn(series, "portfolio_value") },
      { key: "spy", label: "S&P 500 (SPY)", color: SPY_COLOR, ret: windowReturn(series, "spy_close") },
      ...QUADS.map((q) => ({
        key: q, label: QLABEL[q], color: QCOLOR[q],
        ret: lastQ && isNum(lastQ.quadrants[q]) ? lastQ.quadrants[q] - 100 : null,
      })),
    ].filter((r) => isNum(r.ret)).sort((a, b) => b.ret - a.ret);
    const max = Math.max(1, ...rows.map((r) => Math.abs(r.ret)));
    const bestQ = rows.find((r) => QLABEL[r.key]);
    el.innerHTML = `<h3>This window, ranked</h3>` +
      `<ul class="pf-bars">${rows.map((r) => {
        const w = Math.abs(r.ret) / max * 50;
        const left = r.ret >= 0 ? 50 : 50 - w;
        return `<li class="${bestQ && r.key === bestQ.key ? "best" : ""}">` +
          `<span class="lab"><span class="pf-swatch" style="background:${r.color}"></span><span>${esc(r.label)}${bestQ && r.key === bestQ.key ? " ★" : ""}</span></span>` +
          `<span class="val ${cls(r.ret)}">${fmtPct(r.ret)}</span>` +
          `<span class="track centered"><span class="fill" style="left:${left}%;width:${w}%;background:${r.color}"></span></span></li>`;
      }).join("")}</ul>` +
      `<span class="eg-small eg-muted">★ best quadrant basket. Baskets are context, not an achievable alternative.</span>` +
      `<button type="button" class="pf-link" data-goto="regimes">Regime scorecard →</button>`;
  }

  function renderBook(data) {
    const el = document.getElementById("pf-book");
    const series = data.series || [];
    const holdings = data.holdings || [];
    const bal = data.balances || {};
    const last = series.length ? series[series.length - 1] : {};
    const cashPt = lastWhere(series, (p) => isNum(p.cash_pct));
    const sleevePt = lastWhere(series, (p) => isNum(p.sleeve_contribution_pp));
    const top = holdings.slice(0, 5);
    const maxW = Math.max(1, ...top.map((h) => h.weight_pct || 0));
    const rows = [
      ["Equity", fmtMoney0(last.portfolio_value)],
      ["Cash", cashPt ? fmtPctU(cashPt.cash_pct) : "—"],
      ["Positions", String(holdings.length)],
    ];
    if (isNum(bal.dayGainDollar)) rows.push(["Day P/L", `<span class="${cls(bal.dayGainDollar)}">${fmtMoney0(bal.dayGainDollar)}</span>`]);
    if (sleevePt) rows.push(["Flex sleeve, this window", `<span class="${cls(sleevePt.sleeve_contribution_pp)}">${fmtPp(sleevePt.sleeve_contribution_pp)}</span>`]);
    el.innerHTML = `<h3>The book</h3>` +
      `<dl class="pf-stats">${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>` +
      (top.length
        ? `<h3 style="margin-top:4px">Largest positions</h3><ul class="pf-bars">${top.map((h) =>
            `<li><span class="lab"><span>${esc(h.ticker)}</span></span>` +
            `<span class="val">${fmtPctU(h.weight_pct)} <span class="${cls(h.total_gain_pct)}">${fmtPct(h.total_gain_pct)}</span></span>` +
            `<span class="track"><span class="fill" style="left:0;width:${(h.weight_pct || 0) / maxW * 100}%;background:${PF_COLOR}"></span></span></li>`).join("")}</ul>`
        : "") +
      `<button type="button" class="pf-link" data-goto="holdings">All holdings →</button>`;
  }

  // -------------------------------------------------------------------------------------------- Regimes tab
  // Per-quadrant window return + alpha vs SPY; best quadrant highlighted. Drop and look-ahead disclosures are kept
  // (2026-08-21 measurement-integrity cycle, Tasks A/A2) — a dropped member is never hidden, and a window whose
  // composition uses today's roster retroactively says so.
  function renderQuadSummary(data) {
    const el = document.getElementById("quad-summary");
    const notes = document.getElementById("quad-notes");
    const series = (data.series || []).filter((p) => p.quadrants);
    if (!series.length) { el.innerHTML = `<p class="eg-muted">No quadrant basket data in this window.</p>`; notes.innerHTML = ""; return; }
    const last = series[series.length - 1];
    const spyRet = last.spy_norm != null ? last.spy_norm - 100 : null;
    const pfRet = last.portfolio_norm != null ? last.portfolio_norm - 100 : null;
    const meta = data.quadrant_index_meta || null;
    const rows = QUADS
      .map((q) => ({ q, ret: last.quadrants[q] != null ? last.quadrants[q] - 100 : null }))
      .filter((r) => r.ret != null);
    if (!rows.length) { el.innerHTML = `<p class="eg-muted">No quadrant basket data in this window.</p>`; notes.innerHTML = ""; return; }
    const best = rows.reduce((a, b) => (b.ret > a.ret ? b : a)).q;
    el.innerHTML = `<table class="eg-table"><thead><tr><th>Basket</th><th class="r">Return</th><th class="r">vs SPY</th>` +
      `<th class="r">vs Portfolio</th><th>Members used</th><th>Dropped</th></tr></thead><tbody>` +
      rows.map(({ q, ret }) => {
        const m = meta && meta[q];
        const dropped = m && m.members_dropped && m.members_dropped.length;
        return `<tr><td><span class="pf-swatch" style="background:${QCOLOR[q]}"></span> <strong>${QLABEL[q]}</strong>${q === best ? " ★" : ""}</td>` +
          `<td class="r ${cls(ret)}">${fmtPct(ret)}</td>` +
          `<td class="r ${cls(spyRet != null ? ret - spyRet : null)}">${fmtPp(spyRet != null ? ret - spyRet : null)}</td>` +
          `<td class="r ${cls(pfRet != null ? ret - pfRet : null)}">${fmtPp(pfRet != null ? ret - pfRet : null)}</td>` +
          `<td class="eg-small">${m ? membersText(m.members_used) : "—"}</td>` +
          `<td class="eg-small"${dropped ? ` title="No price at window start — excluded from this window's basket"` : ""}>${dropped ? `⚠ ${membersText(m.members_dropped)}` : "—"}</td></tr>`;
      }).join("") + `</tbody></table>`;
    notes.innerHTML =
      `<p style="margin:0">Shaded bands on the Overview chart = favored quadrant(s) that day; ★ = best basket in this window.</p>` +
      (meta && meta.membership_basis === "current_map_applied_retroactively"
        ? `<p class="pf-warn" style="margin:8px 0 0">⚠ Basket composition for this window uses TODAY's current roster applied ` +
          `retroactively (no per-day membership recorded yet for the window start) — a look-ahead toward whichever incumbent is currently selected.</p>`
        : "");
  }

  // Regime-call accountability scorecard (2026-08-21 SWA lean-visibility cycle, Task A) — deliberately SEPARATE from the
  // basket table: that one answers "how did the basket do?"; this one answers "how did OUR PICKING do?". Echoes
  // `data.quadrant_accountability` verbatim -- never recomputes an excess or a suspect flag client-side.
  function suspectTitle(path, n) {
    if (path === "both") {
      return `Lagged SPY on a long consecutive run of sessions AND over the trailing ${n} sessions — both triggers fired.`;
    }
    if (path === "streak") {
      return "Lagged SPY every session checked, consecutively, long enough to flag (legacy streak rule).";
    }
    if (path === "rolling") {
      return `Favored on enough of the trailing ${n} sessions with negative excess over that window (rolling rule) — not necessarily one unbroken losing streak.`;
    }
    return "";
  }

  function renderQuadAccountability(data) {
    const el = document.getElementById("quad-accountability");
    const qa = data.quadrant_accountability;
    if (!qa || !qa.available) { el.innerHTML = `<p class="eg-muted">Scorecard not available yet.</p>`; return; }
    const n = qa.trailing_window_sessions;
    const cards = QUADS.filter((q) => qa.buckets[q]).map((q) => {
      const b = qa.buckets[q];
      const cum = b.cumulative_favored_excess_pp;
      const trail = b.trailing_excess_pp;
      const fs = b.favored_sessions;
      const share = isNum(fs) && isNum(n) && n > 0 ? Math.min(100, fs / n * 100) : null;
      const badge = b.suspect
        ? `<span class="badge suspect" title="${esc(suspectTitle(b.suspect_path, n))}">⚠ suspect</span>`
        : "";
      return `<div class="pf-qcard" style="--q:${QCOLOR[q]}" title="${QLABEL[q]} — excess vs SPY earned only on sessions this quadrant was favored">` +
        `<div class="head"><span>${QLABEL[q]}</span>${badge}</div>` +
        `<span class="big ${cls(cum)}">${fmtPp(cum)}</span>` +
        `<span class="sub">cumulative excess while favored</span>` +
        `<dl class="pf-stats"><dt>Trailing ${isNum(n) ? n : ""} sessions</dt><dd class="${cls(trail)}">${fmtPp(trail)}</dd>` +
        `<dt>Sessions favored</dt><dd>${isNum(fs) && isNum(n) ? `${fs}/${n}` : "—"}</dd></dl>` +
        (share != null
          ? `<ul class="pf-bars"><li><span class="track"><span class="fill" style="left:0;width:${share}%;background:${QCOLOR[q]}"></span></span></li></ul>`
          : "") +
        `</div>`;
    });
    el.innerHTML = cards.length ? cards.join("") : `<p class="eg-muted">Scorecard not available yet.</p>`;
  }

  // Share of this window's sessions each quadrant was favored (a two-quadrant day counts for both), from the series.
  function renderRegimeTime(data) {
    const el = document.getElementById("pf-regime-time");
    const series = data.series || [];
    if (!series.length) { el.innerHTML = `<h3>Time favored this window</h3><p class="eg-muted eg-small">No data.</p>`; return; }
    const counts = { Q1: 0, Q2: 0, Q3: 0, Q4: 0 };
    let none = 0, changes = 0, prev = null;
    series.forEach((p) => {
      const b = (p.favored_bucket || []).filter((q) => q in counts);
      if (!b.length) none++;
      b.forEach((q) => counts[q]++);
      const k = b.join("+");
      if (prev != null && k !== prev) changes++;
      prev = k;
    });
    const N = series.length;
    el.innerHTML = `<h3>Time favored this window</h3>` +
      `<ul class="pf-bars">${QUADS.map((q) => {
        const pct = counts[q] / N * 100;
        return `<li><span class="lab"><span class="pf-swatch" style="background:${QCOLOR[q]}"></span><span>${QLABEL[q]}</span></span>` +
          `<span class="val">${counts[q]} <span class="eg-muted">(${pct.toFixed(0)}%)</span></span>` +
          `<span class="track"><span class="fill" style="left:0;width:${pct}%;background:${QCOLOR[q]}"></span></span></li>`;
      }).join("")}</ul>` +
      `<dl class="pf-stats"><dt>Sessions</dt><dd>${N}</dd><dt>No quadrant favored</dt><dd>${none}</dd>` +
      `<dt>Regime changes</dt><dd>${changes}</dd></dl>` +
      `<span class="eg-small eg-muted">A two-quadrant (borderline) day counts for both, so shares can add to more than 100%.</span>`;
  }

  // ------------------------------------------------------------------------------------------------- charts
  // Background shading by the day's favored quadrant bucket. Contiguous days
  // with the same bucket become one band; a two-quadrant (borderline) bucket
  // splits the band into stacked half-height tints. Drawn before gridlines so
  // the chart chrome stays on top.
  const regimeBands = {
    id: "regimeBands",
    beforeDraw(c) {
      const meta = regimeKeys;
      const area = c.chartArea;
      const x = c.scales && c.scales.x;
      if (!meta.length || !area || !x) return;
      const ctx = c.ctx;
      const step = meta.length > 1
        ? x.getPixelForValue(1) - x.getPixelForValue(0) : 0;
      let i = 0;
      while (i < meta.length) {
        const key = meta[i];
        let j = i;
        while (j + 1 < meta.length && meta[j + 1] === key) j++;
        if (key) {
          const quads = key.split("+").filter(q => QTINT[q]);
          if (quads.length) {
            const left  = Math.max(area.left,  x.getPixelForValue(i) - step / 2);
            const right = Math.min(area.right, x.getPixelForValue(j) + step / 2);
            const h = (area.bottom - area.top) / quads.length;
            quads.forEach((q, k) => {
              ctx.fillStyle = QTINT[q];
              ctx.fillRect(left, area.top + k * h, right - left, h);
            });
            if (right - left > 36) {
              ctx.fillStyle = "#8a93a6";
              ctx.font = "10px 'IBM Plex Sans', -apple-system, 'Segoe UI', sans-serif";
              ctx.textAlign = "center";
              ctx.fillText(key.replace("+", "/"), (left + right) / 2, area.top + 11);
            }
          }
        }
        i = j + 1;
      }
    },
  };

  // Transition-lean rail (2026-08-21 SWA lean-visibility cycle, Task B) — a THIN RAIL along the chart-area bottom, on
  // its own visual track so a realized-Q4 / projected-Q2 session reads as two different quadrants, never one blended
  // colour. Added ONLY to the main chart. Reuses the validated QCOLOR hues at a different opacity (B3a) — no new hue.
  const LEAN_RAIL_HEIGHT = 9;
  const LEAN_RAIL_ALPHA = 0.55;          // active: higher than QTINT's 0.10 band tint
  const LEAN_RAIL_UNKNOWN_ALPHA = 0.20;  // unknown: faint -- closer to "not asserted" than to "deployed"

  function _leanRailFill(q, alpha) {
    const hex = QCOLOR[q];
    const r = parseInt(hex.slice(1, 3), 16), g = parseInt(hex.slice(3, 5), 16), b = parseInt(hex.slice(5, 7), 16);
    return `rgba(${r},${g},${b},${alpha})`;
  }

  const leanRail = {
    id: "leanRail",
    beforeDraw(c) {
      const meta = leanKeys;
      const area = c.chartArea;
      const x = c.scales && c.scales.x;
      if (!meta.length || !area || !x) return;
      const ctx = c.ctx;
      const step = meta.length > 1 ? x.getPixelForValue(1) - x.getPixelForValue(0) : 0;
      const y = area.bottom - LEAN_RAIL_HEIGHT;
      let i = 0;
      while (i < meta.length) {
        const key = meta[i];  // "Q2|active" / "Q1|inert" / "Q1|unknown" / null (no lean, or unknown pre-#17 history)
        let j = i;
        while (j + 1 < meta.length && meta[j + 1] === key) j++;
        if (key) {
          const [q, state] = key.split("|");
          if (QCOLOR[q]) {
            const left  = Math.max(area.left,  x.getPixelForValue(i) - step / 2);
            const right = Math.min(area.right, x.getPixelForValue(j) + step / 2);
            if (state === "inert") {
              // Hatched/outlined, never solid -- reference weight pointed at gate-blocked names is not deployed exposure.
              ctx.save();
              ctx.strokeStyle = QCOLOR[q];
              ctx.lineWidth = 1.5;
              ctx.setLineDash([3, 2]);
              ctx.strokeRect(left, y, right - left, LEAN_RAIL_HEIGHT);
              ctx.restore();
            } else if (state === "unknown") {
              // PR #43 review, Finding M1: projected quadrant known, deployability never recorded — a third, deliberately
              // less assertive treatment (faint fill, no outline).
              ctx.fillStyle = _leanRailFill(q, LEAN_RAIL_UNKNOWN_ALPHA);
              ctx.fillRect(left, y, right - left, LEAN_RAIL_HEIGHT);
            } else {
              ctx.fillStyle = _leanRailFill(q, LEAN_RAIL_ALPHA);
              ctx.fillRect(left, y, right - left, LEAN_RAIL_HEIGHT);
            }
          }
        }
        i = j + 1;
      }
    },
  };

  const pctTick = (v) => `${v >= 0 ? "+" : ""}${Number(v).toFixed(1)}%`;
  const baseScales = (yTitle, yCb) => ({
    x: { ticks: { color: TICK, maxTicksLimit: 10 }, grid: { color: GRID } },
    y: { ticks: { color: TICK, callback: yCb }, grid: { color: GRID },
         title: { display: !!yTitle, text: yTitle, color: TICK } },
  });

  function renderChart(data) {
    const series = data.series || [];
    const labels = series.map(p => p.date);
    // Convert normalized (start=100) into percent change from start.
    const pfData  = series.map(p => p.portfolio_norm != null ? p.portfolio_norm - 100 : null);
    const spyData = series.map(p => p.spy_norm       != null ? p.spy_norm       - 100 : null);

    const datasets = [
      { label: "Portfolio", data: pfData, borderColor: PF_COLOR, backgroundColor: "transparent",
        borderWidth: 2.5, tension: 0.15, pointRadius: 0, pointHoverRadius: 5 },
      { label: "S&P 500 (SPY)", data: spyData, borderColor: SPY_COLOR, backgroundColor: "transparent",
        borderWidth: 2, tension: 0.15, pointRadius: 0, pointHoverRadius: 5, borderDash: [5, 4] },
    ];
    // Quadrant basket lines — context, so thinner and point-free.
    if (series.some(p => p.quadrants)) {
      for (const q of QUADS) {
        datasets.push({
          label: QLABEL[q],
          data: series.map(p => p.quadrants && p.quadrants[q] != null ? p.quadrants[q] - 100 : null),
          borderColor: QCOLOR[q], backgroundColor: "transparent",
          borderWidth: 1.5, tension: 0.15, pointRadius: 0, pointHoverRadius: 4,
          spanGaps: true,
        });
      }
    }

    const cfg = {
      type: "line",
      data: { labels, datasets },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { labels: { color: "#e6e8ee", boxWidth: 22, boxHeight: 3 } },
          tooltip: {
            callbacks: {
              label: (ctx) => {
                const v = ctx.parsed.y;
                return v == null ? `${ctx.dataset.label}: —`
                  : `${ctx.dataset.label}: ${v >= 0 ? "+" : ""}${v.toFixed(2)}%`;
              },
              footer: (items) => {
                const p = series[items[0] && items[0].dataIndex];
                const lines = [];
                const b = p && p.favored_bucket;
                if (b && b.length) lines.push(`Favored: ${b.join("/")}`);
                const lean = p && p.lean;
                if (lean && lean.projected_quadrant) {
                  const pct = `${Math.round((lean.staged_fraction || 0) * 100)}%`;
                  const base = `Lean: ${lean.projected_quadrant} (${lean.direction}, ${pct})`;
                  // Finding M1 (PR #43 review): never say "gate-blocked" for a session that was never evaluated.
                  if (lean.inert == null) {
                    lines.push(`${base} — deployability unknown (predates lean diagnostics)`);
                  } else if (lean.inert) {
                    lines.push(`${base} — gate-blocked, not buyable`);
                  } else {
                    lines.push(base);
                  }
                }
                if (p && isNum(p.cash_pct)) lines.push(`Cash: ${p.cash_pct.toFixed(1)}%`);
                return lines;
              },
            },
          },
        },
        scales: baseScales("% change from window start", pctTick),
      },
      plugins: [regimeBands, leanRail],
    };

    const canvas = document.getElementById("perfChart");
    if (chart) chart.destroy();
    regimeKeys = series.map(p => (p.favored_bucket || []).join("+"));
    // "Q2|active" / "Q1|inert" / "Q1|unknown" per point; null for no active lean. `inert` is THREE-way (Finding M1):
    // `lean.inert == null` catches both undefined and explicit null — deliberately NOT a bare falsy check.
    leanKeys = series.map(p => {
      const lean = p.lean;
      if (!lean || !lean.projected_quadrant) return null;
      const state = lean.inert == null ? "unknown" : (lean.inert ? "inert" : "active");
      return `${lean.projected_quadrant}|${state}`;
    });
    chart = new Chart(canvas, cfg);
  }

  // Drawdown from the running peak, portfolio equity vs SPY close — same shape as the EasyGrid tab's panel.
  function renderDrawdownChart(data) {
    const series = data.series || [];
    const canvas = document.getElementById("ddChart");
    if (ddChart) { ddChart.destroy(); ddChart = null; }
    if (!series.length) return;
    const pf = drawdown(series, "portfolio_value").line;
    const spy = drawdown(series, "spy_close").line;
    ddChart = new Chart(canvas, {
      type: "line",
      data: {
        labels: series.map(p => p.date),
        datasets: [
          { label: "Portfolio", data: pf, borderColor: PF_COLOR, backgroundColor: "rgba(79,140,255,.15)", fill: "origin",
            borderWidth: 2, tension: 0.1, pointRadius: 0, pointHoverRadius: 4 },
          { label: "S&P 500 (SPY)", data: spy, borderColor: SPY_COLOR, backgroundColor: "transparent", borderDash: [5, 4],
            borderWidth: 1.5, tension: 0.1, pointRadius: 0, pointHoverRadius: 4 },
        ],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: false },
          tooltip: { callbacks: { label: (ctx) => `${ctx.dataset.label}: ${ctx.parsed.y == null ? "—" : ctx.parsed.y.toFixed(2) + "%"}` } },
        },
        scales: {
          ...baseScales("", null),
          y: { max: 0, ticks: { color: TICK, callback: (v) => `${Number(v).toFixed(1)}%` }, grid: { color: GRID } },
        },
      },
    });
  }

  // ----------------------------------------------------------------------------------------- Flex sleeve tab
  function renderSleeveKeys(data) {
    const el = document.getElementById("sleeve-keys");
    const st = data.sleeve_trades;
    const t = (st && st.available && st.totals) || {};
    const n = data.sleeve_available ? (data.sleeve_closed_trade_count_total || 0) : (t.closed_trades || 0);
    const series = data.series || [];
    const sleevePt = lastWhere(series, (p) => isNum(p.sleeve_contribution_pp));
    el.innerHTML = [
      keyCard("Closed trades", String(n), n < SLEEVE_MIN_N ? `Below ${SLEEVE_MIN_N} — not yet a meaningful sample` : "Since inception", "num"),
      keyCard("Realised P&amp;L", isNum(t.pnl_usd) ? fmtMoney(t.pnl_usd) : "—", `On ${isNum(t.capital_usd) ? fmtMoney0(t.capital_usd) : "—"} deployed`, `num ${signCls(t.pnl_usd)}`),
      keyCard("Gain on capital", fmtPct(t.gain_pct), "Not annualised", `num ${signCls(t.gain_pct)}`),
      keyCard("Contribution, this window", sleevePt ? fmtPp(sleevePt.sleeve_contribution_pp) : "—", "Points of total equity", `num ${signCls(sleevePt && sleevePt.sleeve_contribution_pp)}`),
      keyCard("Open positions", isNum(t.open_positions) ? String(t.open_positions) : "0", "Unrealised P&amp;L is in the line", "num"),
    ].join("");
  }

  // Sample-size honesty (required, not optional — Task E): the closed-trade count is always shown, and no
  // Sharpe/win-rate/skill statistic is ever computed or displayed on this panel at any N.
  function renderSleeveSummary(data) {
    const el = document.getElementById("sleeve-summary");
    if (!el) return;
    const st = data.sleeve_trades;
    const haveTrades = !!(st && st.available);
    if (!data.sleeve_available && !haveTrades) {
      el.textContent = "No sleeve activity recorded yet.";
      return;
    }
    const n = data.sleeve_closed_trade_count_total != null && data.sleeve_available
      ? data.sleeve_closed_trade_count_total
      : (haveTrades && st.totals ? st.totals.closed_trades || 0 : 0);
    el.innerHTML = n < SLEEVE_MIN_N
      ? `Below ${SLEEVE_MIN_N} closed trades the line is shown dashed and grey.`
      : "";
  }

  // One dataset of markers on the sleeve line. WHICH markers exist (and their labels) is decided by
  // SleeveTrades.buildMarkers; only the Chart.js styling lives here. Every option is scriptable and
  // tolerates ctx.dataIndex === undefined, which is what the legend passes.
  function markerDataset(kind, list, n) {
    const byIndex = new Map(list.map(m => [m.index, m]));
    const data = Array(n).fill(null);
    list.forEach(m => { data[m.index] = m.y; });
    const entry = kind === "entry";
    const outcome = (ctx) => { const m = byIndex.get(ctx.dataIndex); return m ? m.outcome : "unknown"; };
    const fill = (ctx) => {
      const o = outcome(ctx);
      return o === "gain" ? MARK_GAIN : (o === "loss" ? MARK_LOSS : MARK_NEUTRAL);
    };
    return {
      label: entry ? "Entry (ticker chosen)" : "Exit (trade closed)",
      data, markerList: list, markerKind: kind,
      order: 0, showLine: false, spanGaps: false,
      pointRadius: entry ? 6 : 7, pointHoverRadius: entry ? 8 : 9, pointBorderWidth: 2,
      pointStyle: (ctx) => entry ? "rectRot" : (["gain", "loss"].includes(outcome(ctx)) || byIndex.get(ctx.dataIndex) == null ? "triangle" : "circle"),
      pointRotation: (ctx) => (!entry && outcome(ctx) === "loss" ? 180 : 0),
      pointBackgroundColor: (ctx) => entry ? MARK_PANEL : fill(ctx),
      pointBorderColor: (ctx) => entry ? "#e6e8ee" : fill(ctx),
      borderColor: entry ? "#e6e8ee" : MARK_NEUTRAL, backgroundColor: entry ? MARK_PANEL : MARK_NEUTRAL,
    };
  }

  // Draws each marker's ticker (entries above the point; exits below, with the realised return) in a small
  // panel-coloured box so it stays readable over the line. Boxes that would collide are nudged vertically.
  const sleeveTickerLabels = {
    id: "sleeveTickerLabels",
    afterDatasetsDraw(chart) {
      const ST = window.SleeveTrades;
      if (!ST) return;
      const { ctx, chartArea } = chart;
      ctx.save();
      ctx.font = "600 11px 'IBM Plex Sans', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif";
      ctx.textBaseline = "middle";
      ctx.textAlign = "left";  // Chart.js leaves "center" set after drawing its own text
      const placed = [];
      chart.data.datasets.forEach((ds, di) => {
        if (!ds.markerList || !chart.isDatasetVisible(di)) return;
        const meta = chart.getDatasetMeta(di);
        const above = ds.markerKind === "entry";
        ds.markerList.forEach((m) => {
          const el = meta.data[m.index];
          if (!el) return;
          const w = ctx.measureText(m.label).width + 8, h = 15;
          const x0 = Math.min(Math.max(el.x - w / 2, chartArea.left), Math.max(chartArea.left, chartArea.right - w));
          let y0 = above ? el.y - 11 - h : el.y + 11;
          if (y0 < chartArea.top) y0 = el.y + 11;
          else if (y0 + h > chartArea.bottom) y0 = el.y - 11 - h;
          const box = { x0, x1: x0 + w, y0, y1: y0 + h };
          const dy = ST.pickLabelOffset(box, placed, [0, 15, -15, 30, -30]);
          box.y0 += dy; box.y1 += dy;
          placed.push(box);
          ctx.fillStyle = "rgba(22,26,34,.88)";
          ctx.fillRect(box.x0, box.y0, w, h);
          ctx.fillStyle = above ? "#e6e8ee" : (m.outcome === "gain" ? MARK_GAIN : (m.outcome === "loss" ? MARK_LOSS : "#c3c8d4"));
          ctx.fillText(m.label, box.x0 + 4, box.y0 + h / 2 + 0.5);
        });
      });
      ctx.restore();
    },
  };

  // Separate panel, separate y-axis unit (percentage points of equity contributed, not a buy-and-hold index) — shares
  // x-axis labels, the window selector, and the regimeBands plugin/regimeKeys with the main chart (renderChart must run
  // first each load() to set regimeKeys). Markers (session 2026-10-17): the ticker chosen at its entry date and each
  // closed trade at its close date, sitting ON the contribution line.
  function renderSleeveChart(data) {
    const canvas = document.getElementById("sleeveChart");
    if (sleeveChart) { sleeveChart.destroy(); sleeveChart = null; }
    if (!data.sleeve_available) return;

    const series = data.series || [];
    const labels = series.map(p => p.date);
    const n = data.sleeve_closed_trade_count_total || 0;
    const thin = n < SLEEVE_MIN_N;
    const sleeveData = series.map(p => p.sleeve_contribution_pp != null ? p.sleeve_contribution_pp : null);
    const markers = window.SleeveTrades
      ? window.SleeveTrades.buildMarkers(series, data.sleeve_trades)
      : { entries: [], exits: [] };
    const markerSets = [];
    if (markers.entries.length) markerSets.push(markerDataset("entry", markers.entries, labels.length));
    if (markers.exits.length) markerSets.push(markerDataset("exit", markers.exits, labels.length));

    const cfg = {
      type: "line",
      data: {
        labels,
        datasets: [{
          label: "Flex sleeve contribution",
          data: sleeveData,
          borderColor: thin ? SLEEVE_THIN_COLOR : SLEEVE_COLOR,
          backgroundColor: "transparent",
          borderWidth: 2,
          borderDash: thin ? [5, 4] : [],
          tension: 0.15, pointRadius: 0, pointHoverRadius: 4, spanGaps: true,
          order: 1,
        }, ...markerSets],
      },
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { labels: { color: thin ? SLEEVE_THIN_COLOR : "#e6e8ee", usePointStyle: true } },
          tooltip: {
            filter: (item) => item.raw != null,
            callbacks: {
              label: (ctx) => {
                const ds = ctx.dataset;
                if (ds.markerList && window.SleeveTrades) {
                  const m = ds.markerList.find(x => x.index === ctx.dataIndex);
                  return m ? window.SleeveTrades.tooltipLines(m) : "";
                }
                const v = ctx.parsed.y;
                const pt = series[ctx.dataIndex];
                const tc = pt && pt.sleeve_trade_count != null ? pt.sleeve_trade_count : null;
                const pct = v == null ? "—" : `${v >= 0 ? "+" : ""}${v.toFixed(3)}pp`;
                return tc != null ? `${ds.label}: ${pct} (${tc} trades)` : `${ds.label}: ${pct}`;
              },
            },
          },
        },
        scales: baseScales("percentage points of equity contributed", (v) => `${v >= 0 ? "+" : ""}${Number(v).toFixed(2)}pp`),
      },
      plugins: [regimeBands, sleeveTickerLabels],
    };
    sleeveChart = new Chart(canvas, cfg);
  }

  // The Flex section's tables (since inception; independent of the window selector).
  function renderSleeveTrades(data) {
    const byEl = document.getElementById("sleeve-by-ticker");
    const logEl = document.getElementById("sleeve-trade-log");
    const wrap = document.getElementById("sleeve-log-wrap");
    const ST = window.SleeveTrades;
    const st = data.sleeve_trades;
    if (!ST || !st || !st.available) {
      byEl.innerHTML = `<p class="eg-muted">No flex trades recorded yet.</p>`;
      logEl.innerHTML = "";
      if (wrap) wrap.hidden = true;
      return;
    }
    if (wrap) wrap.hidden = false;
    byEl.innerHTML = ST.byTickerHtml(st);
    logEl.innerHTML = ST.tradeLogHtml(st);
  }

  // Static legend for the leanRail track (Task B4) — shown whenever the series carries the `lean` field at all.
  function renderLeanLegend(data) {
    const el = document.getElementById("lean-legend");
    const series = data.series || [];
    if (!series.some(p => "lean" in p)) { el.innerHTML = ""; return; }
    el.innerHTML =
      `<span>Shaded bands = favored quadrant(s) that day. Bottom rail = transition lean (projected quadrant):</span>` +
      `<span><span class="swatch-rail inert"></span> inert — gate-blocked, not buyable</span>` +
      `<span><span class="swatch-rail unknown"></span> deployability unknown (pre-2026-08-21 history)</span>`;
  }

  // ------------------------------------------------------------------------------------------- Holdings tab
  function renderTable(data) {
    const tbody = document.querySelector("#valuations tbody");
    const rows = data.holdings || [];
    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="eg-muted">No holdings.</td></tr>`;
      return;
    }
    tbody.innerHTML = rows.map(h => `
      <tr>
        <td><strong>${esc(h.ticker)}</strong></td>
        <td class="r">${fmtQty(h.quantity)}</td>
        <td class="r">${h.weight_pct != null ? h.weight_pct.toFixed(2) + "%" : "—"}</td>
        <td class="r">${fmtMoney(h.cost_basis)}</td>
        <td class="r">${fmtMoney(h.market_value)}</td>
        <td class="r ${cls(h.total_gain)}">${fmtMoney(h.total_gain)} <span class="eg-muted">(${fmtPct(h.total_gain_pct)})</span></td>
        <td class="r eg-muted">${h.dividends_gain == null ? "—" : fmtMoney(h.dividends_gain)}</td>
      </tr>`).join("");
  }

  function renderAlloc(data) {
    const el = document.getElementById("pf-alloc");
    const rows = data.holdings || [];
    const series = data.series || [];
    const cashPt = lastWhere(series, (p) => isNum(p.cash_pct));
    if (!rows.length) { el.innerHTML = `<h3>Allocation</h3><p class="eg-muted eg-small">No holdings.</p>`; return; }
    const totMv = rows.reduce((a, h) => a + (h.market_value || 0), 0);
    const totCost = rows.reduce((a, h) => a + (h.cost_basis || 0), 0);
    const totGain = rows.reduce((a, h) => a + (isNum(h.total_gain) ? h.total_gain : 0), 0);
    const winners = rows.filter((h) => isNum(h.total_gain) && h.total_gain > 0).length;
    const maxW = Math.max(1, ...rows.map((h) => h.weight_pct || 0));
    el.innerHTML = `<h3>Allocation</h3>` +
      `<dl class="pf-stats">` +
      `<dt>Invested value</dt><dd>${fmtMoney0(totMv)}</dd>` +
      `<dt>Cost basis</dt><dd>${fmtMoney0(totCost)}</dd>` +
      `<dt>Unrealised gain</dt><dd class="${cls(totGain)}">${fmtMoney0(totGain)} (${fmtPct(totCost ? totGain / totCost * 100 : null)})</dd>` +
      `<dt>Positions up / down</dt><dd>${winners} / ${rows.length - winners}</dd>` +
      (cashPt ? `<dt>Cash (of equity)</dt><dd>${fmtPctU(cashPt.cash_pct)}</dd>` : "") +
      `</dl>` +
      `<span class="eg-small eg-muted">Weight of invested value</span>` +
      `<ul class="pf-bars">${rows.map((h) =>
        `<li><span class="lab"><span>${esc(h.ticker)}</span></span><span class="val">${fmtPctU(h.weight_pct)}</span>` +
        `<span class="track"><span class="fill" style="left:0;width:${(h.weight_pct || 0) / maxW * 100}%;background:${PF_COLOR}"></span></span></li>`).join("")}</ul>`;
  }

  // ---------------------------------------------------------------------------------- macro inputs (Overview)
  // Plain-language meaning of each tracked series. Labels/units are fallbacks for when the snapshot's
  // series_meta lacks them; every VALUE, date and stale flag is echoed from data.macro_inputs (the collector's
  // deterministic `freshness` block) and never re-derived here.
  const MACRO_INFO = {
    GDPNOW:       { label: "GDPNow", unit: "%", what: "Atlanta Fed's running estimate of this quarter's real GDP growth (annualised). Its within-quarter vintage trend sets the growth axis." },
    CPILFESL:     { label: "Core CPI", unit: "index", what: "Consumer prices excluding food and energy (index level, monthly). Inflation-axis input." },
    PCEPILFE:     { label: "Core PCE", unit: "index", what: "The Fed's preferred inflation gauge, ex food and energy (index level, monthly). Inflation-axis input." },
    CPIAUCSL:     { label: "Headline CPI", unit: "index", what: "All-items consumer prices (index level, monthly)." },
    PCEPI:        { label: "Headline PCE", unit: "index", what: "All-items PCE prices (index level, monthly)." },
    DFF:          { label: "Fed funds (effective)", unit: "%", what: "The overnight policy rate actually in force." },
    DGS2:         { label: "2-year Treasury", unit: "%", what: "Market's expected path for policy rates; its 20-day change feeds the policy stance when no fresh manual read exists." },
    DFII10:       { label: "10-year real yield", unit: "%", what: "Yield after expected inflation (TIPS). Higher pressures long-duration assets and gold." },
    DCOILWTICO:   { label: "WTI crude", unit: "$", what: "US oil benchmark; energy-price input to the inflation picture." },
    DCOILBRENTEU: { label: "Brent crude", unit: "$", what: "Global oil benchmark." },
    DTWEXBGS:     { label: "Broad US dollar", unit: "index", what: "Trade-weighted dollar index. A stronger dollar weighs on commodities and international assets." },
    T5YIE:        { label: "5-year breakeven", unit: "%", what: "Market-implied inflation over 5 years. Describe-only: never sets the inflation direction." },
    T5YIFR:       { label: "5y5y forward inflation", unit: "%", what: "Market-implied inflation 5–10 years out; long-run expectations anchor. Describe-only." },
    T10YIE:       { label: "10-year breakeven", unit: "%", what: "Market-implied inflation over 10 years. Describe-only." },
    BAMLH0A0HYM2: { label: "High-yield spread (OAS)", unit: "%", what: "Extra yield on junk bonds over Treasuries — a credit-stress gauge. Widening = risk-off." },
  };

  function fmtMacroVal(v, unit) {
    if (!isNum(v)) return "—";
    if (unit === "%") return `${v.toFixed(2)}%`;
    if (unit === "$") return `$${v.toFixed(2)}`;
    return v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 3 });
  }
  function fmtMacroDelta(d, unit) {
    if (!isNum(d)) return "—";
    const r = Math.round(d * 1000) / 1000;
    if (r === 0) return "0";
    const body = Math.abs(r).toFixed(unit === "%" ? 2 : 2);
    return `${r > 0 ? "+" : "−"}${unit === "$" ? "$" : ""}${body}${unit === "%" ? "pp" : ""}`;
  }

  function axisChip(label, a) {
    if (!a) return "";
    const main = a.direction || a.stance;
    if (!main) return "";
    const bits = [];
    if (a.confidence) bits.push(esc(a.confidence));
    if (isNum(a.confidence_damped) && a.confidence_damped < 1) bits.push(`damped ${a.confidence_damped.toFixed(2)}`);
    if (isNum(a.bridge_disagreement_score) && a.bridge_disagreement_score > 0) bits.push(`bridge disagrees ${a.bridge_disagreement_score}`);
    const title = a.basis ? ` title="basis: ${esc(a.basis)}${a.as_of ? `, as of ${esc(a.as_of)}` : ""}"` : "";
    return `<span class="eg-chip pf-axis-chip"${title}>${label}: <strong>${esc(main)}</strong>${bits.length ? ` <span class="eg-muted">(${bits.join(", ")})</span>` : ""}</span>`;
  }

  function renderMacro(data) {
    const tbl = document.getElementById("pf-macro-table");
    const axesEl = document.getElementById("pf-macro-axes");
    const note = document.getElementById("pf-macro-note");
    const mi = data.macro_inputs;
    if (!mi || !mi.available || !(mi.series || []).length) {
      tbl.innerHTML = `<p class="eg-muted">The latest snapshot has no data-freshness table.</p>`;
      axesEl.innerHTML = ""; note.textContent = "";
      return;
    }
    const ax = mi.axes || {};
    axesEl.innerHTML = axisChip("Growth", ax.growth_axis) + axisChip("Inflation", ax.inflation_axis) + axisChip("Policy", ax.policy_axis);
    const staleN = mi.series.filter((r) => r.stale === true).length;
    const rows = mi.series.map((r) => {
      const info = MACRO_INFO[r.id] || {};
      const unit = r.unit || info.unit || "";
      const label = info.label || r.name || r.id;
      const conv = r.convention === "vintage_date" ? "vintage date" : (r.convention === "observation_date" ? "observation date" : (r.convention || ""));
      const status = r.stale === true
        ? `<span class="pf-stale">⚠ Stale</span>`
        : (r.stale === false ? `<span class="pf-fresh">✓ Fresh</span>` : `<span class="eg-muted">—</span>`);
      const missing = r.value == null ? ` <span class="pf-stale">missing</span>` : "";
      return `<tr class="${r.stale === true ? "is-stale" : ""}">` +
        `<td><strong>${esc(label)}</strong><span class="sid">${esc(r.id)}</span></td>` +
        `<td class="what">${esc(info.what || r.name || "")}</td>` +
        `<td class="r mono">${fmtMacroVal(r.value, unit)}${missing}</td>` +
        `<td class="mono">${esc(r.as_of || "—")}<span class="sid">${esc(conv)}</span></td>` +
        `<td class="r mono">${isNum(r.days_stale) ? `${r.days_stale}d` : "—"}<span class="sid">limit ${isNum(r.threshold_days) ? r.threshold_days + "d" : "—"}</span></td>` +
        `<td>${status}</td>` +
        `<td class="r mono">${fmtMacroDelta(r.delta, unit)}${r.new_print ? `<span class="pf-newprint" title="Value or as-of date changed since ${esc(mi.prior_date || "the prior snapshot")}">new print</span>` : ""}</td>` +
        `</tr>`;
    }).join("");
    tbl.innerHTML = `<table class="eg-table pf-macro-table"><thead><tr><th>Input</th><th>What it tells us</th><th class="r">Value</th>` +
      `<th>As of</th><th class="r">Age</th><th>Status</th><th class="r">Change vs ${esc(mi.prior_date || "prior")}</th></tr></thead><tbody>${rows}</tbody></table>`;
    note.innerHTML = `${staleN ? `<strong class="pf-stale">${staleN} stale input${staleN === 1 ? "" : "s"}.</strong> ` : "All inputs within their freshness limit. "}` +
      `Age = days since the as-of date; GDPNow is dated by its newest vintage, everything else by observation date. ` +
      `Monthly CPI/PCE are index levels, not year-over-year rates. Hover an axis chip for its basis.`;
  }

  // ------------------------------------------------------------------------------- quadrant map (Overview)
  // The fixed Quadrant Reference legend (identical in every daily report, src/config/project-instructions.md)
  // joined with data.quadrant_roster: the live roster per quadrant and Table A/B figures, all echoed.
  const QREF = {
    Q1: { growth: "Rising",  inflation: "Falling", best: "US/global equities (esp. growth/tech), credit, EM", hurt: "Commodities, gold, cash" },
    Q2: { growth: "Rising",  inflation: "Rising",  best: "Commodities, energy, materials, industrials, EM, TIPS", hurt: "Long bonds, defensive equity" },
    Q3: { growth: "Falling", inflation: "Rising",  best: "Gold, commodities, TIPS, energy, defensive sectors", hurt: "Growth equity, long bonds" },
    Q4: { growth: "Falling", inflation: "Falling", best: "Long Treasuries, US dollar cash, defensive equity", hurt: "Commodities, EM, cyclicals" },
  };
  const dirArrow = (d) => d === "Rising" ? "▲ Rising" : "▼ Falling";
  const roleLabel = (r) => r ? String(r).replace(/_/g, " ") : "";

  function renderQuadMap(data) {
    const el = document.getElementById("pf-quadmap-table");
    const note = document.getElementById("pf-quadmap-note");
    const qr = data.quadrant_roster;
    const series = data.series || [];
    const fav = lastWhere(series, (p) => p.favored_bucket && p.favored_bucket.length);
    const favSet = new Set(fav ? fav.favored_bucket : []);
    const has = !!(qr && qr.available);
    const rows = QUADS.map((q) => {
      const ref = QREF[q];
      const d = has ? qr.quadrants[q] || {} : {};
      const tickers = (d.members || []).map((m) => {
        const held = isNum(m.held_pct) && m.held_pct > 0;
        const title = `${m.ticker}${m.role ? ` — ${roleLabel(m.role)}` : ""}${m.switched_from ? ` (auto-switched from ${m.switched_from})` : ""}` +
          `${held ? `, ${m.held_pct.toFixed(2)}% of equity` : ", not held"}`;
        return `<span class="pf-tk${held ? "" : " not-held"}" style="--q:${QCOLOR[q]}" title="${esc(title)}">` +
          `<span class="t">${esc(m.ticker)}${m.switched_from ? ` <span class="sw">↺</span>` : ""}</span>` +
          (m.role ? `<span class="r">${esc(roleLabel(m.role))}</span>` : "") +
          `<span class="h">${held ? `${m.held_pct.toFixed(1)}%` : "not held"}</span></span>`;
      }).join("");
      const cur = d.current_pct, rp = d.reference_pct;
      const gap = isNum(cur) && isNum(rp) ? cur - rp : null;
      return `<tr class="${favSet.has(q) ? "favored" : ""}" style="--q:${QCOLOR[q]}">` +
        `<td><span class="qname"><span class="pf-swatch" style="background:${QCOLOR[q]}"></span>${QLABEL[q]}</span>` +
        `${favSet.has(q) ? `<span class="pf-badge-fav">favored now</span>` : ""}</td>` +
        `<td class="pf-dir">${dirArrow(ref.growth)}</td><td class="pf-dir">${dirArrow(ref.inflation)}</td>` +
        `<td class="assets">${ref.best}</td><td class="assets">${ref.hurt}</td>` +
        `<td>${tickers ? `<div class="pf-tickers">${tickers}</div>` : `<span class="eg-muted">—</span>`}</td>` +
        `<td class="r mono">${fmtPctU(cur)}</td><td class="r mono">${fmtPctU(rp)}</td>` +
        `<td class="r mono ${cls(gap)}">${fmtPp(gap)}</td>` +
        `<td class="r mono">${fmtPctU(d.coverage_pct)}</td></tr>`;
    });
    const extras = has ? Object.values(qr.extras || {}).map((x) => {
      const gap = isNum(x.current_pct) && isNum(x.reference_pct) ? x.current_pct - x.reference_pct : null;
      return `<tr class="extra"><td colspan="6">${esc(x.label)}</td><td class="r mono">${fmtPctU(x.current_pct)}</td>` +
        `<td class="r mono">${fmtPctU(x.reference_pct)}</td><td class="r mono ${cls(gap)}">${fmtPp(gap)}</td><td class="r mono">—</td></tr>`;
    }) : [];
    el.innerHTML = `<table class="eg-table pf-quadmap-table"><thead><tr><th>Quadrant</th><th>Growth</th><th>Inflation</th>` +
      `<th>Best assets</th><th>Hurt assets</th><th>Tickers (role · held % of equity)</th>` +
      `<th class="r" title="Table A Current: where the dollars sit, each name counted once">Current</th>` +
      `<th class="r" title="Table A Reference: the deterministic target">Reference</th>` +
      `<th class="r">Gap</th>` +
      `<th class="r" title="Table B: every quadrant a held name's role covers; not additive to 100%">Coverage</th>` +
      `</tr></thead><tbody>${rows.join("")}${extras.join("")}</tbody></table>`;
    const bits = [];
    if (!has) bits.push("Roster and allocation figures are unavailable in the latest snapshot; showing the fixed quadrant legend only.");
    else {
      bits.push(qr.roster_basis === "effective"
        ? "Tickers are each role's effective pick; ↺ marks an auto-switched incumbent (hover for the config pick it replaced)."
        : "Tickers are each role's config pick (no role-selection data in the snapshot).");
      bits.push("A name that serves two quadrants (e.g. GLD, VDE, XLP) appears in both.");
      bits.push("Current/Reference count each dollar once (rows sum to ~100% with the extra rows); Coverage counts a name in every quadrant it serves, so it does not.");
      bits.push("International is rotation-governed, not a quadrant.");
    }
    note.textContent = bits.join(" ");
  }

  // ------------------------------------------------------------------------------------------------ sub-tabs
  const TABS = ["overview", "regimes", "sleeve", "holdings"];
  function showTab(name, focus) {
    if (!TABS.includes(name)) name = "overview";
    TABS.forEach((t) => {
      const btn = document.getElementById(`tab-btn-${t}`);
      const panel = document.getElementById(`tab-${t}`);
      const on = t === name;
      btn.setAttribute("aria-selected", on ? "true" : "false");
      btn.tabIndex = on ? 0 : -1;
      panel.hidden = !on;
      if (on && focus) btn.focus();
    });
    if (location.hash !== `#${name}`) history.replaceState(null, "", `#${name}`);
    // Charts built while their panel was hidden have zero size; resize once visible.
    requestAnimationFrame(() => [chart, ddChart, sleeveChart].forEach((c) => c && c.resize()));
  }

  const tablist = document.getElementById("pf-tabs");
  tablist.addEventListener("click", (e) => {
    const btn = e.target.closest("[role=tab]");
    if (btn) showTab(btn.dataset.tab);
  });
  tablist.addEventListener("keydown", (e) => {
    const cur = TABS.findIndex((t) => document.getElementById(`tab-btn-${t}`).getAttribute("aria-selected") === "true");
    let next = null;
    if (e.key === "ArrowRight") next = (cur + 1) % TABS.length;
    else if (e.key === "ArrowLeft") next = (cur - 1 + TABS.length) % TABS.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = TABS.length - 1;
    if (next != null) { e.preventDefault(); showTab(TABS[next], true); }
  });
  document.addEventListener("click", (e) => {
    const link = e.target.closest("[data-goto]");
    if (link) { showTab(link.dataset.goto); window.scrollTo({ top: tablist.offsetTop - 16, behavior: "smooth" }); }
  });
  window.addEventListener("hashchange", () => showTab(location.hash.slice(1)));

  // Window buttons.
  document.getElementById("window-tabs").addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-window]");
    if (!btn) return;
    document.querySelectorAll("#window-tabs [data-window]").forEach((b) => b.setAttribute("aria-pressed", b === btn ? "true" : "false"));
    load(btn.dataset.window);
  });

  showTab(location.hash.slice(1) || "overview");
  load("1Y");
})();
