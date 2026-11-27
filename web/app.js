// Shared client-side helpers for Portfolio Automation SWA.

/** GET JSON from the SWA managed API. */
async function api(path, init) {
  const res = await fetch(path, { credentials: "same-origin", ...init });
  if (!res.ok) throw new Error(`${path} → ${res.status} ${res.statusText}`);
  const ct = res.headers.get("content-type") || "";
  return ct.includes("application/json") ? res.json() : res.text();
}

/** POST JSON */
async function postJson(path, body) {
  return api(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Fill the top-right user label from SWA's built-in /.auth/me. */
async function renderUser() {
  const el = document.getElementById("user");
  if (!el) return;
  try {
    const r = await fetch("/.auth/me");
    const data = await r.json();
    const p = data && data.clientPrincipal;
    if (p) {
      el.innerHTML = `${p.userDetails} &middot; <a href="/logout">sign out</a>`;
    } else {
      el.innerHTML = `<a href="/login">sign in</a>`;
    }
  } catch {
    el.textContent = "";
  }
}

/** "Improvement" nav link (the Learning Loop tab, FOLLOWUPS #13/#32). Shown at every LEARNING_PHASE since
 * 2026-11-27 — the page itself renders read-only below phase 3, so visibility no longer needs a phase gate.
 * The GET is still fired from every page: it is what lazily reconciles merged amendment PRs
 * (_reconcile_approved_prs), which writes the amendment rows the grader later stamps. */
async function renderLearningNav() {
  const nav = document.querySelector(".topnav nav");
  if (!nav || nav.querySelector("[data-learning-nav]")) return;
  const a = document.createElement("a");
  a.href = "/learning.html";
  a.textContent = "Improvement";
  a.dataset.learningNav = "1";
  if (location.pathname.endsWith("/learning.html")) { a.className = "active"; a.setAttribute("aria-current", "page"); }
  nav.appendChild(a);
  try {
    await fetch("/api/learning/proposals");
  } catch {
    // Never let the reconcile ping break navigation on any other page.
  }
}

document.addEventListener("DOMContentLoaded", renderUser);
document.addEventListener("DOMContentLoaded", renderLearningNav);

window.pfauto = { api, postJson };
