"use strict";
// OutBack system monitor front end.  Polls /api/state and /api/history.

const $ = (id) => document.getElementById(id);
// ?redact in the address hides the system's name and network addresses (for
// screenshots to share); #history, #dash, #log, #statements or #equip opens that tab.
const REDACT = new URLSearchParams(location.search).has("redact");
const REDACT_NAME = "My system";
function redactText(t) {
  return REDACT ? String(t).replace(/\b\d{1,3}(\.\d{1,3}){3}(:\d+)?\b/g, "(address hidden)") : t;
}
const SVGNS = "http://www.w3.org/2000/svg";
const SERIES = [
  { key: "load_w", name: "Loads", color: "--s1" },
  { key: "solar_w", name: "Solar", color: "--s2" },
  { key: "source_w", name: "Generator", color: "--s3" },
  { key: "battery_w", name: "Battery (+ charging)", color: "--s4" },
];
let rangeMin = 180;
let lastState = null;
let historyRows = [];
let options = null;

function css(v) { return getComputedStyle(document.documentElement).getPropertyValue(v).trim(); }
function el(tag, attrs = {}, text) {
  const e = tag.startsWith("svg:") ? document.createElementNS(SVGNS, tag.slice(4)) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (text !== undefined) e.textContent = text;
  return e;
}
// Times are the MATE3's local clock, sent as seconds with no time zone: show them as UTC.
function hhmm(t) { return t == null ? "–" : new Date(t * 1000).toISOString().slice(11, 16); }
function hhmmss(t) { return t == null ? "–" : new Date(t * 1000).toISOString().slice(11, 19); }
function fmtW(w) {
  if (w == null) return "–";
  const a = Math.abs(w);
  return a >= 10000 ? (w / 1000).toFixed(1) + " kW" : a >= 1000 ? (w / 1000).toFixed(2) + " kW" : Math.round(w) + " W";
}
function tickW(v) { return Math.abs(v) >= 1000 ? `${+(v / 1000).toFixed(1)} kW` : `${v} W`; }
function num(w) { return w == null ? "–" : Math.round(w).toLocaleString(); }

// -- theme ---------------------------------------------------------------------
(function () {
  const sel = $("theme");
  sel.value = localStorage.getItem("theme") || "auto";
  const redraw = () => {
    if (!lastState) return;
    renderState(lastState);
    renderCharts();
    if (window.loadHistory && !$("history").hidden) window.loadHistory();
  };
  sel.addEventListener("change", () => {
    if (sel.value === "auto") { delete document.documentElement.dataset.theme; localStorage.removeItem("theme"); }
    else { document.documentElement.dataset.theme = sel.value; localStorage.setItem("theme", sel.value); }
    redraw();   // charts read their colors from the CSS variables when drawn
  });
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", redraw);
})();

// -- tabs ----------------------------------------------------------------------
document.querySelectorAll(".tabs button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tabs button").forEach((x) => x.setAttribute("aria-selected", x === b));
  document.querySelectorAll(".tab-panel").forEach((p) => { p.hidden = p.id !== b.dataset.tab; });
  if (b.dataset.tab === "equip") loadEditor();
  if (b.dataset.tab === "statements" && window.loadStatements) window.loadStatements();
  if (b.dataset.tab === "dash") renderCharts();
  if (b.dataset.tab === "history" && window.loadHistory) window.loadHistory();
  if (b.dataset.tab === "log" && window.loadLog) window.loadLog();
  if (b.dataset.tab === "sim" && window.loadSim) window.loadSim();
  if (lastState) renderState(lastState);
}));
document.querySelectorAll(".range button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".range button").forEach((x) => x.setAttribute("aria-pressed", x === b));
  rangeMin = +b.dataset.min;
  pollHistory();
}));

// -- polling -------------------------------------------------------------------
async function pollState() {
  try {
    const r = await fetch("/api/state");
    lastState = await r.json();
    renderState(lastState);
  } catch (e) {
    $("source").textContent = "monitor server not reachable";
    $("source-dot").className = "dot bad";
  }
}
async function pollHistory() {
  try {
    const r = await fetch(`/api/history?minutes=${rangeMin}`);
    historyRows = (await r.json()).map((row) => ({ ...row, source_w: (row.generator_w || 0) + (row.grid_w || 0) }));
    renderCharts();
  } catch (e) { /* the state poll reports connectivity */ }
}
setInterval(pollState, 2000);
setInterval(pollHistory, 10000);
pollState();
pollHistory();
// Open the tab named in the address (#history etc.), once every script has loaded.
function openHashTab() {
  const want = location.hash.slice(1);
  const b = want && document.querySelector(`.tabs button[data-tab="${want}"]`);
  if (b) b.click();
}
window.addEventListener("load", openHashTab);
window.addEventListener("hashchange", openHashTab);
// Redraw what is sized to the window when it is resized or a phone is turned:
// the charts, the timeline and the System diagram, which goes vertical when
// the window is too narrow for its horizontal layout.
let resizeTimer = null;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    renderCharts();
    if (lastState) { renderTimeline(lastState); if (window.renderSystem) window.renderSystem(lastState); }
  }, 120);
});

