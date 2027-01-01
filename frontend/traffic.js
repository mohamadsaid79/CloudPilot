"use strict";
const pages = {
  overview: [
    "Overview",
    "Live traffic and server health",
    "M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z",
  ],
  traffic: ["Traffic", "Requests through the load balancer", "M2 12h5l3-8 4 16 3-8h5"],
  servers: [
    "Servers",
    "Power states and response time",
    "M3 3h18v7H3z M3 14h18v7H3z M6 6.5h1 M6 17.5h1",
  ],
  pools: ["Load Balancers", "Groups, sites, and ports", "M12 2v6M4 15V9h16v6M1 15h6v6H1z M17 15h6v6h-6z"],
  "self-healing": ["Self-Healing", "Choose the lab VMs to recover automatically", "M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11z M8 12l3 3 5-6"],
  diagnostics: ["Diagnostics", "Compare VM state and HTTP health", "M2 12h5l3-8 4 16 3-8h5"],
  incidents: ["Outages", "Downtime and recovery times", "M12 3 1.8 21h20.4z M12 9v5 M12 17v.1"],
  settings: ["Settings", "Telegram alerts and console access", "M4 5h16M4 12h16M4 19h16M8 3v4M16 10v4M10 17v4"],
  reports: ["Reports", "Export a summary snapshot", "M5 3h9l5 5v13H5z M14 3v6h5 M9 13h6 M9 17h4"],
};
const icons = {
  sun: "M12 2v2 M12 20v2 M2 12h2 M20 12h2 M5 5l1.5 1.5 M17.5 17.5 1.5 1.5 M5 19l1.5-1.5 M17.5 6.5l1.5-1.5 M17 12a5 5 0 1 1-10 0 5 5 0 1 1 10 0",
  moon: "M21 14a9 9 0 0 1-11-11 9.3 9.3 0 1 0 11 11z",
  check: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M7.5 12l3 3 6-6",
  fail: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M9 9l6 6 M9 15l6-6",
  timer: "M21 14a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 14l4-4 M10 2h4",
};
function icon(key) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", 18);
  svg.setAttribute("height", 18);
  svg.setAttribute("aria-hidden", "true");
  svg.innerHTML =
    '<path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" d="' +
    (icons[key] || pages[key][2]) +
    '"/>';
  return svg;
}
const fmt = (v) => (v == null ? "—" : v.toLocaleString("en-US"));
const percent = (a, b) => (b ? ((a * 100) / b).toFixed(1) + "%" : "—");
const duration = (s) =>
  s == null ? "—" : s < 60 ? Math.round(s) + "s" : Math.floor(s / 60) + "m " + Math.floor(s % 60) + "s";
const stamp = (t) => (t ? new Date(t).toLocaleString("en-GB") : "—");
const palette = ["var(--blue)", "var(--mint)", ...Array.from({length: 98}, (_,i)=>"hsl("+((36+i*137)%360)+" 75% 60%)")];
const dot = (color) => {
  const x = element("i", "");
  x.style.background = color;
  return x;
};
let feed = null,
  page = "overview";
