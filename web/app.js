"use strict";
// ------------------------------------------------------------------ helpers
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const rupee = (s) => String(s ?? "").replace(/\bRs\.?\s?(?=[\d-])/g, "₹");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const isNum = (v) => v != null && v !== "" && !isNaN(v) && isFinite(v);
const rs = (v, d = 2) => (!isNum(v) ? "-" : "₹" + Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
const rs0 = (v) => rs(v, 0);
const pct = (v, d = 1) => (!isNum(v) ? "-" : (v * 100).toFixed(d) + "%");
const spct = (v, d = 1) => (!isNum(v) ? "-" : (v > 0 ? "+" : v < 0 ? "−" : "") + Math.abs(v * 100).toFixed(d) + "%");
const srs = (v) => (!isNum(v) ? "-" : (v > 0 ? "+" : v < 0 ? "−" : "") + rs0(Math.abs(v)));
const num = (v, d = 2) => (!isNum(v) ? "-" : Number(v).toFixed(d));
const cls = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
const arr = (v) => (Array.isArray(v) ? v : []);
const obj = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});
const thirds = (q) => Math.max(1, Math.round((Number(q) || 0) / 3));
function fmtDate(iso, opts = { weekday: "short", day: "numeric", month: "short" }) {
  if (!iso) return "-";
  const d = new Date(String(iso).slice(0, 10) + "T00:00:00");
  return isNaN(d) ? String(iso) : d.toLocaleDateString("en-IN", opts);
}
function fmtTime(value) {
  const d = new Date(value);
  if (isNaN(d)) return "";
  try { return new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" }).format(d); }
  catch (e) { return String(value).slice(0, 16).replace("T", " "); }
}
function istToday() {
  return lastStatus && lastStatus.now_ist ? String(lastStatus.now_ist).slice(0, 10) : new Date().toISOString().slice(0, 10);
}
function shiftIso(iso, days) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d - days)).toISOString().slice(0, 10);
}
function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), 2600);
}

// ------------------------------------------------------------------ network
async function fetchWithRetry(path, opts) {
  // The free Render instance can be asleep or restarting; a single dropped connection is retried once.
  for (let attempt = 1; ; attempt++) {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 60000);
    try {
      return await fetch(path, { headers: { "Content-Type": "application/json" }, signal: ctrl.signal, ...opts });
    } catch (e) {
      if (attempt >= 2) {
        const why = e.name === "AbortError" ? "the server took longer than 60 seconds" : "the connection to the server was lost";
        throw new Error(`Could not reach the server (${why}). It may be waking up on the free hosting plan. Wait a minute, then press Retry.`);
      }
      await new Promise((res) => setTimeout(res, 1500));
    } finally {
      clearTimeout(timer);
    }
  }
}
async function api(path, opts = {}) {
  const r = await fetchWithRetry(path, opts);
  if (!r.ok) {
    let t = await r.text();
    const raw = t.trim();
    const bare = !raw || ["Internal Server Error", "Bad Gateway", "Gateway Timeout", "Service Unavailable"].includes(raw);
    try { const d = JSON.parse(t).detail; t = typeof d === "string" ? d : d ? JSON.stringify(d) : t; } catch (e) {}
    if (bare) t = `The server could not complete this request (HTTP ${r.status}). Please try again in a minute.`;
    throw new Error(t || `${r.status} ${r.statusText}`);
  }
  return r.json();
}
const post = (p, body) => api(p, { method: "POST", body: JSON.stringify(body || {}) });

// ------------------------------------------------------------------ tabs
const loaders = {};
const TABS = ["today", "trades", "stocks", "results", "chat", "data"];
function currentTab() { const s = $(".tab.active"); return s ? s.id.replace("tab-", "") : "today"; }

async function runLoader(name) {
  const fn = loaders[name];
  if (!fn) return;
  const el = $("#tab-" + name);
  if (name !== "chat" && el && !el.innerHTML.trim()) el.innerHTML = `<div class="card empty">Loading…</div>`;
  try {
    await fn();
  } catch (e) {
    if (name === "chat") { addMsg("assistant", "Could not load chat history: " + e.message); return; }
    if (!el) return;
    el.innerHTML = `<div class="banner bad"><div class="ico">!</div><div><b>Could not load this page</b><p>${esc(e.message)}</p>
      <button type="button" class="btn btn-sm" data-retry style="margin-top:8px">Retry</button></div></div>`;
    const b = $("[data-retry]", el);
    if (b) b.onclick = () => { el.innerHTML = ""; runLoader(name); };
  }
}
function showTab(name) {
  if (!TABS.includes(name)) name = "today";
  $$("#tabs button").forEach((x) => {
    const on = x.dataset.tab === name;
    x.classList.toggle("active", on);
    if (on) x.setAttribute("aria-current", "page"); else x.removeAttribute("aria-current");
  });
  $$(".tab").forEach((x) => x.classList.toggle("active", x.id === "tab-" + name));
  try { localStorage.setItem("tab", name); } catch (e) {}
  window.scrollTo(0, 0);
  runLoader(name);
}
$$("#tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
$("#footData").addEventListener("click", (e) => { e.preventDefault(); showTab("data"); });

// ------------------------------------------------------------------ status bar
let lastStatus = {};
let statusLoaded = false;
let lastJobFinished = null;
let chipsHtml = null;

function jobText(job) {
  const log = arr(job && job.log);
  return log.length ? log.join("\n") : job && job.name ? `${job.name}: starting…` : "No job has run since the server started.";
}
function initStatusbar() {
  $("#statusbar").innerHTML = `<span id="statuschips" class="row" aria-live="polite"></span>
    <button type="button" class="btn btn-sm" id="btnDaily" data-job title="Download the latest NSE data and run the daily scan">Update now</button>`;
  $("#btnDaily").onclick = () => runJob("daily");
}
function setChips(html) {
  if (html === chipsHtml) return;
  chipsHtml = html;
  $("#statuschips").innerHTML = html;
  const d = $("#chipData"); if (d) d.onclick = () => showTab("data");
  const c = $("#chipCap"); if (c) c.onclick = editCapital;
  const k = $("#chipSave"); if (k) k.onclick = () => showTab("data");
}
async function editCapital() {
  showModal(`<h2 style="margin:0 0 4px">Trading capital</h2>
    <p class="muted small" style="margin:0">Used to size every trade. Each trade risks about 0.75% of this amount.</p>
    <form id="capForm"><div class="fields"><label class="field">Capital in ₹<input class="inp" id="capIn" inputmode="numeric" value="${esc(lastStatus.capital ?? "")}"></label></div>
    <div class="row"><button class="btn btn-primary" type="submit">Save</button><span id="capMsg" class="small" role="status"></span></div></form>`);
  $("#capIn").focus();
  $("#capForm").onsubmit = async (e) => {
    e.preventDefault();
    const n = Number($("#capIn").value.replace(/[,₹\s]/g, ""));
    if (!isFinite(n) || n < 10000) { $("#capMsg").textContent = "Enter at least 10,000."; return; }
    try { await post("/api/settings", { capital: n }); closeModal(); toast("Capital saved"); await loadStatus(); runLoader(currentTab()); }
    catch (er) { $("#capMsg").textContent = er.message; }
  };
}
/** Today screen before the first scan: says whether the data is on its way. */
const emptyMsg = (job) => (job && job.name && !job.finished
  ? "<b>Getting your data ready</b>The bar above shows how far it has got."
  : "<b>No data yet</b>Press “Update now” at the top to download it.");
/** Progress bar while the server downloads data and rebuilds the trades: 0 to 100%. */
function renderJobBar(job, running) {
  const el = $("#jobbar"), p = obj(job.progress);
  const show = running && isNum(p.pct);
  el.classList.toggle("hidden", !show);
  if (!show) { el.innerHTML = ""; return; }
  const v = Math.max(0, Math.min(100, Math.floor(p.pct)));
  if (!el.firstChild) {
    el.innerHTML = `<div class="top"><b id="jbStage"></b><span class="pc" id="jbPct"></span></div>
      <div class="track" id="jbTrack" role="progressbar" aria-label="Setup progress" aria-valuemin="0" aria-valuemax="100"><div class="fill" id="jbFill"></div></div>
      <div class="small muted" id="jbNote"></div>`;
  }
  $("#jbStage").textContent = p.stage || "Starting";
  $("#jbPct").textContent = v + "%";
  $("#jbFill").style.width = v + "%";
  $("#jbTrack").setAttribute("aria-valuenow", v);
  const first = job.name === "bootstrap", sv = obj(lastStatus.saving);
  $("#jbNote").textContent = [p.detail, !first ? "" : sv.enabled && sv.ready ? "Your saved trades are already loaded. Today's prices and pick follow when this reaches 100%."
    : sv.enabled ? "Loading your saved trades first." : "Your trades and picks are not complete until this reaches 100%. Restarting the server starts it again from 0%."]
    .filter(Boolean).join(" · ");
}
/** Says so when an entry is not in the outside database yet, or when there is none and a restart erases entries. */
function savingChip(sv) {
  if (sv.enabled && !sv.ready) return `<span class="chip" title="${esc(sv.error || "")}"><span class="dot ${sv.error ? "bad" : "warn"}"></span>Saved trades not loaded yet</span>`;
  if (sv.enabled && sv.error && sv.pending) return `<span class="chip" title="${esc(sv.error)}. Trying again automatically."><span class="dot bad"></span>Not saved yet</span>`;
  if (sv.wiped_on_restart) return `<button type="button" class="chip" id="chipSave" title="Entries on this server are erased when it restarts. Click for details."><span class="dot warn"></span>Not backed up</button>`;
  return "";
}
async function loadStatus() {
  let s;
  try { s = obj(await api("/api/status")); } catch (e) {
    setChips(`<span class="chip"><span class="dot bad"></span>Server offline</span>`);
    $$("[data-job]").forEach((b) => (b.disabled = true));
    return;
  }
  lastStatus = s;
  const job = obj(s.job);
  const running = !!(job.name && !job.finished);
  const fresh = !!(s.fresh && s.latest_data);
  const jobLabel = { daily: "Updating data", backtest: "Running backtests", bootstrap: "Setting up" }[job.name] || job.name;
  setChips(`
    ${running ? `<span class="chip"><span class="spin"></span>${esc(jobLabel)}…</span>` : ""}
    ${!running && job.finished && job.ok === false ? `<span class="chip" title="${esc(arr(job.log).slice(-1)[0] || "")}"><span class="dot bad"></span>Last update failed</span>` : ""}
    ${savingChip(obj(s.saving))}
    <button type="button" class="chip" id="chipData" title="Latest NSE closing data in the app. Click for sources.">
      <span class="dot ${fresh ? "good" : "warn"}"></span>${s.latest_data ? `NSE ${esc(fmtDate(s.latest_data, { day: "numeric", month: "short" }))}${fresh ? "" : " · old"}` : "No data yet"}</button>
    <button type="button" class="chip hide-sm" id="chipCap" title="Change trading capital">Capital ${esc(rs0(s.capital))}</button>`);
  $$("[data-job]").forEach((b) => (b.disabled = running));
  window.__job = job;
  renderJobBar(job, running);
  const em = $("#emptyMsg"); if (em) em.innerHTML = emptyMsg(job);
  $$(".joblog[data-live]").forEach((jl) => (jl.textContent = jobText(job)));
  if (statusLoaded && job.finished && job.finished !== lastJobFinished) runLoader(currentTab());
  lastJobFinished = job.finished || null;
  statusLoaded = true;
}
async function runJob(name) {
  try { await post("/api/run/" + name); toast(name === "daily" ? "Updating NSE data and running the scan…" : "Running backtests…"); }
  catch (e) { toast(e.message); }
  await loadStatus();
}
setInterval(loadStatus, 4000);

// ------------------------------------------------------------------ modal (Escape closes, focus is kept inside and restored)
let modalReturnFocus = null;
const modalOpen = () => !$("#modal").classList.contains("hidden");
function showModal(html) {
  $("#modalbody").innerHTML = html;
  if (!modalOpen()) {
    modalReturnFocus = document.activeElement;
    $("#modal").classList.remove("hidden");
    document.body.classList.add("modal-open");
  }
  $("#modalbox").scrollTop = 0;
  $("#modalbox").focus();
}
function closeModal() {
  if (!modalOpen()) return;
  $("#modal").classList.add("hidden");
  document.body.classList.remove("modal-open");
  if (modalReturnFocus && document.contains(modalReturnFocus) && modalReturnFocus.focus) modalReturnFocus.focus();
  modalReturnFocus = null;
}
$("#modalx").onclick = closeModal;
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });
document.addEventListener("keydown", (e) => {
  if (!modalOpen()) return;
  if (e.key === "Escape") { e.preventDefault(); closeModal(); return; }
  if (e.key !== "Tab") return;
  const f = $$('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea, summary, [tabindex]:not([tabindex="-1"])', $("#modalbox"))
    .filter((x) => x.offsetParent !== null);
  if (!f.length) { e.preventDefault(); return; }
  const first = f[0], last = f[f.length - 1];
  if (e.shiftKey && (document.activeElement === first || document.activeElement === $("#modalbox"))) { e.preventDefault(); last.focus(); }
  else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
  else if (!$("#modalbox").contains(document.activeElement)) { e.preventDefault(); first.focus(); }
});

// ------------------------------------------------------------------ building blocks
const STATUS_WORDS = { planned: ["Waiting to buy", "warn"], open: ["Holding", "good"], closed: ["Closed", ""],
  expired: ["Not bought", ""], cancelled: ["Skipped", ""] };
const statusBadge = (s) => { const [w, c] = STATUS_WORDS[s] || [s, ""]; return `<span class="badge ${c}">${esc(w)}</span>`; };
const modeBadge = (m) => (m === "live" ? `<span class="badge accent" title="You placed this trade with real money">Real money</span>`
  : `<span class="badge" title="Simulated with NSE prices; no real money">Paper</span>`);

