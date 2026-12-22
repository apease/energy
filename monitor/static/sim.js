"use strict";
// Simulator tab: the demo's control panel (household power use, fault rate and
// likelihoods, faults started by hand).  Shown only when the source is the demo.

(function () {
  let sim = null;          // last /api/sim state
  let drawnCatalog = "";   // catalog drawn for this family and set of available faults
  const LIKELY = { off: "Never", low: "Low", normal: "Normal", high: "High" };

  async function post(body, msgId) {
    const msg = msgId ? $(msgId) : null;
    try {
      const r = await fetch("/api/sim", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const out = await r.json();
      if (!r.ok) throw new Error(out.error || r.statusText);
      sim = out;
      render();
      if (msg) { msg.textContent = "Done."; setTimeout(() => { msg.textContent = ""; }, 2500); }
    } catch (e) {
      if (msg) msg.textContent = `Not done: ${e.message}`;
      else alert(`Not done: ${e.message}`);
    }
  }

  function codeText(f) {
    if (!f.codes.length) return "monitor alert";
    return f.codes.map((c) => c.field === "mode" ? `mode ${c.value}` : `${c.field.replace("cc_fault", "fault")} bit ${c.bit}`).join(", ");
  }
  function terms(list) {
    const d = el("div", { class: "sim-terms" });
    list.forEach((t) => d.appendChild(el("span", { class: "sim-term", title: "SUMO term" }, t)));
    return d;
  }
  function usageWords(v) {
    return v === 0 ? "only all-day devices" : v < 60 ? "quiet" : v <= 140 ? "typical" : v <= 220 ? "busy" : "very busy";
  }

  function renderControls() {
    const u = Math.round(sim.usage * 100);
    if (document.activeElement !== $("sim-usage")) $("sim-usage").value = u;
    $("sim-usage-v").textContent = `${$("sim-usage").value}% (${usageWords(+$("sim-usage").value)})`;
    if (document.activeElement !== $("sim-rate")) $("sim-rate").value = sim.faults.faults_per_day;
    $("sim-rate-v").textContent = `${$("sim-rate").value} a day`;
    const box = $("sim-devices");
    if (box.childElementCount !== sim.devices.length) {
      box.replaceChildren();
      sim.devices.forEach((d) => {
        const lab = el("label");
        const cb = el("input", { type: "checkbox", "data-dev": d.id });
        cb.addEventListener("change", () => {
          const off = [...box.querySelectorAll("input:not(:checked)")].map((x) => x.dataset.dev);
          post({ action: "loads", disabled: off }, "sim-load-msg");
        });
        lab.appendChild(cb);
        const txt = el("span", {}, d.id);
        txt.appendChild(el("span", { class: "cls" }, ` ${d.sumo_class || ""}${d.always_on ? " · runs all day" : ""}`));
        lab.appendChild(txt);
        box.appendChild(lab);
      });
    }
    sim.devices.forEach((d) => { const cb = box.querySelector(`input[data-dev="${d.id}"]`); if (cb) cb.checked = d.enabled; });
    const dmg = sim.faults.damage || {};
    $("sim-damage").textContent = dmg.pv_scale != null && dmg.pv_scale < 1
      ? `Lasting damage: the array produces ${Math.round(dmg.pv_scale * 100)}% of what it did, until it is repaired.` : "";
  }

  function renderActive() {
    const ul = $("sim-active");
    ul.replaceChildren();
    const act = sim.faults.active;
    $("sim-active-count").textContent = act.length;
    $("sim-active-count").className = "count " + (act.length ? "critical" : "");
    if (!act.length) ul.appendChild(el("li", { class: "none" }, "No simulated faults right now."));
    act.forEach((a) => {
      const li = el("li", { class: "critical" });
      li.appendChild(el("span", { class: "icon", "aria-hidden": "true" }, "!"));
      const body = el("div");
      body.appendChild(el("div", { class: "title" }, `${a.title} (${a.outback})`));
      body.appendChild(el("div", { class: "detail" }, `Cause: ${a.cause_text}`));
      body.appendChild(terms((a.sumo ? [a.sumo] : []).concat(a.cause_sumo)));
      li.appendChild(body);
      const side = el("div");
      side.appendChild(el("div", { class: "since" }, `${hhmm(a.start)}–${hhmm(a.end)}`));
      const b = el("button", { type: "button", class: "small" }, "End");
      b.addEventListener("click", () => post({ action: "clear", fault: a.fault }));
      side.appendChild(b);
      li.appendChild(side);
      ul.appendChild(li);
    });
  }

  function renderCatalog() {
    const cat = sim.faults.catalog;
    const key = sim.faults.family + cat.map((f) => f.id + f.missing.join()).join();
    $("sim-family").textContent = `Codes shown for ${sim.faults.family === "Radian" ? "a Radian" : "an FX or FXR"} inverter`;
    const active = new Set(sim.faults.active.map((a) => a.fault));
    if (key !== drawnCatalog) {
      drawnCatalog = key;
      const box = $("sim-catalog");
      box.replaceChildren();
      const head = el("div", { class: "sim-fault", "aria-hidden": "true" });
      const hs = el("summary", { class: "muted small", style: "cursor:default" });
      ["Fault", "OutBack code", "SUMO attribute", "Likelihood", ""].forEach((h) => hs.appendChild(el("span", {}, h)));
      head.appendChild(hs);
      box.appendChild(head);
      let group = null, sec = null;
      cat.forEach((f) => {
        if (f.group !== group) {
          group = f.group;
          sec = el("section", { class: "sim-group" });
          sec.appendChild(el("h3", {}, group));
          box.appendChild(sec);
        }
        const det = el("details", { class: "sim-fault", "data-fault": f.id });
        const sum = el("summary");
        sum.appendChild(el("span", { class: "t" }, f.title));
        sum.appendChild(el("span", { class: "code" }, `${f.outback} · ${codeText(f)}`));
        sum.appendChild(el("span", { class: "code" }, f.sumo || "–"));
        const sel = el("select", { "aria-label": `Likelihood of ${f.title}` });
        sim.faults.likelihoods.forEach((l) => { const o = el("option", { value: l }, LIKELY[l] || l); sel.appendChild(o); });
        sel.value = f.likelihood;
        sel.addEventListener("click", (e) => e.preventDefault());
        sel.addEventListener("change", () => post({ action: "faults", likelihood: { [f.id]: sel.value } }, "sim-msg"));
        sum.appendChild(sel);
        const go = el("button", { type: "button", class: "small" }, "Start");
        go.addEventListener("click", (e) => { e.preventDefault(); post({ action: "inject", fault: f.id }); });
        sum.appendChild(go);
        det.appendChild(sum);
        const body = el("div", { class: "sim-body" });
        body.appendChild(el("p", {}, f.meaning + ` Lasts ${f.minutes[0]}–${f.minutes[1]} simulated minutes.`));
        if (f.missing.length) {
          det.classList.add("unavailable");
          sel.disabled = go.disabled = true;
          body.appendChild(el("p", {}, `Not possible here: it needs a ${f.missing.join(", ").replace(/_/g, " ")} in the equipment list.`));
        }
        const ul = el("ul", { class: "sim-causes" });
        f.causes.forEach((c, i) => {
          const li = el("li");
          const d = el("div", {}, c.text);
          d.appendChild(terms(c.sumo));
          li.appendChild(d);
          const b = el("button", { type: "button", class: "small" }, "Start with this cause");
          b.disabled = !c.possible || f.missing.length > 0;
          if (!c.possible) b.title = "Not possible with this equipment";
          b.addEventListener("click", () => post({ action: "inject", fault: f.id, cause: i }));
          li.appendChild(b);
          ul.appendChild(li);
        });
        body.appendChild(ul);
        det.appendChild(body);
        sec.appendChild(det);
      });
    }
    document.querySelectorAll(".sim-fault[data-fault]").forEach((d) => {
      d.classList.toggle("active", active.has(d.dataset.fault));
      const f = cat.find((x) => x.id === d.dataset.fault);
      const sel = d.querySelector("select");
      if (f && sel && document.activeElement !== sel) sel.value = f.likelihood;
    });
  }

  function renderLog() {
    const t = $("sim-log");
    t.replaceChildren();
    const hr = el("tr");
    ["Started", "Ended", "Fault", "Cause", "How it started"].forEach((h) => hr.appendChild(el("th", {}, h)));
    t.appendChild(hr);
    const log = sim.faults.log;
    if (!log.length) { const r = el("tr"); r.appendChild(el("td", { colspan: 5 }, "No faults yet.")); t.appendChild(r); }
    log.forEach((e) => {
      const r = el("tr");
      r.appendChild(el("td", {}, hhmm(e.start)));
      r.appendChild(el("td", {}, e.ended ? `${hhmm(e.ended)} (${e.ended_how})` : "still active"));
      r.appendChild(el("td", {}, e.title));
      r.appendChild(el("td", {}, e.cause_text));
      r.appendChild(el("td", {}, e.how));
      t.appendChild(r);
    });
  }

  function render() {
    if (!sim) return;
    renderControls();
    renderActive();
    renderCatalog();
    renderLog();
  }

  async function poll() {
    try {
      const r = await fetch("/api/sim");
      if (r.status === 404) return false;
      sim = await r.json();
      $("sim-tab").hidden = false;
      if (!$("sim").hidden) render();
      return true;
    } catch (e) { return true; }
  }

  $("sim-usage").addEventListener("input", () => { $("sim-usage-v").textContent = `${$("sim-usage").value}% (${usageWords(+$("sim-usage").value)})`; });
  $("sim-usage").addEventListener("change", () => post({ action: "loads", usage: +$("sim-usage").value / 100 }, "sim-load-msg"));
  $("sim-rate").addEventListener("input", () => { $("sim-rate-v").textContent = `${$("sim-rate").value} a day`; });
  $("sim-rate").addEventListener("change", () => post({ action: "faults", faults_per_day: +$("sim-rate").value }, "sim-msg"));
  $("sim-reshuffle").addEventListener("click", () => post({ action: "loads", reshuffle: true }, "sim-load-msg"));
  $("sim-clear").addEventListener("click", () => post({ action: "clear" }, "sim-msg"));
  $("sim-repair").addEventListener("click", () => post({ action: "clear", repair: true }, "sim-msg"));

  window.loadSim = () => { if (sim) render(); poll(); };
  poll().then((isSim) => { if (isSim) setInterval(poll, 2000); });
})();