// -- tiles ---------------------------------------------------------------------
function fmtDuration(h) {
  const m = Math.round(h * 60);
  if (m < 1) return "under a minute";
  if (m < 60) return `${m} min`;
  if (m < 48 * 60) return `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, "0")} min`;
  const hh = Math.round(h);
  return `${Math.floor(hh / 24)} d ${hh % 24} h`;
}

// Time until full (charging) or until the low-battery warning (discharging),
// at the net battery current averaged over the last few minutes.
// Label, value and hover text for the battery time estimate; null without one.
// Shared by the Details tile and the System tab's Battery box.
function batteryEtaText(eta) {
  if (!eta) return null;
  const rate = `${Math.abs(eta.amps).toFixed(1)} A`;
  const avg = `${Math.round(eta.window_s / 60)}-minute average`;
  const LABEL = { full: "Full in", warning: "Low warning in", critical: "Critical in" };
  if (eta.state === "steady")
    return { label: "Time left", value: "holding steady", moving: false,
             title: `Net battery current ${rate} (${avg}): neither charging nor discharging noticeably.` };
  if (eta.state === "full") return { label: "Charge", value: "full", moving: false, title: "" };
  if (eta.state === "below")
    return { label: "Time left", value: `below the ${eta.target_soc}% critical level`, moving: false, title: "" };
  return { label: LABEL[eta.target], value: eta.beyond ? "more than a week" : fmtDuration(eta.hours), moving: true,
           title: eta.state === "charging"
             ? `To 100% at ${rate} net into the battery (${avg}), if that rate holds. A charger tapers near full, so this is a lower bound.`
             : `To the ${eta.target_soc}% ${eta.target} level at ${rate} net out of the battery (${avg}), if that rate holds.` };
}

function renderBatteryEta(eta) {
  const t = batteryEtaText(eta);
  $("bat-eta-label").textContent = t ? t.label : "Time left";
  $("bat-eta").textContent = t ? t.value : "–";
  $("bat-eta").title = t ? t.title : "Needs a state of charge (battery monitor) and the bank's capacity in amp-hours.";
}

// When the MATE3 stops sending (the "stale" alert, after the alert settings'
// stale_s), the readings shown are the last ones it sent: grey them out and
// say from when, so old numbers are not read as current.
function renderStale(st) {
  const stale = (st.alerts || []).some((a) => a.id === "stale") && st.now;
  document.body.classList.toggle("stale", !!stale);
  const b = $("stale-banner");
  b.hidden = !stale;
  if (!stale) return;
  const s = st.source.seconds_since_data;
  const ago = s < 120 ? `${Math.round(s)} s` : s < 7200 ? `${Math.round(s / 60)} min` : `${(s / 3600).toFixed(1)} h`;
  const when = new Date(st.now * 1000).toISOString().slice(0, 19).replace("T", " ");
  b.textContent = `No data from the MATE3 for ${ago}. The readings below are from ${when} (MATE3 time) and are not current.`;
}