/** "What if you had taken it?" for a skipped pick, from the tracker's what-if (same rules as paper trades). */
function whatIf(wi) {
  wi = wi ? obj(wi) : { status: "pending" };
  const d = (x) => fmtDate(x, { day: "numeric", month: "short" });
  if (wi.status === "closed") {
    return { short: `${srs(wi.pnl)} · ${spct(wi.ret)}`, tone: cls(wi.pnl), settled: true,
      text: `If you had taken it: you would have ${wi.pnl > 0 ? "made" : "lost"} ${rs0(Math.abs(wi.pnl))} (${spct(wi.ret)}). Bought at ${rs(wi.entry)} on ${d(wi.entry_date)}, sold at ${rs(wi.exit_price)} on ${d(wi.exit_date)}: ${wi.reason}.` };
  }
  if (wi.status === "open") {
    return { short: `${srs(wi.pnl)} · ${spct(wi.ret)}`, tone: cls(wi.pnl), settled: false,
      text: `If you had taken it: bought at ${rs(wi.entry)} on ${d(wi.entry_date)}, it would still be open at ${rs(wi.last_price)} (${d(wi.until)}): ${srs(wi.pnl)} (${spct(wi.ret)}) so far. The app keeps following it until the plan would have sold.` };
  }
  if (wi.status === "not_filled") {
    return { short: "Not bought", tone: "", settled: true,
      text: "If you had taken it: it would not have been bought. The price never came into the buy zone below the no-chase price within 3 sessions, so skipping changed nothing." };
  }
  return { short: "Checking…", tone: "", settled: false,
    text: wi.status === "waiting" ? "Still inside its 3-session buy window. The app checks after each NSE close whether the plan would have bought it."
      : "The app works this out after the next NSE close." };
}
const SKIP_REASONS = ["Price went above my buy price", "Don't trust this stock or sector", "Not enough cash", "Market looks weak",
  "Results or news coming", "Already hold enough", "Other"];

/** Horizontal price ladder: stop (red) → buy (blue) → targets (green), with the current price as a dot. */
function ladder(o) {
  const zone = arr(o.zone).filter(isNum).map(Number);
  const pts = [o.stop, o.t1, o.t2, o.now, o.entry, ...zone].filter(isNum).map(Number);
  if (pts.length < 3) return "";
  let lo = Math.min(...pts), hi = Math.max(...pts);
  const pad = (hi - lo) * 0.04 || 1;
  lo -= pad; hi += pad;
  const X = (v) => Math.max(0, Math.min(100, ((v - lo) / (hi - lo)) * 100));
  const base = isNum(o.entry) ? Number(o.entry) : zone.length ? zone[zone.length - 1] : null;
  const band = (a, b, k) => (isNum(a) && isNum(b) ? `<div class="zone ${k}" style="left:${X(Math.min(a, b))}%;width:${Math.abs(X(b) - X(a))}%"></div>` : "");
  const tick = (v, k, label) => (isNum(v) ? `<div class="tick ${k}" style="left:${X(v)}%"><span>${label}</span></div>` : "");
  return `<div class="ladder" role="img" aria-label="Price levels: stop ${rs(o.stop)}, target 1 ${rs(o.t1)}, target 2 ${rs(o.t2)}${isNum(o.now) ? ", now " + rs(o.now) : ""}">
    <div class="track"></div>
    ${band(o.stop, base, "loss")}${band(base, o.t2, "gain")}${zone.length === 2 ? band(zone[0], zone[1], "buy") : ""}
    ${tick(o.stop, "stop", "Stop")}${isNum(o.entry) ? tick(o.entry, "entry", "Bought") : zone.length ? tick(zone[1], "entry", "Buy") : ""}
    ${tick(o.t1, "tgt", "T1")}${tick(o.t2, "tgt", "T2")}
    ${isNum(o.now) ? `<div class="now" style="left:${X(o.now)}%"><span>${rs0(o.now)}</span></div>` : ""}
  </div>`;
}

function lineChart(points, opts = {}) {
  points = arr(points).filter((p) => p && isFinite(p.y));
  if (points.length < 2) return `<div class="muted small">No chart data.</div>`;
  const refsIn = arr(opts.refs).filter((r) => r && isFinite(r.y));
  const W = Math.max(300, Math.min(640, Math.round((window.innerWidth || 640) - 90))), H = 180, P = 28;
  const ys = points.map((p) => p.y).concat(refsIn.map((r) => r.y));
  const lo = Math.min(...ys), hi = Math.max(...ys), span = hi - lo || 1;
  const X = (i, n) => P + (i * (W - 2 * P)) / (n - 1);
  const Y = (v) => H - P + 6 - ((v - lo) / span) * (H - 2 * P);
  const path = points.map((p, i) => (i ? "L" : "M") + X(i, points.length).toFixed(1) + "," + Y(p.y).toFixed(1)).join("");
  const refs = refsIn.map((r) => `<line class="ref" x1="${P}" x2="${W - P}" y1="${Y(r.y)}" y2="${Y(r.y)}" stroke="${r.color}"/>
     <text x="${W - P + 2}" y="${Y(r.y) + 3}" style="fill:${r.color}">${esc(r.label)}</text>`).join("");
  return `<svg class="chart" viewBox="0 0 ${W + 40} ${H}" preserveAspectRatio="none" role="img" aria-label="${esc(opts.label || "chart")}">
    ${refs}<path class="line" d="${path}"/>
    <text x="${P}" y="12">${esc(points[0].x)}</text><text x="${W - P - 60}" y="12">${esc(points[points.length - 1].x)}</text>
    <text x="2" y="${Y(hi) + 4}">${num(hi, 0)}</text><text x="2" y="${Y(lo)}">${num(lo, 0)}</text></svg>`;
}

/** Copyable order text for the broker. */
function orderText(plan, day) {
  const p = obj(plan.position), q = p.qty || 0, bz = arr(plan.buy_zone);
  return [`BUY ${plan.symbol} (NSE)${day ? " on " + fmtDate(day) : ""}`,
    `Quantity: ${q} shares`,
    `Limit buy: ${rs(bz[1])} or lower (buy zone ${rs(bz[0])} – ${rs(bz[1])}). Skip if it opens above ${rs(plan.no_chase_above)}.`,
    `Stop-loss: ${rs(plan.stop)} (sell all ${q})`,
    `Target 1: ${rs(plan.target1)} → sell ${thirds(q)}, move stop to your buy price`,
    `Target 2: ${rs(plan.target2)} → sell ${thirds(q)}, trail the rest`].join("\n");
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast("Order details copied"); }
  catch (e) {
    const t = document.createElement("textarea"); t.value = text; document.body.appendChild(t); t.select();
    try { document.execCommand("copy"); toast("Order details copied"); } catch (er) { toast("Copy failed. Select the text manually."); }
    t.remove();
  }
}

/** Plain-language checks for a plan. */
function checksList(plan, verdictBlocked) {
  const c = obj(plan.company), res = obj(c.results);
  const blocked = arr(verdictBlocked);
  const out = [];
  blocked.forEach((b) => out.push(["x", "✕", b]));
  if (!blocked.length) {
    out.push(["ok", "✓", "Not under NSE surveillance or in an F&O ban"]);
    out.push(["ok", "✓", "No results meeting in the next 3 days"]);
  }
  if (isNum(res.pat_yoy)) out.push([res.pat_yoy >= 0 ? "ok" : "no", res.pat_yoy >= 0 ? "✓" : "!", `Quarterly profit ${spct(res.pat_yoy, 0)} vs a year ago`]);
  else if (obj(res.current).pat != null) out.push(["ok", "✓", "Latest quarter is profitable"]);
  else out.push(["no", "!", "Latest results could not be read; profit not checked"]);
  arr(c.warnings).filter((w) => !/Profit down|could not be read/.test(w)).forEach((w) => out.push(["no", "!", w]));
  return `<ul class="checks">${out.map(([k, s, t]) => `<li><span class="${k}" aria-hidden="true">${s}</span><span>${esc(t)}</span></li>`).join("")}</ul>`;
}

/** Why this stock / strategy / buy conditions, from plan.explain (built by the scan). */
function whyBlock(ex, isPick) {
  return `<div class="why"><h3>${isPick ? "Why this stock" : "What the rules say"}</h3>
    <ul class="reasons">${arr(ex.reasons).map((r) => `<li>${esc(rupee(r))}</li>`).join("")}</ul></div>`;
}
const EXIT_WORDS = { "stop": "Stop-loss", "stop (gap)": "Stop-loss (gap down)", "trailing stop": "Trailing stop",
  "target 1": "Target 1", "target 2": "Target 2", "time exit": "Day-45 time exit", "max hold": "Max holding time",
  "rank exit": "Left the top ranks" };
/** This stock's own record under the strategy: every earlier buy signal, traded by the same rules. */
function historyBlock(h, sym) {
  if (!h) return "";
  h = obj(h);
  const since = fmtDate(h.since, { month: "short", year: "numeric" });
  const head = `<h3>Past trades in ${esc(sym)} <span class="muted">· same strategy, since ${esc(since)}</span></h3>`;
  if (!h.trades) return `<div class="hist">${head}<p class="small muted" style="margin:0">This strategy hasn't bought ${esc(sym)} since ${esc(since)}, so there's no record for this stock. Only the strategy's overall record applies.</p></div>`;
  const tone = (v) => (v > 0 ? "good" : v < 0 ? "bad" : "");
  const rows = arr(h.recent).map((t) => `<tr><td>${esc(fmtDate(t.entry_date, { day: "numeric", month: "short", year: "2-digit" }))}<br><span class="muted">${esc(rs(t.entry))}</span></td>
      <td>${esc(fmtDate(t.exit_date, { day: "numeric", month: "short", year: "2-digit" }))}<br><span class="muted">${esc(rs(t.avg_exit))}</span></td>
      <td class="num ${tone(t.ret)}"><b>${spct(t.ret)}</b><br><span class="muted">${esc(t.hold_days)} days</span></td>
      <td>${esc(EXIT_WORDS[t.reason] || t.reason || "-")}</td></tr>`).join("");
  return `<div class="hist">${head}
    <div class="hist-stats">
      <div><span>Times bought</span><b>${esc(h.trades)}</b></div>
      <div class="good"><span>Won</span><b>${esc(h.wins)}</b>${h.wins ? `<small>avg ${spct(h.avg_gain)}</small>` : ""}</div>
      <div class="bad"><span>Lost</span><b>${esc(h.losses)}</b>${h.losses ? `<small>avg ${spct(h.avg_loss)}</small>` : ""}</div>
      <div class="${tone(h.avg_ret)}"><span>Average per trade</span><b>${spct(h.avg_ret)}</b><small>after costs</small></div>
    </div>
    <p class="small muted" style="margin:6px 0">Best ${spct(h.best)}, worst ${spct(h.worst)}; held about ${esc(Math.round(h.avg_hold_days || 0))} trading days on average.
      ${h.trades < 5 ? "Only a few trades, so treat this as a hint, not proof." : ""}</p>
    <details class="more inline"><summary>Last ${arr(h.recent).length} trade${arr(h.recent).length === 1 ? "" : "s"}</summary>
      <div style="overflow-x:auto"><table class="hist-table"><thead><tr><th>Bought</th><th>Sold</th><th class="num">Result</th><th>Why it ended</th></tr></thead>
      <tbody>${rows}</tbody></table></div></details></div>`;
}
function strategyBlock(st) {
  st = obj(st);
  const t = st.tested ? obj(st.tested) : null;
  return `<div class="strat"><h3>Strategy: ${esc(st.name)} <span class="muted">(${esc(st.key)})</span></h3>
    <p class="small" style="margin:0 0 6px">${esc(rupee(st.summary))}</p>
    ${t ? `<p class="small muted" style="margin:0 0 6px">Tested on 2021–26 NSE data: ${esc(t.trades)} trades, ${pct(t.win_rate, 0)} won,
      ${spct(t.expectancy)} per trade after costs, ${pct(t.cagr_after_cost_tax)} a year (Nifty 500 ${pct(t.bench_cagr)}).</p>` : ""}
    <details class="more inline"><summary>How the strategy works</summary>
      <ol class="plain small">${arr(st.how).map((h) => `<li>${esc(rupee(h))}</li>`).join("")}</ol></details></div>`;
}
function conditionsBlock(ex, plan) {
  const groups = [];
  arr(ex.conditions).forEach((c) => {
    let g = groups.find((x) => x.name === c.group);
    if (!g) groups.push((g = { name: c.group, rows: [] }));
    g.rows.push(c);
  });
  const warn = arr(obj(plan.company).warnings).filter((w) => !/Profit down|could not be read/.test(w));
  const mark = (ok) => (ok === true ? ["ok", "✓"] : ok === false ? ["x", "✕"] : ["na", "?"]);
  return `<h3>Buy conditions <span class="muted">· ${esc(ex.met)} of ${esc(ex.total)} met</span></h3>
    <div class="cgroups">${groups.map((g) => `<div class="cgroup"><div class="cg">${esc(g.name)}</div>
      <ul class="conds">${g.rows.map((c) => { const [k, m] = mark(c.ok); return `<li class="${k}"><span class="m" aria-label="${k === "ok" ? "met" : k === "x" ? "not met" : "not checked"}">${m}</span><span class="r">${esc(rupee(c.rule))}</span><span class="val">${esc(rupee(c.value))}</span></li>`; }).join("")}</ul></div>`).join("")}</div>
    ${warn.length ? `<ul class="checks" style="margin-top:8px">${warn.map((w) => `<li><span class="no" aria-hidden="true">!</span><span>${esc(w)}</span></li>`).join("")}</ul>` : ""}`;
}

