"use strict";
// History tab: energy generated and consumed, and state of charge, over a
// selectable day, week, month or year (from /api/energy).  Uses the helpers
// of app.js ($, el, css, niceTicks, showTip, hideTip).

let hPeriod = "day", hEnd = null, hData = null;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function kwhs(x) { return x == null ? "–" : x >= 100 ? `${Math.round(x)} kWh` : `${x.toFixed(x >= 10 ? 1 : 2)} kWh`; }
function sourceName(d) { return (d && d.totals.grid_kwh > d.totals.generator_kwh) ? "Grid" : "Generator"; }
function hSeries(d) {
  const src = sourceName(d);
  return [
    { key: "solar_kwh", name: "Solar", color: "--s2", stack: "gen" },
    { key: src === "Grid" ? "grid_kwh" : "generator_kwh", name: src, color: "--s3", stack: "gen" },
    { key: "load_kwh", name: "Consumption", color: "--s1", stack: "use" },
  ];
}
function barLabel(b, period) {
  const d = new Date(b.t * 1000);
  if (period === "day") return `${String(d.getUTCHours()).padStart(2, "0")}:00`;
  if (period === "week") return `${DAYS[d.getUTCDay()]} ${d.getUTCDate()}`;
  if (period === "month") return `${d.getUTCDate()}`;
  return MONTHS[d.getUTCMonth()];
}
function barTitle(b, period) {
  const d = new Date(b.t * 1000);
  if (period === "day") return `${d.toISOString().slice(0, 10)} ${barLabel(b, period)}–${String((d.getUTCHours() + 1) % 24).padStart(2, "0")}:00`;
  if (period === "year") return `${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`;
  return `${DAYS[d.getUTCDay()]} ${d.toISOString().slice(0, 10)}`;
}

window.loadHistory = async function () {
  const q = `/api/energy?period=${hPeriod}` + (hEnd != null ? `&end=${hEnd}` : "");
  const r = await fetch(q);
  if (!r.ok) { $("h-label").textContent = "No history file"; return; }
  hData = await r.json();
  renderHistory();
};

document.querySelectorAll("[data-period]").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("[data-period]").forEach((x) => x.setAttribute("aria-pressed", x === b));
  hPeriod = b.dataset.period;
  window.loadHistory();
}));
$("h-prev").addEventListener("click", () => { if (hData) { hEnd = hData.t0 - 1; window.loadHistory(); } });
$("h-next").addEventListener("click", () => {
  if (!hData) return;
  const last = hData.span.last;
  hEnd = last != null && hData.t1 > last ? null : hData.t1;
  window.loadHistory();
});
window.addEventListener("resize", () => { if (hData && !$("history").hidden) renderHistory(); });

function renderHistory() {
  const d = hData, t = d.totals;
  $("h-label").textContent = d.label;
  const last = d.span.last;
  $("h-next").disabled = last == null || d.t1 > last;
  $("h-prev").disabled = d.span.first == null || d.t0 <= d.span.first;
  const src = sourceName(d);
  $("h-gen").textContent = kwhs(t.generation_kwh);
  $("h-gen-d").textContent = `solar ${kwhs(t.solar_kwh)} · ${src.toLowerCase()} ${kwhs(src === "Grid" ? t.grid_kwh : t.generator_kwh)}`;
  $("h-load").textContent = kwhs(t.consumption_kwh);
  $("h-load-d").textContent = "used by the loads";
  $("h-bat").textContent = `${kwhs(t.bat_in_kwh)} in`;
  $("h-bat-d").textContent = `${kwhs(t.bat_out_kwh)} out`;
  $("h-share").textContent = t.solar_share == null ? "–" : `${Math.round(t.solar_share * 100)}%`;
  const sim = $("h-sim");
  sim.hidden = !d.simulated_buckets;
  sim.textContent = "This period includes simulated history, written by the demo so the charts have something to show. A real system's history starts when the monitor first receives its data (or from SD-card logs replayed with --replay).";
  const series = hSeries(d);
  const legend = $("h-legend");
  legend.replaceChildren();
  for (const s of series) {
    const span = el("span"), key = el("i");
    key.style.background = css(s.color); key.style.height = "10px"; key.style.width = "10px"; key.style.borderRadius = "2px";
    span.appendChild(key); span.appendChild(document.createTextNode(s.name)); legend.appendChild(span);
  }
  energyChart($("h-energy"), d, series);
  socChart($("h-soc"), d);
  historyTable(d, series);
}