function renderState(st) {
  const s = st.snapshot || {};
  const eq = st.equipment || {};
  const bat = eq.battery || {};
  $("site").textContent = REDACT ? REDACT_NAME : st.site;
  $("clock").textContent = st.now ? `MATE3 time ${new Date(st.now * 1000).toISOString().slice(0, 19).replace("T", " ")}` : "waiting for data…";
  const ok = st.source.seconds_since_data < 15;
  $("source-dot").className = "dot " + (ok ? "ok" : "bad");
  $("source").textContent = redactText(`${st.source.name} · ${st.source.status}`);
  renderStale(st);

  $("soc").textContent = s.soc == null ? "–" : s.soc;
  $("soc-bar").style.width = (s.soc || 0) + "%";
  $("bat-v").textContent = s.battery_v == null ? "–" : `${s.battery_v.toFixed(1)} V`;
  const bw = s.battery_w;
  $("bat-dir-label").textContent = bw == null ? "Power" : bw >= 0 ? "Charging" : "Discharging";
  $("bat-w").textContent = bw == null ? "–" : `${fmtW(Math.abs(bw))} (${Math.abs(s.battery_a || 0).toFixed(1)} A)`;
  renderBatteryEta(s.battery_eta);
  $("bat-t").textContent = s.battery_temp_c == null ? "not reported" : `${s.battery_temp_c} °C`;
  $("bat-t").title = s.battery_temp_c == null
    ? "The MATE3 reports a battery temperature only from a sensor on the FLEXnet DC. " +
      "A sensor (RTS) plugged into the inverter or charge controller still compensates " +
      "their charging, but the MATE3 does not pass its reading on."
    : "";
  $("bat-kind").textContent = `${(bat.chemistry || "").replace(/Battery$/, "").replace(/([a-z])([A-Z])/g, "$1 $2")}, ${bat.nominal_v || "?"} V ${bat.capacity_ah || "?"} Ah`;

  const devs = Object.values(st.devices || {});
  const ccs = devs.filter((d) => d.kind === "charge_controller");
  const invs = devs.filter((d) => d.kind === "inverter");
  $("solar-w").textContent = num(s.solar_w);
  $("pv").textContent = ccs.length ? `${fmtW(s.pv_w)} at ${ccs.map((c) => c.pv_v + " V").join(", ")}` : "no charge controller";
  $("pv-kwh").textContent = ccs.length ? ccs.reduce((a, c) => a + c.daily_kwh, 0).toFixed(1) + " kWh" : "–";
  $("cc-mode").textContent = ccs.map((c) => c.mode_name).join(", ") || "–";
  $("pv-rated").textContent = st.limits.pv_rated_w ? fmtW(st.limits.pv_rated_w) : "not set";

  const src = s.ac_source === "grid" ? "Grid" : "Generator";
  $("gen-title").textContent = src;
  SERIES[2].name = src;
  $("gen-w").textContent = num(s.ac_input_w);
  $("gen-state").textContent = (s.ac_input_w || 0) > 50 ? (src === "Grid" ? "importing" : "running") : (src === "Grid" ? "not importing" : "off");
  $("charger-w").textContent = fmtW(s.charger_w);
  $("ac-mode").textContent = invs.map((i) => i.ac_mode).join(", ") || "–";

  $("load-w").textContent = num(s.load_w);
  $("inv-mode").textContent = invs.map((i) => i.mode_name).join(", ") || "–";
  $("load-res").textContent = s.load_res_w == null ? "–" : `±${Math.round(s.load_res_w / 2)} W` + (s.load_res_w < 20 ? " (DC shunt)" : " (AC amps)");
  const running = (st.analysis && st.analysis.running) || [];
  $("dev-count").textContent = st.analysis ? `${running.length} (guess)` : "analysing…";

  if (window.renderSystem) window.renderSystem(st);
  renderFlow(s);
  renderAlerts(st);
  renderRunning(st);
  renderTimeline(st);
}

// -- power flow ----------------------------------------------------------------
function renderFlow(s) {
  const svg = $("flow");
  svg.replaceChildren();
  const nodes = {
    gen: { x: 20, y: 20, label: SERIES[2].name, w: s.ac_input_w },
    solar: { x: 20, y: 170, label: "Solar", w: s.solar_w },
    inv: { x: 220, y: 20, label: "Inverter", w: null },
    bat: { x: 220, y: 170, label: "Battery", w: s.battery_w },
    load: { x: 420, y: 20, label: "Loads", w: s.load_w },
  };
  const invDc = (s.load_w || 0) > 0 && !(s.ac_input_w > 50) ? (s.load_w / 0.92 + 25) : -(s.charger_w || 0) * 0.9;
  const links = [
    ["solar", "bat", s.solar_w, "--s2"],
    ["gen", "inv", s.ac_input_w, "--s3"],
    ["bat", "inv", invDc, "--s4"],
    ["inv", "load", s.load_w, "--s1"],
  ];
  const c = (n, dx = 60, dy = 30) => [nodes[n].x + dx, nodes[n].y + dy];
  for (const [a, b, w, color] of links) {
    let [x1, y1] = c(a), [x2, y2] = c(b);
    if ((w || 0) < 0) [x1, y1, x2, y2] = [x2, y2, x1, y1];
    svg.appendChild(el("svg:line", { x1, y1, x2, y2, class: "link" }));
    if (Math.abs(w || 0) > 5) {
      const width = Math.min(12, 2 + Math.sqrt(Math.abs(w)) / 8);
      svg.appendChild(el("svg:line", { x1, y1, x2, y2, class: "flow", stroke: css(color), "stroke-width": width }));
    }
  }
  for (const [key, n] of Object.entries(nodes)) {
    const g = el("svg:g", { class: "node", transform: `translate(${n.x},${n.y})` });
    g.appendChild(el("svg:rect", { width: 120, height: 60, rx: 8 }));
    g.appendChild(el("svg:text", { x: 60, y: 24, "text-anchor": "middle", class: "lbl" }, n.label));
    let v = key === "inv" ? (lastState && Object.values(lastState.devices || {}).find((d) => d.kind === "inverter") || {}).mode_name || "" : fmtW(n.w == null ? null : Math.abs(n.w));
    if (key === "bat" && n.w != null) v += n.w >= 0 ? " in" : " out";
    g.appendChild(el("svg:text", { x: 60, y: 44, "text-anchor": "middle", class: "val" }, v));
    svg.appendChild(g);
  }
}