/** The trade ticket: one card with everything needed to place the order. */
function ticket(plan, ctx = {}) {
  plan = obj(plan);
  const pos = obj(plan.position), bz = arr(plan.buy_zone), q = pos.qty || 0;
  const ref = isNum(bz[1]) ? bz[1] : plan.signal_close;
  const from = (v) => (isNum(v) && isNum(ref) ? (v - ref) / ref : null);
  const v = obj(ctx.verdict).verdict;
  const isPick = ctx.mode === "pick";
  const side = isPick ? ["BUY", ""] : { BUY: ["BUY", ""], WAIT: ["WAIT", "wait"], AVOID: ["AVOID", "avoid"], HOLD: ["HOLD", "hold"], EXIT: ["EXIT", "avoid"] }[v] || ["INFO", "hold"];
  const capital = pos.capital;
  const steps = isPick ? `
    <h3>How to place this trade</h3>
    <ol class="steps">
      <li>On <b>${esc(fmtDate(ctx.nextSession))}</b>, place a <b>limit buy</b> for <b>${q}</b> shares at <b>${rs(bz[1])}</b> or lower.
        If the price opens above <b>${rs(plan.no_chase_above)}</b>, skip the trade.</li>
      <li>As soon as it fills, place a <b>stop-loss</b> sell order for all ${q} shares at <b>${rs(plan.stop)}</b> (a GTT order works too).</li>
      <li>At <b>${rs(plan.target1)}</b>, sell <b>${thirds(q)}</b> shares and move your stop-loss up to your buy price.</li>
      <li>At <b>${rs(plan.target2)}</b>, sell another <b>${thirds(q)}</b>. The app gives you a new stop each evening for the rest.</li>
    </ol>
    <p class="small muted" style="margin:-4px 0 14px">Not at Target 1 by day ${esc(plan.time_exit_day || 45)}? Sell at the close. If the price gaps below the stop, the loss can be bigger than planned.</p>` : "";
  const chart = arr(plan.chart).map((p) => ({ x: p.date, y: p.close }));
  const ex = plan.explain ? obj(plan.explain) : null;
  return `<div class="card ticket ${isPick ? "" : "ref"}">
    <div class="ticket-top">
      <span class="side ${side[1]}">${side[0]}</span>
      <div><div class="sym">${esc(plan.symbol)}</div><div class="cname">${esc(plan.name || "")}${plan.industry ? " · " + esc(plan.industry) : ""}</div></div>
      <div class="when">${isPick ? `Buy on<b>${esc(fmtDate(ctx.nextSession))}</b>` : `Levels from<b>${esc(fmtDate(plan.data_date))}</b>`}<span>NSE close ${esc(fmtDate(plan.data_date, { day: "numeric", month: "short" }))}</span></div>
    </div>
    ${!isPick && ctx.note ? `<div class="banner ${ctx.noteKind || "warn"}" style="margin-bottom:14px"><div class="ico">${ctx.noteKind === "bad" ? "✕" : "!"}</div><div><b>${esc(ctx.note)}</b>${ctx.noteDetail ? `<p>${esc(ctx.noteDetail)}</p>` : ""}</div></div>` : ""}
    ${ex ? whyBlock(ex, isPick) + strategyBlock(ex.strategy) + historyBlock(ex.history, plan.symbol) : ""}
    <div class="levels">
      <div class="lv buy"><div class="l">Buy</div><div class="v">${rs(bz[1])}</div><div class="s">or lower · zone from ${rs(bz[0])}</div></div>
      <div class="lv stop"><div class="l">Stop-loss</div><div class="v">${rs(plan.stop)}</div><div class="s">${spct(from(plan.stop))} · sell all</div></div>
      <div class="lv tgt"><div class="l">Target 1</div><div class="v">${rs(plan.target1)}</div><div class="s">${spct(from(plan.target1))}${q ? ` · sell ${thirds(q)}` : ""}</div></div>
      <div class="lv tgt"><div class="l">Target 2</div><div class="v">${rs(plan.target2)}</div><div class="s">${spct(from(plan.target2))}${q ? ` · sell ${thirds(q)}` : ""}</div></div>
    </div>
    ${ladder({ stop: plan.stop, zone: bz, t1: plan.target1, t2: plan.target2 })}
    <div class="sizebar">
      ${q ? `<div><div class="l">Shares</div><div class="v">${q}</div></div>
      <div><div class="l">Cost</div><div class="v">≈ ${rs0(pos.value)} <span class="muted small">(${esc(pos.pct_capital ?? "-")}% of capital)</span></div></div>
      <div><div class="l">Most you can lose</div><div class="v neg">${rs0(pos.max_loss)} <span class="muted small">(${esc(pos.max_loss_pct ?? "-")}%)</span></div></div>`
      : `<div><div class="l">Shares</div><div class="v">None</div></div><div><div class="l">Why</div><div class="v small">No buy signal today, so no position size</div></div>`}
      ${isNum(plan.t1_hit_rate) ? `<div><div class="l">Past trades that hit Target 1</div><div class="v">${pct(plan.t1_hit_rate, 0)}${isNum(plan.t1_days_median) ? ` <span class="muted small">in ~${esc(plan.t1_days_median)} sessions</span>` : ""}</div></div>` : ""}
    </div>
    ${steps}
    ${ex ? conditionsBlock(ex, plan) : `<h3>Checks</h3>${checksList(plan, ctx.blocked)}`}
    <details class="more"><summary>${ex ? "Chart and exit rules" : "Why this stock, chart and rules"}</summary>
      ${ex ? "" : `<ul class="plain small">${arr(plan.why).map((w) => `<li>${esc(rupee(w))}</li>`).join("")}</ul>`}
      ${lineChart(chart, { label: (plan.symbol || "") + " price, last 6 months", refs: [
        { y: plan.stop, label: "Stop", color: "var(--bad)" }, { y: plan.target1, label: "T1", color: "var(--good)" }, { y: plan.target2, label: "T2", color: "var(--good)" }] })}
      <h3>If it goes up</h3><ul class="plain small">${arr(plan.if_up).map((w) => `<li>${esc(rupee(w))}</li>`).join("")}</ul>
      <h3>If it goes down</h3><ul class="plain small">${arr(plan.if_down).map((w) => `<li>${esc(rupee(w))}</li>`).join("")}</ul>
      <p class="small muted">${esc(rupee(plan.stop_reason || ""))}</p>
    </details>
    ${ctx.actions ? `<div class="actions">${ctx.actions}</div>` : ""}
  </div>`;
}

/** One card per open, planned or recently closed trade. */
function positionCard(p) {
  const steps = arr(p.steps);
  const first = steps[0];
  const open = p.status === "open", planned = p.status === "planned";
  const facts = open ? [
      `Bought <b>${esc(p.qty)}</b> at <b>${rs(p.entry_price)}</b> on ${esc(fmtDate(p.entry_date))}`,
      `Now <b>${rs(p.last_price)}</b> <span class="muted">(${esc(fmtDate(p.last_date, { day: "numeric", month: "short" }))})</span>`,
      `Stop-loss <b>${rs(p.stop)}</b>`,
      `Targets <b>${rs(p.target1)}</b>${p.t1_done ? " ✓" : ""} and <b>${rs(p.target2)}</b>${p.t2_done ? " ✓" : ""}`,
      p.signal_fired && p.origin ? `App's buy signal: <b>${esc(fmtDate(p.signal_fired, { day: "numeric", month: "short" }))}</b>` : "",
      isNum(p.sessions_held) ? `Day <b>${p.sessions_held}</b> of ${esc(p.time_exit_day)}` : ""]
    : planned ? [`Buy <b>${esc(p.qty ?? "-")}</b> at <b>${rs(arr(p.buy_zone)[1])}</b> or lower`, `Stop-loss <b>${rs(p.plan_stop)}</b>`, `Picked ${esc(fmtDate(p.signal_date))}`]
    : [p.entry_price ? `Bought at <b>${rs(p.entry_price)}</b>, sold at <b>${rs(p.exit_price)}</b>` : "", esc(p.exit_reason || ""), p.exit_date ? `on ${esc(fmtDate(p.exit_date))}` : ""];
  const progress = open ? (p.t2_done ? "Target 2 done" : p.t1_done ? "Target 1 done" : "") : "";
  const buttons = planned
    ? `<button type="button" class="btn btn-good btn-sm" data-do="bought" data-id="${p.id}">I bought it</button>
       <button type="button" class="btn btn-sm btn-danger" data-do="skip" data-id="${p.id}">Skip</button>`
    : open ? `<button type="button" class="btn btn-sm" data-do="sold" data-id="${p.id}">I sold</button>` : "";
  return `<div class="card pos-card">
    <div class="head">
      <div class="sym">${esc(p.symbol)}</div>${statusBadge(p.status)}${modeBadge(p.mode)}${progress ? `<span class="badge good">${progress}</span>` : ""}
      ${isNum(p.pnl) ? `<div class="pnl"><div class="v ${cls(p.pnl)}">${srs(p.pnl)}</div><div class="small ${cls(p.ret)}">${spct(p.ret)}</div></div>` : ""}
    </div>
    <div class="facts">${facts.filter(Boolean).map((f) => `<span>${f}</span>`).join("")}</div>
    ${open || planned ? ladder({ stop: open ? p.stop : p.plan_stop, zone: planned ? p.buy_zone : null, entry: open ? p.entry_price : null,
      t1: p.target1, t2: p.target2, now: open ? p.last_price : null }) : ""}
    ${first ? `<div class="nextstep ${first.level === "act" ? "act" : ""}"><div><div class="t">${first.level === "act" ? "To do: " : ""}${esc(first.title)}</div><div class="d">${esc(rupee(first.detail))}</div>
      ${steps.slice(1).map((s) => `<div class="t" style="margin-top:8px">${esc(s.title)}</div><div class="d">${esc(rupee(s.detail))}</div>`).join("")}</div></div>` : ""}
    <div class="actions">${buttons}<button type="button" class="btn btn-sm btn-quiet" data-do="details" data-id="${p.id}">Details and history</button></div>
  </div>`;
}

/** Shares you held before the app followed them (tt/holdings.py): one line of advice each, by the rules. */
const HOLD_BADGE = { ADD: ["accent", "May buy more"], HOLD: ["good", "Hold"], WATCH: ["", "Wait"], WEAK: ["warn", "Weak"] };
function holdingState(p) {
  const act = arr(p.steps).find((s) => s.level === "act"), chk = obj(p.check);
  if (act && chk.verdict !== "ADD") return { rank: 0, badge: ["bad", "To do"], title: act.title, detail: act.detail };
  if (p.no_data) return { rank: 5, badge: ["", "Recorded only"], title: "", detail: obj(arr(p.steps)[0]).detail || "" };
  if (!chk.verdict) return { rank: 4, badge: ["", "Checking…"], title: "", detail: "Its first check is running." };
  return { rank: { ADD: 1, WEAK: 2, WATCH: 3, HOLD: 4 }[chk.verdict], badge: HOLD_BADGE[chk.verdict], title: chk.title, detail: chk.detail };
}
function holdingLevels(p) {
  if (p.no_data) return "";
  const next = p.t1_done ? p.target2 : p.target1;
  return `<dl class="hold-levels"><div><dt>Sell if it falls to</dt><dd class="neg">${rs(p.stop)}</dd></div>
    <div><dt>${p.t2_done ? "Targets" : "Sell a third at"}</dt><dd class="pos">${p.t2_done ? "both done" : rs(next)}</dd></div>
    <div class="wide"><dt>Average?</dt><dd>${esc(rupee(obj(p.check).add || "Checked after the next update."))}</dd></div></dl>`;
}
function holdingsSection(list) {
  const rows = arr(list).filter((p) => p.status === "open").map((p) => ({ p, s: holdingState(p) })).sort((a, b) => a.s.rank - b.s.rank || (a.p.pnl || 0) - (b.p.pnl || 0));
  if (!rows.length) return "";
  const cost = rows.reduce((t, { p }) => t + (p.entry_price || 0) * (p.qty_open || 0), 0);
  const now = rows.reduce((t, { p }) => t + (p.last_price || 0) * (p.qty_open || 0), 0);
  return `<div class="section-title">My own investments (${rows.length})</div>
    <div class="card"><div class="kpis">
      <div class="kpi"><div class="l">You paid</div><div class="v">${rs0(cost)}</div></div>
      <div class="kpi"><div class="l">Worth now</div><div class="v">${rs0(now)}</div></div>
      <div class="kpi"><div class="l">Profit / loss</div><div class="v ${cls(now - cost)}">${srs(now - cost)}</div><div class="s ${cls(now - cost)}">${cost ? spct(now / cost - 1) : ""}</div></div></div>
    <ul class="holds">${rows.map(({ p, s }) => `<li>
      <div class="hold-top"><button type="button" class="hold-sym" data-do="details" data-id="${esc(p.id)}">${esc(p.symbol)}</button><span class="badge ${s.badge[0]}">${esc(s.badge[1])}</span>
        <span class="hold-pnl ${cls(p.pnl)}">${isNum(p.ret) ? spct(p.ret) : "-"}</span></div>
      <div class="small muted">${esc(p.qty_open)} shares at ${rs(p.entry_price)}, now ${rs(p.last_price)}</div>
      <div class="hold-say">${s.title && s.badge[1] !== s.title ? `<b>${esc(s.title)}.</b> ` : ""}${esc(rupee(s.detail))}</div>
      ${holdingLevels(p)}</li>`).join("")}</ul>
    <p class="small muted" style="margin:12px 0 0">Rule checks on NSE prices, not personal advice. Levels are measured from the price on the day you added each stock. They aren't backtested for stocks bought without the app's signal.</p></div>`;
}

function holdingsForm() {
  showModal(`<h2 style="margin:0 0 6px">Add many at once</h2>
    <p class="muted small" style="margin:0 0 10px">One stock per line: <b>name, shares, average price</b>. If you know the buy date, add it at the end and the app follows the trade from that day.
      Sending a list again updates shares and averages; nothing is removed.</p>
    <form id="hlForm"><label class="field">Your list<textarea class="inp" id="hlText" rows="10" required spellcheck="false" placeholder="TCS 10 3100.50&#10;ITC 25 294.50&#10;INFY 5 1480 2026-12-28"></textarea></label>
    <div class="actions"><button class="btn btn-primary" type="submit" id="hlGo">Save list</button><button type="button" class="btn" id="hlNo">Cancel</button></div>
    <div id="hlMsg" class="small neg" role="alert"></div></form>`);
  $("#hlText").focus();
  $("#hlNo").onclick = closeModal;
  $("#hlForm").onsubmit = async (e) => {
    e.preventDefault();
    $("#hlGo").disabled = true; $("#hlGo").textContent = "Saving…"; $("#hlMsg").textContent = "";
    try {
      const r = arr(obj(await post("/api/holdings", { text: $("#hlText").value })).items);
      const n = (k) => r.filter((x) => k.includes(x.status)).length;
      closeModal();
      toast([n(["added", "trade"]) && `${n(["added", "trade"])} added`, n(["updated"]) && `${n(["updated"])} updated`, n(["unchanged", "tracked"]) && `${n(["unchanged", "tracked"])} already there`].filter(Boolean).join(", "));
      runLoader(currentTab());
      [8000, 25000].forEach((t) => setTimeout(() => { if (!modalOpen()) runLoader(currentTab()); }, t));   // the first checks run in the background
    } catch (er) { if ($("#hlMsg")) { $("#hlMsg").textContent = er.message; $("#hlGo").disabled = false; $("#hlGo").textContent = "Save list"; } }
  };
}

