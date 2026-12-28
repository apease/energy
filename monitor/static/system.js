"use strict";
// System view: a diagram of the site's hardware with live values, today's
// energy, configuration checks, and the SUO-KIF site statements editor.
// Uses the helpers of app.js ($, el, css, fmtW, num, hhmm, showTip, hideTip).

const STATUS = {
  ok: { word: "OK", color: "--good", icon: "✓" },
  warning: { word: "Warning", color: "--warning", icon: "!" },
  fault: { word: "Fault", color: "--critical", icon: "!" },
  check: { word: "Check description", color: "--serious", icon: "?" },
  nodata: { word: "No data", color: "--muted", icon: "–" },
  info: { word: "", color: "--muted", icon: "" },
};
// Line drawings of the components (40 x 40), drawn with the text color.
const ICONS = {
  solar: "M6 8 L34 8 L30 26 L2 26 Z M13 8 L10 26 M20 8 L17 26 M27 8 L24 26 M4 14 L32 14 M3 20 L31 20 M16 26 L16 34 M10 34 L22 34",
  controller: "M7 4 H33 V36 H7 Z M11 8 H29 V17 H11 Z M21 21 L17 28 H22 L19 34 M12 32 h0 M28 32 h0",
  battery: "M4 11 H36 V34 H4 Z M9 11 V7 H15 V11 M25 11 V7 H31 V11 M9 21 H16 M12.5 17.5 V24.5 M25 21 H31",
  monitor: "M6 6 H34 V34 H6 Z M11 26 A9 9 0 0 1 29 26 M20 26 L25 18 M12 30 H28",
  inverter: "M4 6 H36 V34 H4 Z M4 34 L36 6 M8 12 H18 M8 16 H10 M12 16 H14 M16 16 H18 M21 27 q2.5 -6 5 0 q2.5 6 5 0",
  generator: "M4 13 H36 V30 H4 Z M8 13 L11 7 H29 L32 13 M14 21.5 m-5 0 a5 5 0 1 0 10 0 a5 5 0 1 0 -10 0 M24 17 H32 V23 H24 Z M9 30 v4 M31 30 v4",
  grid: "M20 3 L12 37 M20 3 L28 37 M14 29 H26 M16 21 H24 M7 11 H33 M13 37 L25 21 M27 37 L15 21 M7 11 v3 M33 11 v3",
  house: "M3 20 L20 5 L37 20 M8 16 V36 H32 V16 M17 36 V26 H23 V36 M26 21 h3 v3 h-3 Z",
  hub: "M6 6 H34 V34 H6 Z M10 10 H30 V22 H10 Z M12 28 h4 M18 28 h4 M24 28 h4",
};
function icon(name, x, y, size = 38) {
  const g = el("svg:g", { transform: `translate(${x},${y}) scale(${size / 40})`, class: "dicon", "aria-hidden": "true" });
  g.appendChild(el("svg:path", { d: ICONS[name] || ICONS.hub }));
  return g;
}
function portOf(st, item) {
  const p = (st.ports || {})[item.id];
  return p != null ? p : item.port;
}
function portText(st, item) {
  const p = portOf(st, item);
  if (p == null) return "";
  return item.port == null ? ` · HUB ${p} (matched)` : ` · HUB ${p}`;
}
function clsOf(st, id, fallback) { return pretty((st.classes || {})[id] || fallback); }
const SEV_WORD = { critical: "critical", serious: "conflict", warning: "warning", info: "note", error: "error" };

function pretty(cls) {
  // "OutBackFXRInverter" -> "OutBack FXR Inverter", "LithiumIronPhosphateBattery" -> "Lithium Iron Phosphate Battery"
  return (cls || "").replace(/([a-z])([A-Z])/g, "$1 $2").replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2")
    .replace("Out Back", "OutBack").replace("FLE Xmax", "FLEXmax").replace("FLE Xnet DC", "FLEXnet DC");
}
function label(st, id) { return ((st.site_description || {}).labels || {})[id] || id; }
function kwh(x) { return x == null ? "–" : `${x.toFixed(x < 10 ? 2 : 1)} kWh`; }