// -- alerts ----------------------------------------------------------------------
const ICON = { critical: "!", serious: "!", warning: "!", info: "i" };
function alertItem(a, cleared) {
  const li = el("li", { class: a.severity });
  li.appendChild(el("span", { class: "icon", "aria-hidden": "true" }, ICON[a.severity]));
  const body = el("div");
  body.appendChild(el("div", { class: "sev" }, a.severity));
  body.appendChild(el("div", { class: "title" }, a.title));
  body.appendChild(el("div", { class: "detail" }, a.detail));
  li.appendChild(body);
  li.appendChild(el("span", { class: "since" }, cleared ? `${hhmm(a.since)}–${hhmm(a.cleared)}` : `since ${hhmm(a.since)}`));
  return li;
}
function renderAlerts(st) {
  const ul = $("alerts");
  ul.replaceChildren();
  const list = st.alerts || [];
  if (!list.length) ul.appendChild(el("li", { class: "none" }, "No alerts. Everything reported is within limits."));
  list.forEach((a) => ul.appendChild(alertItem(a, false)));
  if (st.analysis_error) ul.appendChild(alertItem({ severity: "warning", title: "Load analysis failed", detail: st.analysis_error, since: st.now }, false));
  const n = list.filter((a) => a.severity !== "info").length;
  const cnt = $("alert-count");
  cnt.textContent = n;
  cnt.className = "count " + (list.some((a) => a.severity === "critical") ? "critical" : n ? "warning" : "");
  const h = $("alert-history");
  h.replaceChildren();
  (st.alert_history || []).slice(0, 20).forEach((a) => h.appendChild(alertItem(a, true)));
  if (!(st.alert_history || []).length) h.appendChild(el("li", { class: "none" }, "None yet."));
}

// -- running devices ---------------------------------------------------------------
function renderRunning(st) {
  const ul = $("running");
  ul.replaceChildren();
  const a = st.analysis;
  if (!a) { ul.appendChild(el("li", { class: "muted" }, "Collecting data for the first analysis…")); return; }
  for (const r of a.running) {
    const li = el("li");
    const name = el("div");
    name.appendChild(el("div", { class: "name" }, r.id));
    name.appendChild(el("div", { class: "cls" }, `${r.sumo_class} · ${r.state.replace("_", " ")} · since ${hhmm(r.since)}`));
    li.appendChild(name);
    li.appendChild(el("div", { class: "w" }, `~${fmtW(r.watts)}`));
    const conf = el("div", { class: "conf", title: "confidence" });
    const bar = el("div", { class: "bar" });
    const fill = el("div");
    fill.style.width = Math.round((r.confidence || 0) * 100) + "%";
    bar.appendChild(fill);
    conf.appendChild(bar);
    conf.appendChild(el("span", {}, r.confidence == null ? "–" : Math.round(r.confidence * 100) + "%"));
    li.appendChild(conf);
    ul.appendChild(li);
  }
  if (!a.running.length) ul.appendChild(el("li", { class: "muted" }, "No listed device seems to be on."));
  const notes = [`Analysed the last ${a.window_h} h (${a.segments} steady stretches), at ${hhmmss(a.t)}.`];
  notes.push(a.calibrated ? "Confidences are calibrated for this equipment list." : "Confidences are not calibrated: run 'python -m loadid calibrate'.");
  (a.notes || []).forEach((n) => notes.push(n));
  $("analysis-note").textContent = notes.join(" ");
}

// -- device timeline -----------------------------------------------------------------
function confColor(c) {
  return css(c < 0.25 ? "--seq-1" : c < 0.5 ? "--seq-2" : c < 0.75 ? "--seq-3" : "--seq-4");
}
function renderTimeline(st) {
  const box = $("timeline");
  box.replaceChildren();
  const a = st.analysis;
  if (!a) return;
  const ids = [...new Set(a.activities.map((x) => x.device))];
  const W = box.clientWidth || 600, rowH = 18, left = 130, right = 10, top = 4;
  const H = top + ids.length * rowH + 22;
  const t1 = a.t, t0 = t1 - a.window_h * 3600;
  const x = (t) => left + ((t - t0) / (t1 - t0)) * (W - left - right);
  const svg = el("svg:svg", { viewBox: `0 0 ${W} ${H}`, height: H });
  ids.forEach((id, i) => {
    const y = top + i * rowH;
    svg.appendChild(el("svg:text", { x: left - 6, y: y + 12, "text-anchor": "end", class: "rowlabel" }, id));
    svg.appendChild(el("svg:line", { x1: left, x2: W - right, y1: y + rowH - 1, y2: y + rowH - 1, class: "gridline" }));
  });
  for (const act of a.activities) {
    const i = ids.indexOf(act.device);
    const xs = x(Math.max(act.start, t0)), xe = x(act.end);
    const r = el("svg:rect", { x: xs, y: top + i * rowH + 3, width: Math.max(2, xe - xs), height: rowH - 7,
                               class: "bar", fill: confColor(act.confidence), tabindex: 0 });
    const tip = () => [`${act.device}`, `${hhmmss(act.start)}–${hhmmss(act.end)}`,
                       `confidence ${Math.round(act.confidence * 100)}%`,
                       Object.entries(act.states).map(([k, v]) => `${k.replace("_", " ")} ${Math.round(v / 60)} min`).join(", ")];
    r.addEventListener("pointermove", (e) => showTip(e.clientX, e.clientY, tip().map((t) => [null, t])));
    r.addEventListener("focus", (e) => { const b = r.getBoundingClientRect(); showTip(b.left, b.top, tip().map((t) => [null, t])); });
    r.addEventListener("pointerleave", hideTip);
    r.addEventListener("blur", hideTip);
    svg.appendChild(r);
  }
  const ticks = timeTicks(t0, t1, 6);
  for (const t of ticks) svg.appendChild(el("svg:text", { x: x(t), y: H - 6, "text-anchor": "middle", class: "rowlabel" }, hhmm(t)));
  box.appendChild(svg);
}