function bindPositionActions(el, rows) {
  $$("[data-do]", el).forEach((b) => b.addEventListener("click", () => {
    const id = Number(b.dataset.id);
    const p = rows.find((r) => r.id === id) || { id };
    if (b.dataset.do === "details") openCall(id);
    else actionForm(b.dataset.do, p);
  }));
}

/** Record a trade made at the broker, whether or not the app picked it. */
function ownTradeForm() {
  showModal(`<h2 style="margin:0 0 6px">Add my own trade</h2>
    <p class="muted small" style="margin:0">For shares you already bought at your broker. The app works out a stop-loss and targets from its
      rules, follows the trade from your buy date, and tells you each evening what to do. It doesn't use up one of the app's 8 places.</p>
    <form id="ownForm"><div class="fields">
      <label class="field">Stock<input class="inp" id="owSym" list="owList" required autocomplete="off" placeholder="e.g. MCX"></label>
      <datalist id="owList"></datalist>
      <label class="field">Price you paid per share (₹)<input class="inp" id="owPx" inputmode="decimal" required></label>
      <label class="field">Shares<input class="inp" id="owQty" inputmode="numeric" required></label>
      <label class="field">Bought on<input class="inp" id="owDate" type="date" max="${esc(istToday())}" value="${esc(istToday())}" required></label></div>
    <div class="actions"><button class="btn btn-primary" type="submit" id="owGo">Add trade</button>
      <button type="button" class="btn" id="owNo">Cancel</button></div><div id="owMsg" class="small neg" role="alert"></div></form>`);
  $("#owSym").focus();
  $("#owNo").onclick = closeModal;
  let timer;
  $("#owSym").oninput = () => { clearTimeout(timer); timer = setTimeout(async () => {
    const v = $("#owSym") && $("#owSym").value.trim(); if (!v || v.length < 2) return;
    try { const r = arr(await api("/api/search?q=" + encodeURIComponent(v))); if ($("#owList")) $("#owList").innerHTML = r.map((x) => `<option value="${esc(x.symbol)}">${esc(x.name)}</option>`).join(""); } catch (e) {}
  }, 250); };
  $("#ownForm").onsubmit = async (e) => {
    e.preventDefault();
    const num = (id) => Number($(id).value.replace(/[,₹\s]/g, ""));
    const price = num("#owPx"), qty = num("#owQty");
    if (!(price > 0)) { $("#owMsg").textContent = "Enter the price you paid per share."; $("#owPx").focus(); return; }
    if (!(qty > 0) || !Number.isInteger(qty)) { $("#owMsg").textContent = "Enter a whole number of shares."; $("#owQty").focus(); return; }
    $("#owGo").disabled = true; $("#owMsg").textContent = "";
    try {
      const c = obj(await post("/api/calls", { symbol: $("#owSym").value.trim(), price, qty, date: $("#owDate").value || null }));
      toast(`${c.symbol} added to your trades`); runLoader(currentTab()); openCall(c.id);
      // the server follows the trade from the buy date to the latest close in the background: show that when it is done
      setTimeout(() => { runLoader(currentTab()); const m = $("#cRemove"); if (modalOpen() && m && m.dataset.id === String(c.id) && !m.dataset.sure) openCall(c.id); }, 9000);
    } catch (er) { if ($("#owMsg")) { $("#owMsg").textContent = er.message; $("#owGo").disabled = false; } }
  };
}

/** Forms for logging what the user actually did at the broker. */
function actionForm(kind, p) {
  if (kind === "skip") {
    showModal(`<h2 style="margin:0 0 6px">Skip ${esc(p.symbol)}?</h2>
      <p class="muted" style="margin:0 0 12px">Why are you skipping it? The app keeps following the plan by its rules, so you can
        see later whether skipping saved you money or cost you a profit. You won't be asked to buy it again.</p>
      <fieldset class="chips" aria-label="Reason"><legend class="small muted">Pick a reason</legend>
        ${SKIP_REASONS.map((r, k) => `<label class="why-chip"><input type="radio" name="skipWhy" value="${esc(r)}"${k === 0 ? "" : ""}><span>${esc(r)}</span></label>`).join("")}</fieldset>
      <label class="small muted" for="skipNote" style="display:block;margin:10px 0 4px">Add details (optional, needed for "Other")</label>
      <textarea id="skipNote" rows="2" maxlength="250" placeholder="e.g. It opened at 836, above my limit"></textarea>
      <div class="actions"><button type="button" class="btn btn-primary" id="skipGo">Skip this trade</button>
      <button type="button" class="btn" id="skipNo">Keep it</button></div><div id="aMsg" class="small neg" role="status"></div>`);
    $("#skipNo").onclick = closeModal;
    $("#skipGo").onclick = async () => {
      const pick = (document.querySelector('input[name="skipWhy"]:checked') || {}).value || "";
      const note = $("#skipNote").value.trim();
      if (!pick && !note) { $("#aMsg").textContent = "Pick a reason or write one."; return; }
      if (pick === "Other" && !note) { $("#aMsg").textContent = "Write a few words about the reason."; $("#skipNote").focus(); return; }
      const reason = pick && pick !== "Other" ? pick + (note ? ": " + note : "") : note;
      try { await post(`/api/calls/${p.id}/action`, { action: "cancel", reason }); closeModal(); toast(`${p.symbol} skipped. The app will track how it would have done.`); runLoader(currentTab()); }
      catch (e) { $("#aMsg").textContent = e.message; }
    };
    return;
  }
  const cfg = {
    bought: { title: `I bought ${p.symbol}`, price: arr(p.buy_zone)[1] ?? p.entry_price, qty: p.qty, btn: "Save purchase",
      note: p.mode === "live" ? "" : "This switches the trade from paper to real money: the app stops simulating it and instead tells you each evening what to do. Log your sells here too." },
    sold: { title: `I sold ${p.symbol}`, price: p.last_price, qty: p.qty_open, btn: "Save sale", note: "Leave shares at the full amount to close the trade, or enter fewer for a partial sale." },
    average: { title: `I added to ${p.symbol}`, price: p.last_price, qty: p.qty, btn: "Save", note: "Allowed once, only when the app says averaging conditions are met." },
  }[kind];
  if (!cfg) return;
  showModal(`<h2 style="margin:0 0 6px">${esc(cfg.title)}</h2>
    ${cfg.note ? `<p class="muted small" style="margin:0">${esc(cfg.note)}</p>` : ""}
    <form id="aForm"><div class="fields">
      <label class="field">Price per share (₹)<input class="inp" id="aPx" type="number" step="0.05" min="0" inputmode="decimal" value="${esc(isNum(cfg.price) ? Number(cfg.price).toFixed(2) : "")}" required></label>
      <label class="field">Shares<input class="inp" id="aQty" type="number" min="1" step="1" inputmode="numeric" value="${esc(cfg.qty ?? "")}"></label>
      <label class="field">Date<input class="inp" id="aDate" type="date" value="${esc(istToday())}"></label>
    </div>
    <div class="row"><button type="submit" class="btn btn-primary">${esc(cfg.btn)}</button><span id="aMsg" class="small neg" role="status"></span></div></form>`);
  $("#aPx").focus();
  $("#aForm").onsubmit = async (e) => {
    e.preventDefault();
    const px = Number($("#aPx").value), qty = Number($("#aQty").value), d = $("#aDate").value || null;
    if (!(px > 0)) { $("#aMsg").textContent = "Enter the price you got."; return; }
    const body = { price: px, qty: qty > 0 ? Math.floor(qty) : null, date: d };
    try {
      if (kind === "bought") {
        if (p.mode !== "live") await post(`/api/calls/${p.id}/action`, { action: "live", date: d });
        await post(`/api/calls/${p.id}/action`, { action: "buy", ...body });
      } else {
        await post(`/api/calls/${p.id}/action`, { action: kind === "sold" ? "sell" : "average", ...body });
      }
      closeModal();
      toast("Saved");
      runLoader(currentTab());
    } catch (er) { $("#aMsg").textContent = er.message; }
  };
}

// ------------------------------------------------------------------ TODAY
const REGIME_WORDS = {
  ON: ["good", "✓", "Market is healthy", "New trades use full size."],
  PARTIAL: ["warn", "½", "Market is mixed", "New trades use half size."],
  OFF: ["bad", "✕", "Market is weak", "No new buys until it recovers. Open trades keep their stops (tightened)."],
};

loaders.today = async function () {
  const el = $("#tab-today");
  const h = obj(await api("/api/home"));
  const reg = obj(h.regime), pick = h.pick ? obj(h.pick) : null;
  const positions = arr(h.positions);
  const active = positions.filter((p) => ["open", "planned"].includes(p.status));
  const sum = obj(h.summary), strat = obj(h.strategy);
  let html = `<h1 class="page-title">Today</h1>
    <p class="lead">${h.data_date ? `Based on the NSE close of <b>${esc(fmtDate(h.data_date))}</b>${h.run_at ? ` · checked ${esc(fmtTime(h.run_at))}` : ""}` : "No scan yet"} · the scan runs every trading day after 6:45 pm.</p>`;

  if (!h.status) {
    html += `<div class="card empty"><div id="emptyMsg">${emptyMsg(window.__job)}</div>
      <div class="joblog" data-live style="margin-top:12px;text-align:left">${esc(jobText(window.__job || {}))}</div></div>`;
    el.innerHTML = html;
    return;
  }
  if (h.status === "stale") {
    html += `<div class="banner bad"><div class="ico">!</div><div><b>Today's NSE data isn't in yet</b><p>${esc(h.message || "")}</p>
      <button type="button" class="btn btn-sm" data-job id="staleUpd" style="margin-top:8px">Update now</button></div></div>`;
  }
  const rw = REGIME_WORDS[reg.state];
  if (rw) html += `<div class="banner ${rw[0]}"><div class="ico">${rw[1]}</div><div><b>${rw[2]}</b>
    <p>${rw[3]} ${isNum(reg.breadth) ? `${pct(reg.breadth, 0)} of Nifty 500 stocks are in an uptrend; the index is ${reg.index > reg.index_200dma ? "above" : "below"} its 200-day average.` : ""}</p></div></div>`;

  html += `<div id="liveBox"></div>`;

  // to-do list
  const todo = [];
  const mine = arr(h.holdings);
  if (pick) todo.push(["act", pick.symbol, `Buy on ${fmtDate(h.next_session)}`, "New trade. Follow the 4 steps on the ticket below."]);
  active.filter((p) => !(pick && p.symbol === pick.symbol && p.status === "planned")).forEach((p) => {
    const steps = arr(p.steps);
    if (p.status === "planned") steps.forEach((s) => todo.push([s.level, p.symbol, s.title, s.detail]));
    else steps.filter((s) => s.level !== "wait").forEach((s) => todo.push([s.level, p.symbol, s.title, s.detail]));
  });
  mine.forEach((p) => arr(p.steps).filter((s) => s.level === "act").forEach((s) => todo.push([s.level, p.symbol, s.title, s.detail])));
  const quiet = active.filter((p) => p.status === "open" && !arr(p.steps).some((s) => s.level !== "wait")).map((p) => p.symbol);
  html += `<div class="card"><h2>What to do</h2>
    ${todo.length ? `<ul class="todo">${todo.map(([lv, who, t, d]) => `<li><span class="mark ${lv}"></span><div><div class="t"><span class="who">${esc(who)}</span> · ${esc(t)}</div><div class="d">${esc(rupee(d))}</div></div></li>`).join("")}</ul>` : ""}
    ${quiet.length ? `<p class="small muted" style="margin:${todo.length ? "10px" : "0"} 0 0">Nothing to do for ${esc(quiet.join(", "))}: hold, and leave the stop-loss${quiet.length > 1 ? "es" : ""} where ${quiet.length > 1 ? "they are" : "it is"}.</p>` : ""}
    ${!todo.length && !quiet.length ? `<p class="muted" style="margin:0">Nothing to do today. No open trades and no new pick.</p>` : ""}
  </div>`;

  // new trade
  html += `<div class="section-title">New trade</div>`;
  const planned = pick ? positions.find((p) => p.symbol === pick.symbol && p.status === "planned") : null;
  if (pick) {
    html += ticket(pick, { mode: "pick", nextSession: h.next_session, actions:
      `<button type="button" class="btn btn-primary" id="copyOrder">Copy order details</button>
       ${planned ? `<button type="button" class="btn btn-good" data-do="bought" data-id="${planned.id}">I bought it</button>
       <button type="button" class="btn btn-danger" data-do="skip" data-id="${planned.id}">Skip this trade</button>` : ""}` });
  } else {
    const why = String(h.message || "").replace(/^No trade today:\s*/i, "");
    html += `<div class="card"><h2>No new trade today</h2><p class="muted" style="margin:0 0 4px">${esc(why ? why.charAt(0).toUpperCase() + why.slice(1) : "No stock passed every rule.")}</p>
      <p class="small muted" style="margin:0">That's normal: the rules wait for a good setup. Most days have no trade.</p>
      ${arr(h.setups).length ? `<h3>Closest to a buy signal</h3><p class="small muted" style="margin:-4px 0 8px">In an uptrend but not pulled back enough yet. Tap one to see its levels. Not a buy.</p>
        <div class="row">${arr(h.setups).map((s) => `<button type="button" class="btn btn-sm" data-an="${esc(s.symbol)}">${esc(s.symbol)} <span class="muted">${rs0(s.close)}</span></button>`).join("")}</div>` : ""}
    </div>`;
  }

  // positions (today's pick is already shown as the ticket above)
  const cards = positions.filter((p) => p !== planned);
  html += `<div class="section-title">Your trades (${cards.filter((p) => ["open", "planned"].includes(p.status)).length})</div>`;
  html += cards.length ? cards.map(positionCard).join("")
    : `<div class="card empty"><b>${planned ? "No other trades" : "No trades yet"}</b>${planned ? "Today's pick is above." : "When the scan finds a pick, it appears above. Paper trades are tracked automatically."}</div>`;

  html += holdingsSection(mine);

  // record
  const closed = sum.closed || 0;
  html += `<div class="card"><div class="spread"><div><h2>Paper record</h2>
      <p class="small muted" style="margin:0">${closed} of 30 closed paper trades. The plan: paper-trade 30, compare with the backtest, then decide on real money.</p></div>
      <button type="button" class="btn btn-sm" id="toResults">See results</button></div>
    <div class="progress" style="margin-top:10px"><div style="width:${Math.min(100, (closed / 30) * 100)}%"></div></div>
    <div class="kpis" style="margin-top:12px">
      <div class="kpi"><div class="l">Win rate (paper)</div><div class="v">${closed ? pct(sum.win_rate, 0) : "-"}</div><div class="s">backtest ${pct(strat.win_rate, 0)}</div></div>
      <div class="kpi"><div class="l">Avg per trade (paper)</div><div class="v ${cls(sum.expectancy)}">${closed ? spct(sum.expectancy) : "-"}</div><div class="s">backtest ${spct(strat.expectancy)}</div></div>
      <div class="kpi"><div class="l">Net P&amp;L closed</div><div class="v ${cls(sum.total_pnl)}">${closed ? srs(sum.total_pnl) : "-"}</div></div>
    </div></div>`;

  el.innerHTML = html;
  const cp = $("#copyOrder"); if (cp) cp.onclick = () => copyText(orderText(pick, h.next_session));
  const su = $("#staleUpd"); if (su) su.onclick = () => runJob("daily");
  $("#toResults").onclick = () => showTab("results");
  bindPositionActions(el, positions.concat(mine));
  bindAnalyse(el);
  liveRefresh();
};

