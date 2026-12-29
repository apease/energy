"use strict";
// Log tab: the history of error and warning codes (from /api/codes), one row
// per spell of a code on a device.  Uses the helpers of app.js ($, el) and
// redactNames from system.js.

let logDays = 30, logData = null, logTimer = null;
const LOG_KINDS = {
  error: { word: "Error", sev: "critical" },
  mode: { word: "Error mode", sev: "critical" },
  fault: { word: "Fault", sev: "critical" },
  warning: { word: "Warning", sev: "warning" },
};

function logWhen(t) {
  if (t == null) return "–";
  const iso = new Date(t * 1000).toISOString();
  return `${iso.slice(0, 10)} ${iso.slice(11, 19)}`;
}
function logLasted(e, now) {
  const s = Math.max(0, (e.end != null ? e.end : now) - e.start);
  if (s < 60) return `${Math.round(s)} s`;
  if (s < 3600) return `${Math.round(s / 60)} min`;
  if (s < 86400) return `${(s / 3600).toFixed(1)} h`;
  return `${(s / 86400).toFixed(1)} days`;
}
function logName(n) { return window.redactNames ? window.redactNames(n) : n; }

window.loadLog = async function () {
  const r = await fetch(`/api/codes?days=${logDays}`);
  if (!r.ok) { $("log-summary").textContent = "The code log is not available."; return; }
  logData = await r.json();
  renderLog();
  clearTimeout(logTimer);
  logTimer = setTimeout(() => { if (!$("log").hidden) window.loadLog(); }, 15000);
};

function renderLog() {
  const d = logData;
  if (!d) return;
  // The device list keeps the current choice even when that device has no events now.
  const dev = $("log-device"), keep = dev.value;
  const names = new Map(d.events.map((e) => [e.device, e.device_name]));
  if (keep && !names.has(keep)) names.set(keep, keep);
  dev.replaceChildren(el("option", { value: "" }, "All"));
  for (const [k, n] of [...names].sort((a, b) => a[1].localeCompare(b[1]))) dev.appendChild(el("option", { value: k }, logName(n)));
  dev.value = keep;
  const kind = $("log-kind").value;
  const rows = d.events.filter((e) => (!keep || e.device === keep) && (!kind || e.kind === kind));

  const body = $("log-table").tBodies[0];
  body.replaceChildren();
  if (!rows.length) {
    const tr = el("tr");
    tr.appendChild(el("td", { colspan: 8, class: "empty" },
      d.events.length ? "No codes match these filters." : "No error or warning codes in this period."));
    body.appendChild(tr);
  }
  for (const e of rows) {
    const k = LOG_KINDS[e.kind] || { word: e.kind, sev: "warning" };
    const tr = el("tr", { class: e.end == null ? "active" : "" });
    tr.appendChild(el("td", {}, logWhen(e.start)));
    tr.appendChild(el("td", {}, e.end == null ? "Still active" : logWhen(e.end)));
    tr.appendChild(el("td", {}, logLasted(e, d.now)));
    tr.appendChild(el("td", {}, logName(e.device_name)));
    const kc = el("td");
    const ks = el("span", { class: `kind ${k.sev}` });
    ks.appendChild(el("span", { class: "icon", "aria-hidden": "true" }, "!"));
    ks.appendChild(document.createTextNode(k.word));
    kc.appendChild(ks);
    tr.appendChild(kc);
    tr.appendChild(el("td", {}, e.title ? `${e.code} (${e.title})` : e.code));
    tr.appendChild(el("td", { class: "meaning" }, e.meaning || "–"));
    tr.appendChild(el("td", { class: "num" }, String(e.count)));
    body.appendChild(tr);
  }
  const active = rows.filter((e) => e.end == null).length;
  const period = { 1: "the last day", 7: "the last week", 30: "the last 30 days", 0: "all recorded time" }[logDays];
  $("log-summary").textContent =
    `${rows.length} spell${rows.length === 1 ? "" : "s"} in ${period}` + (active ? `, ${active} still active` : "") + ".";
}

document.querySelectorAll("#log .range button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#log .range button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
  logDays = Number(b.dataset.days);
  window.loadLog();
}));
$("log-device").addEventListener("change", renderLog);
$("log-kind").addEventListener("change", renderLog);