// -- summary strip ---------------------------------------------------------------------------
function renderStrip(st) {
  const s = st.snapshot || {}, e = st.energy_today || {};
  $("sx-solar").textContent = fmtW(s.solar_w);
  $("sx-solar-d").textContent = `today ${kwh(e.solar_kwh)}` + (s.pv_w != null ? ` · array ${fmtW(s.pv_w)}` : "");
  const bw = s.battery_w;
  $("sx-bat").textContent = s.soc == null ? fmtW(bw == null ? null : Math.abs(bw)) : `${s.soc}%`;
  $("sx-bat-d").textContent = (bw == null ? "–" : `${bw >= 0 ? "charging" : "discharging"} ${fmtW(Math.abs(bw))}`) +
    (s.battery_v != null ? ` · ${s.battery_v.toFixed(1)} V` : "") +
    (e.battery_in_kwh != null ? ` · today in ${kwh(e.battery_in_kwh)}, out ${kwh(e.battery_out_kwh)}` : "");
  $("sx-load").textContent = fmtW(s.load_w);
  $("sx-load-d").textContent = `today ${kwh(e.load_kwh)}`;
  const grid = s.ac_source === "grid";
  $("sx-src-name").textContent = grid ? "Grid" : "Generator";
  $("sx-src").textContent = fmtW(s.ac_input_w);
  $("sx-src-d").textContent = `today ${kwh(grid ? e.grid_kwh : e.generator_kwh)}`;
  const c = (st.conflicts || []).filter((x) => x.severity !== "info");
  const iss = ((st.site_description || {}).issues || []).filter((i) => i.severity === "error");
  $("sx-cfg").textContent = c.length ? `${c.length} conflict${c.length > 1 ? "s" : ""}` : iss.length ? `${iss.length} error${iss.length > 1 ? "s" : ""}` : "Consistent";
  $("sx-cfg-d").textContent = (st.site_description || {}).source === "kif" ? "from the SUO-KIF description" : "from the JSON equipment list";
}

// -- diagram ---------------------------------------------------------------------------------
function deviceAt(st, kind, port) { return (st.devices || {})[`${kind}:${port}`]; }

function statusOf(st, id, rec, extraFault) {
  const c = (st.conflicts || []).filter((x) => x.device === id && x.severity !== "info");
  if (rec && ((rec.errors || []).length || (rec.faults || []).length || extraFault)) return "fault";
  if (c.some((x) => x.severity === "serious")) return "check";
  if (rec && (rec.warnings || []).length) return "warning";
  if (c.length) return "check";
  if (rec === undefined) return "nodata";
  return "ok";
}

// Below this battery power (W) either way the bank counts as idle.
const BAT_IDLE_W = 25;
// full / usable / warning / critical, by the same thresholds as the alerts.
function batteryLevel(soc, lim) {
  if (soc == null) return null;
  if (soc >= 100) return "full";
  if (lim.soc_critical != null && soc < lim.soc_critical) return "critical";
  if (lim.soc_warning != null && soc < lim.soc_warning) return "warning";
  return "usable";
}