// ------------------------------------------------------------------ live check (market hours)
const LIVE_STYLE = { BUY: "good", BOOK: "good", SELL: "bad", SKIP: "bad", WAIT: "warn", PLAN: "acc", HOLD: "", NOPRICE: "", NONE: "" };
const LIVE_WORD = { BUY: "Buy now", BOOK: "Book profit", SELL: "Sell", SKIP: "Skip", WAIT: "Wait", PLAN: "At the open", HOLD: "Hold", NOPRICE: "No price", NONE: "-" };
const LIVE_ALERT = ["BUY", "BOOK", "SELL", "SKIP"];
let liveTimer = null;
const liveLast = {};   // symbol -> last action, to alert only on a change

function liveItem(d) {
  const st = LIVE_STYLE[d.action] ?? "";
  const src = d.price_source === "typed" ? "price you typed" : d.price_source === "close" ? "last NSE close"
    : d.as_of ? `NSE ${String(d.as_of).slice(11, 16)}` : "";
  return `<li class="live-item">
    <span class="live-act ${st}">${esc(LIVE_WORD[d.action] || d.action)}</span>
    <div class="live-body">
      <div class="t"><span class="who">${esc(d.symbol)}</span>${isNum(d.price) ? ` · ${rs(d.price)} <span class="muted small">${esc(src)}</span>` : ""}</div>
      <div class="live-title">${esc(rupee(d.title))}</div>
      <div class="d">${esc(rupee(d.detail))}</div>
      ${d.warning ? `<div class="d warn-ink">${esc(d.warning)}</div>` : ""}
      ${d.status === "open" ? `<div class="live-levels small"><span>Stop <b class="neg">${rs(d.stop)}</b></span><span>Target 1 <b>${rs(d.target1)}</b></span><span>Target 2 <b>${rs(d.target2)}</b></span>${isNum(d.day_low) ? `<span>Day low ${rs(d.day_low)}</span>` : ""}</div>`
        : isNum(d.limit) ? `<div class="live-levels small"><span>Buy limit <b>${rs(d.limit)}</b></span><span>Stop <b class="neg">${rs(d.stop)}</b></span><span>No-chase <b>${rs(d.no_chase_above)}</b></span>${isNum(d.day_low) ? `<span>Day low ${rs(d.day_low)}</span>` : ""}</div>` : ""}
      <form class="live-price" data-sym="${esc(d.symbol)}">
        <label class="small muted" for="lp-${esc(d.symbol)}">Price in your broker app</label>
        <input id="lp-${esc(d.symbol)}" inputmode="decimal" autocomplete="off" placeholder="e.g. ${isNum(d.price) ? num(d.price) : "812"}">
        <button type="submit" class="btn btn-sm">Check</button>
      </form>
    </div></li>`;
}

function liveNotify(d) {
  const prev = liveLast[d.symbol];
  liveLast[d.symbol] = d.action;
  if (prev === undefined || prev === d.action || !LIVE_ALERT.includes(d.action) || d.price_source === "typed") return;
  toast(`${d.symbol}: ${rupee(d.title)}`);
  try {
    if ("Notification" in window && Notification.permission === "granted")
      new Notification(`${d.symbol}: ${LIVE_WORD[d.action]}`, { body: rupee(d.title), tag: "tt-" + d.symbol });
  } catch (e) {}
}

function bindLiveForms(box) {
  $$(".live-price", box).forEach((f) => {
    f.onsubmit = async (e) => {
      e.preventDefault();
      const v = parseFloat(String($("input", f).value).replace(/[₹,\s]/g, ""));
      if (!(v > 0)) { toast("Type the price you see, for example 812"); return; }
      const btn = $("button", f); btn.disabled = true;
      try {
        const d = obj(await api(`/api/live/${encodeURIComponent(f.dataset.sym)}?price=${v}`));
        f.closest(".live-item").outerHTML = liveItem(d);
        bindLiveForms(box);
      } catch (err) { toast(err.message); btn.disabled = false; }
    };
  });
}