const rows = () => Object.entries(feed?.current?.members || {}).sort(([a], [b]) => a.localeCompare(b));
const incidents = () => feed?.incidents || [];
const signal = () => feed?.state === "live";
function stats() {
  const items = incidents().filter((i) => i.name !== "BACKEND");
  const closed = items.filter((i) => i.state === "recovered");
  const avg = closed.length ? closed.reduce((sum, i) => sum + i.seconds, 0) / closed.length : null;
  return [items.length, items.filter((i) => i.state === "down").length, closed.length, avg];
}
function pill(label, color) {
  const x = element("span", "pill " + color, label);
  x.prepend(element("i", ""));
  return x;
}
const displayName = key => feed?.names?.[key] ?? key;
const scopeTitle = () => feed?.groups?.find(g=>g.id===feed.group)?.title || "";
function table(id, headers, data, empty = "Waiting for data…") {
  const target = $(id);
  if (!data.length) {
    target.replaceChildren(element("div", "empty", empty));
    return;
  }
  const t = element("table", "");
  const hr = t.createTHead().insertRow();
  headers.forEach((h) => hr.append(element("th", "", h)));
  const body = t.createTBody();
  data.forEach((r) => {
    const tr = body.insertRow();
    r.forEach((value, i) => {
      const cell = tr.insertCell();
      cell.dataset.field = headers[i];
      cell.append(value ?? "—");
    });
  });
  target.replaceChildren(t);
}
function metrics(id, list) {
  const panels = $(id).children;
  if (panels.length === list.length) {
    list.forEach(([, value], index) => {
      const number = panels[index].querySelector("strong");
      if (number.textContent !== value) number.textContent = value;
    });
    return;
  }
  $(id).replaceChildren(
    ...list.map(([title, value, detail, color, key]) => {
      const panel = element("article", "metric");
      const label = element("div", "label", title),
        badge = element("span", "badge-icon " + color);
      badge.append(icon(key));
      label.append(badge);
      panel.append(label, element("strong", "", value), element("p", "", detail));
      return panel;
    }),
  );
}
// Bound keys to the fixed view IDs, never to timestamps or sample counts.
const viewKeys = new Map();
function changed(id, values) {
  const next = JSON.stringify([feed?.group,feed?.names,values]);
  if (viewKeys.get(id) === next) return false;
  viewKeys.set(id, next);
  return true;
}
function trafficTable(id, small = false) {
  if (!changed(id, [rows().map(([name, v]) => [name, v.ok, v.failed, v.status])])) return;
  const sum = rows().reduce((s, [, v]) => s + v.total, 0);
  const heading = ["Server", "Status", "Requests", "Share"];
  if (!small) heading.push("OK (2xx–3xx)", "Failed (4xx–5xx)");

  table(
    id,
    heading,
    rows().map(([name, v]) => {
      const server = element("span", "name", displayName(name));
      server.prepend(icon("servers"));
      const data = [
        server,
        pill(v.status, v.status === "UP" ? "ok" : v.status === "DOWN" ? "bad" : "warn"),
        fmt(v.total),
        percent(v.total, sum),
      ];
      if (!small) data.push(fmt(v.ok), fmt(v.failed));

      return data;
    }),
  );
}
function incidentTable(id, events) {
  if (!changed(id, [feed?.state, events])) return;
  table(
    id,
    ["Target", "Status", "Down since", "Recovered", "Duration"],
    events.map((e) => {
      const state = e.state === "down" && !signal() ? "unknown" : e.state;
      const time = state === "down" ? e.seconds : state === "recovered" ? e.seconds : null;
      return [
        e.name === "BACKEND" ? "Group" : displayName(e.name),
        pill(
          state[0].toUpperCase() + state.slice(1),
          state === "recovered" ? "ok" : state === "down" ? "bad" : "warn",
        ),
        stamp(e.start),
        stamp(e.end),
        duration(time),
      ];
    }),
    feed?.state === "disabled" ? "Connect HAProxy to track outages" : "No outages recorded",
  );
}
function distribution() {
  if (!changed("distribution", rows().map(([name, v]) => [name, v.total]))) return;
  const total = rows().reduce((s, [, v]) => s + v.total, 0);
  const host = $("distribution");
  host.replaceChildren();
  if (!rows().length) {
    host.append(element("div", "empty", "No traffic data"));
    return;
  }
  const ring = element("div", "ring");
  ring.append(element("strong", "", fmt(total)), element("span", "", "Requests"));
  if (total) {
    let end = 0;
    const stops = rows().map(([,v], i) => {
      const begin = end;
      end += 100*v.total/total;
      return palette[i]+" "+begin+"% "+end+"%";
    });
    ring.style.background = "conic-gradient("+stops.join(",")+")";
  }
  host.append(ring);
  rows().forEach(([name, v], i) => {
    const line = element("div", "share");
    line.append(
      dot(palette[i]),
      displayName(name),
      element("b", "", fmt(v.total)),
      element("small", "", percent(v.total, total)),
    );
    host.append(line);
  });
}
// Reuse the axes, series paths and hit area across the rolling sample window.
const plots = new WeakMap();
function makePlot(host) {
  function add(tag, attrs, parent) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [attr, value] of Object.entries(attrs)) node.setAttribute(attr, value);
    parent.append(node);
    return node;
  }
  host.replaceChildren();
  const svg = add("svg", { role: "img", "aria-label": "Responses per sample" }, host);
  const axes = add("g", {}, svg);
  const lines = add("g", { fill: "none", "stroke-linecap": "round", "stroke-linejoin": "round" }, svg);
  const hit = add("rect", { width: "100%", height: "100%", fill: "transparent" }, svg);
  const tip = element("span", "plot-tip");
  tip.hidden = true;
  host.append(tip);
  const plot = { svg, axes, lines, tip, add };
  hit.onpointermove = (event) => {
    const left = svg.getBoundingClientRect().left;
    plot.pointer = event.clientX - left;
    showPoint(plot);
  };
  hit.onpointerleave = () => {
    plot.pointer = null;
    tip.hidden = true;
  };
  plots.set(host, plot);
  return plot;
}