function buildModel(st) {
  const eq = st.equipment || {}, s = st.snapshot || {};
  const ccs = eq.charge_controllers || [], invs = eq.inverters || [], arrays = eq.pv_arrays || [];
  const bat = eq.battery || {}, mon = eq.battery_monitor, gen = eq.generator;
  const nodes = [], links = [];
  // Charge controllers and their arrays.
  ccs.forEach((cc, i) => {
    const r = deviceAt(st, "charge_controller", portOf(st, cc));
    nodes.push({ id: cc.id, col: 1, row: i, title: label(st, cc.id), cls: clsOf(st, cc.id, cc.model), port: portOf(st, cc), portText: portText(st, cc), icon: "controller", status: statusOf(st, cc.id, r),
      lines: r ? [`${fmtW(r.output_a * r.battery_v)} to battery`, `array ${r.pv_v} V · ${r.pv_a} A`, `${r.mode_name} · ${r.daily_kwh} kWh today`] : ["no data from this port"] });
    const mine = arrays.filter((a) => a.controller === cc.id);
    const rated = mine.reduce((t, a) => t + (a.panels || 0) * (a.panel_w || 0), 0);
    mine.forEach((a) => {
      const share = rated ? ((a.panels || 0) * (a.panel_w || 0)) / rated : 1 / mine.length;
      const w = r ? r.pv_a * r.pv_v * share : null;
      links.push({ from: a.id, to: cc.id, w, color: "--s2" });
    });
    links.push({ from: cc.id, to: bat.id || "battery", w: r ? r.output_a * r.battery_v : null, color: "--s2" });
  });
  // Arrays: next to their controller, or after the others.
  let spare = ccs.length;
  arrays.forEach((a) => {
    const ci = ccs.findIndex((c) => c.id === a.controller);
    const peers = arrays.filter((x) => x.controller === a.controller);
    const k = peers.indexOf(a);
    const rated = (a.panels || 0) * (a.panel_w || 0);
    const r = ci >= 0 ? deviceAt(st, "charge_controller", portOf(st, ccs[ci])) : null;
    nodes.push({ id: a.id, col: 0, row: ci >= 0 ? ci + k * 0.62 : spare++, title: label(st, a.id), cls: "Photovoltaic array", icon: "solar",
      status: statusOf(st, a.id, ci >= 0 ? r : undefined),
      lines: [rated ? `${a.panels} × ${a.panel_w} W = ${fmtW(rated)}` : "rating not given", r ? `${fmtW(r.pv_a * r.pv_v / peers.length)} now` : ""] , small: peers.length > 1 });
  });
  // Battery bank and monitor.  The box is tinted by its state of charge and
  // outlined by the way the current flows; its lines say both in words.
  const level = batteryLevel(s.soc, st.limits || {});
  const dir = s.battery_w == null ? null : s.battery_w > BAT_IDLE_W ? "charging" : s.battery_w < -BAT_IDLE_W ? "discharging" : "idle";
  const DIR_TEXT = { charging: "▲ charging", discharging: "▼ discharging", idle: "■ idle" };
  const eta = batteryEtaText(s.battery_eta);
  const monRec = mon ? deviceAt(st, "battery_monitor", portOf(st, mon)) : null;
  const nRows = Math.max(ccs.length, invs.length, 1);
  nodes.push({ id: bat.id || "battery", col: 2, row: (nRows - 1) / 2, title: label(st, bat.id || "Battery"), cls: pretty(bat.chemistry), icon: "battery",
    status: statusOf(st, bat.id, monRec === undefined && mon ? undefined : {}, (st.alerts || []).some((a) => a.id === "overvoltage" || a.id === "undervoltage")),
    lines: [s.soc != null ? `${s.soc}% charged` + (level ? ` · ${level}` : "") : `${bat.nominal_v || "?"} V ${bat.capacity_ah || "?"} Ah`,
            s.battery_v != null ? `${s.battery_v.toFixed(1)} V · ${dir == null ? "–" : DIR_TEXT[dir] + (dir === "idle" ? "" : " " + fmtW(Math.abs(s.battery_w)))}` : "",
            eta && eta.moving ? `${eta.label} ${eta.value}` : "",
            s.battery_temp_c != null ? `${s.battery_temp_c} °C` : `${bat.nominal_v || "?"} V · ${bat.capacity_ah || "?"} Ah`], big: true,
    batClass: [level && `bat-${level}`, dir && dir !== "idle" && `bat-${dir}`].filter(Boolean).join(" ") });
  if (mon) {
    const sh = monRec ? ["A", "B", "C"].filter((n) => (mon.shunts || {})[n] && mon.shunts[n] !== "none")
      .map((n) => `${n} ${mon.shunts[n].replace("_", " ")} ${monRec.shunts[n] >= 0 ? "+" : ""}${monRec.shunts[n].toFixed(1)} A`) : ["no data from this port"];
    nodes.push({ id: mon.id, col: 2, row: (nRows - 1) / 2 - 0.95, title: label(st, mon.id), cls: "FLEXnet DC battery monitor", port: portOf(st, mon), portText: portText(st, mon), icon: "monitor",
      status: statusOf(st, mon.id, monRec), lines: sh.slice(0, 3), small: true });
  }
  // Inverters, their AC source and the loads.
  invs.forEach((inv, i) => {
    const r = deviceAt(st, "inverter", portOf(st, inv));
    let out = null, chg = null, inp = null;
    if (r) {
      out = r.legs.reduce((t, l) => t + Math.max(0, l.inv_a + l.buy_a - l.chg_a) * l.ac_out_v, 0);
      chg = r.legs.reduce((t, l) => t + l.chg_a * l.ac_in_v, 0);
      inp = r.legs.reduce((t, l) => t + l.buy_a * l.ac_in_v, 0);
    }
    nodes.push({ id: inv.id, col: 3, row: i, title: label(st, inv.id), cls: clsOf(st, inv.id, inv.model), port: portOf(st, inv), portText: portText(st, inv), icon: "inverter", status: statusOf(st, inv.id, r),
      lines: r ? [`${r.mode_name}`, `AC out ${fmtW(out)} at ${r.legs[0].ac_out_v} V`, chg ? `charging ${fmtW(chg)}` : (inv.rated_w ? `rated ${fmtW(inv.rated_w)}` : r.ac_mode)] : ["no data from this port"] });
    const dc = r ? (chg > 0 ? -chg * 0.9 : (r.legs.reduce((t, l) => t + l.inv_a * l.ac_out_v, 0)) / 0.92) : null;
    links.push({ from: bat.id || "battery", to: inv.id, w: dc, color: "--s4" });
    links.push({ from: inv.id, to: "loads", w: out, color: "--s1" });
    const srcId = inv.ac_source_id || (inv.ac_input === "generator" ? (gen && gen.id) || "generator" : "grid");
    links.push({ from: srcId, to: inv.id, w: r ? inp : null, color: "--s3" });
  });
  const srcIds = [...new Set(invs.map((inv) => inv.ac_source_id || (inv.ac_input === "generator" ? (gen && gen.id) || "generator" : "grid")))];
  srcIds.forEach((id, k) => {
    const isGen = gen && id === gen.id || id === "generator";
    const declared = invs.some((inv) => (inv.ac_source_id || "") === id) || !invs.some((inv) => inv.ac_input_declared === true);
    nodes.push({ id, col: 3, row: -1.05 - k * 0.8, title: label(st, id === "grid" ? "Grid" : id), cls: isGen ? "Engine generator" : "Electrical grid", icon: isGen ? "generator" : "grid",
      status: statusOf(st, id, {}), small: true,
      lines: [`${fmtW(s.ac_input_w)} in` + (isGen && gen.rated_w ? ` · rated ${fmtW(gen.rated_w)}` : ""), declared ? "" : "assumed: not described"] });
  });
  const running = ((st.analysis || {}).running || []).slice(0, 5);
  nodes.push({ id: "loads", col: 4, row: (nRows - 1) / 2, title: "Loads", cls: (st.loads || []).length ? `${st.loads.length} devices listed` : "AC load panel", icon: "house", status: "info",
    lines: [`${fmtW(s.load_w)} now`, ...running.map((r) => `~${fmtW(r.watts)} ${r.id}`)], tall: running.length > 1 });
  return { nodes, links };
}