async function liveRefresh() {
  clearTimeout(liveTimer);
  const box = $("#liveBox");
  if (!box || currentTab() !== "today") return;
  let res;
  try { res = obj(await api("/api/live")); } catch (e) { box.innerHTML = ""; return; }
  const items = arr(res.items);
  const open = res.market === "open", pre = res.market === "pre-open";
  if (!items.length) { box.innerHTML = ""; return; }
  // don't wipe a price the user is typing
  if (box.contains(document.activeElement) && ["INPUT", "SELECT"].includes(document.activeElement.tagName)) {
    liveTimer = setTimeout(liveRefresh, 30000);
    return;
  }
  const canAsk = "Notification" in window && Notification.permission === "default";
  const hold = items.filter((d) => d.action === "HOLD"), none = items.filter((d) => d.action === "NOPRICE");
  const act = items.filter((d) => !["HOLD", "NOPRICE"].includes(d.action));
  const every = res.refresh_s > 60 ? `${Math.round(res.refresh_s / 60)} minutes` : "30 seconds";
  box.innerHTML = `<div class="card live">
    <div class="spread"><div><h2>${open ? "Live check" : pre ? "Pre-open check" : "Live check (market closed)"}</h2>
      <p class="small muted" style="margin:0">Only the shares you hold. ${open ? `Prices update about every ${every} · ${esc(fmtTime(res.at))}.` : pre ? "Opens at 9:15. Prices are indicative." : "Shown at the last close. Market hours are 9:15–3:30 on trading days."} Rules only: it can't tell where the price goes next.</p></div>
      ${canAsk ? `<button type="button" class="btn btn-sm" id="liveAlerts">Turn on alerts</button>` : ""}</div>
    <ul class="live-list" id="liveTop">${act.map(liveItem).join("")}</ul>
    ${none.length ? `<p class="small" style="margin:10px 0 0"><b>No live price for ${esc(none.map((d) => d.symbol).join(", "))}.</b> NSE didn't answer. Type the price from your broker app below.</p>` : ""}
    ${hold.length ? `<div class="small muted" style="margin:12px 0 4px">${act.length || none.length ? "The others: hold" : "Hold all: nothing to do"}</div>
      <ul class="live-rows">${hold.map((d) => { const next = isNum(d.target1) && d.price < d.target1 ? d.target1 : d.target2;
        return `<li><b>${esc(d.symbol)}</b><span>${rs(d.price)}</span><span class="muted">sell at <b class="neg">${rs(d.stop)}</b></span><span class="muted">target <b class="pos">${rs(next)}</b></span></li>`; }).join("")}</ul>` : ""}
    <ul class="live-list" id="liveTyped"></ul>
    <form class="live-price" id="liveOne"><label class="small muted" for="loSym">Check a price yourself</label>
      <select id="loSym" class="inp" aria-label="Stock">${items.map((d) => `<option>${esc(d.symbol)}</option>`).join("")}</select>
      <input id="loPx" inputmode="decimal" autocomplete="off" placeholder="Price now" aria-label="Price in your broker app"><button type="submit" class="btn btn-sm">Check</button></form></div>`;
  items.forEach(liveNotify);
  bindLiveForms($("#liveTop"));
  $("#liveOne").onsubmit = async (e) => {
    e.preventDefault();
    const v = parseFloat($("#loPx").value.replace(/[₹,\s]/g, "")), sym = $("#loSym").value;
    if (!(v > 0)) { toast("Type the price you see, for example 812"); return; }
    try {
      $("#liveTyped").innerHTML = liveItem(obj(await api(`/api/live/${encodeURIComponent(sym)}?price=${v}`)));
      bindLiveForms($("#liveTyped"));
      $("#loPx").value = "";
    } catch (err) { toast(err.message); }
  };
  const al = $("#liveAlerts");
  if (al) al.onclick = async () => { try { await Notification.requestPermission(); } catch (e) {} liveRefresh(); };
  if ((open || pre) && document.visibilityState === "visible") liveTimer = setTimeout(liveRefresh, 30000);
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") liveRefresh(); });

function bindAnalyse(el) {
  $$("[data-an]", el).forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); openAnalysis(a.dataset.an); }));
}

// ------------------------------------------------------------------ stock analysis
async function openAnalysis(sym) {
  showModal(`<div class="empty">Checking ${esc(sym)} against the rules and NSE filings…</div>`);
  try {
    const a = obj(await api("/api/analyse/" + encodeURIComponent(sym)));
    if (a.error) return showModal(`<div class="banner bad"><div class="ico">!</div><div><b>${esc(a.error)}</b></div></div>`);
    const v = obj(a.verdict), plan = obj(a.plan);
    const blocked = arr(plan.blocked);
    const notes = {
      BUY: ["A buy signal fired today", "good", "If today's scan didn't pick it, another stock ranked higher. Check Today."],
      WAIT: ["No buy signal today", "warn", "The levels below are for reference only. Don't buy until a signal fires."],
      AVOID: ["Avoid for now", "bad", arr(v.reasons).join(" ")],
      HOLD: ["You hold this stock", "warn", arr(v.reasons).join(" ")],
      EXIT: ["Exit rule triggered", "bad", arr(v.reasons).join(" ")],
    }[v.verdict] || ["Rule check", "warn", ""];
    showModal(ticket(plan, { mode: "ref", verdict: v, blocked, note: notes[0], noteKind: notes[1], noteDetail: notes[2],
      actions: `<button type="button" class="btn" id="mWatch">Add to watchlist</button>` }));
    const mWatch = $("#mWatch");
    if (mWatch) mWatch.onclick = async () => {
      try { await post("/api/watchlist", { symbol: sym }); mWatch.textContent = "On your watchlist ✓"; mWatch.disabled = true; toast(`${sym} added to watchlist`);
        if (currentTab() === "stocks") runLoader("stocks"); }
      catch (e) { toast(e.message); }
    };
  } catch (e) { showModal(`<div class="banner bad"><div class="ico">!</div><div><b>${esc(e.message)}</b></div></div>`); }
}

// ------------------------------------------------------------------ trade detail
async function openCall(id) {
  showModal(`<div class="empty">Loading trade…</div>`);
  let c;
  try { c = obj(await api("/api/calls/" + encodeURIComponent(id))); } catch (e) { return showModal(`<div class="banner bad"><div class="ico">!</div><div><b>${esc(e.message)}</b></div></div>`); }
  const plan = obj(c.plan), events = arr(c.events);
  const open = c.status === "open", planned = c.status === "planned";
  let pnl = null, ret = null;
  if (c.entry_price && c.qty) {
    const cost = c.entry_price * c.qty;
    if (c.status === "closed") pnl = (c.realized || 0) - cost - (c.charges || 0);
    else if (c.last_price) pnl = (c.realized || 0) + c.last_price * (c.qty_open || 0) - cost - (c.charges || 0);
    if (pnl != null) ret = pnl / cost;
  }
  const evKind = (k) => (["fill", "target"].includes(k) ? "good" : ["exit", "redflag", "expired", "cancel"].includes(k) ? "bad" : ["trail", "plan", "regime"].includes(k) ? "acc" : "");
  const p = { id: c.id, symbol: c.symbol, mode: c.mode, buy_zone: plan.buy_zone, qty: c.qty || obj(plan.position).qty, qty_open: c.qty_open,
    entry_price: c.entry_price, last_price: c.last_price };
  showModal(`
    <div class="ticket-top">
      <div><div class="sym">${esc(c.symbol)}</div><div class="cname">${esc(c.name || "")}</div></div>
      <div class="row">${statusBadge(c.status)}${modeBadge(c.mode)}</div>
    </div>
    <div class="kpis">
      <div class="kpi"><div class="l">${planned ? "Plan" : "Bought"}</div><div class="v">${planned ? rs(arr(plan.buy_zone)[1]) : rs(c.entry_price)}</div><div class="s">${esc(c.qty || obj(plan.position).qty || 0)} shares</div></div>
      <div class="kpi"><div class="l">${c.status === "closed" ? "Sold (avg)" : "Last price"}</div><div class="v">${rs(c.status === "closed" ? c.exit_price : c.last_price)}</div><div class="s">${esc(fmtDate(c.status === "closed" ? c.exit_date : c.last_date))}</div></div>
      <div class="kpi"><div class="l">Stop-loss</div><div class="v neg">${rs(c.stop)}</div></div>
      <div class="kpi"><div class="l">Profit / loss</div><div class="v ${cls(pnl)}">${isNum(pnl) ? srs(pnl) : "-"}</div><div class="s ${cls(ret)}">${isNum(ret) ? spct(ret) : "after charges"}</div></div>
    </div>
    ${open || planned ? ladder({ stop: c.stop, zone: planned ? plan.buy_zone : null, entry: open && c.origin !== "holding" ? c.entry_price : null, t1: plan.target1, t2: plan.target2, now: open ? c.last_price : null }) : ""}
    ${open && c.origin === "holding" ? (() => { let chk = null; try { chk = JSON.parse(c.notes).check; } catch (e) {}
      return chk ? `<div class="nextstep"><div><div class="t">${esc(chk.title)}</div><div class="d">${esc(rupee(chk.detail))}</div><div class="t" style="margin-top:8px">Average?</div><div class="d">${esc(rupee(chk.add))}</div></div></div>`
        : plan.no_data ? `<div class="nextstep"><div><div class="t">Recorded only</div><div class="d">${esc(plan.no_data_reason)}</div></div></div>` : ""; })() : ""}
    <div class="actions">
      ${planned ? `<button type="button" class="btn btn-good" data-c="bought">I bought it</button><button type="button" class="btn btn-danger" data-c="skip">Skip</button>` : ""}
      ${open ? `<button type="button" class="btn" data-c="sold">I sold</button>` : ""}
      ${open && c.average_ok ? `<button type="button" class="btn" data-c="average">I added more</button>` : ""}
      ${open && c.mode !== "live" ? `<button type="button" class="btn btn-quiet" data-c="live" title="Stop simulating; you'll log real fills">I hold this for real</button>` : ""}
      ${plan.no_data ? "" : `<button type="button" class="btn btn-quiet" id="cPdf">Download PDF</button>`}
      ${c.origin ? `<button type="button" class="btn btn-quiet" id="cRemove" data-id="${esc(c.id)}">Remove (added by mistake)</button>` : ""}
    </div>
    ${c.status === "cancelled" && c.skip_reason ? (() => { const w = whatIf(c.whatif); return `<div class="banner ${w.tone === "pos" ? "warn" : w.tone === "neg" ? "good" : ""}" style="margin-top:14px"><div class="ico">?</div><div>
      <b>You skipped it: ${esc(c.skip_reason)}</b><p>${esc(w.text)}</p>
      ${w.tone ? `<p class="small">${w.tone === "pos" ? "Skipping cost you this profit." : "Skipping saved you this loss."}${w.settled ? "" : " Not final yet."}</p>` : ""}</div></div>`; })() : ""}
    <h3 style="margin-top:20px">History</h3>
    ${events.length ? `<ul class="timeline">${events.map((e) => `<li class="${evKind(e.kind)}"><div class="dt">${esc(fmtDate(e.date))}</div>${esc(rupee(e.message))}</li>`).join("")}</ul>` : `<p class="muted">No events yet.</p>`}
    ${plan.no_data ? "" : `<details class="more"><summary>Original trade plan</summary>${ticket(plan, { mode: "ref", verdict: { verdict: "INFO" } })}</details>`}`);
  $$("[data-c]").forEach((b) => (b.onclick = async () => {
    if (b.dataset.c === "live") {
      try { await post(`/api/calls/${c.id}/action`, { action: "live" }); toast("Marked as a real-money trade"); openCall(c.id); runLoader(currentTab()); }
      catch (e) { toast(e.message); }
      return;
    }
    actionForm(b.dataset.c, p);
  }));
  const cRm = $("#cRemove");
  if (cRm) cRm.onclick = async () => {
    if (cRm.dataset.sure !== "1") { cRm.dataset.sure = "1"; cRm.textContent = "Tap again to remove it for good"; cRm.classList.add("btn-danger"); return; }
    try { await api(`/api/calls/${c.id}`, { method: "DELETE" }); closeModal(); toast(`${c.symbol} removed`); runLoader(currentTab()); }
    catch (e) { toast(e.message); }
  };
  const cPdf = $("#cPdf");
  if (cPdf) cPdf.onclick = () => pdfDownload(cPdf, async () => obj(await post(`/api/pdf/call/${encodeURIComponent(c.id)}`)).pdf);
}

// ------------------------------------------------------------------ PDF download
async function pdfDownload(btn, getName) {
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "Making PDF…"; }
  try {
    const name = await getName();
    if (!name) throw new Error("No PDF was produced.");
    const a = document.createElement("a");
    a.href = "/api/pdf/" + encodeURIComponent(name);
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch (e) {
    toast(e.message);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}

// ------------------------------------------------------------------ MY TRADES
let tradesRange = { key: "all", from: "", to: "" };
loaders.trades = async function () {
  const el = $("#tab-trades");
  const q = new URLSearchParams();
  if (tradesRange.from) q.set("from", tradesRange.from);
  if (tradesRange.to) q.set("to", tradesRange.to);
  const d = obj(await api("/api/dashboard" + (q.toString() ? "?" + q : "")));
  const rows = arr(d.calls);
  const seg = [["all", "All"], ["30", "30 days"], ["7", "7 days"], ["today", "Today"]];
  el.innerHTML = `<div class="spread"><h1 class="page-title">My trades</h1><div class="row"><button type="button" class="btn btn-primary" id="addOwn">Add my own trade</button><button type="button" class="btn" id="addMany">Add many at once</button></div></div>
    <p class="lead">Every pick the app has made, plus trades you added. Tap a trade for its full history.</p>
    <div class="row" style="margin-bottom:14px"><div class="seg" role="group" aria-label="Date range">
      ${seg.map(([k, l]) => `<button type="button" data-range="${k}" class="${tradesRange.key === k ? "on" : ""}" aria-pressed="${tradesRange.key === k}">${l}</button>`).join("")}</div>
      <span class="small muted">by the day the stock was picked</span></div>
    <div class="kpis" style="margin-bottom:14px">
      <div class="kpi"><div class="l">Bought</div><div class="v">${d.triggered ?? 0}</div><div class="s">of ${d.total_calls ?? 0} picks</div></div>
      <div class="kpi"><div class="l">Holding now</div><div class="v">${d.open ?? 0}</div><div class="s">${d.pending ?? 0} waiting to buy</div></div>
      <div class="kpi"><div class="l">Won / lost</div><div class="v"><span class="pos">${d.wins ?? 0}</span> / <span class="neg">${d.losses ?? 0}</span></div><div class="s">win rate ${d.accuracy == null ? "-" : pct(d.accuracy, 0)}</div></div>
      <div class="kpi"><div class="l">Profit / loss</div><div class="v ${cls(d.net_pnl)}">${srs(d.net_pnl)}</div><div class="s">booked ${srs(d.realized_pnl)} · open ${srs(d.unrealized_pnl)} before charges</div></div>
      <div class="kpi"><div class="l">Targets / stops hit</div><div class="v"><span class="pos">${d.target_hits ?? 0}</span> / <span class="neg">${d.stop_hits ?? 0}</span></div></div>
      ${(() => { const sk = rows.filter((r) => r.status === "cancelled" && r.skip_reason); if (!sk.length) return "";
        const w = sk.map((r) => obj(r.whatif)).filter((x) => ["closed", "open"].includes(x.status));
        const tot = w.reduce((a, x) => a + (x.pnl || 0), 0);
        return `<div class="kpi"><div class="l">Skipped by you</div><div class="v">${sk.length}</div><div class="s">${w.length ? `if taken: <span class="${cls(tot)}">${srs(tot)}</span>` : "results after the next close"}</div></div>`; })()}
    </div>
    ${rows.length ? `<div class="tablewrap"><table><thead><tr><th>Stock</th><th>Status</th><th>Picked</th><th class="n">Bought at</th><th class="n">Shares</th><th class="n">Result</th><th>Note</th></tr></thead><tbody>
      ${rows.map((r) => `<tr class="click" data-call="${esc(r.id)}" tabindex="0"><td class="cell-sym"><b>${esc(r.symbol)}</b><span>${r.origin ? "added by you" : "#" + esc(r.id)}</span></td>
        <td>${statusBadge(r.status)}</td><td>${esc(fmtDate(r.signal_date, { day: "numeric", month: "short" }))}</td>
        <td class="n">${rs(r.entry_price)}</td><td class="n">${esc(r.qty ?? "-")}</td>
        ${r.status === "cancelled" && r.skip_reason ? (() => { const w = whatIf(r.whatif); return `<td class="n"><span class="small muted">if taken</span><br><span class="${w.tone}">${esc(w.short)}</span></td>
        <td class="small muted">${esc(r.skip_reason ? "Skipped: " + r.skip_reason : "Skipped")}</td></tr>`; })()
        : `<td class="n ${cls(r.ret)}">${isNum(r.pnl) ? srs(r.pnl) + "<br>" : ""}<span class="small">${isNum(r.ret) ? spct(r.ret) : "-"}</span></td>
        <td class="small muted">${esc(r.exit_reason || (r.status === "open" ? "Now " + rs(r.last_price) : ""))}</td></tr>`}`).join("")}</tbody></table></div>`
      : `<div class="card empty"><b>No trades in this range</b>Picks from the daily scan appear here.</div>`}
    ${holdingsSection(d.holdings)}`;
  $("#addOwn").onclick = ownTradeForm;
  $("#addMany").onclick = holdingsForm;
  bindPositionActions(el, arr(d.holdings));
  $$("[data-range]", el).forEach((b) => (b.onclick = () => {
    const today = istToday(), k = b.dataset.range;
    tradesRange = { key: k, ...({ today: { from: today, to: today }, 7: { from: shiftIso(today, 6), to: today },
      30: { from: shiftIso(today, 29), to: today }, all: { from: "", to: "" } }[k]) };
    runLoader("trades");
  }));
  $$("tr[data-call]", el).forEach((tr) => {
    const go = () => openCall(tr.dataset.call);
    tr.onclick = go;
    tr.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } };
  });
};

// ------------------------------------------------------------------ STOCKS
loaders.stocks = async function () {
  const el = $("#tab-stocks");
  const [w0, h0] = await Promise.all([api("/api/watchlist"), api("/api/home")]);
  const w = obj(w0), h = obj(h0);
  const manual = arr(w.manual), upcoming = arr(w.upcoming), setups = arr(h.setups);
  el.innerHTML = `<h1 class="page-title">Stocks</h1>
    <p class="lead">Check any NSE stock against the rules, and keep a watchlist.</p>
    <div class="card"><h2>Check a stock</h2>
      <form class="search" id="sForm" role="search"><input class="inp" id="sIn" list="sList" placeholder="Symbol or company, e.g. TCS or Tata Motors" aria-label="Stock symbol or company name" autocomplete="off">
        <datalist id="sList"></datalist><button class="btn btn-primary" type="submit">Check</button></form>
      <p class="small muted" style="margin:8px 0 0">Shows whether it's a buy today, the levels, and the company checks.</p></div>

    <div class="section-title">My watchlist</div>
    ${manual.length ? `<div class="tablewrap"><table><thead><tr><th>Stock</th><th class="n">Last close</th><th class="n">Day</th><th><span class="sr-only">Actions</span></th></tr></thead><tbody>
      ${manual.map((r) => `<tr><td class="cell-sym"><a href="#" data-an="${esc(r.symbol)}"><b>${esc(r.symbol)}</b></a><span>${esc(r.name || "")}</span></td>
        <td class="n">${rs(r.close)}</td><td class="n ${cls(r.chg)}">${spct(r.chg, 2)}</td>
        <td class="n"><button type="button" class="btn btn-sm btn-quiet" data-del="${esc(r.symbol)}" aria-label="Remove ${esc(r.symbol)}">Remove</button></td></tr>`).join("")}</tbody></table></div>`
      : `<div class="card empty"><b>Your watchlist is empty</b>Check a stock above, then tap “Add to watchlist”.</div>`}

    <div class="section-title">Close to a buy signal</div>
    <div class="card"><p class="small muted" style="margin:0 0 10px">Strong stocks in an uptrend that are close to the pullback trigger. <b>Not buys yet.</b> The app picks one automatically when the signal fires.</p>
      ${setups.length ? `<div class="tablewrap"><table><thead><tr><th>Stock</th><th class="n">Close</th><th class="n">Buy zone if it triggers</th></tr></thead><tbody>
        ${setups.map((s) => `<tr><td class="cell-sym"><a href="#" data-an="${esc(s.symbol)}"><b>${esc(s.symbol)}</b></a><span>${esc(s.name || "")}</span></td>
          <td class="n">${rs(s.close)}</td><td class="n">${arr(s.buy_zone).length === 2 ? `${rs0(s.buy_zone[0])} – ${rs0(s.buy_zone[1])}` : "-"}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted" style="margin:0">None right now.</p>`}</div>

    <details class="card"><summary>Near a 52-week high (${upcoming.length})</summary>
      <p class="small muted" style="margin:0 0 10px">Within 3% of a breakout. Used by the breakout rule set (S2), which isn't the active strategy.</p>
      ${upcoming.length ? `<div class="tablewrap"><table><thead><tr><th>Stock</th><th class="n">Close</th><th class="n">52-week high</th><th class="n">Away</th></tr></thead><tbody>
        ${upcoming.map((u) => `<tr><td class="cell-sym"><a href="#" data-an="${esc(u.symbol)}"><b>${esc(u.symbol)}</b></a><span>${esc(u.name || "")}</span></td>
          <td class="n">${rs(u.close)}</td><td class="n">${rs(u.hi252)}</td><td class="n">${isNum(u.gap_pct) ? esc(u.gap_pct) + "%" : "-"}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted" style="margin:0">None right now.</p>`}</details>`;
  const inp = $("#sIn");
  let t = null;
  inp.addEventListener("input", () => {
    clearTimeout(t);
    const v = inp.value.trim();
    if (v.length < 2) return;
    t = setTimeout(async () => {
      try { const r = arr(await api("/api/search?q=" + encodeURIComponent(v)));
        $("#sList").innerHTML = r.map((x) => `<option value="${esc(x.symbol)}">${esc(x.name)}</option>`).join(""); } catch (e) {}
    }, 200);
  });
  $("#sForm").onsubmit = (e) => { e.preventDefault(); const v = inp.value.trim(); if (v) openAnalysis(v); };
  $$("[data-del]", el).forEach((b) => (b.onclick = async () => {
    b.disabled = true;
    try { await api("/api/watchlist/" + encodeURIComponent(b.dataset.del), { method: "DELETE" }); toast(`${b.dataset.del} removed`); runLoader("stocks"); }
    catch (e) { b.disabled = false; toast(e.message); }
  }));
  bindAnalyse(el);
};

// ------------------------------------------------------------------ RESULTS
/** Results: your skipped trades, and whether skipping helped. */
function skippedCard(sk) {
  const items = arr(sk.items);
  if (!items.length) return `<div class="card"><h2>Your skipped trades</h2><p class="muted" style="margin:0">None yet. When you skip a pick, say why; the app then follows it by the plan's rules and shows here whether skipping saved you money or cost you a profit.</p></div>`;
  const total = (sk.pnl_closed || 0) + (sk.pnl_open || 0);
  const verdict = !(sk.would_win + sk.would_lose + sk.still_open) ? "No skipped trade would have been bought yet."
    : total > 0 ? `Skipping has cost you ${rs0(total)} of profit so far.` : total < 0 ? `Skipping has saved you ${rs0(-total)} of losses so far.` : "Skipping has made no difference so far.";
  return `<div class="card"><h2>Your skipped trades</h2>
    <p class="small muted" style="margin:0 0 10px">Each skipped pick is followed with the same rules as a paper trade: same buy zone, stop, targets and exits, after charges.</p>
    <div class="kpis">
      <div class="kpi"><div class="l">Skipped</div><div class="v">${esc(sk.skipped)}</div><div class="s">${esc(sk.not_filled)} would not have been bought</div></div>
      <div class="kpi"><div class="l">Would have won / lost</div><div class="v"><span class="pos">${esc(sk.would_win)}</span> / <span class="neg">${esc(sk.would_lose)}</span></div><div class="s">${esc(sk.still_open)} still open</div></div>
      <div class="kpi"><div class="l">If you had taken them</div><div class="v ${cls(total)}">${srs(total)}</div><div class="s">closed ${srs(sk.pnl_closed)} · open ${srs(sk.pnl_open)}</div></div>
    </div>
    <p style="margin:12px 0 8px"><b>${esc(verdict)}</b></p>
    ${arr(sk.by_reason).length ? `<h3>By your reason</h3><div class="tablewrap"><table><thead><tr><th>Reason</th><th class="n">Trades</th><th class="n">Won / lost</th><th class="n">Still open</th><th class="n">If taken</th></tr></thead><tbody>
      ${arr(sk.by_reason).map((g) => `<tr><td>${esc(g.reason)}</td><td class="n">${esc(g.count)}</td><td class="n"><span class="pos">${esc(g.wins)}</span> / <span class="neg">${esc(g.losses)}</span></td><td class="n">${esc(g.open || 0)}</td><td class="n ${cls(g.pnl)}">${srs(g.pnl)}</td></tr>`).join("")}
      </tbody></table></div><p class="small muted" style="margin:6px 0 0">Counts trades that would have been bought, including ones still open.</p>` : ""}
    <details class="more"><summary>Every skipped trade</summary><div class="tablewrap"><table><thead><tr><th>Stock</th><th>Picked</th><th>Your reason</th><th class="n">If taken</th></tr></thead><tbody>
      ${items.map((x) => { const w = whatIf(x.whatif); return `<tr class="click" data-call="${esc(x.id)}" tabindex="0"><td class="cell-sym"><b>${esc(x.symbol)}</b><span>#${esc(x.id)}</span></td><td>${esc(fmtDate(x.signal_date, { day: "numeric", month: "short" }))}</td>
        <td class="small">${esc(x.reason || "-")}</td><td class="n ${w.tone}">${esc(w.short)}${w.settled || !["closed", "open"].includes(obj(x.whatif).status) ? "" : `<br><span class="small muted">still open</span>`}</td></tr>`; }).join("")}
    </tbody></table></div></details></div>`;
}

loaders.results = async function () {
  const el = $("#tab-results");
  const [d0, b0, s0] = await Promise.all([api("/api/dashboard"), api("/api/backtests"), api("/api/skipped").catch(() => ({}))]);
  const d = obj(d0), b = obj(b0), sk = obj(s0);
  const results = arr(b.results).map((r) => ({ ...r, metrics: obj(r.metrics) }));
  const act = results.find((r) => r.strategy === b.active);
  const f = act ? obj(act.metrics.full) : {}, early = act ? obj(act.metrics.early) : {}, recent = act ? obj(act.metrics.recent) : {};
  const cash = act ? obj(act.metrics.with_cash_yield) : {};
  const job = window.__job || {};
  const running = !!(job.name && !job.finished);
  const closed = d.closed || 0;
  const maxBar = Math.max(...[f.cagr_after_cost_tax, cash.cagr_after_cost_tax, f.bench_cagr].filter(isNum), 0.01);
  const bar = (label, v, alt) => `<div class="bar"><div class="lbl"><span>${label}</span><b class="${cls(v)}">${pct(v)}</b></div>
    <div class="track"><div class="fill ${alt ? "alt" : ""}" style="width:${isNum(v) ? Math.max(0, (v / maxBar) * 100) : 0}%"></div></div></div>`;

  let html = `<h1 class="page-title">Results</h1>
    <p class="lead">How the paper trades are doing, and what history says to expect.</p>
    <div class="grid2">
      <div class="card"><h2>Paper trading so far</h2>
        <p class="small muted" style="margin:0 0 10px">${closed} of 30 closed trades needed before judging the strategy.</p>
        <div class="progress" style="margin-bottom:12px"><div style="width:${Math.min(100, (closed / 30) * 100)}%"></div></div>
        <div class="kpis">
          <div class="kpi"><div class="l">Win rate</div><div class="v">${d.accuracy == null ? "-" : pct(d.accuracy, 0)}</div><div class="s">expected ~${pct(f.win_rate, 0)}</div></div>
          <div class="kpi"><div class="l">Profit / loss</div><div class="v ${cls(d.net_pnl)}">${srs(d.net_pnl)}</div><div class="s">booked + open</div></div>
          <div class="kpi"><div class="l">Holding</div><div class="v">${d.open ?? 0}</div><div class="s">${rs0(d.open_value)} invested now</div></div>
        </div></div>
      <div class="card"><h2>What to expect</h2>
        ${act ? `<p class="small" style="margin:0 0 12px">Backtest of <b>${esc(act.name)}</b> on real NSE prices, Jan 2021 – now, after all charges and 20% tax:</p>
        <ul class="plain small">
          <li>About <b>${pct(f.win_rate, 0)}</b> of trades win. Winners average <b class="pos">${spct(f.avg_win)}</b>, losers <b class="neg">${spct(f.avg_loss)}</b>.</li>
          <li>Expect losing streaks of up to <b>${esc(f.max_losing_streak ?? "-")}</b> trades in a row, and falls of up to <b>${pct(Math.abs(f.max_drawdown || 0), 0)}</b> from a peak.</li>
          <li>A typical trade lasts about <b>${num(f.avg_hold_days, 0)}</b> sessions.</li>
          <li>Recent years were weaker: <b>${pct(early.cagr_after_cost_tax)}</b> a year in 2021–23, <b>${pct(recent.cagr_after_cost_tax)}</b> in 2024–now.</li>
        </ul>` : `<p class="muted">No backtest yet. Run one from “Compare strategies” below.</p>`}</div>
    </div>
    ${act ? `<div class="card"><h2>Yearly return vs simply holding the index</h2>
      <p class="small muted" style="margin:0 0 12px">Jan 2021 – now. The strategy keeps much of its money in cash, which is why it lags.</p>
      <div class="bars">
        ${bar(`${esc(act.strategy)} strategy`, f.cagr_after_cost_tax)}
        ${bar(`${esc(act.strategy)} + idle cash in a liquid fund (~5%)`, cash.cagr_after_cost_tax)}
        ${bar("Nifty 500 buy-and-hold (price index)", f.bench_cagr, true)}
      </div>
      <div class="banner ${isNum(f.cagr_after_cost_tax) && f.cagr_after_cost_tax > f.bench_cagr ? "good" : "warn"}" style="margin:16px 0 0"><div class="ico">i</div><div>
        <b>${isNum(f.cagr_after_cost_tax) && f.cagr_after_cost_tax > f.bench_cagr ? "The strategy beat the index in this period." : "The strategy did not beat simply holding the index."}</b>
        <p>Use it for a small part of your money, with most in an index fund. Real results may be a bit lower: the test uses today's Nifty 500 list.</p></div></div>
      ${lineChart(arr(act.equity).filter(Array.isArray).map((e) => ({ x: e[0], y: e[1] })), { label: "Backtest account value" })}
      <div class="small muted">Backtest account value, starting at ₹10 lakh. Yearly: ${Object.entries(obj(f.yearly)).map(([y, v]) => `${esc(y)} <span class="${cls(v)}">${spct(v)}</span>`).join(" · ") || "-"}</div>
    </div>` : ""}`;

  // advanced
  const metricRows = [["trades", "Trades", (v) => esc(v)], ["win_rate", "Win rate", (v) => pct(v, 0)], ["expectancy", "Average per trade", (v) => spct(v, 2)],
    ["cagr_after_cost_tax", "Yearly return after costs and tax", (v) => pct(v)], ["max_drawdown", "Worst fall from a peak", (v) => pct(v, 0)],
    ["max_losing_streak", "Longest losing streak", (v) => esc(v)], ["avg_hold_days", "Average hold (sessions)", (v) => num(v, 0)]];
  html += skippedCard(sk);
  html += `<details class="card" id="cmpCard"><summary>Compare strategies and re-run backtests</summary>
    <div class="spread" style="margin-bottom:10px"><p class="small muted" style="margin:0;max-width:640px">Each rule set is tested on NSE data since 2021 with the same plan rules as live trades.
      The app uses the one that stayed positive in both 2021–23 and 2024–now and with stops 20% wider or tighter.</p>
      <button type="button" class="btn btn-sm" id="btnBt" data-job ${running ? "disabled" : ""}>Run backtests</button></div>
    ${running || job.name === "backtest" ? `<div class="joblog" data-live style="margin-bottom:10px">${esc(jobText(job))}</div>` : ""}
    ${results.length ? `<div class="tablewrap"><table><thead><tr><th></th>${results.map((r) => `<th class="n" title="${esc(r.name)}">${esc(r.strategy)}${r.strategy === b.active ? " ★" : ""}</th>`).join("")}</tr></thead><tbody>
      ${["full", "recent"].map((per) => `<tr><td colspan="${results.length + 1}" class="small" style="font-weight:700">${per === "full" ? "2021 – now" : "2024 – now"}</td></tr>` +
        metricRows.filter((m) => per === "full" || ["trades", "win_rate", "expectancy", "cagr_after_cost_tax"].includes(m[0])).map(([k, lab, fn]) =>
          `<tr><td>${lab}</td>${results.map((r) => { const v = obj(r.metrics[per])[k]; return `<td class="n ${["expectancy", "cagr_after_cost_tax"].includes(k) ? cls(v) : ""}">${v == null ? "-" : fn(v)}</td>`; }).join("")}</tr>`).join("")).join("")}
      <tr><td></td>${results.map((r) => `<td class="n">${r.strategy === b.active ? `<span class="badge good">In use</span>` : `<button type="button" class="btn btn-sm" data-act="${esc(r.strategy)}" aria-label="Use ${esc(r.strategy)}">Use</button>`}</td>`).join("")}</tr>
      </tbody></table></div>
      <ul class="plain small">${results.map((r) => `<li><b>${esc(r.strategy)}</b> ${esc(r.name)}: ${esc(r.description)}</li>`).join("")}</ul>`
      : `<p class="muted">No backtest yet.</p>`}
  </details>
  <details class="card" id="btTrades"><summary>Every backtest trade of ${esc(b.active || "-")} (${arr(b.trades).length})</summary>
    <div class="search" style="margin-bottom:10px"><input class="inp" id="tradeSearch" placeholder="Filter by symbol, e.g. TCS" aria-label="Filter trades by symbol"></div>
    <div class="tablewrap"><table><thead><tr><th>Stock</th><th>Bought</th><th>Sold</th><th class="n">Return</th><th class="n">Sessions</th><th>Exit</th></tr></thead><tbody id="tradeBody"></tbody></table></div>
  </details>`;
  el.innerHTML = html;
  $$("tr[data-call]", el).forEach((tr) => {
    const go = () => openCall(tr.dataset.call);
    tr.onclick = go;
    tr.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } };
  });

  const trades = arr(b.trades).slice().sort((x, y) => String(y.exit_date || "").localeCompare(String(x.exit_date || "")));
  const render = (q) => {
    q = String(q || "").trim().toUpperCase();
    const shown = trades.filter((t) => String(t.symbol || "").toUpperCase().includes(q)).slice(0, 400);
    $("#tradeBody").innerHTML = shown.map((t) => `<tr><td><b>${esc(t.symbol)}</b></td><td>${esc(t.entry_date)}</td><td>${esc(t.exit_date)}</td>
      <td class="n ${cls(t.ret)}">${spct(t.ret, 2)}</td><td class="n">${esc(t.hold_days ?? "-")}</td><td class="small">${esc(t.reason || "-")}</td></tr>`).join("")
      || `<tr><td colspan="6" class="muted">No trades match.</td></tr>`;
  };
  render("");
  $("#tradeSearch").oninput = (e) => render(e.target.value);
  $("#btnBt").onclick = () => runJob("backtest");
  if (running && job.name === "backtest") $("#cmpCard").open = true;
  $$("[data-act]", el).forEach((x) => (x.onclick = async () => {
    try { await post("/api/strategy/active", { key: x.dataset.act }); toast(`${x.dataset.act} is now in use`); } catch (e) { toast(e.message); }
    runLoader("results"); loadStatus();
  }));
};