function showPoint(plot) {
  if (plot.pointer == null) return;
  const { data, xs, keys, tip, pointer } = plot;
  let index = 0;
  for (let i = 1; i < xs.length; i++) {
    if (Math.abs(xs[i] - pointer) < Math.abs(xs[index] - pointer)) index = i;
  }
  const d = data[index];
  tip.textContent = clock(d.at) + " · " + keys.map((k) => displayName(k) + " " + fmt(d.delta?.[k])).join(" · ");
  tip.hidden = false;
}

function chart(id, keys, colors, seconds) {
  const host = $(id);
  const w = host.clientWidth, h = host.clientHeight;
  if (w <= 43 || h <= 40) return;
  const cutoff = Date.now() - seconds * 1000;
  const data = (feed?.samples || []).slice(-150).filter((d) => Date.parse(d.at) >= cutoff);
  if (!signal() || data.length < 2 || !data.some((d) => d.delta)) {
    plots.delete(host);
    const message = signal() ? "Collecting data…" : "Waiting for live connection";
    if (host.textContent !== message) host.replaceChildren(element("div", "empty", message));
    return;
  }
  const plot = plots.get(host) || makePlot(host);
  const { axes, lines, add } = plot;
  const left = 36, right = w - 7, bottom = h - 25;
  const max = Math.max(4, ...data.flatMap((d) => keys.map((k) => d.delta?.[k] || 0)));
  const top = Math.ceil(max / 4) * 4;
  const times = data.map((d) => Date.parse(d.at));
  const span = Math.max(1, times.at(-1) - times[0]);
  const xs = times.map((t) => Math.round(left + (right - left) * (t - times[0]) / span));
  const y = (v) => Math.round(bottom - (v / top) * (bottom - 14));
  const ticks = Math.min(data.length, Math.max(2, Math.floor(w / 96)));
  const layout = [w, h, ticks, top].join("/");
  if (layout !== plot.layout) {
    plot.layout = layout;
    axes.replaceChildren();
    for (let n = 0; n <= 4; n++) {
      const v = (top * n) / 4;
      add("path", { d: "M" + left + " " + y(v) + "H" + right, stroke: "var(--grid)", "stroke-dasharray": "3 4" }, axes);
      add("text", { "text-anchor": "end", x: left - 8, y: y(v) + 4 }, axes).textContent = fmt(v);
    }
    plot.ticks = Array.from({ length: ticks }, (_, i) =>
      add("text", { y: h - 3, "text-anchor": i === 0 ? "start" : i === ticks - 1 ? "end" : "middle" }, axes));
  }
  plot.ticks.forEach((tick, i) => {
    const j = Math.round((i * (data.length - 1)) / (ticks - 1));
    tick.setAttribute("x", xs[j]);
    tick.textContent = clock(times[j]);
  });
  if (lines.childElementCount !== keys.length * 2) {
    lines.replaceChildren();
    keys.forEach((_, i) => {
      add("path", { stroke: colors[i], "stroke-width": 2.2 }, lines);
      add("path", { stroke: colors[i], "stroke-width": 5 }, lines);
    });
  }
  keys.forEach((key, i) => {
    let path = "", dots = "", move = true;
    data.forEach((d, j) => {
      const value = d.delta?.[key];
      if (value == null) {
        move = true;
        return;
      }
      const point = xs[j] + " " + y(value);
      if (move || j === data.length - 1 || data.length < 30) dots += "M" + point + "h0.01";
      path += (move ? "M" : "L") + point;
      move = false;
    });
    lines.children[i * 2].setAttribute("d", path);
    lines.children[i * 2 + 1].setAttribute("d", dots);
  });
  Object.assign(plot, { data, xs, keys });
  showPoint(plot);
}
function trafficKpis(id) {
  const f = feed?.current?.front;
  metrics(id, [
    ["Total requests", fmt(f?.total), "Through load balancer", "blue", "traffic"],
    ["OK", fmt(f?.ok), "HTTP 2xx & 3xx", "ok", "check"],
    ["Failed", fmt(f?.failed), "HTTP 4xx & 5xx", "bad", "fail"],
    ["Success rate", percent(f?.ok, f?.total), "Of all responses", "blue", "overview"],
  ]);
}
function recovery(id) {
  const [count, active, closed, avg] = stats();
  metrics(id, [
    ["Total outages", fmt(count), "This session", "blue", "incidents"],
    ["Ongoing", signal() ? fmt(active) : "—", "Servers down now", "bad", "fail"],
    ["Recovered", fmt(closed), "Back online", "ok", "check"],
    ["Avg recovery", duration(avg), "Per outage", "blue", "timer"],
  ]);
}
function inventory() {
  return novaState === "connected" ? samples.at(-1).servers.filter(vm=>!feed?.servers||feed.servers.includes(vm.id)) : null;
}
// A delta belongs to (previous.at, sample.at]. Never prorate a boundary
// interval or treat missing measurements as successful requests.
function responseWindows(source) {
  const end = Date.parse(source?.current?.at);
  if (source?.state !== "live" || !Number.isFinite(end)) return [];
  const samples = source.samples || [];
  return [60, 300].map(seconds => {
    const start = end - seconds * 1000;
    let ok = 0, failed = 0, observedMs = 0;
    for (let i = 1; i < samples.length; i++) {
      const from = Date.parse(samples[i - 1].at);
      const to = Date.parse(samples[i].at);
      const d = samples[i].delta;
      if (!(from >= start && to <= end && to > from) || !d) continue;
      if (![d.ok, d.failed].every(n => Number.isSafeInteger(n) && n >= 0)) continue;
      observedMs += to - from;
      ok += d.ok;
      failed += d.failed;
    }
    return {
      seconds, start: new Date(start).toISOString(), end: new Date(end).toISOString(),
      observed_s: observedMs / 1000,
      ok: observedMs ? ok : null, failed: observedMs ? failed : null,
      total: observedMs ? ok + failed : null,
    };
  });
}

