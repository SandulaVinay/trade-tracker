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
const TITLES = { today: "Today", trades: "My trades", stocks: "Stocks", results: "Results", chat: "Ask", data: "Data and backups" };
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
  $("#topTitle").textContent = TITLES[name];
  try { sessionStorage.setItem("tab", name); } catch (e) {}
  window.scrollTo(0, 0);
  runLoader(name);
}
$$("#tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
$("#footData").addEventListener("click", () => showTab("data"));
document.addEventListener("click", (e) => {
  const g = e.target.closest("[data-goto]"), j = e.target.closest("[data-jump]");
  if (g) showTab(g.dataset.goto);
  else if (j) { const t = document.getElementById(j.dataset.jump); if (t) t.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" }); }
});
function themeLabels() { const d = document.documentElement.dataset.theme === "dark"; $$("#btnTheme, [data-theme-btn]").forEach((b) => (b.textContent = d ? "Light mode" : "Dark mode")); }
function flipTheme() {
  const t = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("theme", t); } catch (e) {}
  themeLabels();
}
$$("#btnTheme, [data-theme-btn]").forEach((b) => (b.onclick = flipTheme));
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", (e) => { let own; try { own = localStorage.getItem("theme"); } catch (x) {} if (!own) { document.documentElement.dataset.theme = e.matches ? "dark" : "light"; themeLabels(); } });
themeLabels();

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
  Charts.hideTip();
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

/** Price history with its levels. points: [{x: date, y: price}] */
function priceChart(points, opts = {}) {
  const pts = arr(points).filter((p) => p && isNum(p.y));
  return chartSlot((el) => Charts.line(el, { dates: pts.map((p) => p.x), series: [{ name: "close", values: pts.map((p) => p.y), color: "var(--accent)", area: true }], refs: arr(opts.refs), marks: opts.marks,
    label: opts.label, height: opts.height || 250, fmt: (v) => rs(v), axis: (v) => Math.round(v).toLocaleString("en-IN"), empty: "No price history for this stock." }), opts.height || 250);
}
const levelRefs = (p) => [{ y: p.target2, label: `Target 2 ${rs(p.target2)}`, color: "var(--gain)" }, { y: p.target1, label: `Target 1 ${rs(p.target1)}`, color: "var(--gain)" }, { y: p.stop, label: `Sell ${rs(p.stop)}`, color: "var(--loss)" }].filter((x) => isNum(x.y));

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
      <li>At <b>${rs(plan.target1)}</b>, sell <b>${thirds(q)}</b> share${thirds(q) === 1 ? "" : "s"} and move your stop-loss up to your buy price.</li>
      <li>At <b>${rs(plan.target2)}</b>, sell another <b>${thirds(q)}</b>. The app gives you a new stop each evening for the rest.</li>
    </ol>
    <p class="small muted" style="margin:-4px 0 14px">Not at Target 1 by day ${esc(plan.time_exit_day || 45)}? Sell at the close. If the price gaps below the stop, the loss can be bigger than planned.</p>` : "";
  const chart = arr(plan.chart).map((p) => ({ x: p.date, y: p.close })).slice(-120);
  const ex = plan.explain ? obj(plan.explain) : null;
  return `<div class="card ticket ${isPick ? "" : "ref"}">
    <div class="ticket-top">
      <span class="vtag ${side[1]}">${side[0]}</span>
      <div><div class="sym">${esc(plan.symbol)}</div><div class="cname">${esc(plan.name || "")}${plan.industry ? " · " + esc(plan.industry) : ""}</div></div>
      <div class="when">${isPick ? `Buy on<b>${esc(fmtDate(ctx.nextSession))}</b>` : `Levels from<b>${esc(fmtDate(plan.data_date))}</b>`}<span>NSE close ${esc(fmtDate(plan.data_date, { day: "numeric", month: "short" }))}</span></div>
    </div>
    ${!isPick && ctx.note ? `<div class="banner ${ctx.noteKind || "warn"}" style="margin-bottom:14px"><div class="ico">${ctx.noteKind === "bad" ? "✕" : "!"}</div><div><b>${esc(ctx.note)}</b>${ctx.noteDetail ? `<p>${esc(ctx.noteDetail)}</p>` : ""}</div></div>` : ""}
    <div class="ticket-grid"><div>${priceChart(chart, { label: (plan.symbol || "") + " price with its levels", refs: levelRefs(plan).concat(isNum(bz[1]) ? [{ y: bz[1], label: `Buy ${rs(bz[1])}`, color: "var(--accent)" }] : []), height: 280 })}</div>
    <div><div class="levels">
      <div class="lv buy"><div class="l">Buy</div><div class="v">${rs(bz[1])}</div><div class="s">or lower, from ${rs(bz[0])}</div></div>
      <div class="lv stop"><div class="l">Stop-loss</div><div class="v">${rs(plan.stop)}</div><div class="s">${spct(from(plan.stop))}, sell all</div></div>
      <div class="lv tgt"><div class="l">Target 1</div><div class="v">${rs(plan.target1)}</div><div class="s">${spct(from(plan.target1))}${q ? `, sell ${thirds(q)}` : ""}</div></div>
      <div class="lv tgt"><div class="l">Target 2</div><div class="v">${rs(plan.target2)}</div><div class="s">${spct(from(plan.target2))}${q ? `, sell ${thirds(q)}` : ""}</div></div>
    </div>
    <div class="sizebar">
      ${q ? `<div><div class="l">Shares</div><div class="v">${q}</div></div>
      <div><div class="l">Cost</div><div class="v">≈ ${rs0(pos.value)} <span class="muted small">(${esc(pos.pct_capital ?? "-")}% of capital)</span></div></div>
      <div><div class="l">Most you can lose</div><div class="v neg">${rs0(pos.max_loss)} <span class="muted small">(${esc(pos.max_loss_pct ?? "-")}%)</span></div></div>`
      : `<div><div class="l">Shares</div><div class="v">None</div></div><div><div class="l">Why</div><div class="v small">No buy signal today, so no position size</div></div>`}
      ${isNum(plan.t1_hit_rate) ? `<div><div class="l">Past trades that hit Target 1</div><div class="v">${pct(plan.t1_hit_rate, 0)}${isNum(plan.t1_days_median) ? ` <span class="muted small">in ~${esc(plan.t1_days_median)} sessions</span>` : ""}</div></div>` : ""}
    </div></div></div>
    ${ctx.actions ? `<div class="actions" style="margin:0 0 16px">${ctx.actions}</div>` : ""}
    ${steps}
    ${ex ? whyBlock(ex, isPick) + strategyBlock(ex.strategy) + historyBlock(ex.history, plan.symbol) : ""}
    ${ex ? conditionsBlock(ex, plan) : `<h3>Checks</h3>${checksList(plan, ctx.blocked)}`}
    <details class="more"><summary>${ex ? "Exit rules" : "Why this stock, and the exit rules"}</summary>
      ${ex ? "" : `<ul class="plain small">${arr(plan.why).map((w) => `<li>${esc(rupee(w))}</li>`).join("")}</ul>`}
      <h3>If it goes up</h3><ul class="plain small">${arr(plan.if_up).map((w) => `<li>${esc(rupee(w))}</li>`).join("")}</ul>
      <h3>If it goes down</h3><ul class="plain small">${arr(plan.if_down).map((w) => `<li>${esc(rupee(w))}</li>`).join("")}</ul>
      <p class="small muted">${esc(rupee(plan.stop_reason || ""))}</p>
    </details>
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
/** One card per share you hold: when to sell, and when to average. */
function adviceSection(list) {
  const rows = arr(list).filter(isOpen).map((p) => ({ p, s: holdingState(p) })).sort((a, b) => a.s.rank - b.s.rank || (a.p.pnl || 0) - (b.p.pnl || 0));
  if (!rows.length) return "";
  return `<div class="section-title">When to sell, and when to average (${rows.length})</div>
    <div class="advice">${rows.map(({ p, s }) => `<div class="adv">
      <div class="hold-top"><button type="button" class="hold-sym" data-do="details" data-id="${esc(p.id)}">${esc(p.symbol)}</button><span class="badge ${s.badge[0]}">${esc(s.badge[1])}</span>
        <span class="hold-pnl ${cls(p.pnl)}">${isNum(p.ret) ? spct(p.ret) : "-"}</span></div>
      <div class="small muted">${esc(p.qty_open)} shares at ${rs(p.entry_price)}, now ${rs(p.last_price)}</div>
      <p class="hold-say">${s.title && s.badge[1] !== s.title ? `<b>${esc(s.title)}.</b> ` : ""}${esc(rupee(s.detail))}</p>
      ${holdingLevels(p)}</div>`).join("")}</div>
    <p class="small muted" style="margin:12px 0 0">Rule checks on NSE prices, not personal advice. Levels are measured from the price on the day you added each stock. They aren't backtested for stocks bought without the app's signal.</p>`;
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
    sold: { title: `I sold ${p.symbol}`, price: priceOf(p), qty: p.qty_open, btn: "Save sale", note: "Leave shares at the full amount to close the trade, or enter fewer for a partial sale." },
    average: { title: `I added to ${p.symbol}`, price: priceOf(p), qty: p.qty, btn: "Save", note: "Allowed once, only when the app says averaging conditions are met." },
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

// ------------------------------------------------------------------ live check (market hours): only shares you hold
const live = { items: {}, market: "", at: "", refresh: 30 };
const LIVE_STYLE = { BUY: "good", BOOK: "good", SELL: "bad", SKIP: "bad", WAIT: "warn", PLAN: "acc", HOLD: "", NOPRICE: "", NONE: "" };
const LIVE_WORD = { BUY: "Buy now", BOOK: "Book profit", SELL: "Sell", SKIP: "Skip", WAIT: "Wait", PLAN: "At the open", HOLD: "Hold", NOPRICE: "No price", NONE: "-" };
const LIVE_ALERT = ["BUY", "BOOK", "SELL", "SKIP"];
let liveTimer = null;
const liveLast = {};   // symbol -> last action, to alert only on a change

function liveItem(d) {
  const src = d.price_source === "typed" ? "price you typed" : d.price_source === "close" ? "last NSE close" : d.as_of ? `NSE ${String(d.as_of).slice(11, 16)}` : "";
  return `<li class="live-item"><span class="live-act ${LIVE_STYLE[d.action] ?? ""}">${esc(LIVE_WORD[d.action] || d.action)}</span>
    <div class="live-body"><div class="t"><span class="who">${esc(d.symbol)}</span>${isNum(d.price) ? ` · ${rs(d.price)} <span class="muted small">${esc(src)}</span>` : ""}</div>
      <div class="live-title">${esc(rupee(d.title))}</div><div class="d">${esc(rupee(d.detail))}</div>
      ${d.warning ? `<div class="d warn-ink">${esc(d.warning)}</div>` : ""}</div></li>`;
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
/** Type the price you see at your broker: the rule's answer for that price, straight away. */
function liveFormHtml(items) {
  const open = live.market === "open", pre = live.market === "pre-open";
  const none = items.filter((d) => d.action === "NOPRICE").length, got = items.length - none;
  const say = open ? (none === items.length ? "The market is open, but NSE isn't giving live prices right now. The prices above are the last close."
      : `Live check: ${got} of ${items.length} stocks have a live price, ${esc(fmtTime(live.at))}.${none ? " The rest show the last close." : ""}`)
    : pre ? "The market opens at 9:15. Prices above are the last close." : "The market is closed. Prices above are the last close.";
  const canAsk = "Notification" in window && Notification.permission === "default";
  return `<ul class="live-list" id="liveTyped"></ul><div class="live-note">${say}</div>
    <form class="live-price" id="liveOne"><label class="small" for="loSym"><b>Check a price yourself</b></label>
      <select id="loSym" class="sel" aria-label="Stock">${items.map((d) => `<option>${esc(d.symbol)}</option>`).join("")}</select>
      <input id="loPx" inputmode="decimal" autocomplete="off" placeholder="Price now" aria-label="Price in your broker app"><button type="submit" class="btn btn-sm">Check</button>
      ${canAsk ? `<button type="button" class="btn btn-sm btn-quiet" id="liveAlerts">Turn on alerts</button>` : ""}</form>`;
}
async function liveRefresh() {
  clearTimeout(liveTimer);
  const box = $("#liveForm");
  if (!box || currentTab() !== "today") return;
  let res;
  try { res = obj(await api("/api/live")); } catch (e) { return; }
  const items = arr(res.items);
  const before = JSON.stringify(live.items);
  Object.assign(live, { items: Object.fromEntries(items.map((d) => [d.symbol, d])), market: res.market, at: res.at, refresh: res.refresh_s || 30 });
  if (!items.length || !box.isConnected) { box.innerHTML = ""; return; }
  items.forEach(liveNotify);
  if (before !== JSON.stringify(live.items) && homeNow && items.some((d) => isNum(d.price) && d.price_source !== "close")) {
    drawHero(homeNow); redrawStand();
    const ts = $("#tiles"); if (ts) { ts.innerHTML = tilesRow(homeNow); $$("[data-open]", ts).forEach((b) => (b.onclick = () => openCall(b.dataset.open))); fillTiles(); }
    const a = $("#actCard"); if (a) { a.innerHTML = actCard(homeNow); bindPositionActions(a, arr(homeNow.positions).concat(arr(homeNow.holdings))); }
  }
  // don't wipe a price the user is typing or an answer they are reading
  if (!box.contains(document.activeElement) && !$("#liveTyped li")) {
    box.innerHTML = liveFormHtml(items);
    $("#liveOne").onsubmit = async (e) => {
      e.preventDefault();
      const v = parseFloat($("#loPx").value.replace(/[₹,\s]/g, "")), sym = $("#loSym").value;
      if (!(v > 0)) { toast("Type the price you see, for example 812"); return; }
      try { $("#liveTyped").innerHTML = liveItem(obj(await api(`/api/live/${encodeURIComponent(sym)}?price=${v}`))); $("#loPx").value = ""; } catch (err) { toast(err.message); }
    };
    const al = $("#liveAlerts");
    if (al) al.onclick = async () => { try { await Notification.requestPermission(); } catch (e) {} al.remove(); };
  }
  if (["open", "pre-open"].includes(res.market) && document.visibilityState === "visible") liveTimer = setTimeout(liveRefresh, 30000);
}
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") liveRefresh(); });

// ------------------------------------------------------------------ chart data, shared by Today and My trades
let visNow = null;                      // the last answer, so a refresh never blanks the charts
let visWait = null;
function loadVisuals() {
  visWait = api("/api/visuals").then((v) => (visNow = obj(v)));
  visWait.catch(() => {});
  return visWait;
}
/** A chart that needs /api/visuals: drawn once it has arrived. */
const visSlot = (draw, height, cls) => chartSlot(async (el) => {
  let v = visNow;
  try { v = await (visWait || loadVisuals()); } catch (e) { if (!v) { el.innerHTML = `<p class="small muted chart-none">The chart could not be loaded. Reload the page to try again.</p>`; return; } }
  if (el.isConnected) draw(el, v);
}, height, cls);

// ------------------------------------------------------------------ TODAY
const REGIME_WORDS = {
  ON: ["good", "✓", "Healthy", "New trades use full size."],
  PARTIAL: ["warn", "½", "Mixed", "New trades use half size."],
  OFF: ["bad", "✕", "Weak", "No new buys until it recovers."],
};
const isOpen = (p) => p.status === "open";
const isMine = (p) => isOpen(p) && (p.origin === "holding" || p.mode === "live");
const livePrice = (p) => { const d = live.items[p.symbol]; return d && isNum(d.price) && d.price_source !== "close" && p.mode === "live" ? Number(d.price) : null; };
const priceOf = (p) => livePrice(p) ?? p.last_price;
/** Gain now, using the live price when there is one. */
function gainOf(p) {
  const lp = livePrice(p);
  const pnl = lp == null || !isNum(p.pnl) ? p.pnl : p.pnl + (lp - p.last_price) * (p.qty_open || 0);
  return { pnl, ret: isNum(pnl) && p.entry_price && p.qty ? pnl / (p.entry_price * p.qty) : p.ret };
}
function stateOf(p) {
  const d = live.items[p.symbol];
  if (p.mode === "live" && d && d.action === "SELL") return { rank: 0, badge: ["bad", "Sell"], title: d.title, detail: d.detail };
  if (p.mode === "live" && d && d.action === "BOOK") return { rank: 0, badge: ["good", "Book profit"], title: d.title, detail: d.detail };
  if (p.origin === "holding") return holdingState(p);
  const act = arr(p.steps).find((s) => s.level === "act");
  if (act) return { rank: 0, badge: ["bad", "To do"], title: act.title, detail: act.detail };
  const s = obj(arr(p.steps)[0]);
  return { rank: 4, badge: ["good", p.t2_done ? "Target 2 done" : p.t1_done ? "Target 1 done" : "Hold"], title: s.title || "Hold", detail: s.detail || "" };
}
const nextTarget = (p) => (p.t2_done ? null : p.t1_done ? p.target2 : p.target1);

// ---- where every stock stands: one shared scale, the price now in the middle
let standView = { who: "mine", sort: "stop" };
const SORTS = { stop: "Closest to its sell price", target: "Closest to its target", loss: "Biggest loss", gain: "Biggest gain", size: "Most money in it" };
function standRows(h) {
  const open = arr(h.positions).concat(arr(h.holdings)).filter(isOpen);
  const rows = open.filter((p) => (standView.who === "mine" ? isMine(p) : !isMine(p))).map((p) => {
    const now = priceOf(p), t = nextTarget(p), g = gainOf(p), rel = (v) => (isNum(v) && now ? v / now - 1 : null);
    return { p, now, g, s: stateOf(p), stop: p.no_data ? null : rel(p.stop), t1: p.no_data ? null : rel(t), t2: p.no_data || p.t2_done ? null : rel(p.target2) };
  });
  const far = 1e9, key = { stop: (r) => (r.s.rank === 0 ? -1e6 : 0) - (r.stop ?? -far), target: (r) => r.t1 ?? far, loss: (r) => r.g.pnl ?? far, gain: (r) => -(r.g.pnl ?? -far), size: (r) => -(r.now || 0) * (r.p.qty_open || 0) }[standView.sort];
  return rows.sort((a, b) => key(a) - key(b));
}
function standCard(h) {
  const open = arr(h.positions).concat(arr(h.holdings)).filter(isOpen), nMine = open.filter(isMine).length;
  if (!open.length) return `<div class="card empty"><b>No open trades yet</b>When the scan finds a pick it appears here. You can also add shares you already own.
    <div style="margin-top:12px"><button type="button" class="btn btn-primary" id="addManyT">Add my shares</button></div></div>`;
  if (!nMine) standView.who = "paper"; else if (nMine === open.length) standView.who = "mine";
  return `<div class="card" id="stand"><div class="card-head"><div><h2>Where each stock stands</h2>
      <p class="small muted">The dark line is the price now. Red: how far it can fall before the rule says sell. Green: how far to the next target.</p></div>
      <div class="row">${nMine && nMine < open.length ? `<div class="seg" role="group" aria-label="Which stocks">${[["mine", `My shares (${nMine})`], ["paper", `App's paper trades (${open.length - nMine})`]].map(([k, l]) => `<button type="button" data-who="${k}" class="${standView.who === k ? "on" : ""}" aria-pressed="${standView.who === k}">${l}</button>`).join("")}</div>` : ""}
      <select class="sel" id="standSort" aria-label="Sort by">${Object.entries(SORTS).map(([k, l]) => `<option value="${k}" ${standView.sort === k ? "selected" : ""}>${l}</option>`).join("")}</select></div></div>
    <div id="standBody">${standBody(h)}</div><div id="liveForm"></div></div>`;
}
function standBody(h) {
  const rows = standRows(h), sp = obj(obj(visNow && visNow.spark).close);
  const lows = rows.map((r) => r.stop).filter(isNum), highs = rows.map((r) => r.t2 ?? r.t1).filter(isNum);
  const lo = Math.max(-0.3, Math.min(-0.05, ...lows) - 0.01), hi = Math.min(0.6, Math.max(0.1, ...highs) + 0.01);
  const X = (v) => ((Math.max(lo, Math.min(hi, v)) - lo) / (hi - lo)) * 100;
  const tk = Charts.ticks(lo, hi, 6);
  const bar = (r) => {
    if (r.p.no_data) return `<span class="small muted">No NSE prices for this one. Follow it in your broker app.</span>`;
    if (!isNum(r.stop)) return `<span class="small muted">Levels come with the next update.</span>`;
    const z = X(0);
    return `<span class="rp" data-tip="${esc(r.p.symbol)}">${tk.map((v) => `<i class="g" style="left:${X(v)}%"></i>`).join("")}
      ${r.stop < 0 ? `<i class="lo" style="left:${X(r.stop)}%;width:${z - X(r.stop)}%"></i>` : ""}
      ${isNum(r.t1) && r.t1 > 0 ? `<i class="hi" style="left:${z}%;width:${X(r.t1) - z}%"></i>${isNum(r.t2) && r.t2 > r.t1 ? `<i class="h2" style="left:calc(${X(r.t1)}% + 2px);width:calc(${X(r.t2) - X(r.t1)}% - 2px)"></i>` : ""}` : ""}
      <i class="z" style="left:${z}%"></i></span>`;
  };
  return `<div class="srow head" aria-hidden="true"><span>Stock</span><span>60 days</span><span class="r">Price</span>
      <span class="rp-ax">${tk.map((v) => `<span style="left:${X(v)}%">${v === 0 ? "now" : Charts.pc(v)}</span>`).join("")}</span><span class="r">Sell at</span><span class="r">Target</span><span class="r">Gain / loss</span><span class="bd">Rule says</span></div>
    <ul class="stand">${rows.map((r) => { const { p } = r, lp = livePrice(p);
      return `<li><button type="button" class="srow" data-open="${esc(p.id)}" aria-label="${esc(p.symbol)}, ${esc(r.s.badge[1])}. Price ${rs(r.now)}${isNum(r.stop) ? `, sell at ${rs(p.stop)}, ${pct(Math.abs(r.stop))} ${r.stop < 0 ? "below" : "above"} the price` : ""}. Gain or loss ${srs(r.g.pnl)}. Open details">
      <span class="sy">${esc(p.symbol)}<small>${esc(p.qty_open)} at ${rs(p.entry_price)}</small></span>
      <span class="c-sp">${visNow ? Charts.spark(sp[p.symbol]) : ""}</span>
      <span class="r c-now"><b>${rs(r.now)}</b><small>${lp != null ? "live" : esc(fmtDate(p.last_date, { day: "numeric", month: "short" }))}</small></span>
      <span class="c-rp">${bar(r)}</span>
      <span class="r c-stop"><b>${p.no_data ? "-" : rs(p.stop)}</b>${isNum(r.stop) ? `<small class="${r.stop >= 0 ? "neg" : ""}">${r.stop >= 0 ? "reached" : Charts.pc(r.stop, 1)}</small>` : ""}</span>
      <span class="r c-tgt"><b>${p.no_data ? "-" : p.t2_done ? "both done" : rs(nextTarget(p))}</b>${isNum(r.t1) ? `<small>${r.t1 <= 0 ? "reached" : Charts.pc(r.t1, 1)}</small>` : ""}</span>
      <span class="r c-pl"><b class="${cls(r.g.pnl)}">${srs(r.g.pnl)}</b><small class="${cls(r.g.ret)}">${spct(r.g.ret)}</small></span>
      <span class="bd badge ${r.s.badge[0]}">${esc(r.s.badge[1])}</span></button></li>`; }).join("")}</ul>
    <div class="keys" style="margin-top:12px"><span><i style="--kc:var(--loss)"></i>Room before the sell price</span><span><i style="--kc:var(--gain)"></i>To the next target</span><span><i style="--kc:color-mix(in srgb, var(--gain) 32%, var(--surface))"></i>On to target 2</span><span><i class="up" style="--kc:var(--ink)"></i>Price now</span></div>`;
}
function bindStand(h) {
  const card = $("#stand");
  const am = $("#addManyT"); if (am) am.onclick = holdingsForm;
  if (!card) return;
  const rows = () => {
    $$("[data-open]", card).forEach((b) => (b.onclick = () => openCall(b.dataset.open)));
    const all = standRows(h);
    Charts.marks(card, ".rp", (m) => { const r = all.find((x) => x.p.symbol === m.dataset.tip);
      return [`${r.p.symbol} at ${rs(r.now)}`, [[r.stop >= 0 ? "the sell price is reached" : "before the sell price", r.stop >= 0 ? rs(r.p.stop) : pct(-r.stop), "var(--loss)"],
        isNum(r.t1) ? [`to ${r.p.t1_done ? "target 2" : "target 1"} (${rs(nextTarget(r.p))})`, Charts.pc(r.t1, 1), "var(--gain)"] : null,
        isNum(r.t2) && !r.p.t1_done ? [`to target 2 (${rs(r.p.target2)})`, Charts.pc(r.t2, 1), ""] : null]]; });
  };
  redrawStand = () => { const b = $("#standBody"); if (b) { b.innerHTML = standBody(h); rows(); } };
  $$("[data-who]", card).forEach((b) => (b.onclick = () => { standView.who = b.dataset.who; $$("[data-who]", card).forEach((x) => { x.classList.toggle("on", x === b); x.setAttribute("aria-pressed", x === b); }); redrawStand(); }));
  $("#standSort").onchange = (e) => { standView.sort = e.target.value; redrawStand(); };
  rows();
}
let redrawStand = () => {};

// ---- what to do today
const CALM = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M8 12.5l2.8 2.8L16.5 9.5"/></svg>`;
/** "Sell ABC: the stop..." -> "Sell. The stop...": the card already starts with the stock's name. */
const bareTitle = (t, sym) => { const s = String(t || "").replace(` ${sym}:`, ":").replace(` ${sym}`, "").replace(/^([^:]+): (.)/, (m, a, b) => `${a}. ${b.toUpperCase()}`); return s; };
function actItems(h) {
  const out = [], pick = h.pick ? obj(h.pick) : null, open = arr(h.positions).concat(arr(h.holdings));
  const btn = (p, k, l, c = "") => `<button type="button" class="btn btn-sm ${c}" data-do="${k}" data-id="${esc(p.id)}">${l}</button>`;
  open.filter(isOpen).map((p) => ({ p, s: stateOf(p) })).filter(({ s }) => s.rank === 0).forEach(({ p, s }) => {
    out.push({ k: /sell|exit|stop/i.test(s.title) && s.badge[0] !== "good" ? "bad" : "good", who: p.symbol, t: bareTitle(s.title, p.symbol), d: s.detail, b: btn(p, "sold", "I sold") + btn(p, "details", "Details", "btn-quiet"), o: 0 }); });
  if (pick) out.push({ k: "acc", who: pick.symbol, t: `New trade: buy on ${fmtDate(h.next_session)}`, d: `Limit buy at ${rs(arr(pick.buy_zone)[1])} or lower. The full order is below.`, b: `<button type="button" class="btn btn-sm btn-primary" data-jump="newTrade">See the order</button>`, o: 1 });
  open.filter((p) => p.status === "planned" && !(pick && p.symbol === pick.symbol)).forEach((p) => { const s = obj(arr(p.steps)[0]);
    out.push({ k: "acc", who: p.symbol, t: s.title || "Waiting to buy", d: s.detail || "", b: btn(p, "bought", "I bought it", "btn-good") + btn(p, "skip", "Skip", "btn-danger"), o: 2 }); });
  open.filter((p) => isOpen(p) && p.origin !== "holding").forEach((p) => arr(p.steps).filter((s) => s.level === "info").forEach((s) => out.push({ k: "", who: p.symbol, t: s.title, d: s.detail, b: "", o: 3 })));
  arr(h.holdings).filter((p) => isOpen(p) && obj(p.check).verdict === "ADD").forEach((p) => out.push({ k: "acc", who: p.symbol, t: obj(p.check).title, d: obj(p.check).detail, b: btn(p, "details", "Details"), o: 2 }));
  return out.sort((a, b) => a.o - b.o);
}
function actCard(h) {
  const items = actItems(h), open = arr(h.positions).concat(arr(h.holdings)).filter(isOpen);
  const weak = arr(h.holdings).filter((p) => isOpen(p) && obj(p.check).verdict === "WEAK").map((p) => p.symbol);
  const near = open.filter((p) => isMine(p) && !p.no_data && isNum(p.stop) && priceOf(p)).map((p) => ({ p, d: 1 - p.stop / priceOf(p) })).filter((x) => x.d > 0 && x.d <= 0.05).sort((a, b) => a.d - b.d);
  return `<div class="card-head"><h2>Do today</h2>${items.length ? `<span class="badge accent">${items.length}</span>` : ""}</div>
    ${items.length ? `<ul class="acts">${items.slice(0, 6).map((a) => `<li class="act ${a.k}"><div class="t">${esc(a.who)}: ${esc(a.t)}</div><div class="d">${esc(rupee(a.d))}</div>${a.b ? `<div class="row">${a.b}</div>` : ""}</li>`).join("")}</ul>${items.length > 6 ? `<p class="small muted">And ${items.length - 6} more in the list below.</p>` : ""}`
      : `<div class="calm">${CALM}<b>Nothing to sell or buy</b><span class="small">${open.length ? `Keep the stop-losses where they are for all ${open.length} open trades.` : "No open trades and no new pick."}</span></div>`}
    ${near.length || weak.length ? `<ul class="acts" style="margin-top:10px">
      ${near.length ? `<li class="act warn"><div class="t">Watch: close to the sell price</div><div class="d">${near.map((x) => `${esc(x.p.symbol)} is ${pct(x.d)} above ${rs(x.p.stop)}`).join("; ")}.</div></li>` : ""}
      ${weak.length ? `<li class="act"><div class="t">Don't average ${weak.length} weak stock${weak.length > 1 ? "s" : ""}</div><div class="d">${esc(weak.join(", "))}. ${weak.length > 1 ? "They are" : "It is"} in a downtrend.</div></li>` : ""}</ul>` : ""}`;
}

// ---- what the money is worth
let heroDays = 250;
function heroCard(h) {
  const mine = arr(h.positions).concat(arr(h.holdings)).filter(isMine), paper = arr(h.positions).filter((p) => isOpen(p) && !isMine(p));
  const list = mine.length ? mine : paper;
  const cost = list.reduce((t, p) => t + (p.entry_price || 0) * (p.qty_open || 0), 0), now = list.reduce((t, p) => t + (priceOf(p) || 0) * (p.qty_open || 0), 0), gain = now - cost;
  const up = list.filter((p) => (gainOf(p).pnl || 0) > 0).length, liveN = list.filter((p) => livePrice(p) != null).length;
  return `<div class="card-head" style="margin:0"><div><div class="lab">${mine.length ? "My shares are worth" : "The app's paper trades are worth"}</div>
      <div class="big" id="heroBig">${rs0(now)}</div></div>
      <div class="seg" role="group" aria-label="Chart range">${[[62, "3M"], [124, "6M"], [250, "1Y"]].map(([d, l]) => `<button type="button" data-days="${d}" class="${heroDays === d ? "on" : ""}" aria-pressed="${heroDays === d}">${l}</button>`).join("")}</div></div>
    <div class="moves"><span><span class="pill ${cls(gain)}">${gain < 0 ? "▼" : "▲"} ${rs0(Math.abs(gain))} (${spct(cost ? gain / cost : null)})</span> since you bought</span>
      <span>You paid <b>${rs0(cost)}</b></span><span><b>${up}</b> of ${list.length} in profit</span><span id="heroDay"></span>${liveN ? `<span>${liveN} live price${liveN > 1 ? "s" : ""} used</span>` : ""}</div>
    ${mine.length ? visSlot((el, v) => {
      const w = obj(v.worth), k = Math.max(0, arr(w.dates).length - heroDays), vals = arr(w.value);
      if (vals.length > 1) { const d = vals[vals.length - 1] - vals[vals.length - 2], x = $("#heroDay"); if (x) x.innerHTML = `<b class="${cls(d)}">${srs(d)}</b> on ${esc(fmtDate(w.dates[w.dates.length - 1], { day: "numeric", month: "short" }))}`; }
      Charts.line(el, { dates: arr(w.dates).slice(k), height: 250, label: "Worth of the shares I own now, by day", empty: "The chart appears after the next update.",
        series: [{ name: "worth", values: vals.slice(k), color: "var(--accent)", area: true }], refs: [{ y: w.cost, label: `You paid ${Charts.inr(w.cost)}${arr(w.left_out).length ? ` (without ${w.left_out.join(", ")})` : ""}` }], tip: rs0 });
      const late = Object.entries(obj(w.newly_listed)), note = $("#heroNote");
      if (note) note.textContent = ["The shares you own now, at each day's closing price.", arr(w.left_out).length ? `${w.left_out.join(", ")} ${w.left_out.length > 1 ? "have" : "has"} no NSE prices, so the chart leaves ${w.left_out.length > 1 ? "them" : "it"} out.` : "",
        late.length ? late.map(([s, d]) => `${s} started trading on ${fmtDate(d, { day: "numeric", month: "short" })}; before that it counts at its first price.`).join(" ") : ""].filter(Boolean).join(" ");
    }, 250) + `<p class="note" id="heroNote"></p>` : ""}`;
}

/** Small headline tiles under the hero. */
function tilesRow(h) {
  const reg = obj(h.regime), rw = REGIME_WORDS[reg.state], pick = h.pick ? obj(h.pick) : null;
  const near = arr(h.positions).concat(arr(h.holdings)).filter((p) => isMine(p) && !p.no_data && isNum(p.stop) && priceOf(p)).map((p) => ({ p, d: 1 - p.stop / priceOf(p) })).sort((a, b) => a.d - b.d)[0];
  const first = arr(h.setups)[0];
  return `<button type="button" class="card tile-k w3" data-jump="marketCard"><span class="l">Market</span><span class="v">${rw ? rw[2] : "-"}</span>
      <span class="s">${isNum(reg.breadth) ? `${pct(reg.breadth, 0)} of Nifty 500 stocks rising` : "after the next scan"}</span>
      <span class="foot-v"><span class="meter" style="display:block;--mc:var(--${rw ? rw[0] : "accent"})"><i style="width:${Math.round((reg.breadth || 0) * 100)}%"></i></span></span></button>
    <button type="button" class="card tile-k w3" data-jump="newTrade"><span class="l">New pick</span><span class="v">${pick ? esc(pick.symbol) : "None today"}</span>
      <span class="s">${pick ? `buy at ${rs(arr(pick.buy_zone)[1])} or lower` : first ? `closest to a signal: ${esc(first.symbol)}` : "the rules wait for a good setup"}</span></button>
    <button type="button" class="card tile-k w3" ${near ? `data-open="${esc(near.p.id)}"` : `data-jump="stand"`}><span class="l">Closest to its sell price</span><span class="v">${near ? esc(near.p.symbol) : "-"}</span>
      <span class="s">${near ? (near.d <= 0 ? `<b class="neg">at or below ${rs(near.p.stop)}</b>` : `${pct(near.d)} above ${rs(near.p.stop)}`) : "no shares of yours to follow"}</span></button>
    <button type="button" class="card tile-k w3" data-goto="results"><span class="l">App's picks so far</span><span class="v" id="paperNow">…</span>
      <span class="s" id="paperSub">paper money, after charges</span><span class="foot-v" id="paperSpark"></span></button>`;
}
function fillTiles() {
  loadedVis((v) => { const p = obj(v.paper), a = arr(p.value), x = $("#paperNow"); if (!x) return;
    x.textContent = a.length ? srs(a[a.length - 1]) : "No trades yet"; x.className = "v " + cls(a[a.length - 1]); $("#paperSpark").innerHTML = a.length > 2 ? Charts.spark(a, 120, 28) : ""; });
}
const loadedVis = (fn) => (visWait || loadVisuals()).then(fn).catch(() => {});

/** Money by industry, as shares of the total. */
function byIndustry(list) {
  const g = {};
  list.forEach((p) => { const k = p.industry && p.industry !== "Unknown" ? p.industry : "Not in Nifty 500", v = (priceOf(p) || 0) * (p.qty_open || 0); (g[k] = g[k] || { label: k, value: 0, who: [] }).value += v; g[k].who.push(p.symbol); });
  const t = Object.values(g).reduce((s, x) => s + x.value, 0) || 1;
  return Object.values(g).sort((a, b) => b.value - a.value).map((x) => ({ label: x.label, value: x.value / t, note: x.who.join(", ") }));
}

loaders.today = async function () {
  const el = $("#tab-today");
  loadVisuals();
  const h = obj(await api("/api/home"));
  const reg = obj(h.regime), pick = h.pick ? obj(h.pick) : null;
  const positions = arr(h.positions), mine = positions.concat(arr(h.holdings)).filter(isMine);
  const strat = obj(h.strategy);
  if (!h.status && !positions.length && !arr(h.holdings).length) {
    el.innerHTML = `<div class="card empty"><div id="emptyMsg">${emptyMsg(window.__job)}</div>
      <div class="joblog" data-live style="margin-top:12px;text-align:left">${esc(jobText(window.__job || {}))}</div></div>`;
    return;
  }
  const when = h.data_date ? `Based on the NSE close of <b>${esc(fmtDate(h.data_date))}</b>. The next check runs after 6:45 pm on trading days.` : "The first scan has not run yet.";
  const planned = pick ? positions.find((p) => p.symbol === pick.symbol && p.status === "planned") : null;
  const done = positions.filter((p) => ["closed", "expired"].includes(p.status));
  const openAll = positions.concat(arr(h.holdings)).filter(isOpen);
  let html = `<p class="lead">${when}</p>`;
  if (h.status === "stale") html += `<div class="banner bad"><div class="ico">!</div><div><b>Today's NSE data isn't in yet</b><p>${esc(h.message || "")}</p>
    <button type="button" class="btn btn-sm" data-job id="staleUpd" style="margin-top:8px">Update now</button></div></div>`;
  html += openAll.length ? `<div class="dash"><section class="card hero on-dark w8" id="heroCard" aria-label="What my shares are worth">${heroCard(h)}</section>
      <section class="card w4" id="actCard" aria-label="Do today">${actCard(h)}</section></div>` : `<div class="dash"><section class="card" id="actCard">${actCard(h)}</section></div>`;
  html += `<div class="dash" id="tiles">${tilesRow(h)}</div>`;
  if (pick) html += `<div id="newTrade">${ticket(pick, { mode: "pick", nextSession: h.next_session, actions:
      `<button type="button" class="btn btn-primary" id="copyOrder">Copy order details</button>
       ${planned ? `<button type="button" class="btn btn-good" data-do="bought" data-id="${planned.id}">I bought it</button>
       <button type="button" class="btn btn-danger" data-do="skip" data-id="${planned.id}">Skip this trade</button>` : ""}` })}</div>`;
  html += standCard(h);
  if (mine.length) {
    const tiles = mine.map((p) => ({ id: p.id, label: p.symbol, value: (p.last_price || 0) * (p.qty_open || 0), ret: p.ret || 0 }));
    html += `<div class="dash"><section class="card w7"><div class="card-head"><div><h2>Where my money is</h2><p class="small muted">A bigger box means more money in that stock. Green is a gain, red a loss, and stronger colour means more. Tap a box for details.</p></div></div>
        ${chartSlot((x) => Charts.treemap(x, tiles, { height: x.clientWidth < 480 ? 360 : Math.max(330, mine.length * 25), onPick: (t) => openCall(t.id) }), 330)}</section>
      <section class="card w5"><div class="card-head"><div><h2>Gain and loss in rupees</h2><p class="small muted">Which stocks make up the total.</p></div></div>
        ${chartSlot((x) => Charts.diverging(x, mine.filter((p) => isNum(p.pnl)).sort((a, b) => b.pnl - a.pnl).map((p) => ({ label: p.symbol, value: p.pnl, note: `${spct(p.ret)} since you bought` }))), 330)}</section></div>`;
  }
  const r = REGIME_WORDS[reg.state];
  html += `<div class="dash"><section class="card w7" id="marketCard"><div class="card-head"><div><h2>Market: ${r ? r[2].toLowerCase() : "no reading yet"}</h2><p class="small muted">${r ? `${r[3]} The Nifty 500 is ${reg.index > reg.index_200dma ? "above" : "below"} its 200-day average.` : ""}</p></div>
        <div class="keys"><span><i class="ln" style="--kc:var(--accent)"></i>Nifty 500</span><span><i class="ln" style="--kc:var(--muted)"></i>200-day average</span></div></div>
      ${visSlot((x, v) => { const m = obj(v.market); Charts.line(x, { dates: arr(m.dates), height: 230, label: "Nifty 500 with its 200-day average", fmt: (y) => Math.round(y).toLocaleString("en-IN"),
        series: [{ name: "Nifty 500", values: arr(m.index), color: "var(--accent)", area: true }, { name: "200-day average", values: arr(m.average), color: "var(--muted)" }] }); }, 230)}</section>
    ${mine.length ? `<section class="card w5"><div class="card-head"><div><h2>Money by industry</h2><p class="small muted">Share of what my stocks are worth.</p></div></div>
      ${chartSlot((x) => Charts.bars(x, byIndustry(mine), { fmt: (v) => pct(v, 0), name: "of my money" }), 200, "wide")}</section>`
      : `<section class="card w5"><div class="card-head"><div><h2>Stocks in an uptrend</h2><p class="small muted">Share of the Nifty 500 above its own average.</p></div></div>
      ${visSlot((x, v) => { const b = obj(obj(v.market).breadth); Charts.line(x, { dates: arr(b.dates), height: 230, label: "Share of stocks in an uptrend", fmt: (y) => pct(y, 0), series: [{ name: "in an uptrend", values: arr(b.value), color: "var(--accent)", area: true }], refs: [{ y: 0.5, label: "50%" }] }); }, 230)}</section>`}</div>`;
  if (!pick) {
    const why = String(h.message || "").replace(/^No trade today:\s*/i, "");
    html += `<div class="card" id="newTrade"><h2>No new trade today</h2><p class="muted" style="margin:0 0 10px">${esc(why ? why.charAt(0).toUpperCase() + why.slice(1) : "No stock passed every rule.")} That's normal: most days have no trade.</p>
      ${arr(h.setups).length ? `<p class="small" style="margin:0 0 8px"><b>Closest to a buy signal.</b> <span class="muted">In an uptrend, but not pulled back enough yet. Not a buy.</span></p>
        <div class="row">${arr(h.setups).map((s) => `<button type="button" class="btn btn-sm" data-an="${esc(s.symbol)}">${esc(s.symbol)} <span class="muted">${rs0(s.close)}</span></button>`).join("")}</div>` : ""}</div>`;
  }
  if (done.length) html += `<div class="section-title">Finished this week</div><div class="advice">${done.map((p) => `<div class="adv"><div class="hold-top"><button type="button" class="hold-sym" data-open="${esc(p.id)}">${esc(p.symbol)}</button>${statusBadge(p.status)}<span class="hold-pnl ${cls(p.pnl)}">${isNum(p.pnl) ? srs(p.pnl) : ""}</span></div>
    <div class="small muted">${p.entry_price ? `Bought at ${rs(p.entry_price)}, sold at ${rs(p.exit_price)}. ${esc(p.exit_reason || "")}` : esc(p.exit_reason || "The price never came into the buy zone.")}</div></div>`).join("")}</div>`;
  el.innerHTML = html;
  homeNow = h;
  const cp = $("#copyOrder"); if (cp) cp.onclick = () => copyText(orderText(pick, h.next_session));
  const su = $("#staleUpd"); if (su) su.onclick = () => runJob("daily");
  bindToday(el, h);
  bindPositionActions(el, openAll.concat(positions));
  bindAnalyse(el);
  bindStand(h);
  fillTiles();
  loadedVis(() => redrawStand());
  liveRefresh();
};
let homeNow = null;
function bindToday(el, h) {
  $$("[data-days]", el).forEach((b) => (b.onclick = () => { heroDays = Number(b.dataset.days); drawHero(h); }));
  $$("[data-open]", el).forEach((b) => (b.onclick = () => openCall(b.dataset.open)));
}
function drawHero(h) { const c = $("#heroCard"); if (c) { c.innerHTML = heroCard(h); $$("[data-days]", c).forEach((b) => (b.onclick = () => { heroDays = Number(b.dataset.days); drawHero(h); const n = $(`[data-days="${heroDays}"]`); if (n) n.focus(); })); } }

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
    ${(() => { const l = live.items[c.symbol]; return open && c.mode === "live" && l && ["SELL", "BOOK"].includes(l.action) ? `<div class="banner ${l.action === "SELL" ? "bad" : "good"}"><div class="ico">!</div><div><b>${esc(rupee(l.title))}</b><p>${esc(rupee(l.detail))}</p></div></div>` : ""; })()}
    ${plan.no_data ? "" : chartSlot(async (el) => {
      const d = obj(await api(`/api/series?days=125&symbols=${encodeURIComponent(c.symbol)}`).catch(() => ({}))), v = arr(obj(d.close)[c.symbol]);
      if (el.isConnected) Charts.line(el, { dates: arr(d.dates), series: [{ name: "close", values: v, color: "var(--accent)", area: true }], height: 260, label: `${c.symbol} price`, fmt: (y) => rs(y), axis: (y) => Math.round(y).toLocaleString("en-IN"), empty: "No price history for this stock.",
        refs: open || planned ? levelRefs({ stop: c.stop ?? plan.stop, target1: plan.target1, target2: plan.target2 }).concat(open && c.origin !== "holding" ? [{ y: c.entry_price, label: `Bought ${rs(c.entry_price)}`, color: "var(--accent)" }] : []) : [],
        marks: c.origin === "holding" ? [] : events.filter((e) => ["fill", "target", "exit", "average"].includes(e.kind)).map((e) => ({ date: e.date, kind: e.kind, label: rupee(e.message) })) });
    }, 260)}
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
  loadVisuals();
  const d = obj(await api("/api/dashboard" + (q.toString() ? "?" + q : "")));
  const rows = arr(d.calls);
  const seg = [["all", "All"], ["30", "30 days"], ["7", "7 days"], ["today", "Today"]];
  const sk = rows.filter((r) => r.status === "cancelled" && r.skip_reason), skDone = sk.map((r) => obj(r.whatif)).filter((x) => ["closed", "open"].includes(x.status)), skSum = skDone.reduce((a, x) => a + (x.pnl || 0), 0);
  const bought = rows.filter((r) => isNum(r.pnl));
  const tile = (l, v, s, c = "") => `<div class="card tile-k w3"><span class="l">${l}</span><span class="v ${c}">${v}</span><span class="s">${s}</span></div>`;
  el.innerHTML = `<div class="spread" style="margin-bottom:16px"><div class="row"><div class="seg" role="group" aria-label="Date range">
      ${seg.map(([k, l]) => `<button type="button" data-range="${k}" class="${tradesRange.key === k ? "on" : ""}" aria-pressed="${tradesRange.key === k}">${l}</button>`).join("")}</div>
      <span class="small muted">by the day the stock was picked</span></div>
      <div class="row"><button type="button" class="btn btn-primary" id="addOwn">Add a trade</button><button type="button" class="btn" id="addMany">Add many at once</button></div></div>
    <p class="lead">The app's picks, and trades you added with a buy date.${arr(d.holdings).length ? ` Your ${arr(d.holdings).length} older shares are in <b>When to sell, and when to average</b> further down.` : ""}</p>
    <div class="dash">
      ${tile("Profit / loss", srs(d.net_pnl), `booked <span class="nb">${srs(d.realized_pnl)}</span>, open <span class="nb">${srs(d.unrealized_pnl)}</span>`, cls(d.net_pnl))}
      ${tile("Holding now", d.open ?? 0, `${d.pending ?? 0} waiting to buy`)}
      ${tile("Won / lost", `<span class="pos">${d.wins ?? 0}</span> / <span class="neg">${d.losses ?? 0}</span>`, d.accuracy == null ? "no closed trades yet" : `${pct(d.accuracy, 0)} of closed trades won`)}
      ${sk.length ? tile("Skipped by you", sk.length, skDone.length ? `if taken: <span class="${cls(skSum)}">${srs(skSum)}</span>` : "results after the next close")
        : tile("Targets / stops hit", `<span class="pos">${d.target_hits ?? 0}</span> / <span class="neg">${d.stop_hits ?? 0}</span>`, `${d.triggered ?? 0} of ${d.total_calls ?? 0} picks bought`)}
    </div>
    <div class="dash"><section class="card w7"><div class="card-head"><div><h2>Running profit of the app's picks</h2><p class="small muted">All paper trades together, booked and open, after charges.</p></div></div>
        ${visSlot((x, v) => { const p = obj(v.paper), k = tradesRange.from ? arr(p.dates).findIndex((t) => t >= tradesRange.from) : 0, from = k < 0 ? Math.max(0, arr(p.dates).length - 2) : k;
          Charts.line(x, { dates: arr(p.dates).slice(from), height: 250, signed: true, label: "Running profit of the app's picks", series: [{ name: "profit or loss", values: arr(p.value).slice(from), color: "var(--gain)" }], tip: srs, empty: "This starts with the first paper trade." }); }, 250)}</section>
      <section class="card w5"><div class="card-head"><div><h2>Result of each trade</h2><p class="small muted">Percent gained or lost so far, in this date range.</p></div></div>
        ${bought.length ? chartSlot((x) => Charts.diverging(x, bought.slice().sort((a, b) => b.ret - a.ret).slice(0, 16).map((r) => ({ label: r.symbol, value: r.ret, note: `${srs(r.pnl)}, ${r.status === "open" ? "still open" : r.exit_reason || "closed"}` })), { fmt: (v) => spct(v), name: "result" }), 220) : `<p class="small muted chart-none">No bought trades in this range.</p>`}</section></div>
    <div class="section-title">Every trade</div>
    ${rows.length ? `<div class="tablewrap"><table><thead><tr><th>Stock</th><th>Status</th><th>Picked</th><th class="n">Bought at</th><th class="n">Shares</th><th class="n">Result</th><th>Note</th></tr></thead><tbody>
      ${rows.map((r) => `<tr class="click" data-call="${esc(r.id)}" tabindex="0"><td class="cell-sym"><b>${esc(r.symbol)}</b><span>${r.origin ? "added by you" : "#" + esc(r.id)}</span></td>
        <td>${statusBadge(r.status)}</td><td>${esc(fmtDate(r.signal_date, { day: "numeric", month: "short" }))}</td>
        <td class="n">${rs(r.entry_price)}</td><td class="n">${esc(r.qty ?? "-")}</td>
        ${r.status === "cancelled" && r.skip_reason ? (() => { const w = whatIf(r.whatif); return `<td class="n"><span class="small muted">if taken</span><br><span class="${w.tone}">${esc(w.short)}</span></td>
        <td class="small muted">${esc("Skipped: " + r.skip_reason)}</td></tr>`; })()
        : `<td class="n ${cls(r.pnl ?? r.ret)}">${isNum(r.pnl) ? srs(r.pnl) + "<br>" : ""}<span class="small">${isNum(r.ret) ? spct(r.ret) : "-"}</span></td>
        <td class="small muted">${esc(r.exit_reason || (r.status === "open" ? "Now " + rs(r.last_price) : ""))}</td></tr>`}`).join("")}</tbody></table></div>`
      : `<div class="card empty"><b>No trades in this range</b>Picks from the daily scan appear here.</div>`}
    ${adviceSection(d.holdings)}`;
  $("#addOwn").onclick = ownTradeForm;
  $("#addMany").onclick = holdingsForm;
  bindPositionActions(el, arr(d.holdings));
  $$("[data-range]", el).forEach((b) => (b.onclick = () => {
    const today = istToday(), k = b.dataset.range;
    tradesRange = { key: k, ...({ today: { from: today, to: today }, 7: { from: shiftIso(today, 6), to: today },
      30: { from: shiftIso(today, 29), to: today }, all: { from: "", to: "" } }[k]) };
    runLoader("trades");
  }));
  bindRows(el);
};
/** Table rows that open a trade, by click or keyboard. */
function bindRows(el) {
  $$("tr[data-call]", el).forEach((tr) => {
    const go = () => openCall(tr.dataset.call);
    tr.onclick = go;
    tr.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } };
  });
}