// -- charts ----------------------------------------------------------------------------
function niceTicks(lo, hi, n) {
  const span = hi - lo || 1, step0 = span / n, mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => span / s <= n) || 10 * mag;
  const out = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(6));
  return out;
}
function timeTicks(t0, t1, n) {
  const steps = [600, 900, 1800, 3600, 7200, 10800, 21600];
  const step = steps.find((s) => (t1 - t0) / s <= n) || 21600;
  const out = [];
  for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) out.push(t);
  return out;
}
function lineChart(box, rows, series, opts = {}) {
  box.replaceChildren();
  if (!rows.length) { box.appendChild(el("p", { class: "muted" }, "No data yet.")); return; }
  const W = box.clientWidth || 600, H = box.clientHeight || 200;
  // On a narrow screen the end labels give only the value (the legend above
  // names the series), so the plot keeps most of the width.
  const narrow = W < 560;
  const m = { l: 52, r: narrow ? 62 : 120, t: 8, b: 22 };
  const t0 = rows[0].t, t1 = rows[rows.length - 1].t || t0 + 1;
  let lo = opts.min ?? Infinity, hi = opts.max ?? -Infinity;
  if (opts.min == null || opts.max == null) {
    for (const r of rows) for (const s of series) { const v = r[s.key]; if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }
    lo = Math.min(lo, 0); hi = Math.max(hi, 1);
  }
  const ticks = niceTicks(lo, hi, 5);
  lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]);
  const x = (t) => m.l + ((t - t0) / (t1 - t0 || 1)) * (W - m.l - m.r);
  const y = (v) => m.t + (1 - (v - lo) / (hi - lo || 1)) * (H - m.t - m.b);
  const svg = el("svg:svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": opts.label || "chart" });
  for (const v of ticks) {
    svg.appendChild(el("svg:line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: v === 0 ? "baseline" : "gridline" }));
    svg.appendChild(el("svg:text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end", class: "tick" }, opts.fmt ? opts.fmt(v) : tickW(v)));
  }
  for (const t of timeTicks(t0, t1, Math.max(2, Math.min(6, Math.floor((W - m.l - m.r) / 64)))))
    svg.appendChild(el("svg:text", { x: x(t), y: H - 6, "text-anchor": "middle", class: "tick" }, hhmm(t)));
  const ends = [];
  for (const s of series) {
    let d = "", pen = false;
    for (const r of rows) {
      const v = r[s.key];
      if (v == null) { pen = false; continue; }
      d += (pen ? "L" : "M") + x(r.t).toFixed(1) + "," + y(v).toFixed(1);
      pen = true;
    }
    if (!d) continue;
    svg.appendChild(el("svg:path", { d, class: "series", stroke: css(s.color) }));
    const last = [...rows].reverse().find((r) => r[s.key] != null);
    if (last) ends.push({ s, y: y(last[s.key]), v: last[s.key] });
  }
  // Direct end labels, nudged apart so they never overlap.
  ends.sort((a, b) => a.y - b.y);
  for (let i = 1; i < ends.length; i++) if (ends[i].y - ends[i - 1].y < 13) ends[i].y = ends[i - 1].y + 13;
  for (const e of ends)
    svg.appendChild(el("svg:text", { x: W - m.r + 6, y: e.y + 4, class: "endlabel" }, `${narrow ? "" : e.s.name + " "}${opts.fmt ? opts.fmt(e.v) : fmtW(e.v)}`));
  // Crosshair + one tooltip for every series.
  const cross = el("svg:line", { y1: m.t, y2: H - m.b, class: "crosshair", visibility: "hidden" });
  svg.appendChild(cross);
  const hit = el("svg:rect", { x: m.l, y: 0, width: W - m.l - m.r, height: H, fill: "transparent" });
  hit.addEventListener("pointermove", (e) => {
    const b = svg.getBoundingClientRect();
    const px = ((e.clientX - b.left) / b.width) * W;
    const t = t0 + ((px - m.l) / (W - m.l - m.r)) * (t1 - t0);
    let best = rows[0];
    for (const r of rows) if (Math.abs(r.t - t) < Math.abs(best.t - t)) best = r;
    cross.setAttribute("x1", x(best.t)); cross.setAttribute("x2", x(best.t));
    cross.setAttribute("visibility", "visible");
    showTip(e.clientX, e.clientY, [[null, hhmm(best.t)], ...series.map((s) => [s, best[s.key] == null ? "–" : (opts.fmt ? opts.fmt(best[s.key]) : fmtW(best[s.key]))])]);
  });
  hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); hideTip(); });
  svg.appendChild(hit);
  box.appendChild(svg);
}
function renderCharts() {
  const legend = $("power-legend");
  legend.replaceChildren();
  for (const s of SERIES) {
    const span = el("span");
    const key = el("i");
    key.style.background = css(s.color);
    span.appendChild(key);
    span.appendChild(document.createTextNode(s.name));
    legend.appendChild(span);
  }
  lineChart($("power-chart"), historyRows, SERIES, { label: "Power over time" });
  lineChart($("soc-chart"), historyRows, [{ key: "soc", name: "State of charge", color: "--s4" }],
            { min: 0, max: 100, fmt: (v) => Math.round(v) + "%", label: "State of charge over time" });
  renderTable();
}
function renderTable() {
  const wrap = $("power-table");
  wrap.replaceChildren();
  const table = el("table");
  const head = el("tr");
  ["Time", ...SERIES.map((s) => s.name + " (W)"), "SOC (%)", "Battery (V)"].forEach((h) => head.appendChild(el("th", {}, h)));
  table.appendChild(head);
  const step = Math.max(1, Math.floor(historyRows.length / 60));
  for (let i = historyRows.length - 1; i >= 0; i -= step) {
    const r = historyRows[i];
    const tr = el("tr");
    tr.appendChild(el("td", {}, hhmm(r.t)));
    SERIES.forEach((s) => tr.appendChild(el("td", {}, num(r[s.key]))));
    tr.appendChild(el("td", {}, r.soc == null ? "–" : Math.round(r.soc)));
    tr.appendChild(el("td", {}, r.battery_v == null ? "–" : r.battery_v.toFixed(1)));
    table.appendChild(tr);
  }
  wrap.appendChild(table);
}