// Drawn at full size (no scaling), so the text is exactly the size the CSS gives it.
const BOXW = [250, 262, 292, 282, 240], GAP = 112, ROWH = 200, LINE = 24, PAD = 14;
const COLX = BOXW.reduce((xs, w, i) => xs.concat(i ? xs[i - 1] + BOXW[i - 1] + GAP : 8), []);
// Split a title too long for its box into two lines (18 px bold: about 10 px a character).
function titleLines(title, width) {
  const fit = Math.floor((width - 70) / 10);
  if (title.length <= fit) return [title];
  const cut = title.lastIndexOf(" ", fit);
  return cut > 0 ? [title.slice(0, cut), title.slice(cut + 1)] : [title];
}

// Narrow windows (phones, or a desktop window too small for the horizontal
// layout at full size) get the vertical layout: power flows down the page.
const VMAXW = 340, VSOLOW = 380, VMINW = 250, VGAP = 64, HGAP = 16, VGUT = 56;
function boxHeight(n) { return PAD + LINE * (2 + n.titleLines.length + n.lines.filter((l) => l).length) + 6; }

function layoutHorizontal(nodes) {
  const pos = {};
  for (const n of nodes) {
    n.titleLines = titleLines(n.title, BOXW[n.col]);
    pos[n.id] = { x: COLX[n.col], y: n.row * ROWH, w: BOXW[n.col], h: boxHeight(n) };
  }
  // Boxes in a column keep their order and never overlap.
  for (let c = 0; c < BOXW.length; c++) {
    const col = nodes.filter((n) => n.col === c).sort((a, b) => a.row - b.row);
    for (let i = 1; i < col.length; i++) {
      const prev = pos[col[i - 1].id], cur = pos[col[i].id];
      cur.y = Math.max(cur.y, prev.y + prev.h + 44);
    }
  }
  const top = Math.min(...Object.values(pos).map((p) => p.y));
  for (const p of Object.values(pos)) p.y += 16 - top;
  return { pos, W: COLX[COLX.length - 1] + BOXW[BOXW.length - 1] + 8 };
}

// Tiers from top to bottom: arrays, controllers, battery and its monitor,
// the AC source, inverters, loads.  A tier's boxes sit side by side when they
// fit, and are stacked otherwise.
function layoutVertical(nodes, avail) {
  const W = Math.max(300, Math.min(avail, 900));
  const inner = W - VGUT - 8;
  const tierOf = (n) => (n.col <= 2 ? n.col : n.col === 3 ? (n.row < 0 ? 3 : 4) : 5);
  const tiers = [];
  for (const n of nodes) (tiers[tierOf(n)] = tiers[tierOf(n)] || []).push(n);
  const pos = {};
  let y = 16;
  for (const t of tiers.filter(Boolean)) {
    t.sort((a, b) => a.row - b.row);
    const sideW = Math.min(VMAXW, (inner - (t.length - 1) * HGAP) / t.length);
    if (t.length > 1 && sideW >= VMINW) {
      let x = 8 + (inner - (t.length * sideW + (t.length - 1) * HGAP)) / 2;
      for (const n of t) {
        n.titleLines = titleLines(n.title, sideW);
        pos[n.id] = { x, y, w: sideW, h: boxHeight(n) };
        x += sideW + HGAP;
      }
      const tb = y + Math.max(...t.map((n) => pos[n.id].h));
      for (const n of t) pos[n.id].tb = tb;
      y = tb + VGAP;
    } else {
      const w = Math.min(VSOLOW, inner);
      for (const n of t) {
        n.titleLines = titleLines(n.title, w);
        pos[n.id] = { x: 8 + (inner - w) / 2, y, w, h: boxHeight(n) };
        pos[n.id].tb = y + pos[n.id].h;
        y += pos[n.id].h + VGAP;
      }
    }
  }
  return { pos, W };
}

