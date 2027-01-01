"use strict";
/* Charts for Trade Tracker: plain SVG and HTML, no library to download.
   A chart is put in a page as a string: chartSlot((el) => Charts.line(el, {...})). The slot draws itself when it
   becomes visible and again when its width changes, so charts inside closed panels and dialogs work too. */
const Charts = (() => {
  const E = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const ok = (v) => v != null && v !== "" && isFinite(v);
  const day = (iso, o = { day: "numeric", month: "short", year: "numeric" }) => new Date(String(iso).slice(0, 10) + "T00:00:00").toLocaleDateString("en-IN", o);
  const signed = (v, f) => (v > 0 ? "+" : v < 0 ? "−" : "") + f(Math.abs(v));
  /** ₹1.59L, ₹2.1Cr: for axes and tiles. */
  const inr = (v) => {
    const a = Math.abs(v), s = v < 0 ? "−" : "";
    const t = (x, d) => x.toFixed(d).replace(/\.0+$/, "");
    return s + "₹" + (a >= 1e7 ? t(a / 1e7, 2) + "Cr" : a >= 1e5 ? t(a / 1e5, 2) + "L" : Math.round(a).toLocaleString("en-IN"));
  };
  const pc = (v, d = 0) => signed(v * 100, (x) => x.toFixed(d) + "%");

  // ---------------------------------------------------------------- slots: draw on first sight, redraw on resize
  const slots = new Map();
  let n = 0;
  const ro = new ResizeObserver((list) => list.forEach(({ target }) => {
    const w = Math.round(target.clientWidth);
    if (!w || target._w === w) return;
    target._w = w;
    const draw = slots.get(target.dataset.slot);
    if (draw) try { draw(target); } catch (e) { console.error(e); target.innerHTML = `<p class="small muted">This chart could not be drawn.</p>`; }
  }));
  new MutationObserver((ms) => {
    for (const m of ms) for (const x of m.addedNodes) if (x.nodeType === 1)
      (x.matches("[data-slot]") ? [x] : []).concat([...x.querySelectorAll("[data-slot]")]).forEach((s) => ro.observe(s));
    for (const k of slots.keys()) if (slots.size > 60 && !document.querySelector(`[data-slot="${k}"]`)) slots.delete(k);
  }).observe(document.documentElement, { childList: true, subtree: true });
  function slot(draw, height = 220, cls = "") {
    const k = "s" + ++n;
    slots.set(k, draw);
    return `<div class="chart-slot ${cls}" data-slot="${k}" style="min-height:${height}px"></div>`;
  }
  /** Redraw everything, for a change of theme. */
  const redraw = () => document.querySelectorAll("[data-slot]").forEach((s) => { s._w = 0; ro.unobserve(s); ro.observe(s); });

  // ---------------------------------------------------------------- one tooltip for every chart
  let tip;
  function showTip(x, y, title, rows) {
    if (!tip) { tip = document.createElement("div"); tip.className = "tip"; tip.setAttribute("role", "status"); document.body.appendChild(tip); }
    tip.textContent = "";
    const h = document.createElement("div"); h.className = "tip-t"; h.textContent = title; tip.appendChild(h);
    rows.filter(Boolean).forEach(([name, value, color]) => {
      const r = document.createElement("div"); r.className = "tip-r";
      if (color) { const k = document.createElement("i"); k.style.background = color; r.appendChild(k); }
      const b = document.createElement("b"); b.textContent = value; r.appendChild(b);
      const s = document.createElement("span"); s.textContent = name; r.appendChild(s);
      tip.appendChild(r);
    });
    tip.classList.add("on");
    const w = tip.offsetWidth, t = tip.offsetHeight;
    tip.style.left = Math.max(8, Math.min(innerWidth - w - 8, x + 14 + w > innerWidth - 8 ? x - w - 14 : x + 14)) + "px";
    tip.style.top = Math.max(8, Math.min(innerHeight - t - 8, y - t / 2)) + "px";
  }
  const hideTip = () => tip && tip.classList.remove("on");
  addEventListener("scroll", hideTip, { passive: true });
  /** Hover and keyboard focus show the same details for a mark. */
  function marks(root, sel, info) {
    root.querySelectorAll(sel).forEach((m) => {
      const go = (x, y) => { const t = info(m); showTip(x, y, t[0], t[1]); };
      m.addEventListener("pointermove", (e) => go(e.clientX, e.clientY));
      m.addEventListener("pointerleave", hideTip);
      m.addEventListener("focus", () => { if (!m.matches(":focus-visible")) return; const b = m.getBoundingClientRect(); go(b.right, b.top + b.height / 2); });
      m.addEventListener("blur", hideTip);
    });
  }

  function ticks(lo, hi, count) {
    const span = hi - lo || Math.abs(hi) || 1, raw = span / Math.max(1, count), p = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map((m) => m * p).find((s) => s >= raw);
    const out = [];
    for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-6; v += step) out.push(Math.abs(v) < step * 1e-6 ? 0 : v);
    return out;
  }
  const path = (pts) => pts.map(([x, y], i) => (i ? "L" : "M") + x.toFixed(1) + "," + y.toFixed(1)).join("");

  /** Lines over time. o: {dates, series: [{name, values, color, area, width}], refs: [{y, label, color}], fmt, axis, height,
      signed (gain above zero, loss below), marks: [{date, label, kind}], label} */
  function line(el, o) {
    const fmt = o.fmt || inr, axis = o.axis || fmt, W = el.clientWidth, H = o.height || 220;
    const series = o.series.filter((s) => s.values.some(ok)), N = o.dates.length;
    if (!series.length || N < 2) { el.innerHTML = `<p class="small muted chart-none">${E(o.empty || "Not enough days yet to draw this.")}</p>`; return; }
    const refs = (o.refs || []).filter((r) => ok(r.y));
    const all = series.flatMap((s) => s.values.filter(ok)).concat(refs.map((r) => +r.y), o.signed || o.zero ? [0] : []);
    let lo = Math.min(...all), hi = Math.max(...all);
    const pad = (hi - lo) * 0.07 || Math.abs(hi) * 0.05 || 1;
    if (!(o.top0 && hi <= 0)) hi += pad;
    lo -= pad;
    const ys = ticks(lo, hi, Math.max(2, Math.round(H / 60)));
    const R = Math.max(38, ...ys.map((v) => axis(v).length * 6.7 + 12)), L = 4, T = 10, B = 24;
    const X = (i) => L + (i * (W - L - R)) / (N - 1), Y = (v) => T + ((hi - v) / (hi - lo)) * (H - T - B);
    const id = "c" + ++n;
    let g = ys.map((v) => `<line class="grid${v === 0 && (o.signed || o.zero) ? " base" : ""}" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text class="ax" x="${W - R + 8}" y="${Y(v) + 4}">${E(axis(v))}</text>`).join("");
    // month or year labels, only as many as fit
    const long = N > 520, firsts = [], short = N <= 45;
    if (short) { const gap = Math.max(1, Math.ceil(N / Math.max(2, Math.floor((W - L - R) / 78)))); for (let i = 0; i < N; i += gap) firsts.push(i); }
    else     o.dates.forEach((d, i) => { if (i && d.slice(0, long ? 4 : 7) !== o.dates[i - 1].slice(0, long ? 4 : 7)) firsts.push(i); });
    if (!firsts.length) firsts.push(0);
    const every = short ? 1 : Math.max(1, Math.ceil((firsts.length * (long ? 46 : 52)) / (W - L - R)));
    firsts.filter((_, k) => k % every === 0).forEach((i) => {
      const t = short ? day(o.dates[i], { day: "numeric", month: "short" }) : long ? o.dates[i].slice(0, 4) : day(o.dates[i], { month: "short" }) + (o.dates[i].slice(5, 7) === "01" ? " " + o.dates[i].slice(2, 4) : "");
      if (X(i) + t.length * 6.5 < W - R) g += `<text class="ax" x="${X(i)}" y="${H - 6}">${E(t)}</text>`;
    });
    let body = "";
    series.forEach((s, k) => {
      const pts = s.values.map((v, i) => (ok(v) ? [X(i), Y(v)] : null)).filter(Boolean);
      const base = o.signed || o.zero ? Y(0) : H - B;
      if (o.signed && !k) {
        const z = Y(0);
        body += `<defs><clipPath id="${id}u"><rect x="0" y="0" width="${W}" height="${Math.max(0, z)}"/></clipPath><clipPath id="${id}d"><rect x="0" y="${z}" width="${W}" height="${Math.max(0, H - z)}"/></clipPath></defs>`;
        [["u", "var(--gain)"], ["d", "var(--loss)"]].forEach(([q, c]) => {
          body += `<g clip-path="url(#${id}${q})"><path d="${path(pts)}L${pts[pts.length - 1][0]},${z}L${pts[0][0]},${z}Z" fill="${c}" opacity=".13"/><path class="ln" d="${path(pts)}" stroke="${c}"/></g>`;
        });
      } else {
        if (s.area) body += `<defs><linearGradient id="${id}g${k}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${s.color}" stop-opacity=".26"/><stop offset="1" stop-color="${s.color}" stop-opacity=".02"/></linearGradient></defs>
          <path d="${path(pts)}L${pts[pts.length - 1][0]},${base}L${pts[0][0]},${base}Z" fill="url(#${id}g${k})"/>`;
        body += `<path class="ln" d="${path(pts)}" stroke="${s.color}" stroke-width="${s.width || 2}"/>`;
      }
      const last = pts[pts.length - 1];
      if (!o.noDot) body += `<circle class="end" cx="${last[0]}" cy="${last[1]}" r="4.5" fill="${o.signed && !k ? (s.values[s.values.length - 1] < 0 ? "var(--loss)" : "var(--gain)") : s.color}"/>`;
    });
    // reference lines, labels nudged apart
    let taken = [];
    refs.slice().sort((a, b) => b.y - a.y).forEach((r) => {
      let y = Y(r.y) - 5;
      if (y < T + 8) y = Y(r.y) + 13;
      while (taken.some((t) => Math.abs(t - y) < 13)) y += 13;
      taken.push(y);
      body += `<line class="ref" x1="${L}" x2="${W - R}" y1="${Y(r.y)}" y2="${Y(r.y)}" ${r.color ? `style="stroke:${r.color}"` : ""}/><text class="reflab" x="${L + 4}" y="${y}">${E(r.label)}</text>`;
    });
    const events = (o.marks || []).map((m) => ({ ...m, i: o.dates.indexOf(String(m.date).slice(0, 10)) })).filter((m) => m.i >= 0 && ok(series[0].values[m.i]));
    events.forEach((m) => { body += `<circle class="mark ${E(m.kind)}" cx="${X(m.i)}" cy="${Y(series[0].values[m.i])}" r="5.5"/>`; });
    el.innerHTML = `<svg class="viz" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" tabindex="0" aria-label="${E(o.label || "Chart")}. Use the arrow keys to read values.">${g}${body}
      <g class="cross" visibility="hidden"><line y1="${T}" y2="${H - B}"/>${series.map((s) => `<circle r="4.5" fill="${o.signed ? "var(--ink)" : s.color}"/>`).join("")}</g></svg>`;
    const svg = el.firstChild, cross = svg.querySelector(".cross");
    let at = N - 1;
    const show = (i, cx, cy) => {
      at = Math.max(0, Math.min(N - 1, i));
      cross.setAttribute("visibility", "visible");
      const x = X(at), l = cross.querySelector("line"); l.setAttribute("x1", x); l.setAttribute("x2", x);
      cross.querySelectorAll("circle").forEach((c, k) => { const v = series[k].values[at]; c.setAttribute("visibility", ok(v) ? "visible" : "hidden"); if (ok(v)) { c.setAttribute("cx", x); c.setAttribute("cy", Y(v)); } });
      const b = svg.getBoundingClientRect();
      showTip(cx ?? b.left + x, cy ?? b.top + H / 2, day(o.dates[at]), series.map((s) => (ok(s.values[at]) ? [s.name, (o.tip || fmt)(s.values[at]), o.signed ? (s.values[at] < 0 ? "var(--loss)" : "var(--gain)") : s.color] : null))
        .concat(refs.filter((r) => r.tip).map((r) => [r.label, "", ""])).concat(events.filter((m) => m.i === at).map((m) => [m.label, "●", ""])));
    };
    const off = () => { cross.setAttribute("visibility", "hidden"); hideTip(); };
    svg.addEventListener("pointermove", (e) => show(Math.round(((e.clientX - svg.getBoundingClientRect().left - L) / (W - L - R)) * (N - 1)), e.clientX, e.clientY));
    svg.addEventListener("pointerleave", off);
    svg.addEventListener("blur", off);
    svg.addEventListener("focus", () => { if (svg.matches(":focus-visible")) show(at); });
    svg.addEventListener("keydown", (e) => {
      const d = { ArrowLeft: -1, ArrowRight: 1, PageUp: -20, PageDown: 20, Home: -N, End: N }[e.key];
      if (d) { e.preventDefault(); show(at + d); }
    });
  }

  /** A tiny price line for a table row. */
  function spark(values, w = 96, h = 30) {
    const v = (values || []).filter(ok);
    if (v.length < 2) return `<span class="muted tiny">no chart</span>`;
    const lo = Math.min(...v), hi = Math.max(...v), up = v[v.length - 1] >= v[0];
    const pts = v.map((y, i) => [2 + (i * (w - 8)) / (v.length - 1), 3 + ((hi - y) / (hi - lo || 1)) * (h - 6)]);
    const e = pts[pts.length - 1];
    return `<svg class="spark ${up ? "up" : "down"}" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="Last ${v.length} sessions: ${pc(v[v.length - 1] / v[0] - 1, 1)}"><path d="${path(pts)}"/><circle cx="${e[0]}" cy="${e[1]}" r="2.6"/></svg>`;
  }

  /** Area = money in the stock, colour = gain or loss. items: [{id, label, value, ret, title}] */
  function treemap(el, items, o = {}) {
    const W = el.clientWidth, H = o.height || 300, cap = o.cap || 0.4, gap = 3;
    const list = items.filter((d) => d.value > 0).sort((a, b) => b.value - a.value), total = list.reduce((t, d) => t + d.value, 0);
    if (!list.length) { el.innerHTML = `<p class="small muted chart-none">Nothing to show yet.</p>`; return; }
    // squarified layout: keep adding to a strip while its tiles get closer to square
    const out = [];
    let x = 0, y = 0, w = W, h = H, rest = list.map((d) => ({ d, a: (d.value / total) * W * H }));
    while (rest.length) {
      const side = Math.min(w, h);
      let k = 1;
      const worst = (m) => { const s = rest.slice(0, m).reduce((t, r) => t + r.a, 0), mx = rest[0].a, mn = rest[m - 1].a; return Math.max((side * side * mx) / (s * s), (s * s) / (side * side * mn)); };
      while (k < rest.length && worst(k + 1) <= worst(k)) k++;
      const s = rest.slice(0, k).reduce((t, r) => t + r.a, 0), thick = s / side;
      let off = 0;
      rest.slice(0, k).forEach((r) => {
        const len = r.a / thick;
        out.push(w >= h ? { ...r.d, x, y: y + off, w: thick, h: len } : { ...r.d, x: x + off, y, w: len, h: thick });
        off += len;
      });
      if (w >= h) { x += thick; w -= thick; } else { y += thick; h -= thick; }
      rest = rest.slice(k);
    }
    el.innerHTML = `<div class="tree" style="height:${H}px">${out.map((t, i) => {
      const big = t.w > 62 && t.h > 42, mid = t.w > 44 && t.h > 24, k = Math.round(14 + Math.min(1, Math.abs(t.ret || 0) / cap) * 56);
      const size = Math.max(11, Math.min(20, Math.sqrt(t.w * t.h) / 7.5)), small = (t.w - 17) / (t.label.length * 0.69), fits = size <= small, named = mid && (fits || small >= 8.8);
      return `<button type="button" class="tile" data-i="${i}" style="left:${t.x}px;top:${t.y}px;width:${Math.max(0, t.w - gap)}px;height:${Math.max(0, t.h - gap)}px;--k:${k}%;--c:var(--${t.ret < 0 ? "loss" : "gain"})" aria-label="${E(t.label)}: ${inr(t.value)}, ${pc(t.ret || 0, 1)}">
        ${named ? `<b style="font-size:${fits ? size : small}px">${E(t.label)}</b>` : ""}${big && named ? `<span>${pc(t.ret || 0, 1)}</span>` : ""}</button>`; }).join("")}</div>`;
    marks(el, ".tile", (m) => { const t = out[m.dataset.i]; return [t.title || t.label, [["worth now", inr(t.value)], ["of this money", ((t.value / total) * 100).toFixed(1) + "%"], ["since you bought", pc(t.ret || 0, 1), t.ret < 0 ? "var(--loss)" : "var(--gain)"]]]; });
    if (o.onPick) el.querySelectorAll(".tile").forEach((b) => (b.onclick = () => { hideTip(); o.onPick(out[b.dataset.i]); }));
  }

  /** Bars left (loss) and right (gain) of zero. items: [{label, value, note}] */
  function diverging(el, items, o = {}) {
    const fmt = o.fmt || ((v) => signed(v, inr)), lo = Math.min(0, ...items.map((d) => d.value)), hi = Math.max(0, ...items.map((d) => d.value)), span = hi - lo || 1;
    const z = (-lo / span) * 100;
    el.innerHTML = `<div class="dbars">${items.map((d, i) => `<div class="dbar" tabindex="0" data-i="${i}"><span class="n">${E(d.label)}</span><span class="t"><i class="z" style="left:${z}%"></i><i class="b ${d.value < 0 ? "loss" : "gain"}" style="left:${d.value < 0 ? z - (-d.value / span) * 100 : z}%;width:${Math.max(0.4, (Math.abs(d.value) / span) * 100)}%"></i></span><span class="v ${d.value < 0 ? "neg" : d.value > 0 ? "pos" : ""}">${E(fmt(d.value))}</span></div>`).join("")}</div>`;
    marks(el, ".dbar", (m) => { const d = items[m.dataset.i]; return [d.label, [[o.name || "profit / loss", fmt(d.value), d.value < 0 ? "var(--loss)" : "var(--gain)"]].concat(d.note ? [[d.note, ""]] : [])]; });
  }

  /** Ranked bars in one colour. items: [{label, value, note}] */
  function bars(el, items, o = {}) {
    const fmt = o.fmt || inr, top = Math.max(...items.map((d) => d.value), 1e-9);
    el.innerHTML = `<div class="dbars">${items.map((d, i) => `<div class="dbar" tabindex="0" data-i="${i}"><span class="n">${E(d.label)}</span><span class="t"><i class="b acc" style="left:0;width:${Math.max(0.6, (d.value / top) * 100)}%"></i></span><span class="v">${E(fmt(d.value))}</span></div>`).join("")}</div>`;
    marks(el, ".dbar", (m) => { const d = items[m.dataset.i]; return [d.label, [[o.name || "", fmt(d.value), "var(--accent)"]].concat(d.note ? [[d.note, ""]] : [])]; });
  }

  /** How often each size of result happened. values are fractions (0.05 = 5%). */
  function histogram(el, values, o = {}) {
    const step = o.step || 0.025, lo = o.lo ?? -0.2, hi = o.hi ?? 0.5, W = el.clientWidth, H = o.height || 220, L = 30, B = 26, T = 18;
    const k = Math.round((hi - lo) / step), bins = Array.from({ length: k }, (_, i) => ({ a: lo + i * step, n: 0 }));
    values.forEach((v) => bins[Math.max(0, Math.min(k - 1, Math.floor((v - lo) / step + 1e-9)))].n++);
    const top = Math.max(...bins.map((b) => b.n), 1), ys = ticks(0, top, 4), bw = (W - L - 4) / k;
    const X = (v) => L + ((v - lo) / step) * bw, Y = (c) => T + (1 - c / top) * (H - T - B);
    const avg = values.reduce((t, v) => t + v, 0) / (values.length || 1);
    const name = (b, i) => (i === 0 ? `below ${pc(b.a + step, 1)}` : i === k - 1 ? `above ${pc(b.a, 1)}` : `${pc(b.a, 1)} to ${pc(b.a + step, 1)}`);
    el.innerHTML = `<svg class="viz" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="group" aria-label="${E(o.label || "Distribution")}">
      ${ys.map((v) => `<line class="grid" x1="${L}" x2="${W}" y1="${Y(v)}" y2="${Y(v)}"/><text class="ax" x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${v}</text>`).join("")}
      ${ticks(lo, hi, W < 420 ? 4 : 8).map((v) => `<text class="ax" x="${X(v)}" y="${H - 8}" text-anchor="${X(v) > W - 18 ? "end" : "middle"}">${pc(v)}</text>`).join("")}
      ${bins.map((b, i) => { const h = H - B - Y(b.n), x = L + i * bw + 1, w = Math.min(24, bw - 2), r = Math.min(3, w / 2, h);
        return (b.n ? `<path class="col ${b.a < -1e-9 ? "loss" : "gain"}" d="M${x},${H - B}v${-(h - r)}q0,${-r} ${r},${-r}h${w - 2 * r}q${r},0 ${r},${r}v${h - r}z"/>` : "")
          + `<rect class="hit" data-i="${i}" x="${L + i * bw}" y="${T}" width="${bw}" height="${H - T - B}" ${b.n ? `tabindex="0" aria-label="${E(name(b, i))}: ${b.n} trades"` : ""}/>`; }).join("")}
      <line class="ref" x1="${X(avg)}" x2="${X(avg)}" y1="${T}" y2="${H - B}"/><text class="reflab" x="${X(avg) + 5}" y="${T - 5}">average ${pc(avg, 1)}</text></svg>`;
    marks(el, ".hit", (m) => { const b = bins[m.dataset.i]; return [name(b, +m.dataset.i), [[`trade${b.n === 1 ? "" : "s"}`, String(b.n)], ["of all trades", ((b.n / (values.length || 1)) * 100).toFixed(1) + "%"]]]; });
  }

  /** Return of every month, years down and months across. It is a real table, so it reads without colour too. */
  function months(dates, values) {
    const end = {};
    dates.forEach((d, i) => { if (ok(values[i])) end[d.slice(0, 7)] = values[i]; });
    const keys = Object.keys(end).sort(), ret = {};
    keys.forEach((k, i) => { ret[k] = end[k] / (i ? end[keys[i - 1]] : values.find(ok)) - 1; });
    const years = [...new Set(keys.map((k) => k.slice(0, 4)))], M = Array.from({ length: 12 }, (_, i) => String(i + 1).padStart(2, "0"));
    const cell = (v, t) => (!ok(v) ? `<td></td>` : `<td class="hm" title="${E(t)}: ${pc(v, 1)}" style="--k:${Math.round(8 + Math.min(1, Math.abs(v) / 0.06) * 62)}%;--c:var(--${v < 0 ? "loss" : "gain"})">${signed(v * 100, (x) => x.toFixed(1))}</td>`);
    return `<div class="heatwrap"><table class="heat"><caption class="sr-only">Return of each month, in percent</caption><thead><tr><th></th>${M.map((m) => `<th>${day(`2024-${m}-01`, { month: "short" })}</th>`).join("")}<th>Year</th></tr></thead><tbody>
      ${years.map((y) => { const own = M.map((m) => ret[`${y}-${m}`]), got = own.filter(ok);
        return `<tr><th>${y}</th>${own.map((v, i) => cell(v, `${day(`${y}-${M[i]}-01`, { month: "long", year: "numeric" })}`)).join("")}<td class="yr ${got.length ? "" : "muted"}">${pc(got.reduce((t, v) => t * (1 + v), 1) - 1, 1)}</td></tr>`; }).join("")}</tbody></table></div>`;
  }

  /** Risk across, return up. pts: [{label, name, x, y, on}] */
  function scatter(el, pts, o) {
    const W = el.clientWidth, H = o.height || 280, L = 44, R = 16, T = 14, B = 40;
    const xs = pts.map((p) => p.x), ysv = pts.map((p) => p.y).concat(ok(o.ref) ? [o.ref] : [], 0);
    const x0 = 0, x1 = Math.max(...xs) * 1.12 || 1, y0 = Math.min(...ysv) - 0.01, y1 = Math.max(...ysv) + 0.015;
    const X = (v) => L + ((v - x0) / (x1 - x0)) * (W - L - R), Y = (v) => T + ((y1 - v) / (y1 - y0)) * (H - T - B);
    el.innerHTML = `<svg class="viz" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="group" aria-label="${E(o.label)}">
      ${ticks(y0, y1, 5).map((v) => `<line class="grid${v === 0 ? " base" : ""}" x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}"/><text class="ax" x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${pc(v)}</text>`).join("")}
      ${ticks(x0, x1, W < 420 ? 4 : 7).map((v) => `<text class="ax" x="${X(v)}" y="${H - 22}" text-anchor="middle">${(v * 100).toFixed(0)}%</text>`).join("")}
      <text class="ax" x="${(L + W - R) / 2}" y="${H - 5}" text-anchor="middle">${E(o.xName)}</text>
      ${ok(o.ref) ? `<line class="ref" x1="${L}" x2="${W - R}" y1="${Y(o.ref)}" y2="${Y(o.ref)}"/><text class="reflab" x="${W - R - 4}" y="${Y(o.ref) - 6}" text-anchor="end">${E(o.refName)} ${pc(o.ref, 1)}</text>` : ""}
      ${pts.map((p, i) => `<g class="pt ${p.on ? "on" : ""}" data-i="${i}" tabindex="0" aria-label="${E(p.label)}: return ${pc(p.y, 1)}, worst fall ${(p.x * 100).toFixed(0)}%"><circle class="hit" cx="${X(p.x)}" cy="${Y(p.y)}" r="15"/><circle class="d" cx="${X(p.x)}" cy="${Y(p.y)}" r="${p.on ? 7 : 5}"/>${(() => { const near = pts.some((q) => q !== p && X(q.x) > X(p.x) && X(q.x) - X(p.x) < 40 && Math.abs(Y(q.y) - Y(p.y)) < 13); return near ? `<text x="${X(p.x) - 10}" y="${Y(p.y) + 4}" text-anchor="end">${E(p.label)}</text>` : `<text x="${X(p.x) + 10}" y="${Y(p.y) + 4}">${E(p.label)}</text>`; })()}</g>`).join("")}</svg>`;
    marks(el, ".pt", (m) => { const p = pts[m.dataset.i]; return [`${p.label} ${p.name}`, [[o.yTip, pc(p.y, 1)], [o.xTip, (p.x * 100).toFixed(0) + "%"]]]; });
  }

  return { slot, line, spark, treemap, diverging, bars, histogram, months, scatter, marks, redraw, inr, pc, signed, day, ticks, hideTip };
})();
const chartSlot = Charts.slot;
