"use strict";

/* Dashboard for the PR review agent. Plain JavaScript, no build step.

   Two rules matter here:
   1. Text from the API is always inserted with textContent, never as HTML.
      Review text can contain content from someone else's pull request.
   2. The private token lives only in sessionStorage (this tab) and is only
      ever sent in a request header, never in a URL. */

// Set this to the sandbox repository's address once it exists.
const SANDBOX_REPO_URL = "";

const REFRESH_MS = 30000;
const REQUEST_TIMEOUT_MS = 10000;
const TOKEN_KEY = "pr_review_dashboard_token";

const VERDICTS = {
  request_changes: { label: "Changes suggested", cls: "v-changes" },
  comment: { label: "Comments only", cls: "v-comment" },
  approve: { label: "No issues found", cls: "v-ok" },
};
const SEVERITIES = ["blocking", "warning", "suggestion", "nit"];
const STATUS_LABELS = { running: "In progress", failed: "Failed", degraded: "Unavailable", done: "Done" };

const $ = (id) => document.getElementById(id);

const state = { reviews: [], selectedId: null, token: readToken() };

/* ---------- small helpers ---------- */

function readToken() {
  try { return sessionStorage.getItem(TOKEN_KEY) || ""; } catch (e) { return ""; }
}
function saveToken(value) {
  try { sessionStorage.setItem(TOKEN_KEY, value); } catch (e) { /* private mode: keep it in memory only */ }
}
function clearToken() {
  try { sessionStorage.removeItem(TOKEN_KEY); } catch (e) { /* nothing to clear */ }
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function shortRepo(repo) { return String(repo || "").split("/").pop(); }
function shortSha(sha) { return String(sha || "").slice(0, 7); }

// The server sends UTC times without a zone suffix. Without the "Z",
// the browser would read them as local time and be off by hours.
function parseUtc(iso) {
  if (!iso) return null;
  const hasZone = /([zZ]|[+-]\d{2}:?\d{2})$/.test(iso);
  const date = new Date(hasZone ? iso : iso + "Z");
  return Number.isNaN(date.getTime()) ? null : date;
}

function timeAgo(iso) {
  const date = parseUtc(iso);
  if (!date) return "unknown";
  const seconds = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
  if (seconds < 60) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return minutes + " min ago";
  const hours = Math.round(minutes / 60);
  if (hours < 24) return hours + " h ago";
  return Math.round(hours / 24) + " d ago";
}

function fmtNumber(n) { return n === null || n === undefined ? "—" : Number(n).toLocaleString(); }
function fmtSeconds(n) { return n === null || n === undefined ? "—" : Number(n).toFixed(1) + " s"; }
function totalTokens(r) {
  if (r.prompt_tokens == null && r.completion_tokens == null) return null;
  return (r.prompt_tokens || 0) + (r.completion_tokens || 0);
}

/* ---------- talking to the API ---------- */

async function api(path, withToken) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const headers = withToken && state.token ? { Authorization: "Bearer " + state.token } : {};
    const response = await fetch(path, { headers, signal: controller.signal });
    if (!response.ok) {
      const error = new Error("HTTP " + response.status);
      error.status = response.status;
      throw error;
    }
    return await response.json();
  } finally {
    clearTimeout(timer);
  }
}

async function load() {
  const priv = Boolean(state.token);
  try {
    const [list, metrics] = await Promise.all([
      api(priv ? "/api/reviews?limit=50" : "/api/public/reviews?limit=50", priv),
      api(priv ? "/api/metrics" : "/api/public/metrics", priv),
    ]);
    state.reviews = Array.isArray(list.reviews) ? list.reviews : [];
    if (!state.reviews.some((r) => r.id === state.selectedId)) {
      state.selectedId = state.reviews.length ? state.reviews[0].id : null;
    }
    hideBanner();
    renderStats(metrics || {});
    renderList();
    renderDetail();
    $("updated").textContent = "Updated " + new Date().toLocaleTimeString();
    return true;
  } catch (error) {
    if (priv && error.status === 401) {
      await lock("That token was not accepted.");
      return false;
    }
    showBanner("Couldn't load reviews. This page will try again in 30 seconds.");
    return false;
  }
}