// A link's path and where its wattage label goes.  Horizontal layout: side to
// side.  Vertical layout: bottom to top when nothing is in the way, otherwise
// round the boxes through a lane on the right.
function routeLink(a, b, pos, vertical, lanes) {
  const overlapY = a.y < b.y + b.h && b.y < a.y + a.h;
  if (!vertical || overlapY) {
    const stacked = Math.abs(a.x - b.x) < 5 && !overlapY;
    let [x1, y1] = stacked ? [a.x + a.w / 2, a.y + a.h] : [a.x + a.w, a.y + a.h / 2];
    let [x2, y2] = stacked ? [b.x + b.w / 2, b.y] : [b.x, b.y + b.h / 2];
    if (!stacked && a.x > b.x) { [x1, y1] = [a.x, a.y + a.h / 2]; [x2, y2] = [b.x + b.w, b.y + b.h / 2]; }
    const mx = (x1 + x2) / 2;
    return stacked
      ? { d: `M${x1},${y1} L${x2},${y2}`, lx: x1 + 8, ly: (y1 + y2) / 2, anchor: "start" }
      : { d: `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`, lx: mx, ly: (y1 + y2) / 2 - 6, anchor: "middle" };
  }
  const ax = a.x + a.w / 2, ay = a.y + a.h, bx = b.x + b.w / 2, by = b.y;
  const x0 = Math.min(ax, bx) - 6, x1 = Math.max(ax, bx) + 6;
  const blocked = Object.values(pos).some((p) => p !== a && p !== b && p.x < x1 && p.x + p.w > x0 && p.y < by && p.y + p.h > ay);
  if (!blocked) {
    const my = (ay + by) / 2;
    return { d: `M${ax},${ay} C${ax},${my} ${bx},${my} ${bx},${by}`, lx: Math.max(ax, bx) + 8, ly: ay + 20, anchor: "start" };
  }
  const k = lanes.n++;
  const right = Math.max(...Object.values(pos).map((p) => p.x + p.w));
  const lane = right + 14 + k * Math.min(12, (VGUT - 20) / Math.max(1, lanes.total));
  // Leave and enter at three quarters of the way across, clear of the direct links at the middle.
  const sx = a.x + a.w * 0.75, ex = b.x + b.w * 0.75;
  const yA = (a.tb || ay) + 14 + 6 * k, yB = by - 12 - 6 * k;
  return { d: `M${sx},${ay} V${yA} H${lane} V${yB} H${ex} V${by}`, lx: lane - 6, ly: yB - 5, anchor: "end" };
}