function report() {
  const vms = inventory();
  $("reportDate").textContent = stamp(Date.now());
  $("reportScope").textContent =
    scopeTitle() + " · Last update " +
    stamp(feed?.current?.at) +
    " · Started " +
    stamp(feed?.started) +
    " · Counter resets: " +
    (feed?.resets ?? "—") +
    ". Keeps the latest 100 outages per group.";
  const f = feed?.current?.front;
  const totals = responseWindows(feed).map(w => [
    "Last " + w.seconds / 60 + " min",
    w.observed_s.toFixed(1) + " s",
    ...[w.total, w.ok, w.failed].map(n => n === null ? "—" : fmt(n)),
    percent(w.ok, w.total),
  ]);
  if (f) totals.push(["Proxy total", "—", fmt(f.total), fmt(f.ok), fmt(f.failed), percent(f.ok, f.total)]);
  table("reportTotals", ["Window", "Observed", "Requests", "OK", "Failed", "Success rate"], totals);
  trafficTable("reportTraffic");
  const [count, , closed, avg] = stats();
  $("reportStats").textContent =
    count +
    " server outages · " +
    closed +
    " recovered · Avg recovery " +
    duration(avg) +
    " · " +
    incidents().filter((i) => i.name === "BACKEND").length +
    " full group outages";
  incidentTable("reportLog", incidents());
  table(
    "reportVM",
    ["Server", "State", "IP", "vCPU", "RAM (MB)"],
    (vms || []).map((v) => [v.name, v.status, v.ipv4.join(", "), v.vcpus, v.ram_mb]),
    vms ? "No servers" : "Servers unavailable",
  );
}
function renderPage() {
  $("scopeRow").hidden=!feed?.groups?.length||!["overview","traffic","diagnostics","incidents","reports"].includes(page);
  if (document.hidden) return;
  const live = signal(),
    disabled = feed?.state === "disabled",
    at = feed?.current?.at;
  $("proxy").className = live ? "online" : "";
  $("proxyLabel").textContent = live
    ? "Traffic live"
    : disabled
      ? "Traffic off"
      : "Traffic offline";
  $("notice").hidden = page === "settings" || page === "servers" || page === "diagnostics" || page === "self-healing" || live || !feed;
  $("notice").textContent = disabled
    ? "Traffic monitoring is off. Enable HAProxy metrics and restart the dashboard with --lab."
    : "Live traffic data is unavailable right now. Check the connection and try again.";
  $("fresh").className = "fresh" + (live ? " live" : "");
  $("fresh").replaceChildren();
  if (page !== "servers" && page !== "settings" && page !== "self-healing") {
    if (live) $("fresh").append(dot("var(--mint)"));
    $("fresh").append(live ? "Live · " + clock(at) : feed ? "No live traffic" : "Connecting…");
  }
  if (page === "overview") {
    const healthy = rows().filter(([, s]) => s.status === "UP").length;
    $("subtitle").textContent = live
      ? `Status: ${feed.current.pool.status} · ${healthy} of ${rows().length} servers online`
      : pages.overview[1];
    trafficKpis("kpis");
    distribution();
    if (changed("legend", rows().map(([key]) => key))) $("legend").replaceChildren(
      ...rows().map(([key], i) => {
        const n = element("span", "", displayName(key));
        n.prepend(dot(palette[i]));
        return n;
      }),
      element("span", "muted", "Requests / update"),
    );
    chart(
      "series",
      rows().map((r) => r[0]),
      palette,
      Number($("range").value),
    );
    trafficTable("backends", true);
    incidentTable("recent", incidents().slice(0, 3));
  } else if (page === "traffic") {
    trafficKpis("trafficKpis");
    chart("httpChart", ["ok", "failed"], ["var(--mint)", "var(--red)"], 300);
    trafficTable("breakdown");
  } else if (page === "incidents") {
    recovery("recoveryKpis");
    incidentTable(
      "incidentLog",
      incidents().filter((i) => $("filter").value === "all" || i.state === $("filter").value),
    );
  } else if (page === "diagnostics") paintDiagnostics();
  else if (page === "reports") report();
  else if (page === "servers") paintServers();
}
function download(type) {
  const snapshot = { generated: new Date().toISOString(), nova: inventory(), traffic: {...feed, groups:undefined, title:scopeTitle()} };
  snapshot.response_windows = responseWindows(feed);
  const lines = [
    ["section", "target", "state", "start_utc", "end_utc", "duration_s", "successful", "failed", "total"],
  ];
  const f = feed?.current?.front;
  if (f) lines.push(["traffic", "frontend", "", feed.current.at, "", "", f.ok, f.failed, f.total]);
  for (const w of snapshot.response_windows) {
    lines.push(["window", "frontend", "", w.start, w.end, w.observed_s, w.ok, w.failed, w.total]);
  }
  rows().forEach(([k, v]) =>
    lines.push(["traffic", displayName(k), v.status, feed.current.at, "", "", v.ok, v.failed, v.total]),
  );
  incidents().forEach((i) =>
    lines.push([
      "incident",
      displayName(i.name),
      i.state,
      i.start,
      i.end,
      i.state === "recovered" ? i.seconds : "",
      "",
      "",
      "",
    ]),
  );
  const text =
    type === "json" ? JSON.stringify(snapshot, null, 2) : lines.map((r,i) => [i?scopeTitle():"listener",...r].map(v=>{
      const raw=String(v??"");
      const safe=/^\s*[=+@-]/.test(raw)?"'"+raw:raw;
      return '"'+safe.replaceAll('"','""')+'"';
    }).join(",")).join("\r\n");
  const a = element("a", "");
  a.download = "cloudpilot-" + Date.now() + "." + type;
  a.href = URL.createObjectURL(new Blob([text], { type: type === "json" ? "application/json" : "text/csv" }));
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1500);
}
function route() {
  const id = location.hash.slice(1);
  page = Object.hasOwn(pages, id) ? id : "overview";
  for (const k in pages) {
    $(k).hidden = k !== page;
    const a = $("nav-" + k);
    if (k === page) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
  document.title = "CloudPilot · " + pages[page][0];
  $("pageTitle").textContent = $("crumb").textContent = pages[page][0];
  $("subtitle").textContent = pages[page][1];
  renderPage();
  redraw();
  window.scrollTo(0, 0);
}
function theme() {
  const dark = document.documentElement.dataset.theme === "dark";
  $("theme").replaceChildren(icon(dark ? "sun" : "moon"));
  $("theme").title = dark ? "Use light mode" : "Use dark mode";
  $("theme").setAttribute("aria-label", $("theme").title);
}
for (const [key, [label]] of Object.entries(pages)) {
  const a = element("a", "", label);
  a.id = "nav-" + key;
  a.href = "#" + key;
  a.prepend(icon(key));
  $("nav").append(a);
}
$("theme").onclick = () => {
  document.documentElement.dataset.theme =
    document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  try {
    localStorage.setItem("cp-theme", document.documentElement.dataset.theme);
  } catch {}
  theme();
  renderPage();
  redraw();
};
$("print").onclick = () => {
  report();
  window.print();
};
$("csv").onclick = () => download("csv");
$("json").onclick = () => download("json");
$("filter").onchange = $("range").onchange = renderPage;
window.addEventListener("hashchange", route);
let resizeFrame = 0;
window.addEventListener("resize", () => {
  if (document.hidden || resizeFrame) return;
  resizeFrame = requestAnimationFrame(() => {
    resizeFrame = 0;
    renderPage();
    redraw();
  });
});
theme();
route();

// Keep one outstanding poll. The backend samples continuously even with no viewer.
let pollTimer, pendingPoll, selectedGroup="";
function choose(id){
  selectedGroup=id;
  pendingPoll?.abort();
  pendingPoll=null;
  feed=null;
  setVip(null);
  renderPage();
  update();
}
window.showTraffic=id=>{location.hash="#traffic";choose(id);};
$("scopeChoice").onchange=e=>choose(e.target.value);
async function update() {
  if (document.hidden || pendingPoll) return;
  clearTimeout(pollTimer);
  const controller = new AbortController();
  pendingPoll = controller;
  const timeout = setTimeout(() => controller.abort(), 5000);
  try {
    const r = await fetch("/api/traffic"+(selectedGroup?"?group="+encodeURIComponent(selectedGroup):""), { cache: "no-store", signal: controller.signal });
    if(r.status===404 && pendingPoll===controller){
      selectedGroup="";
      feed=null;
      setVip(null);
    }
    if (!r.ok) throw Error("offline");
    const next = await r.json();
    if (pendingPoll !== controller) return;
    feed = next;
    if(changed("scopeChoice",feed.groups)){
      $("scopeChoice").replaceChildren(...(feed.groups||[]).map(g=>new Option(g.title,g.id)));
    }
    if(feed.group)$("scopeChoice").value=feed.group;
    setVip(feed.site);
    if (feed.state === "disabled" && !location.hash) location.replace("#servers");
  } catch {
    if (pendingPoll !== controller) return;
    feed = { ...feed, state: "offline", current: null };
  } finally {
    clearTimeout(timeout);
    if (pendingPoll === controller) {
      pendingPoll = null;
      if (!document.hidden) pollTimer = setTimeout(update, 2000);
    }
  }
  renderPage();
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    clearTimeout(pollTimer);
    pendingPoll?.abort();
    pendingPoll = null;
    return;
  }
  update();
});
update();