/* ---------- rendering ---------- */

function showBanner(text) { const b = $("banner"); b.textContent = text; b.hidden = false; }
function hideBanner() { $("banner").hidden = true; }

function resultBadge(review) {
  if (review.status === "done" && VERDICTS[review.verdict]) {
    const verdict = VERDICTS[review.verdict];
    return el("span", "badge " + verdict.cls, verdict.label);
  }
  return el("span", "badge v-muted", STATUS_LABELS[review.status] || review.status || "Unknown");
}

function renderStats(metrics) {
  $("stat-total").textContent = fmtNumber(metrics.total);
  $("stat-time").textContent = fmtSeconds(metrics.avg_seconds);
  const hasTokens = metrics.avg_prompt_tokens != null || metrics.avg_completion_tokens != null;
  const avgTokens = hasTokens ? (metrics.avg_prompt_tokens || 0) + (metrics.avg_completion_tokens || 0) : null;
  $("stat-tokens").textContent = avgTokens === null ? "—" : fmtNumber(Math.round(avgTokens));
  $("stat-flagged").textContent = fmtNumber(metrics.suspicious);
  renderVerdictBar(metrics.by_verdict || {});
}

function renderVerdictBar(byVerdict) {
  const bar = $("verdict-bar");
  const legend = $("verdict-legend");
  const entries = Object.keys(VERDICTS)
    .map((key) => [key, Number(byVerdict[key] || 0)])
    .filter((entry) => entry[1] > 0);

  bar.replaceChildren();
  legend.replaceChildren();
  bar.hidden = entries.length === 0;
  bar.setAttribute(
    "aria-label",
    "Verdict mix: " + entries.map(([key, n]) => VERDICTS[key].label + " " + n).join(", ")
  );

  entries.forEach(([key, n]) => {
    const verdict = VERDICTS[key];
    const segment = el("span", "seg " + verdict.cls);
    segment.style.flexGrow = String(n);
    bar.append(segment);

    const item = el("li", "legend-item");
    item.append(el("span", "dot " + verdict.cls), verdict.label + " " + n);
    legend.append(item);
  });
}

function renderList() {
  const body = $("reviews-body");
  body.replaceChildren();
  $("empty").hidden = state.reviews.length > 0;

  state.reviews.forEach((review) => {
    const row = el("tr");
    row.dataset.id = String(review.id);

    const first = el("td");
    const button = el("button", "row-btn");
    button.type = "button";
    const title = el("span", "pr-title", shortRepo(review.repo) + " #" + review.pr_number);
    title.title = review.repo || "";
    button.append(title, el("span", "sha", shortSha(review.head_sha)));
    button.addEventListener("click", () => select(review.id));
    first.append(button);

    const result = el("td");
    result.append(resultBadge(review));

    const findings = el("td", "", (review.comments || []).length);

    const seconds = el("td", "", fmtSeconds(review.seconds));

    const when = el("td", "", timeAgo(review.started_at));
    const date = parseUtc(review.started_at);
    if (date) when.title = date.toLocaleString();

    row.append(first, result, findings, seconds, when);
    body.append(row);
  });
  markSelected();
}

function markSelected() {
  document.querySelectorAll("#reviews-body tr").forEach((row) => {
    const selected = row.dataset.id === String(state.selectedId);
    row.classList.toggle("selected", selected);
    const button = row.querySelector(".row-btn");
    if (button) {
      if (selected) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    }
  });
}

function select(id) {
  state.selectedId = id;
  markSelected();
  renderDetail();
}

function severityOf(comment) {
  return SEVERITIES.includes(comment.severity) ? comment.severity : "nit";
}