function energyChart(box, d, series) {
  box.replaceChildren();
  const bars = d.bars;
  if (!bars.some((b) => b.coverage > 0)) { box.appendChild(el("p", { class: "muted" }, "No data for this period.")); return; }
  const W = box.clientWidth || 700, H = box.clientHeight || 240, m = { l: 56, r: 12, t: 10, b: 24 };
  const gen = series.filter((s) => s.stack === "gen"), use = series.filter((s) => s.stack === "use");
  const hi = Math.max(0.001, ...bars.map((b) => Math.max(gen.reduce((a, s) => a + b[s.key], 0), use.reduce((a, s) => a + b[s.key], 0))));
  const ticks = niceTicks(0, hi, 4);
  const step = ticks.length > 1 ? ticks[1] - ticks[0] : hi;
  while (ticks[ticks.length - 1] < hi) ticks.push(+(ticks[ticks.length - 1] + step).toFixed(6));   // the top tick covers the tallest bar
  const top = ticks[ticks.length - 1];
  const y = (v) => m.t + (1 - v / top) * (H - m.t - m.b);
  const slot = (W - m.l - m.r) / bars.length;
  const bw = Math.max(2, Math.min(18, (slot - 6) / 2));
  const svg = el("svg:svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Energy generated and consumed, ${d.label}` });
  for (const v of ticks) {
    svg.appendChild(el("svg:line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: v === 0 ? "baseline" : "gridline" }));
    svg.appendChild(el("svg:text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end", class: "tick" }, `${+v.toFixed(2)} kWh`));
  }
  const every = Math.ceil(bars.length / Math.max(1, Math.floor((W - m.l - m.r) / 44)));
  bars.forEach((b, i) => {
    const cx = m.l + slot * (i + 0.5);
    const stackAt = (list, x) => {
      let acc = 0;
      list.forEach((s, k) => {
        const v = b[s.key];
        if (v <= 0) return;
        const y1 = y(acc + v), y0 = y(acc);
        // 2 px surface gap between stacked segments; rounded top only on the last.
        const h = Math.max(0, y0 - y1 - (acc > 0 ? 2 : 0));
        svg.appendChild(el("svg:rect", { x, y: y1, width: bw, height: h, rx: k === list.length - 1 || acc + v >= list.reduce((a, s2) => a + b[s2.key], 0) ? 2 : 0,
                                         fill: css(s.color), class: "hbar" }));
        acc += v;
      });
    };
    stackAt(gen, cx - bw - 1);
    stackAt(use, cx + 1);
    if (i % every === 0)
      svg.appendChild(el("svg:text", { x: cx, y: H - 6, "text-anchor": "middle", class: "tick" }, barLabel(b, d.period)));
    const hit = el("svg:rect", { x: m.l + slot * i, y: m.t, width: slot, height: H - m.t - m.b, fill: "transparent", tabindex: 0 });
    const tip = () => [[null, barTitle(b, d.period)],
      ...series.map((s) => [s, kwhs(b[s.key])]),
      [null, `battery in ${kwhs(b.bat_in_kwh)}, out ${kwhs(b.bat_out_kwh)}`],
      ...(b.coverage < 0.95 ? [[null, `data for ${Math.round(b.coverage * 100)}% of the time`]] : [])];
    hit.addEventListener("pointermove", (e) => showTip(e.clientX, e.clientY, tip()));
    hit.addEventListener("focus", () => { const r = hit.getBoundingClientRect(); showTip(r.left, r.top, tip()); });
    hit.addEventListener("pointerleave", hideTip);
    hit.addEventListener("blur", hideTip);
    svg.appendChild(hit);
  });
  box.appendChild(svg);
}

function socChart(box, d) {
  box.replaceChildren();
  const pts = d.soc;
  if (!pts.length) { box.appendChild(el("p", { class: "muted" }, "No state of charge for this period.")); return; }
  const W = box.clientWidth || 700, H = box.clientHeight || 110, m = { l: 56, r: 12, t: 6, b: 20 };
  const x = (t) => m.l + ((t - d.t0) / (d.t1 - d.t0)) * (W - m.l - m.r);
  const y = (v) => m.t + (1 - v / 100) * (H - m.t - m.b);
  const svg = el("svg:svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `State of charge, ${d.label}` });
  for (const v of [0, 50, 100]) {
    svg.appendChild(el("svg:line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: v === 0 ? "baseline" : "gridline" }));
    svg.appendChild(el("svg:text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end", class: "tick" }, `${v}%`));
  }
  // Break the line and band where data is missing.
  const step = pts.length > 1 ? Math.min(...pts.slice(1).map((p, i) => p.t - pts[i].t)) : 1;
  const runs = [[]];
  pts.forEach((p, i) => { if (i && p.t - pts[i - 1].t > step * 1.5) runs.push([]); runs[runs.length - 1].push(p); });
  for (const run of runs) {
    const band = run.map((p) => `${x(p.t).toFixed(1)},${y(p.max).toFixed(1)}`).join(" L") + " L" +
      [...run].reverse().map((p) => `${x(p.t).toFixed(1)},${y(p.min).toFixed(1)}`).join(" L");
    svg.appendChild(el("svg:path", { d: "M" + band + " Z", class: "socband" }));
    svg.appendChild(el("svg:path", { d: "M" + run.map((p) => `${x(p.t).toFixed(1)},${y(p.avg).toFixed(1)}`).join(" L"), class: "series", stroke: css("--s4") }));
  }
  const cross = el("svg:line", { y1: m.t, y2: H - m.b, class: "crosshair", visibility: "hidden" });
  svg.appendChild(cross);
  const hit = el("svg:rect", { x: m.l, y: 0, width: W - m.l - m.r, height: H, fill: "transparent" });
  hit.addEventListener("pointermove", (e) => {
    const b = svg.getBoundingClientRect();
    const t = d.t0 + (((e.clientX - b.left) / b.width) * W - m.l) / (W - m.l - m.r) * (d.t1 - d.t0);
    let best = pts[0];
    for (const p of pts) if (Math.abs(p.t - t) < Math.abs(best.t - t)) best = p;
    cross.setAttribute("x1", x(best.t)); cross.setAttribute("x2", x(best.t)); cross.setAttribute("visibility", "visible");
    const when = new Date(best.t * 1000).toISOString().slice(0, 16).replace("T", " ");
    showTip(e.clientX, e.clientY, [[null, when], [{ name: "State of charge", color: "--s4" }, `${best.avg}% (${best.min}–${best.max}%)`]]);
  });
  hit.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); hideTip(); });
  svg.appendChild(hit);
  box.appendChild(svg);
}

function historyTable(d, series) {
  const wrap = $("h-table");
  wrap.replaceChildren();
  const t = el("table"), head = el("tr");
  ["Interval", ...series.map((s) => `${s.name} (kWh)`), "Battery in (kWh)", "Battery out (kWh)", "Data"].forEach((h) => head.appendChild(el("th", {}, h)));
  t.appendChild(head);
  for (const b of d.bars) {
    const tr = el("tr");
    [barTitle(b, d.period), ...series.map((s) => b[s.key].toFixed(2)), b.bat_in_kwh.toFixed(2), b.bat_out_kwh.toFixed(2),
     `${Math.round(b.coverage * 100)}%`].forEach((v) => tr.appendChild(el("td", {}, v)));
    t.appendChild(tr);
  }
  wrap.appendChild(t);
}