// -- tooltip ------------------------------------------------------------------------------
function showTip(cx, cy, rows) {
  const tip = $("tooltip");
  tip.replaceChildren();
  rows.forEach(([s, text], i) => {
    if (!s) { tip.appendChild(el("div", { class: i === 0 ? "when" : "" }, text)); return; }
    const row = el("div", { class: "row" });
    const key = el("span", { class: "key" });
    key.style.background = css(s.color);
    row.appendChild(key);
    row.appendChild(el("span", {}, s.name));
    row.appendChild(el("b", {}, text));
    tip.appendChild(row);
  });
  tip.hidden = false;
  const w = tip.offsetWidth;
  tip.style.left = Math.min(window.innerWidth - w - 8, cx + 14) + "px";
  tip.style.top = cy + 14 + "px";
}
function hideTip() { $("tooltip").hidden = true; }

// -- equipment editor -----------------------------------------------------------------------
let editCfg = null;
function field(label, value, attrs = {}, onInput) {
  const l = el("label", {}, label);
  const i = el("input", { value: value ?? "", ...attrs });
  i.addEventListener("input", () => onInput(attrs.type === "number" ? (i.value === "" ? null : +i.value) : i.value));
  l.appendChild(i);
  return l;
}
function choice(label, value, opts, onChange) {
  const l = el("label", {}, label);
  const s = el("select");
  for (const o of opts) { const op = el("option", { value: o }, o); if (o === value) op.selected = true; s.appendChild(op); }
  s.addEventListener("change", () => onChange(s.value));
  l.appendChild(s);
  return l;
}
function delButton(onClick) {
  const b = el("button", { type: "button", class: "del" }, "Remove");
  b.addEventListener("click", onClick);
  return b;
}
function listEditor(box, arr, build) {
  box.replaceChildren();
  arr.forEach((item, idx) => {
    const row = el("div", { class: "row" });
    build(item).forEach((n) => row.appendChild(n));
    row.appendChild(delButton(() => { arr.splice(idx, 1); listEditor(box, arr, build); }));
    box.appendChild(row);
  });
  if (!arr.length) box.appendChild(el("p", { class: "muted small" }, "None."));
}
function set(obj, key) { return (v) => { obj[key] = v; }; }

