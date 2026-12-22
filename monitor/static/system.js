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
  const c = st.conflicts || [];
  const iss = ((st.site_description || {}).issues || []).filter((i) => i.severity === "error");
  $("sx-cfg").textContent = c.length ? `${c.length} conflict${c.length > 1 ? "s" : ""}` : iss.length ? `${iss.length} error${iss.length > 1 ? "s" : ""}` : "Consistent";
  $("sx-cfg-d").textContent = (st.site_description || {}).source === "kif" ? "from the SUO-KIF description" : "from the JSON equipment list";
}

// -- diagram ---------------------------------------------------------------------------------
function deviceAt(st, kind, port) { return (st.devices || {})[`${kind}:${port}`]; }

function statusOf(st, id, rec, extraFault) {
  const c = (st.conflicts || []).filter((x) => x.device === id);
  if (rec && ((rec.errors || []).length || (rec.faults || []).length || extraFault)) return "fault";
  if (c.some((x) => x.severity === "serious")) return "check";
  if (rec && (rec.warnings || []).length) return "warning";
  if (c.length) return "check";
  if (rec === undefined) return "nodata";
  return "ok";
}

function buildModel(st) {
  const eq = st.equipment || {}, s = st.snapshot || {};
  const ccs = eq.charge_controllers || [], invs = eq.inverters || [], arrays = eq.pv_arrays || [];
  const bat = eq.battery || {}, mon = eq.battery_monitor, gen = eq.generator;
  const nodes = [], links = [];
  // Charge controllers and their arrays.
  ccs.forEach((cc, i) => {
    const r = deviceAt(st, "charge_controller", cc.port);
    nodes.push({ id: cc.id, col: 1, row: i, title: label(st, cc.id), cls: pretty(cc.model), port: cc.port, status: statusOf(st, cc.id, r),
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
    const r = ci >= 0 ? deviceAt(st, "charge_controller", ccs[ci].port) : null;
    nodes.push({ id: a.id, col: 0, row: ci >= 0 ? ci + k * 0.55 : spare++, title: label(st, a.id), cls: "Photovoltaic array",
      status: statusOf(st, a.id, ci >= 0 ? r : undefined),
      lines: [rated ? `${a.panels} × ${a.panel_w} W = ${fmtW(rated)}` : "rating not given", r ? `${fmtW(r.pv_a * r.pv_v / peers.length)} now` : ""] , small: peers.length > 1 });
  });
  // Battery bank and monitor.
  const monRec = mon ? deviceAt(st, "battery_monitor", mon.port) : null;
  const nRows = Math.max(ccs.length, invs.length, 1);
  nodes.push({ id: bat.id || "battery", col: 2, row: (nRows - 1) / 2, title: label(st, bat.id || "Battery"), cls: pretty(bat.chemistry),
    status: statusOf(st, bat.id, monRec === undefined && mon ? undefined : {}, (st.alerts || []).some((a) => a.id === "overvoltage" || a.id === "undervoltage")),
    lines: [s.soc != null ? `${s.soc}% charged` : `${bat.nominal_v || "?"} V ${bat.capacity_ah || "?"} Ah`,
            s.battery_v != null ? `${s.battery_v.toFixed(1)} V · ${s.battery_w == null ? "–" : (s.battery_w >= 0 ? "in " : "out ") + fmtW(Math.abs(s.battery_w))}` : "",
            s.battery_temp_c != null ? `${s.battery_temp_c} °C` : `${bat.nominal_v || "?"} V · ${bat.capacity_ah || "?"} Ah`], big: true });
  if (mon) {
    const sh = monRec ? ["A", "B", "C"].filter((n) => (mon.shunts || {})[n] && mon.shunts[n] !== "none")
      .map((n) => `${n} ${mon.shunts[n].replace("_", " ")} ${monRec.shunts[n] >= 0 ? "+" : ""}${monRec.shunts[n].toFixed(1)} A`) : ["no data from this port"];
    nodes.push({ id: mon.id, col: 2, row: (nRows - 1) / 2 - 0.95, title: label(st, mon.id), cls: "FLEXnet DC battery monitor", port: mon.port,
      status: statusOf(st, mon.id, monRec), lines: sh.slice(0, 3), small: true });
  }
  // Inverters, their AC source and the loads.
  invs.forEach((inv, i) => {
    const r = deviceAt(st, "inverter", inv.port);
    let out = null, chg = null, inp = null;
    if (r) {
      out = r.legs.reduce((t, l) => t + Math.max(0, l.inv_a + l.buy_a - l.chg_a) * l.ac_out_v, 0);
      chg = r.legs.reduce((t, l) => t + l.chg_a * l.ac_in_v, 0);
      inp = r.legs.reduce((t, l) => t + l.buy_a * l.ac_in_v, 0);
    }
    nodes.push({ id: inv.id, col: 3, row: i, title: label(st, inv.id), cls: pretty(inv.model), port: inv.port, status: statusOf(st, inv.id, r),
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
    nodes.push({ id, col: 3, row: -1.05 - k * 0.8, title: label(st, id === "grid" ? "Grid" : id), cls: isGen ? "Engine generator" : "Electrical grid",
      status: statusOf(st, id, {}), small: true,
      lines: [`${fmtW(s.ac_input_w)} in` + (isGen && gen.rated_w ? ` · rated ${fmtW(gen.rated_w)}` : ""), declared ? "" : "assumed: not described"] });
  });
  const running = ((st.analysis || {}).running || []).slice(0, 5);
  nodes.push({ id: "loads", col: 4, row: (nRows - 1) / 2, title: "Loads", cls: `${(st.loads || []).length} devices listed`, status: "info",
    lines: [`${fmtW(s.load_w)} now`, ...running.map((r) => `~${fmtW(r.watts)} ${r.id}`)], tall: running.length > 1 });
  return { nodes, links };
}

const COLX = [20, 250, 490, 760, 1010], BOXW = [190, 200, 220, 210, 190], ROWH = 150;

function renderDiagram(st) {
  const box = $("diagram");
  if (!box || box.offsetParent === null) return;   // tab hidden
  const { nodes, links } = buildModel(st);
  const rows = nodes.map((n) => n.row);
  const minRow = Math.min(0, ...rows), maxRow = Math.max(0, ...rows);
  const hub = nodes.filter((n) => n.port != null);
  const y0 = 16 - minRow * ROWH;                 // the highest box starts 16 px from the top
  const W = 1220, H = y0 + maxRow * ROWH + 150 + (hub.length ? 100 : 10);
  const pos = {};
  for (const n of nodes) {
    const h = n.tall ? 40 + 16 * n.lines.length : n.small ? 78 : n.big ? 112 : 98;
    pos[n.id] = { x: COLX[n.col], y: y0 + n.row * ROWH, w: BOXW[n.col], h };
  }
  const svg = el("svg:svg", { viewBox: `0 0 ${W} ${H}`, class: "diagram-svg" });
  const mid = (p) => [p.x + p.w / 2, p.y + p.h / 2];
  // Power links.
  for (const L of links) {
    const a = pos[L.from], b = pos[L.to];
    if (!a || !b) continue;
    const vertical = Math.abs(a.x - b.x) < 5;
    let [x1, y1] = vertical ? [a.x + a.w / 2, a.y + a.h] : [a.x + a.w, a.y + a.h / 2];
    let [x2, y2] = vertical ? [b.x + b.w / 2, b.y] : [b.x, b.y + b.h / 2];
    if (!vertical && a.x > b.x) { [x1, y1] = [a.x, a.y + a.h / 2]; [x2, y2] = [b.x + b.w, b.y + b.h / 2]; }
    const w = L.w == null ? 0 : L.w;
    const reverse = w < 0;
    const mx = (x1 + x2) / 2;
    const d = vertical ? `M${x1},${y1} L${x2},${y2}` : `M${x1},${y1} C${mx},${y1} ${mx},${y2} ${x2},${y2}`;
    svg.appendChild(el("svg:path", { d, class: "dlink" }));
    if (Math.abs(w) > 5) {
      const width = Math.min(10, 2 + Math.sqrt(Math.abs(w)) / 9);
      const p = el("svg:path", { d, class: "dflow" + (reverse ? " rev" : ""), stroke: css(L.color), "stroke-width": width });
      svg.appendChild(p);
    }
    const lx = vertical ? x1 + 8 : mx, ly = vertical ? (y1 + y2) / 2 : (y1 + y2) / 2 - 6;
    svg.appendChild(el("svg:text", { x: lx, y: ly, class: "dval", "text-anchor": vertical ? "start" : "middle" },
                       L.w == null ? "" : fmtW(Math.abs(w)) + (reverse ? " ←" : "")));
  }
  // HUB network.
  if (hub.length) {
    const hy = y0 + maxRow * ROWH + 150, hx = 470, hw = 280;
    svg.appendChild(el("svg:rect", { x: hx, y: hy, width: hw, height: 46, rx: 8, class: "dnode hubbox" }));
    svg.appendChild(el("svg:text", { x: hx + hw / 2, y: hy + 20, "text-anchor": "middle", class: "dtitle" }, "MATE3 + HUB"));
    svg.appendChild(el("svg:text", { x: hx + hw / 2, y: hy + 37, "text-anchor": "middle", class: "dline" },
                       `${(st.source || {}).name || ""}`));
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
    g.appendChild(el("svg:rect", { width: p.w, height: p.h, rx: 9, class: "dnode" }));
    if (n.status !== "info") g.appendChild(el("svg:rect", { width: 5, height: p.h - 16, x: 0, y: 8, rx: 2, fill: css(S.color) }));
    g.appendChild(el("svg:text", { x: 14, y: 20, class: "dtitle" }, n.title));
    g.appendChild(el("svg:text", { x: 14, y: 36, class: "dcls" }, n.cls + (n.port != null ? ` · HUB ${n.port}` : "")));
    n.lines.filter((l) => l).forEach((l, k) => g.appendChild(el("svg:text", { x: 14, y: 54 + k * 16, class: "dline" }, l)));
    if (n.status !== "info") {
      const t = el("svg:text", { x: p.w - 10, y: 20, "text-anchor": "end", class: "dstatus" }, `${S.icon} ${S.word}`);
      g.appendChild(t);
    }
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
  box.replaceChildren(svg);
  // Shorten any text that would run past its box (the tooltip keeps it whole).
  svg.querySelectorAll(".dgroup").forEach((g) => {
    const w = +g.querySelector(".dnode").getAttribute("width");
    const status = g.querySelector(".dstatus");
    const statusW = status ? status.getComputedTextLength() + 16 : 0;
    g.querySelectorAll("text").forEach((t) => {
      if (t === status) return;
      const room = w - 14 - 8 - (t.classList.contains("dtitle") ? statusW : 0);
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
  for (const s of list || []) ul.appendChild(el("li", {}, (s.line ? `line ${s.line}: ` : "") + (s.text || "")));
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
  if (!list.length) ul.appendChild(el("li", { class: "none" }, "No conflicts: everything the description says that the MATE3 can confirm agrees with its data."));
  list.forEach((c) => ul.appendChild(checkItem(c)));
  const cnt = $("checks-count");
  cnt.textContent = list.length || "";
  cnt.className = "count " + (list.some((c) => c.severity === "serious") ? "critical" : list.length ? "warning" : "");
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
  un.forEach((u) => ulu.appendChild(el("li", {}, `line ${u.line}: ${u.text} (${u.why})`)));
  $("unused-sum").textContent = `Statements the monitor does not use (${un.length})`;
  $("unused-box").hidden = !un.length;
  const banner = $("equip-banner");
  if (banner) {
    banner.hidden = sd.source !== "kif";
    banner.textContent = `The equipment and loads come from the SUO-KIF description ${sd.kif_path}, which overrides this list. Edit it on the Site statements tab; this tab still sets the alert thresholds.`;
  }
}

window.renderSystem = function (st) {
  renderStrip(st);
  renderDiagram(st);
  renderChecks(st);
};

// -- site statements editor -------------------------------------------------------------------
window.loadStatements = async function () {
  const r = await (await fetch("/api/site-kif")).json();
  $("kif-path").textContent = r.path ? `File: ${r.path}` : "No description yet: saving writes site.kif next to the configuration file.";
  if (!$("kif-text").dataset.loaded) { $("kif-text").value = r.text || TEMPLATE; $("kif-text").dataset.loaded = "1"; }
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