function renderDiagram(st) {
  const box = $("diagram");
  if (!box || box.offsetParent === null) return;   // tab hidden
  const { nodes, links } = buildModel(st);
  const hub = nodes.filter((n) => n.port != null);
  // Each box is as tall as its lines.  The horizontal layout is used only
  // when it fits the panel at full size.
  const avail = box.clientWidth || 1000;
  let L0 = layoutHorizontal(nodes);
  const vertical = L0.W > avail;
  if (vertical) L0 = layoutVertical(nodes, avail);
  const { pos, W } = L0;
  box.dataset.layout = vertical ? "vertical" : "horizontal";
  const hubNote = $("diagram-hub-note");
  if (hubNote) hubNote.textContent = vertical
    ? "The MATE3 + HUB box lists the port each device is on."
    : "Dashed grey lines are the HUB network, labelled with each device's port.";
  const bottom = Math.max(...Object.values(pos).map((p) => p.y + p.h));
  const hubLines = vertical ? [...hub].sort((a, b) => a.port - b.port).map((n) => `port ${n.port}: ${n.title}`) : [];
  const H = bottom + (hub.length ? (vertical ? 40 + 64 + LINE * hubLines.length : 150) : 16);
  const svg = el("svg:svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: "diagram-svg" });
  // Power links.  Their wattage labels go on last, so no box covers them.
  const labels = [];
  const lanes = { n: 0, total: 3 };
  for (const L of links) {
    const a = pos[L.from], b = pos[L.to];
    if (!a || !b) continue;
    const r = routeLink(a, b, pos, vertical, lanes);
    const w = L.w == null ? 0 : L.w;
    const reverse = w < 0;
    svg.appendChild(el("svg:path", { d: r.d, class: "dlink" }));
    if (Math.abs(w) > 5) {
      const width = Math.min(10, 2 + Math.sqrt(Math.abs(w)) / 9);
      svg.appendChild(el("svg:path", { d: r.d, class: "dflow" + (reverse ? " rev" : ""), stroke: css(L.color), "stroke-width": width }));
    }
    labels.push(el("svg:text", { x: r.lx, y: r.ly, class: "dval", "text-anchor": r.anchor },
                       L.w == null ? "" : fmtW(Math.abs(w)) + (reverse ? " ←" : "")));
  }
  // HUB network.  Vertically, the box lists the ports instead of drawing a
  // line to each device, which would cross the power links.
  if (hub.length && vertical) {
    const hw = Math.min(VSOLOW, W - VGUT - 8), hx = 8 + (W - VGUT - 8 - hw) / 2, hy = bottom + 40;
    const g = el("svg:g", { class: "dhub", transform: `translate(${hx},${hy})` });
    g.appendChild(el("svg:rect", { width: hw, height: 64 + LINE * hubLines.length, rx: 9, class: "dnode hubbox" }));
    g.appendChild(icon("hub", 12, 12, 40));
    g.appendChild(el("svg:text", { x: 66, y: 27, class: "dtitle" }, "MATE3 + HUB"));
    g.appendChild(el("svg:text", { x: 66, y: 51, class: "dline" }, redactText(`${(st.source || {}).name || ""}`)));
    hubLines.forEach((t, i) => g.appendChild(el("svg:text", { x: 14, y: 51 + LINE * (i + 1), class: "dline" }, t)));
    svg.appendChild(g);
  }
  // HUB network.
  if (hub.length && !vertical) {
    const hw = 340, hx = COLX[2] + BOXW[2] / 2 - hw / 2, hy = bottom + 80;
    svg.appendChild(el("svg:rect", { x: hx, y: hy, width: hw, height: 64, rx: 9, class: "dnode hubbox" }));
    svg.appendChild(icon("hub", hx + 12, hy + 12, 40));
    svg.appendChild(el("svg:text", { x: hx + 66, y: hy + 27, class: "dtitle" }, "MATE3 + HUB"));
    svg.appendChild(el("svg:text", { x: hx + 66, y: hy + 51, class: "dline" }, redactText(`${(st.source || {}).name || ""}`)));
    hub.forEach((n, i) => {
      const p = pos[n.id];
      const tx = hx + 20 + (i + 0.5) * ((hw - 40) / hub.length);
      const d = `M${p.x + p.w / 2},${p.y + p.h} C${p.x + p.w / 2},${hy - 40} ${tx},${hy - 40} ${tx},${hy}`;
      svg.appendChild(el("svg:path", { d, class: "dcomm" }));
      svg.appendChild(el("svg:text", { x: tx, y: hy - 6, "text-anchor": "middle", class: "dport" }, `port ${n.port}`));
    });
  }
  // Devices.
  for (const n of nodes) {
    const p = pos[n.id], S = STATUS[n.status] || STATUS.info;
    const g = el("svg:g", { class: "dgroup", tabindex: 0, transform: `translate(${p.x},${p.y})` });
    g.appendChild(el("svg:rect", { width: p.w, height: p.h, rx: 9, class: "dnode" + (n.batClass ? " " + n.batClass : "") }));
    if (n.batClass) g.classList.add("dbat");
    if (n.status !== "info") g.appendChild(el("svg:rect", { width: 5, height: p.h - 16, x: 0, y: 8, rx: 2, fill: css(S.color) }));
    g.appendChild(icon(n.icon, 12, PAD, 38));
    const tx = 60;
    let y = PAD + 18 - LINE;
    n.titleLines.forEach((t) => g.appendChild(el("svg:text", { x: tx, y: (y += LINE), class: "dtitle" }, t)));
    g.appendChild(el("svg:text", { x: tx, y: (y += LINE), class: "dcls" }, n.cls));
    const statusLine = n.status !== "info" ? `${S.icon} ${S.word}` : "";
    g.appendChild(el("svg:text", { x: tx, y: (y += LINE), class: "dstatus" }, statusLine + (n.portText ? (statusLine ? " ·" : "") + n.portText.replace(/^ ·/, "") : "")));
    n.lines.filter((l) => l).forEach((l) => g.appendChild(el("svg:text", { x: 14, y: (y += LINE), class: "dline" }, l)));
    const tip = () => {
      const c = (st.conflicts || []).filter((x) => x.device === n.id);
      return [[null, `${n.title} (${n.cls})`], ...n.lines.filter((l) => l).map((l) => [null, l]),
              ...c.map((x) => [null, `${SEV_WORD[x.severity]}: ${x.title}`])];
    };
    g.addEventListener("pointermove", (e) => showTip(e.clientX, e.clientY, tip()));
    g.addEventListener("pointerleave", hideTip);
    g.addEventListener("focus", () => { const b = g.getBoundingClientRect(); showTip(b.left, b.bottom, tip()); });
    g.addEventListener("blur", hideTip);
    svg.appendChild(g);
  }
  labels.forEach((t) => svg.appendChild(t));
  box.replaceChildren(svg);
  // Shorten any text that would run past its box (the tooltip keeps it whole).
  svg.querySelectorAll(".dgroup, .dhub").forEach((g) => {
    const w = +g.querySelector(".dnode").getAttribute("width");
    g.querySelectorAll("text").forEach((t) => {
      const room = w - +t.getAttribute("x") - 10;
      let txt = t.textContent;
      while (txt.length > 3 && t.getComputedTextLength() > room) {
        txt = txt.slice(0, -2);
        t.textContent = txt + "…";
      }
    });
  });
  const sd = st.site_description || {};
  $("diagram-note").textContent = sd.source === "kif" ? `Equipment from ${sd.kif_path} (${sd.statements} statements)` : "Equipment from the JSON equipment list";
}

// -- configuration checks ---------------------------------------------------------------------
function cites(list) {
  const ul = el("ul", { class: "cites" });
  // Quoted statements can name the system, so they are redacted like the editor's text.
  for (const s of list || []) ul.appendChild(el("li", {}, (s.line ? `line ${s.line}: ` : "") + redactNames(s.text || "")));
  return ul;
}
function checkItem(c, kindWord) {
  const sev = c.severity === "error" ? "critical" : c.severity;
  const li = el("li", { class: sev });
  li.appendChild(el("span", { class: "icon", "aria-hidden": "true" }, sev === "info" ? "i" : "!"));
  const body = el("div");
  body.appendChild(el("div", { class: "sev" }, kindWord || SEV_WORD[c.severity] || c.severity));
  body.appendChild(el("div", { class: "title" }, c.title));
  body.appendChild(el("div", { class: "detail" }, c.detail));
  if (c.observed) body.appendChild(el("div", { class: "observed" }, `Observed: ${c.observed}`));
  if ((c.statements || []).length) body.appendChild(cites(c.statements));
  li.appendChild(body);
  return li;
}
function renderChecks(st) {
  const sd = st.site_description || {};
  const ul = $("conflicts");
  ul.replaceChildren();
  const list = st.conflicts || [];
  if (!list.some((c) => c.severity !== "info")) ul.appendChild(el("li", { class: "none" }, "No conflicts: everything the description says that the MATE3 can confirm agrees with its data."));
  list.forEach((c) => ul.appendChild(checkItem(c)));
  const cnt = $("checks-count");
  const real = list.filter((c) => c.severity !== "info");
  cnt.textContent = real.length || "";
  cnt.className = "count " + (real.some((c) => c.severity === "serious") ? "critical" : real.length ? "warning" : "");
  $("checks-source").textContent = sd.source === "kif"
    ? `Checking the ${sd.statements} statements of ${sd.kif_path} against the MATE3 data stream.`
    : "No SUO-KIF description is loaded: checking the JSON equipment list. Add one on the Site statements tab.";
  const iss = sd.issues || [];
  const il = $("issues"); il.replaceChildren();
  iss.forEach((i) => il.appendChild(checkItem(i)));
  $("issues-sum").textContent = `Problems in the statements (${iss.filter((i) => i.severity !== "info").length} problems, ${iss.filter((i) => i.severity === "info").length} notes)`;
  $("issues-box").hidden = !iss.length;
  const un = sd.unused || [];
  const ulu = $("unused"); ulu.replaceChildren();
  un.forEach((u) => ulu.appendChild(el("li", {}, `line ${u.line}: ${redactNames(u.text)} (${u.why})`)));
  $("unused-sum").textContent = `Statements the monitor does not use (${un.length})`;
  $("unused-box").hidden = !un.length;
  const banner = $("equip-banner");
  if (banner) {
    banner.hidden = sd.source !== "kif";
    banner.textContent = `The equipment and loads below come from the SUO-KIF description ${sd.kif_path} and are shown read-only. Edit them on the Site statements tab. Only the alert thresholds can be changed here.`;
  }
}

window.renderSystem = function (st) {
  renderStrip(st);
  renderDiagram(st);
  renderChecks(st);
};

// -- site statements editor -------------------------------------------------------------------
// With ?redact, the statements are shown without their opening comment block
// (which names the owner) and with the system's name replaced.  Saving is
// disabled then, so the redacted text can never overwrite the real file.
// The system's name and label, as last read from the statements or the state.
const redactSite = { site: "", label: "" };
function redactNames(text) {
  if (!REDACT || !text) return text;
  const site = redactSite.site || (lastState && lastState.site) || "";
  const label = redactSite.label || (((lastState || {}).site_description || {}).labels || {})[site];
  let out = redactText(text);
  if (site) {
    out = out.split(site).join("MySystem");
    if (label) out = out.split(label).join(REDACT_NAME);
    // Other names built on the system's name (e.g. its MATE3's) lose that part too.
    const stem = site.replace(/(Solar)?(Power)?System$/i, "");
    if (stem.length >= 3) out = out.split(stem).join("My");
  }
  return out;
}
function redactKif(text) {
  if (!REDACT || !text) return text;
  // Take the system's name and label from the text itself: the statements tab
  // can load before the first /api/state reply has set lastState.
  const m = text.match(/\(instance\s+([A-Za-z0-9_]+)\s+[A-Za-z]*System\)/);
  if (m) {
    redactSite.site = m[1];
    const lm = text.match(new RegExp(`\\(termFormat\\s+\\S+\\s+${m[1]}\\s+"([^"]*)"\\)`));
    if (lm) redactSite.label = lm[1];
  }
  return redactNames(text.replace(/^(\s*;[^\n]*\n|\s*\n)+/, ""));
}
window.loadStatements = async function () {
  if (REDACT) $("kif-save").disabled = true;
  const r = await (await fetch("/api/site-kif")).json();
  $("kif-path").textContent = REDACT ? "Redacted view: saving is turned off." : (r.path ? `File: ${r.path}` : "No description yet: saving writes site.kif next to the configuration file.");
  if (!$("kif-text").dataset.loaded) { $("kif-text").value = redactKif(r.text) || TEMPLATE; $("kif-text").dataset.loaded = "1"; }
  showResult({ issues: r.report.issues, unused: r.report.unused }, null);
};
const TEMPLATE = `(instance MySystem SolarBatteryPowerSystem)

(instance Array1 PhotovoltaicArray)
(panelCount Array1 10)
(panelRatedPower Array1 (MeasureFn 400 Watt))
(suppliesPowerTo Array1 CC1)

(instance CC1 OutBackFLEXmax)
(hubPort CC1 2)
(suppliesPowerTo CC1 Bank1)

(instance Bank1 LithiumIronPhosphateBattery)
(nominalVoltage Bank1 (MeasureFn 48 Volt))
(ratedChargeCapacity Bank1 (MeasureFn 200 AmpereHour))

(instance Inverter1 OutBackFXRInverter)
(hubPort Inverter1 1)
(ratedContinuousPower Inverter1 (MeasureFn 3000 Watt))
`;
function showResult(out, msg) {
  const ul = $("kif-issues");
  ul.replaceChildren();
  (out.issues || []).forEach((i) => ul.appendChild(checkItem(i)));
  if (!(out.issues || []).length) ul.appendChild(el("li", { class: "none" }, "No problems found in the statements."));
  const wrap = $("kif-understood");
  wrap.replaceChildren();
  const eq = out.equipment || (lastState && lastState.equipment);
  if (eq) {
    const t = el("table");
    const head = el("tr");
    ["Device", "Kind", "HUB port", "Details"].forEach((h) => head.appendChild(el("th", {}, h)));
    t.appendChild(head);
    const row = (a, b, c, d) => { const tr = el("tr"); [a, b, c, d].forEach((v) => tr.appendChild(el("td", {}, v == null ? "–" : String(v)))); t.appendChild(tr); };
    (eq.pv_arrays || []).forEach((a) => row(a.id, "solar array", null, `${a.panels} × ${a.panel_w} W into ${a.controller || "?"}`));
    (eq.charge_controllers || []).forEach((c) => row(c.id, pretty(c.model), c.port, c.max_pv_v ? `max array ${c.max_pv_v} V` : ""));
    if (eq.battery) row(eq.battery.id, pretty(eq.battery.chemistry), null, `${eq.battery.nominal_v || "?"} V, ${eq.battery.capacity_ah || "?"} Ah, ${eq.battery.cells_in_series || "?"} cells`);
    if (eq.battery_monitor) row(eq.battery_monitor.id, "FLEXnet DC", eq.battery_monitor.port, Object.entries(eq.battery_monitor.shunts || {}).map(([k, v]) => `${k}: ${v.replace("_", " ")}`).join(", "));
    (eq.inverters || []).forEach((i) => row(i.id, pretty(i.model), i.port, `${i.rated_w ? fmtW(i.rated_w) + ", " : ""}AC input ${i.ac_input}`));
    if (eq.generator) row(eq.generator.id, "generator", null, eq.generator.rated_w ? `rated ${fmtW(eq.generator.rated_w)}` : "");
    wrap.appendChild(t);
    if (out.loads != null) wrap.appendChild(el("p", { class: "small muted" }, `${out.loads} loads.`));
  }
  if (msg) { $("kif-msg").className = msg.err ? "err" : ""; $("kif-msg").textContent = msg.text; }
}
async function postKif(dry) {
  const r = await fetch("/api/site-kif", { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text: $("kif-text").value, dry_run: dry }) });
  const out = await r.json();
  const errs = (out.issues || []).filter((i) => i.severity === "error").length;
  const warns = (out.issues || []).filter((i) => i.severity === "warning").length;
  let text;
  if (out.applied) text = `Saved and applied: ${out.statements} statements. The checks on the System tab now use them.`;
  else if (dry) text = `${out.statements} statements: ${errs} errors, ${warns} warnings.` + (errs ? " Fix the errors before saving." : "");
  else text = `Not saved: ${out.error || "see the problems below"}`;
  showResult(out, { text, err: !!errs || (!dry && !out.applied) });
}
document.addEventListener("DOMContentLoaded", () => {});
$("kif-check").addEventListener("click", () => postKif(true));
$("kif-save").addEventListener("click", () => postKif(false));