// When a SUO-KIF description is in use, the tab shows the equipment and loads
// the monitor took from it, read-only; only the alert thresholds can be edited,
// and saving writes just those into the JSON file (rawCfg) as it is.
let rawCfg = null, fromKif = false;
const clone = (x) => JSON.parse(JSON.stringify(x));
async function loadEditor() {
  if (!options) options = await (await fetch("/api/options")).json();
  if (!lastState) { try { lastState = await (await fetch("/api/state")).json(); } catch (e) { /* keep the JSON list */ } }
  rawCfg = await (await fetch("/api/config")).json();
  fromKif = !!(lastState && (lastState.site_description || {}).source === "kif");
  editCfg = clone(rawCfg);
  if (fromKif) {
    editCfg.equipment = clone(lastState.equipment || {});
    editCfg.loads = clone(lastState.loads || []);
    editCfg.site = lastState.site;
  }
  editCfg.equipment = editCfg.equipment || {};
  const eq = editCfg.equipment;
  for (const k of ["pv_arrays", "charge_controllers", "inverters"]) eq[k] = eq[k] || [];
  editCfg.loads = editCfg.loads || [];
  editCfg.alerts = editCfg.alerts || {};
  const f = $("equip-form");
  f.site.value = REDACT ? "MySystem" : (editCfg.site || "");
  f.site.oninput = () => { editCfg.site = f.site.value; };
  drawEditor();
}
function drawEditor() {
  const eq = editCfg.equipment;
  const pvB = (a) => [field("Id", a.id, {}, set(a, "id")), field("Panels", a.panels, { type: "number", min: 0 }, set(a, "panels")),
    field("Watts per panel", a.panel_w, { type: "number", min: 0 }, set(a, "panel_w")), field("Charge controller", a.controller, {}, set(a, "controller"))];
  const ccB = (c) => [field("Id", c.id, {}, set(c, "id")), choice("Model", c.model, options.controller_models, set(c, "model")),
    field("HUB port", c.port, { type: "number", min: 0, max: 10 }, set(c, "port"))];
  const invB = (i) => [field("Id", i.id, {}, set(i, "id")), choice("Model", i.model, options.inverter_models, set(i, "model")),
    field("HUB port", i.port, { type: "number", min: 0, max: 10 }, set(i, "port")),
    field("Rated W", i.rated_w, { type: "number", min: 0 }, set(i, "rated_w")),
    choice("AC input", i.ac_input || "grid", ["grid", "generator"], set(i, "ac_input"))];
  listEditor($("ed-pv"), eq.pv_arrays, pvB);
  listEditor($("ed-cc"), eq.charge_controllers, ccB);
  listEditor($("ed-inv"), eq.inverters, invB);

  const bat = eq.battery = eq.battery || {};
  const bb = $("ed-bat"); bb.replaceChildren();
  [field("Id", bat.id, {}, set(bat, "id")), choice("Chemistry", bat.chemistry, options.chemistries, set(bat, "chemistry")),
   field("Nominal V", bat.nominal_v, { type: "number" }, set(bat, "nominal_v")),
   field("Capacity Ah", bat.capacity_ah, { type: "number" }, set(bat, "capacity_ah")),
   field("Cells in series", bat.cells_in_series, { type: "number", placeholder: "from nominal V" }, set(bat, "cells_in_series")),
   field("Min V per cell", bat.min_cell_v, { type: "number", step: "0.01", placeholder: "by chemistry" }, set(bat, "min_cell_v")),
   field("Max V per cell", bat.max_cell_v, { type: "number", step: "0.01", placeholder: "by chemistry" }, set(bat, "max_cell_v"))].forEach((n) => bb.appendChild(n));

  const gb = $("ed-gen"); gb.replaceChildren();
  const genOn = el("label", {}, "Has a generator");
  const gc = el("input", { type: "checkbox" }); gc.checked = !!eq.generator;
  gc.addEventListener("change", () => { eq.generator = gc.checked ? { id: "Generator", rated_w: 5000 } : null; drawEditor(); });
  genOn.appendChild(gc); gb.appendChild(genOn);
  if (eq.generator) [field("Id", eq.generator.id, {}, set(eq.generator, "id")),
    field("Rated W", eq.generator.rated_w, { type: "number" }, set(eq.generator, "rated_w"))].forEach((n) => gb.appendChild(n));

  const mb = $("ed-mon"); mb.replaceChildren();
  const monOn = el("label", {}, "Has a FLEXnet DC");
  const mc = el("input", { type: "checkbox" }); mc.checked = !!eq.battery_monitor;
  mc.addEventListener("change", () => { eq.battery_monitor = mc.checked ? { id: "FNDC", port: 2, shunts: { A: "inverter", B: "charge_controller", C: "none" } } : null; drawEditor(); });
  monOn.appendChild(mc); mb.appendChild(monOn);
  if (eq.battery_monitor) {
    const mon = eq.battery_monitor; mon.shunts = mon.shunts || {};
    [field("Id", mon.id, {}, set(mon, "id")), field("HUB port", mon.port, { type: "number", min: 0, max: 10 }, set(mon, "port")),
     ...["A", "B", "C"].map((n) => choice(`Shunt ${n} measures`, mon.shunts[n] || "none", options.shunt_roles, (v) => { mon.shunts[n] = v; }))]
      .forEach((n) => mb.appendChild(n));
  }

  const classes = options.profiles.map((p) => p.sumo_class);
  const loadB = (d) => {
    d.states = d.states || {};
    // A class with no profile (a load known from its own power ranges) shows
    // its own class and states rather than the first profile in the list.
    const stated = { sumo_class: d.sumo_class, states: Object.entries(d.states).map(([name, w]) => ({ name, w })) };
    const prof = options.profiles.find((p) => p.sumo_class === d.sumo_class)
      || (stated.states.length ? stated : options.profiles[0]);
    const kinds = classes.includes(d.sumo_class) ? classes : [d.sumo_class, ...classes];
    const states = el("div", { class: "states" });
    for (const s of prof.states) {
      const cur = d.states[s.name] || [];
      const upd = (i) => (v) => {
        const pair = d.states[s.name] || [s.w[0], s.w[1]];
        pair[i] = v; d.states[s.name] = pair;
        if (pair[0] == null && pair[1] == null) delete d.states[s.name];
      };
      states.appendChild(field(`${s.name.replace("_", " ")} min W`, cur[0], { type: "number", placeholder: s.w[0] }, upd(0)));
      states.appendChild(field(`max W`, cur[1], { type: "number", placeholder: s.w[1] }, upd(1)));
    }
    return [field("Id", d.id, { pattern: "[A-Za-z][A-Za-z0-9_-]*" }, set(d, "id")),
            choice("Kind (SUMO class)", d.sumo_class, kinds, (v) => { d.sumo_class = v; d.states = {}; drawEditor(); }),
            field("Label", d.label, {}, set(d, "label")), states];
  };
  listEditor($("ed-loads"), editCfg.loads, loadB);

  const al = editCfg.alerts; const ab = $("ed-alerts"); ab.replaceChildren();
  [field("Warn below SOC %", al.soc_warning, { type: "number" }, set(al, "soc_warning")),
   field("Critical below SOC %", al.soc_critical, { type: "number" }, set(al, "soc_critical")),
   field("Data stale after s", al.stale_s, { type: "number", placeholder: 15 }, set(al, "stale_s")),
   field("Unrecognized load W", al.unexplained_w, { type: "number", placeholder: 300 }, set(al, "unexplained_w"))].forEach((n) => ab.appendChild(n));
  lockEditor();
}
function lockEditor() {
  const form = $("equip-form");
  form.querySelectorAll("input, select, button").forEach((x) => {
    const editable = x.closest("#ed-alerts") || x.type === "submit";
    x.disabled = fromKif && !editable;
  });
  form.querySelectorAll("[data-add], button.del").forEach((b) => { b.hidden = fromKif; });
  form.querySelector('button[type="submit"]').textContent = fromKif ? "Save alert thresholds" : "Save equipment";
}
document.querySelectorAll("[data-add]").forEach((b) => b.addEventListener("click", () => {
  const eq = editCfg.equipment;
  const add = {
    pv: () => eq.pv_arrays.push({ id: `Array${eq.pv_arrays.length + 1}`, panels: 10, panel_w: 400 }),
    cc: () => eq.charge_controllers.push({ id: `CC${eq.charge_controllers.length + 1}`, model: "OutBackFLEXmax", port: 3 }),
    inv: () => eq.inverters.push({ id: `Inverter${eq.inverters.length + 1}`, model: "OutBackFXRInverter", port: 1, rated_w: 3000, ac_input: "grid" }),
    load: () => editCfg.loads.push({ id: `Device${editCfg.loads.length + 1}`, sumo_class: "Refrigerator" }),
  };
  add[b.dataset.add]();
  drawEditor();
}));
$("equip-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const msg = $("save-msg");
  // Drop empty values so the server's defaults apply.  With a SUO-KIF
  // description in use, only the thresholds change in the JSON file.
  const source = fromKif ? { ...clone(rawCfg), alerts: editCfg.alerts } : editCfg;
  const clean = JSON.parse(JSON.stringify(source, (k, v) => (v === null || v === "") && k !== "generator" && k !== "battery_monitor" ? undefined : v));
  const r = await fetch("/api/config", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(clean) });
  const out = await r.json();
  msg.className = out.ok ? "" : "err";
  msg.textContent = !out.ok ? `Not saved: ${out.error}`
    : fromKif ? "Saved the alert thresholds. The equipment and loads still come from the SUO-KIF description."
    : "Saved. The monitor now uses this equipment list (re-run calibration if you changed the devices).";
  if (out.ok) rawCfg = clone(source);
});