// ------------------------------------------------------------------ STOCKS
loaders.stocks = async function () {
  const el = $("#tab-stocks");
  const [w0, h0] = await Promise.all([api("/api/watchlist"), api("/api/home")]);
  const w = obj(w0), h = obj(h0);
  const manual = arr(w.manual), upcoming = arr(w.upcoming), setups = arr(h.setups);
  const names = [...new Set([...manual, ...setups].map((r) => r.symbol))];
  const card = (r, foot) => `<button type="button" class="wcard" data-an="${esc(r.symbol)}"><b>${esc(r.symbol)}</b><span class="cname">${esc(r.name || "")}</span>
    <span class="spk" data-spark="${esc(r.symbol)}" style="height:40px"></span>${foot}</button>`;
  el.innerHTML = `<div class="card finder on-dark"><h2>Check any NSE stock</h2>
      <p class="muted" style="margin:0 0 14px">See at once whether it's a buy today, the sell price and targets, and the company checks.</p>
      <form class="search" id="sForm" role="search"><input class="inp" id="sIn" list="sList" placeholder="Symbol or company, e.g. TCS or Tata Motors" aria-label="Stock symbol or company name" autocomplete="off">
        <datalist id="sList"></datalist><button class="btn btn-primary" type="submit">Check</button></form></div>
    <div class="section-title">Close to a buy signal</div>
    <p class="lead">Strong stocks in an uptrend, near the dip the strategy waits for. Not buys yet: the app picks one by itself when the signal fires.</p>
    ${setups.length ? `<div class="watch">${setups.map((s) => card(s, `<span class="spread"><b class="num">${rs(s.close)}</b></span><span class="small muted">${arr(s.buy_zone).length === 2 ? `buy zone if it fires: ${rs0(s.buy_zone[0])} to ${rs0(s.buy_zone[1])}` : ""}</span>`)).join("")}</div>` : `<div class="card empty">None right now.</div>`}
    <div class="section-title">My watchlist</div>
    ${manual.length ? `<div class="watch">${manual.map((r) => `<div class="wbox">${card(r, `<span class="spread"><b class="num">${rs(r.close)}</b><span class="pill ${cls(r.chg)}">${spct(r.chg, 2)}</span></span>`)}<button type="button" class="btn btn-sm btn-quiet rm" data-del="${esc(r.symbol)}" aria-label="Remove ${esc(r.symbol)}">Remove</button></div>`).join("")}</div>`
      : `<div class="card empty"><b>Your watchlist is empty</b>Check a stock above, then tap “Add to watchlist”.</div>`}
    <details class="card" style="margin-top:24px"><summary>Near a 52-week high (${upcoming.length})</summary>
      <p class="small muted" style="margin:0 0 10px">Within 3% of a breakout. Used by the breakout rules (S2), which aren't the active strategy.</p>
      ${upcoming.length ? `<div class="tablewrap"><table><thead><tr><th>Stock</th><th class="n">Close</th><th class="n">52-week high</th><th class="n">Away</th></tr></thead><tbody>
        ${upcoming.map((u) => `<tr><td class="cell-sym"><a href="#" data-an="${esc(u.symbol)}"><b>${esc(u.symbol)}</b></a><span>${esc(u.name || "")}</span></td>
          <td class="n">${rs(u.close)}</td><td class="n">${rs(u.hi252)}</td><td class="n">${isNum(u.gap_pct) ? esc(u.gap_pct) + "%" : "-"}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted" style="margin:0">None right now.</p>`}</details>`;
  if (names.length) api(`/api/series?days=90&symbols=${encodeURIComponent(names.join(","))}`).then((d) => $$("[data-spark]", el).forEach((x) => (x.innerHTML = Charts.spark(obj(obj(d).close)[x.dataset.spark], 200, 40)))).catch(() => {});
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
  loadVisuals();
  const [d0, b0, s0, sm0] = await Promise.all([api("/api/dashboard"), api("/api/backtests"), api("/api/skipped").catch(() => ({})), api("/api/summary")]);
  const d = obj(d0), b = obj(b0), sk = obj(s0), sm = obj(sm0);
  const results = arr(b.results).map((r) => ({ ...r, metrics: obj(r.metrics) }));
  const act = results.find((r) => r.strategy === b.active);
  const f = act ? obj(act.metrics.full) : {}, early = act ? obj(act.metrics.early) : {}, recent = act ? obj(act.metrics.recent) : {};
  const cash = act ? obj(act.metrics.with_cash_yield) : {};
  const job = window.__job || {};
  const running = !!(job.name && !job.finished);
  const closed = d.closed || 0;
  const eq = act ? arr(act.equity).filter(Array.isArray) : [], dates = eq.map((e) => String(e[0]).slice(0, 10)), vals = eq.map((e) => e[1]), bench = act ? arr(act.bench) : [];
  let peak = 0;
  const fall = vals.map((v) => { peak = Math.max(peak, v); return peak ? v / peak - 1 : 0; });
  const beat = isNum(f.cagr_after_cost_tax) && f.cagr_after_cost_tax > f.bench_cagr;
  const rets = arr(b.trades).map((t) => t.ret).filter(isNum);
  const why = {};
  arr(b.trades).forEach((t) => { const g = (why[t.reason] = why[t.reason] || { n: 0, sum: 0 }); g.n++; g.sum += t.ret || 0; });
  const tile = (l, v, s, c = "") => `<div class="card tile-k w3"><span class="l">${l}</span><span class="v ${c}">${v}</span><span class="s">${s}</span></div>`;
  const head = (t, p) => `<div class="card-head"><div><h2>${t}</h2><p class="small muted">${p}</p></div></div>`;

  let html = `<div class="section-title">Paper trading so far</div>
    <div class="dash"><section class="card w7">${head("Running profit of the app's picks", "Booked and open together, after charges.")}
        ${visSlot((x, v) => { const p = obj(v.paper); Charts.line(x, { dates: arr(p.dates), height: 240, signed: true, label: "Running profit of the app's picks", series: [{ name: "profit or loss", values: arr(p.value), color: "var(--gain)" }], tip: srs, empty: "This starts with the first paper trade." }); }, 240)}</section>
      <section class="card w5">${head("Is it working? Too early to say", `${closed} of 30 closed trades. Judge it after 30, by comparing it with the backtest.`)}
        <div class="meter" style="margin-bottom:16px" role="progressbar" aria-label="Closed trades" aria-valuemin="0" aria-valuemax="30" aria-valuenow="${Math.min(30, closed)}"><i style="width:${Math.min(100, (closed / 30) * 100)}%"></i></div>
        <div class="tablewrap"><table><thead><tr><th></th><th class="n">Paper</th><th class="n">Backtest</th></tr></thead><tbody>
          <tr><td>Trades that win</td><td class="n">${sm.closed ? pct(sm.win_rate, 0) : "-"}</td><td class="n">${pct(f.win_rate, 0)}</td></tr>
          <tr><td>Average per trade</td><td class="n ${cls(sm.expectancy)}">${sm.closed ? spct(sm.expectancy) : "-"}</td><td class="n ${cls(f.expectancy)}">${spct(f.expectancy)}</td></tr>
          <tr><td>Open now</td><td class="n">${d.open ?? 0}</td><td class="n">about ${num(f.avg_exposure_positions, 0)}</td></tr></tbody></table></div></section></div>`;

  if (act) html += `<div class="section-title">What history says to expect</div>
    <p class="lead">${esc(act.name)} (${esc(act.strategy)}), tested on NSE prices since January 2021, after charges and 20% tax.</p>
    <div class="banner ${beat ? "good" : "warn"}"><div class="ico">i</div><div><b>${beat ? "The strategy beat the index in this period." : "The strategy did not beat simply holding the index."}</b>
      <p>Use it for a small part of your money, with most in an index fund. Real results may be a bit lower: the test uses today's Nifty 500 list.</p></div></div>
    <div class="dash">
      ${tile("Return a year", pct(f.cagr_after_cost_tax), `Nifty 500: ${pct(f.bench_cagr)}`)}
      ${tile("Trades that win", pct(f.win_rate, 0), `winners ${spct(f.avg_win)}, losers ${spct(f.avg_loss)}`)}
      ${tile("Worst fall", pct(Math.abs(f.max_drawdown || 0), 0), `Nifty 500: ${pct(Math.abs(f.bench_max_drawdown || 0), 0)}`)}
      ${tile("Longest losing run", `${esc(f.max_losing_streak ?? "-")} trades`, `a trade lasts about ${num(f.avg_hold_days, 0)} sessions`)}</div>
    <div class="dash"><section class="card w8"><div class="card-head"><div><h2>₹10 lakh in the strategy or in the index</h2><p class="small muted">The strategy keeps much of its money in cash, which is why it lags. With that cash in a liquid fund (about 5%): ${pct(cash.cagr_after_cost_tax)} a year.</p></div>
        <div class="keys"><span><i class="ln" style="--kc:var(--accent)"></i>Strategy</span><span><i class="ln" style="--kc:var(--muted)"></i>Nifty 500</span></div></div>
        ${chartSlot((x) => Charts.line(x, { dates, height: 290, label: "Growth of ten lakh rupees", series: [{ name: "strategy", values: vals, color: "var(--accent)", area: true }].concat(bench.length ? [{ name: "Nifty 500", values: bench, color: "var(--muted)" }] : []), tip: rs0 }), 290)}</section>
      <section class="card w4">${head("How far below its peak", "The falls you would have had to sit through.")}
        ${chartSlot((x) => Charts.line(x, { dates, height: 290, signed: true, top0: true, label: "Fall from the highest value", fmt: (v) => Charts.pc(v, 1), axis: (v) => Charts.pc(v), series: [{ name: "below the peak", values: fall, color: "var(--loss)" }], noDot: true }), 290)}</section></div>
    <div class="dash"><section class="card w7">${head("Return of every month, in %", `Stronger colour means a bigger move. Recent years were weaker: ${pct(early.cagr_after_cost_tax)} a year in 2021–23, ${pct(recent.cagr_after_cost_tax)} since 2024.`)}${Charts.months(dates, vals)}</section>
      <section class="card w5">${head("How single trades ended", `${rets.length} trades after costs. Many small losses, fewer but bigger wins.`)}${chartSlot((x) => Charts.histogram(x, rets, { height: 250, label: "Number of trades by result" }), 250)}</section></div>
    <div class="dash"><section class="card w7">${head("Every rule set the app has tested", `Higher is a better return, further left is a smaller fall. ${esc(act.strategy)} is in use.`)}
        ${chartSlot((x) => Charts.scatter(x, results.filter((r) => isNum(obj(r.metrics.full).cagr_after_cost_tax)).map((r) => { const m = obj(r.metrics.full); return { label: r.strategy, name: r.name, x: Math.abs(m.max_drawdown || 0), y: m.cagr_after_cost_tax, on: r.strategy === b.active }; }),
          { height: 300, ref: f.bench_cagr, refName: "Nifty 500", xName: "worst fall from a peak", yTip: "a year", xTip: "worst fall", label: "Return against worst fall for each rule set" }), 300)}</section>
      <section class="card w5">${head("Why trades were closed", "Average result of each kind of exit.")}
        ${chartSlot((x) => Charts.diverging(x, Object.entries(why).sort((a, c) => c[1].n - a[1].n).map(([k, g]) => ({ label: EXIT_WORDS[k] || k, value: g.sum / g.n, note: `${g.n} trades` })), { fmt: (v) => spct(v), name: "on average" }), 130, "wide")}
        <p class="small muted" style="margin:12px 0 0">${Object.entries(why).sort((a, c) => c[1].n - a[1].n).map(([k, g]) => `${esc(EXIT_WORDS[k] || k)}: ${g.n}`).join(" · ")} trades.</p></section></div>`;
  else html += `<div class="card empty"><b>No backtest yet</b>Run one from “Compare strategies” below.</div>`;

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
  bindRows(el);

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
const ASKS = ["Today's pick", "My holdings", "Average", "Live check", "Market health", "Skipped trades"];
const ASK_TEXT = { "Today's pick": "today", "My holdings": "holdings", "Average": "average", "Live check": "live", "Market health": "regime", "Skipped trades": "skipped" };
$("#asks").innerHTML = ASKS.map((a) => `<button type="button">${esc(a)}</button>`).join("");
$$("#asks button").forEach((b) => (b.onclick = () => { $("#chatin").value = ASK_TEXT[b.textContent]; $("#chatform").requestSubmit(); }));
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
  el.innerHTML = `<p class="lead">Prices come only from official NSE files. A file is used only if the date in its name matches the date inside it.</p>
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
  try { t = sessionStorage.getItem("tab") || "today"; } catch (e) {}      // a new visit always opens on Today
  showTab(TABS.includes(t) ? t : "today");
})();