// ------------------------------------------------------------------ ASK (chat)
function addMsg(role, text, pdf, replace) {
  const d = replace || document.createElement("div");
  d.className = "msg " + (role === "user" ? "user" : "assistant");
  d.textContent = String(text ?? "").replace(/\*\*(.+?)\*\*/g, "$1");
  if (pdf) { const a = document.createElement("a"); a.href = "/api/pdf/" + encodeURIComponent(pdf); a.target = "_blank"; a.rel = "noopener"; a.textContent = "Open PDF"; a.style.display = "block"; d.appendChild(a); }
  if (!replace) $("#chatlog").appendChild(d);
  $("#chatlog").scrollTop = 1e9;
}
loaders.chat = async function () {
  if ($("#chatlog").dataset.loaded) return;
  const h = arr(await api("/api/chat"));
  $("#chatlog").innerHTML = "";
  if (!h.length) addMsg("assistant", 'Hi. Ask "help" to see what I can do. Every number I give comes from NSE data with a date and link.');
  h.forEach((m) => addMsg(m.role, m.text, m.attachment));
  $("#chatlog").dataset.loaded = 1;
};
const SLASH_COMMANDS = [
  ["/today", "Today's pick, or why there is none"],
  ["/live", "Live check for the shares you hold"],
  ["/skipped", "Your skipped trades: did skipping save or cost you money?"],
  ["/SYMBOL now", "Live check for one stock, e.g. ABDL now"],
  ["/SYMBOL PRICE", "Check a price you see, e.g. ABDL 812"],
  ["/holdings", "Open and planned trades"],
  ["/average", "Positions below entry and the averaging verdict"],
  ["/upcoming", "Stocks close to a 52-week-high breakout"],
  ["/regime", "Market health"],
  ["/strategy", "Backtest results and the active strategy"],
  ["/watch SYMBOL", "Add a stock to the watchlist"],
  ["/unwatch SYMBOL", "Remove a stock from the watchlist"],
  ["/analyse SYMBOL", "Rule check for any stock"],
  ["/pdf SYMBOL|today", "PDF for a stock or today's pick"],
  ["/bought N at PRICE", "Log a buy on trade #N"],
  ["/sold N at PRICE", "Log a sell on trade #N"],
  ["/averaged N at PRICE", "Log an add on trade #N"],
  ["/help", "All commands"],
];
let cmdActive = -1;
function closeCmdMenu() {
  const menu = $("#cmdmenu"), inp = $("#chatin");
  if (!menu || !inp) return;
  menu.classList.add("hidden");
  menu.innerHTML = "";
  inp.setAttribute("aria-expanded", "false");
  inp.removeAttribute("aria-activedescendant");
  cmdActive = -1;
}
function setCmdActive() {
  const menu = $("#cmdmenu"), inp = $("#chatin");
  $$('[role="option"]', menu).forEach((el, i) => {
    const on = i === cmdActive;
    el.classList.toggle("active", on);
    el.setAttribute("aria-selected", on ? "true" : "false");
  });
  if (cmdActive >= 0) inp.setAttribute("aria-activedescendant", "cmdopt-" + cmdActive);
  else inp.removeAttribute("aria-activedescendant");
}
function fillSlashCommand(cmd) {
  const inp = $("#chatin");
  inp.value = cmd + " ";
  inp.focus();
  cmdActive = 0;
  renderCmdMenu();
}
function renderCmdMenu() {
  const inp = $("#chatin"), menu = $("#cmdmenu");
  if (!inp || !menu) return;
  const v = inp.value;
  if (!v.startsWith("/")) return closeCmdMenu();
  const matches = SLASH_COMMANDS.filter((c) => c[0].toLowerCase().startsWith(v.toLowerCase()));
  if (!matches.length) return closeCmdMenu();
  cmdActive = cmdActive < 0 ? 0 : Math.min(cmdActive, matches.length - 1);
  menu.innerHTML = matches.map(([cmd, help], i) => `<div id="cmdopt-${i}" role="option" aria-selected="${i === cmdActive}"
    class="${i === cmdActive ? "active" : ""}" data-cmd="${esc(cmd)}"><span class="cmd">${esc(cmd)}</span><span class="help">${esc(help)}</span></div>`).join("");
  menu.classList.remove("hidden");
  inp.setAttribute("aria-expanded", "true");
  setCmdActive();
  $$("[data-cmd]", menu).forEach((el) => el.addEventListener("mousedown", (e) => { e.preventDefault(); fillSlashCommand(el.dataset.cmd); }));
}
$("#chatin").addEventListener("input", renderCmdMenu);
$("#chatin").addEventListener("keydown", (e) => {
  const menu = $("#cmdmenu");
  if (!menu || menu.classList.contains("hidden")) return;
  const opts = $$('[role="option"]', menu);
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    if (opts.length) cmdActive = (cmdActive + (e.key === "ArrowDown" ? 1 : -1) + opts.length) % opts.length;
    setCmdActive();
  } else if (e.key === "Enter") {
    e.preventDefault();
    if (opts[cmdActive]) fillSlashCommand(opts[cmdActive].dataset.cmd);
  } else if (e.key === "Escape") {
    e.preventDefault();
    closeCmdMenu();
  }
});
document.addEventListener("click", (e) => { if (!e.target.closest(".chatinwrap")) closeCmdMenu(); });
$("#chatform").onsubmit = async (e) => {
  e.preventDefault();
  const v = $("#chatin").value.trim();
  if (!v) return;
  closeCmdMenu();
  $("#chatin").value = "";
  addMsg("user", v);
  const wait = document.createElement("div"); wait.className = "msg assistant muted"; wait.textContent = "Working…"; $("#chatlog").appendChild(wait);
  try { const r = obj(await post("/api/chat", { message: v })); addMsg("assistant", r.text || "(no reply)", r.pdf, wait); }
  catch (er) { addMsg("assistant", "Error: " + er.message, null, wait); }
};