function renderDetail() {
  const box = $("detail");
  const review = state.reviews.find((r) => r.id === state.selectedId);
  if (!review) {
    box.replaceChildren(el("p", "muted", "Select a review to read it."));
    return;
  }

  const nodes = [];

  nodes.push(el("h2", "detail-title", shortRepo(review.repo) + " #" + review.pr_number));
  const meta = el("p", "detail-meta");
  meta.append(el("span", "mono", shortSha(review.head_sha)), resultBadge(review), timeAgo(review.started_at));
  nodes.push(meta);

  nodes.push(el("p", "summary", review.summary || "No summary was saved for this review."));

  if (review.suspicious) {
    nodes.push(el(
      "p", "notice",
      "Text in this pull request tried to give the agent instructions. The agent did not follow it, and flagged it."
    ));
  }

  const comments = (review.comments || []).slice().sort(
    (a, b) => SEVERITIES.indexOf(severityOf(a)) - SEVERITIES.indexOf(severityOf(b))
  );
  nodes.push(el("h3", "", comments.length ? "Findings (" + comments.length + ")" : "Findings"));
  if (comments.length === 0) {
    nodes.push(el("p", "muted", "No findings. The agent found nothing it thought the author should change."));
  }
  comments.forEach((comment) => {
    const severity = severityOf(comment);
    const item = el("article", "finding " + severity);
    const head = el("div", "finding-head");
    head.append(
      el("span", "chip", severity),
      el("span", "loc", String(comment.file || "") + (comment.line ? ":" + comment.line : ""))
    );
    item.append(head, el("p", "message", comment.message || ""));
    nodes.push(item);
  });

  nodes.push(el("h3", "", "How it ran"));
  const facts = el("dl", "facts");
  const addFact = (label, value) => {
    facts.append(el("dt", "", label), el("dd", "", value));
  };
  addFact("Review time", fmtSeconds(review.seconds));
  addFact("Model calls", fmtNumber(review.llm_calls));
  addFact(
    "Tokens",
    review.prompt_tokens == null && review.completion_tokens == null
      ? "—"
      : fmtNumber(review.prompt_tokens) + " in, " + fmtNumber(review.completion_tokens) + " out"
  );
  addFact("Models", (review.models || []).join(", ") || "—");
  if (typeof review.posted === "boolean") addFact("Posted to GitHub", review.posted ? "Yes" : "No");
  nodes.push(facts);

  box.replaceChildren(...nodes);
}

/* ---------- admin token ---------- */

function updateMode() {
  const mode = $("mode");
  mode.textContent = state.token ? "Private data" : "Public demo data";
  mode.className = "mode" + (state.token ? " private" : "");
  $("lock").hidden = !state.token;
}

function setAdminMessage(text) { $("admin-message").textContent = text || ""; }

async function unlock() {
  const value = $("token").value.trim();
  if (!value) { setAdminMessage("Enter the dashboard token first."); return; }
  $("token").value = "";
  state.token = value;
  updateMode();
  const ok = await load();
  if (ok) {
    saveToken(value);
    setAdminMessage("Private data is unlocked for this browser tab.");
  } else if (state.token === value) {
    // Not a 401 (that case already locked): the API could not be reached.
    state.token = "";
    updateMode();
    setAdminMessage("Could not reach the API. Try again.");
    await load();
  }
}

async function lock(message) {
  state.token = "";
  clearToken();
  setAdminMessage(message || "");
  updateMode();
  return load();
}

/* ---------- start ---------- */

function setupSandboxLink() {
  if (!SANDBOX_REPO_URL) return;
  const link = el("a", "link", "Open the sandbox repository");
  link.href = SANDBOX_REPO_URL;
  link.rel = "noopener noreferrer";
  $("sandbox-line").replaceChildren(link);
}

function init() {
  $("admin-toggle").addEventListener("click", () => {
    const panel = $("admin-panel");
    const opening = panel.hidden;
    panel.hidden = !opening;
    $("admin-toggle").setAttribute("aria-expanded", String(opening));
    if (opening) $("token").focus();
  });
  $("unlock").addEventListener("click", unlock);
  $("token").addEventListener("keydown", (event) => { if (event.key === "Enter") unlock(); });
  $("lock").addEventListener("click", () => lock("Private data is locked."));

  updateMode();
  setupSandboxLink();
  load();
  setInterval(() => { if (!document.hidden) load(); }, REFRESH_MS);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
}

init();