// ------------------------------------------------------------------ DATA & SOURCES
function savingCard(sv) {
  const body = sv.enabled
    ? `<p style="margin:0"><span class="dot ${sv.error ? "bad" : "good"}"></span> ${sv.error ? `There is a problem: ${esc(sv.error)}. The app keeps trying.`
        : `Saved in your own database, so a restart does not erase them.${sv.saved_at ? ` Last saved ${esc(fmtTime(sv.saved_at))}.` : ""}`}</p>
      ${sv.pending ? `<p class="small muted" style="margin:6px 0 0">${esc(sv.pending)} change${sv.pending === 1 ? "" : "s"} waiting to be sent.</p>` : ""}`
    : sv.wiped_on_restart
      ? `<p style="margin:0"><span class="dot warn"></span> <b>Not backed up.</b> This free server erases its disk whenever it restarts, and your entries go with it.
          To keep them, create a free Neon database and add its link in Render as <code>TT_DATABASE_URL</code>. The README has the steps.</p>`
      : `<p style="margin:0"><span class="dot good"></span> Saved on this computer.</p>`;
  return `<div class="card"><h2>Your trades, skips and settings</h2>${body}</div>`;
}
const BACKUP_KINDS = { weekly: "Friday night", update: "Before an app update", restore: "Before a restore" };
function backupsCard(b) {
  const items = arr(b.items);
  const what = (x) => `${esc(x.trades)} trade${x.trades === 1 ? "" : "s"}, ${esc(x.skips)} skipped, ${esc(x.watchlist)} on watchlist`;
  return `<div class="card" id="backups"><h2>Backups</h2>
    ${b.enabled ? `<p class="small muted" style="margin:0 0 10px">Made by itself every Friday night, and each time an app update is pushed. The newest ${esc(b.keep)} of each kind are kept; the oldest goes only after a new one is stored and checked.</p>`
      : `<p class="small muted" style="margin:0 0 10px">Automatic backups start when the free database is connected. Until then you can download a copy.</p>`}
    ${b.error ? `<p class="small neg">The last backup failed: ${esc(b.error)}. The app tries again within an hour; older backups are untouched.</p>` : ""}
    ${items.length ? `<ul class="backup-list">${items.map((x) => `<li><div><b>${esc(fmtTime(x.made_at))}</b> · ${esc(BACKUP_KINDS[x.kind] || x.kind)}<div class="small muted">${what(x)}</div></div>
      <div class="row"><a class="btn btn-sm" href="/api/backups/${esc(x.id)}" download>Download</a><button type="button" class="btn btn-sm" data-restore="${esc(x.id)}">Restore</button></div></li>`).join("")}</ul>`
      : b.enabled ? `<p class="muted">No backup yet. The first is made once there is something to save.</p>` : ""}
    <div class="actions"><a class="btn btn-sm" href="/api/backups/current" download>Download a copy now</a>
      <button type="button" class="btn btn-sm" id="bkFileBtn">Restore from a file</button><input type="file" id="bkFile" accept=".json,application/json" hidden aria-label="Backup file"></div>
    <div id="bkMsg" class="small" role="status"></div></div>`;
}
function bindBackups() {
  const done = (r) => { toast(r.status === "waiting" ? "The app is busy updating. Your backup goes back at the next safe point." : `Restored ${r.trades} trade${r.trades === 1 ? "" : "s"}`); runLoader("data"); loadStatus(); };
  const ask = (html, go) => {
    showModal(`<h2 style="margin:0 0 6px">Restore this backup?</h2><p style="margin:0 0 12px">${html}</p>
      <p class="muted small" style="margin:0 0 12px">It replaces your current trades, skips, watchlist, chat and capital. Anything newer than the backup is removed.
        ${obj(lastStatus.saving).enabled ? "A backup of what you have now is made first, so you can undo this." : "A copy of what you have now is kept in the app's data/backups folder first."}</p>
      <div class="actions"><button type="button" class="btn btn-danger" id="rsGo">Restore it</button><button type="button" class="btn" id="rsNo">Cancel</button></div><div id="rsMsg" class="small neg" role="alert"></div>`);
    $("#rsNo").onclick = closeModal;
    $("#rsGo").onclick = async () => {
      $("#rsGo").disabled = true;
      try { const r = obj(await go()); closeModal(); done(r); } catch (e) { $("#rsMsg").textContent = e.message; $("#rsGo").disabled = false; }
    };
  };
  $$("[data-restore]").forEach((x) => (x.onclick = () => ask(esc(x.closest("li").querySelector("div").innerText), () => post(`/api/backups/${x.dataset.restore}/restore`))));
  $("#bkFileBtn").onclick = () => $("#bkFile").click();
  $("#bkFile").onchange = async () => {
    const f = $("#bkFile").files[0]; if (!f) return;
    let doc; try { doc = JSON.parse(await f.text()); } catch (e) { doc = null; }
    $("#bkFile").value = "";
    const calls = doc && doc.tables && doc.tables.calls;
    if (!Array.isArray(calls)) { $("#bkMsg").textContent = "This is not a Trade Tracker backup file."; $("#bkMsg").className = "small neg"; return; }
    ask(`<b>${esc(f.name)}</b>, made ${esc(fmtTime(doc.made_at))}, with ${calls.length} trade${calls.length === 1 ? "" : "s"}.`, () => post("/api/backups/restore", doc));
  };
}
loaders.data = async function () {
  const el = $("#tab-data");
  const [s0, bk] = await Promise.all([api("/api/sources"), api("/api/backups")]);
  const s = obj(s0);
  const summary = arr(s.summary), recent = arr(s.recent), rejected = arr(s.rejected), uni = obj(s.universe);
  const st = (x) => `<span class="badge ${x === "ok" ? "good" : x === "date_mismatch" ? "bad" : ""}">${esc(x === "ok" ? "verified" : x === "date_mismatch" ? "rejected" : x || "-")}</span>`;
  const noData = `<p class="muted">No NSE files yet. Press “Update now”.</p>`;
  el.innerHTML = `<h1 class="page-title">Data &amp; sources</h1>
    <p class="lead">Prices come only from official NSE files. A file is used only if the date in its name matches the date inside it.</p>
    ${savingCard(obj(lastStatus.saving))}
    ${backupsCard(obj(bk))}
    <div class="card"><h2>Data feeds</h2>
      ${summary.length ? `<div class="tablewrap"><table><thead><tr><th>Feed</th><th>Status</th><th class="n">Files</th><th>From</th><th>To</th></tr></thead><tbody>
      ${summary.map((r) => `<tr><td>${esc(r.kind)}</td><td>${st(r.status)}</td><td class="n">${esc(r.n ?? "-")}</td><td>${esc(r.first)}</td><td>${esc(r.last)}</td></tr>`).join("")}</tbody></table></div>` : noData}
      <p class="small muted">Stocks: ${uni.url ? `<a href="${esc(uni.url)}" target="_blank" rel="noopener">Nifty 500 list</a>` : "Nifty 500 list"} (${esc(uni.count || "-")} stocks) ·
        Holidays: ${s.holidays_url ? `<a href="${esc(s.holidays_url)}" target="_blank" rel="noopener">NSE holiday list</a>` : "-"}</p></div>
    <details class="card"><summary>Latest files (${recent.length})</summary>
      ${recent.length ? `<div class="tablewrap"><table><thead><tr><th>Feed</th><th>Day</th><th>Fetched</th><th>Status</th><th class="n">Rows</th><th>Link</th></tr></thead><tbody>
      ${recent.map((r) => `<tr><td>${esc(r.kind)}</td><td>${esc(r.date)}</td><td class="small">${esc(fmtTime(r.fetched_at))}</td><td>${st(r.status)}</td>
        <td class="n">${esc(r.rows ?? "-")}</td><td>${r.url ? `<a href="${esc(r.url)}" target="_blank" rel="noopener">file</a>` : "-"}</td></tr>`).join("")}</tbody></table></div>` : noData}</details>
    <details class="card"><summary>Rejected files (${rejected.length})</summary>
      ${rejected.length ? `<div class="tablewrap"><table><thead><tr><th>Feed</th><th>Day</th><th>Why</th></tr></thead><tbody>${rejected.map((r) => `<tr><td>${esc(r.kind)}</td><td>${esc(r.date)}</td><td class="small">${esc(r.detail)}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">None.</p>`}
      <p class="small muted">Usually exchange holidays, where NSE serves the previous day's file under the holiday's name.</p></details>
    <details class="card"><summary>How sources are trusted</summary><ul class="plain small">
      <li><b>Tier 1</b>: NSE/BSE files and filings, SEBI, RBI, AMFI, NSE Indices, rating agencies. Only Tier 1 sets prices and trade levels.</li>
      <li><b>Tier 2</b>: Reuters, Bloomberg, Business Standard, ET, Mint, BusinessLine, FE, Moneycontrol. Context only.</li>
      <li><b>Tier 3–4</b>: aggregators, blogs, social media, Telegram, YouTube: never used.</li>
      <li>Unconfirmed bad news can block a buy; unconfirmed good news never triggers one.</li></ul></details>`;
  bindBackups();
};

// ------------------------------------------------------------------ boot
(async function () {
  initStatusbar();
  await loadStatus();
  let t = "today";
  try { t = localStorage.getItem("tab") || "today"; } catch (e) {}
  showTab(TABS.includes(t) ? t : "today");
})();
