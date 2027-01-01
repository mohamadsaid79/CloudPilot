const $ = id => document.getElementById(id);
const COLORS = {blue: "#579bff", muted: "#94a3b8", grid: "#27364b"};
const timeFormat = new Intl.DateTimeFormat("en-GB", {timeStyle: "medium"});
const clock = value => timeFormat.format(new Date(value));
const labels = {
    unauthorized: "Invalid credentials",
    unconfigured: "Setup incomplete",
    disconnected: "Disconnected",
    stale: "Connection lost"
};
let samples = [];
let timer;
let lastEvents = null;

function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text != null) node.textContent = text;
    return node;
}

function setVip(value) {
    const link = $("demoLink");
    if (value && link.getAttribute("href") === value) return;
    link.hidden = true;
    link.removeAttribute("href");
    if (!value) return;
    try {
        const target = new URL(value);
        if (!["https:", "http:"].includes(target.protocol) || target.username || target.password) return;
        link.href = target.href;
        link.hidden = false;
        link.removeAttribute("aria-disabled");
    } catch {
        // No VIP configured. Never substitute a local web server.
    }
}

function card(vm, history) {
    const node = element("article", "server-card");
    const title = element("div", "server-top");
    const state = vm.status === "ACTIVE" ? "healthy" : vm.status === "ERROR" ? "offline" : "unknown";
    title.append(element("h3", "server-name", vm.name || vm.id),
                 element("span", "server-status " + state, vm.status));
    const details = element("dl", "details");
    const size = (n, unit) => n == null ? "—" : n + " " + unit;
    for (const [label, value] of [
        ["IPv4", vm.ipv4.join(", ") || "—"],
        ["vCPU", vm.vcpus ?? "—"],
        ["RAM", size(vm.ram_mb, "MB")],
        ["Disk", size(vm.disk_gb, "GB")]
    ]) {
        const item = element("div", "");
        item.append(element("dt", "", label), element("dd", "", value));
        details.append(item);
    }
    const strip = element("div", "strip");
    strip.setAttribute("aria-hidden", "true");
    let active = 0, known = 0;
    for (const row of history) {
        const status = row.byId.get(vm.id)?.status;
        if (status) known++;
        if (status === "ACTIVE") active++;
        const mark = element("i", status === "ACTIVE" ? "" : status ? "inactive" : "unknown");
        mark.title = row.time + " · " + (status || "No reading");
        strip.append(mark);
    }
    node.append(title, element("code", "vm-uuid", vm.id), details, strip,
        element("p", "pass-count", active + "/" + known + " checks online"));
    window.addVMControls?.(node, vm);
    window.addDeleteControl?.(node, vm);
    return node;
}

function renderEvents(rows) {
    const events = [];
    for (let n = 0; n < rows.length; n++) {
        const row = rows[n], prev = rows[n-1];
        const add = (type, text) => events.unshift([row.time, type, text]);
        if (row.state !== "connected") {
            if (prev?.state !== row.state) add("warning", labels[row.state]);
            continue;
        }
        if (!prev) continue;
        if (prev.state !== "connected") {
            add("recovery", "Connection restored");
            continue;
        }
        for (const [id, vm] of row.byId) {
            const old = prev.byId.get(id);
            if (!old) add("recovery", vm.name + " added");
            else if (vm.status !== old.status)
                add(vm.status === "ACTIVE" ? "recovery" : "warning",
                    vm.name + " · " + old.status + " → " + vm.status);
        }
        for (const [id, vm] of prev.byId) {
            if (!row.byId.has(id)) add("warning", vm.name + " removed");
        }
    }
    const key = JSON.stringify(events);
    if (key === lastEvents) return;
    lastEvents = key;
    const nodes = events.map(([time, type, text]) => {
        const line = element("div", "event-row");
        const message = element("div", "event-message");
        message.append(element("span", "event-indicator " + type), element("span", "", text));
        line.append(element("time", "event-time", time), message);
        return line;
    });
    $("events").replaceChildren(...(nodes.length ? nodes : [
        element("div", "empty-events", "No recent changes.")
    ]));
}

let novaState = "connecting";
let lastFrame = "";
let paintedHistory = null;
let paintedState = null;

function render(rows) {
    if (!Array.isArray(rows) || !rows.length) throw Error("Missing history");
    const recent = rows.slice(-60);
    for (const row of recent) {
        if (row.source !== "openstack" || !Number.isFinite(Date.parse(row.checked_at)) ||
            (row.state === "connected" ? !Array.isArray(row.servers) ||
                !Number.isFinite(row.latency_ms) : !Object.hasOwn(labels, row.state))) {
            throw Error("Unexpected inventory sample");
        }
    }
    samples = recent;
    novaState = samples.at(-1).state;
    paintNova();
}

function paintNova() {
    if (document.hidden) return;
    const last = samples.at(-1);
    const connected = novaState === "connected";
    const message = connected ? "Servers connected" : labels[novaState] || "Checking servers…";
    if ($("summary").textContent !== message) {
        $("summary").textContent = message;
        $("service").className = connected ? "service online" : "service unknown";
    }
    if (!$("servers").hidden) paintServers();
    if (!$("diagnostics").hidden) paintDiagnostics();
}

function paintServers() {
    if (document.hidden || $("servers").hidden || novaState === "connecting") return;
    const last = samples.at(-1);
    if (paintedHistory === samples && paintedState === novaState) return;
    const changed = paintedHistory !== samples;
    if (changed && samples.length) {
        // Only the visible inventory needs per-VM maps and formatted history.
        for (const row of samples) {
            row.time = clock(row.checked_at);
            row.byId = new Map((row.servers || []).map(vm => [vm.id, vm]));
        }
        renderEvents(samples);
        drawMainChart();
    }
    paintedHistory = samples;
    paintedState = novaState;
    const stale = novaState === "stale";
    $("lastChecked").textContent = stale ? "Paused" : "Updated " + last.time;
    if (novaState !== "connected") {
        $("stream").className = "";
        $("stream").textContent = stale ? "Offline" : "Retrying";
        $("healthyCount").textContent = "Status unknown";
        $("members").replaceChildren(element("div", "loading",
            novaState === "unauthorized" || novaState === "unconfigured"
                ? "Check your credentials and restart the dashboard."
                : "Waiting for server status…"));
        $("members").firstElementChild.classList.add("nova-notice");
        if (stale) $("caption").textContent = "Showing last saved data · Connection lost";
        return;
    }
    const total = last.servers.length;
    const active = last.servers.filter(vm => vm.status === "ACTIVE").length;
    $("stream").textContent = "Live";
    $("stream").className = "live";
    $("healthyCount").textContent = active + " of " + total + " online";
    $("members").replaceChildren(...(total ? last.servers.map(vm => card(vm, samples)) : [
        element("div", "loading", "Connected · No servers yet.")
    ]));
}

function setupCanvas(canvas) {
    const ratio = window.devicePixelRatio || 1;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const w = Math.round(width * ratio), h = Math.round(height * ratio);
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    return {
        ctx,
        width,
        height
    };

}


/* =========================
   Draw Chart Line
========================= */

function drawLine(
    ctx,
    values,
    color,
    left,
    top,
    width,
    height,
    maxValue
) {
    // Close each filled segment at a gap so missing checks stay visible.
    const fill = ctx.createLinearGradient(0, top, 0, top + height);
    fill.addColorStop(0, color + "48");
    fill.addColorStop(1, color + "00");
    ctx.fillStyle = fill;
    const xAt = i => left + width * (values.length === 1 ? .5 : i / (values.length - 1));
    const yAt = v => top + height * (1 - v / maxValue);
    let connected = false;
    values.forEach((v, i) => {
        if (v === null) return;
        if (!connected) {
            ctx.beginPath();
            ctx.moveTo(xAt(i), top + height);
        }
        ctx.lineTo(xAt(i), yAt(v));
        connected = Number.isFinite(values[i + 1]);
        if (!connected) {
            ctx.lineTo(xAt(i), top + height);
            ctx.fill();
        }
    });
    ctx.beginPath();
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2.5;
    ctx.lineJoin = "round";
    ctx.lineCap = "round";
    values.forEach((value, index) => {
        if (value === null) {
            connected = false;
            return;
        }
        const x = xAt(index), y = yAt(value);
        if (connected) {
            ctx.lineTo(x, y);
        } else {
            ctx.moveTo(x, y);
        }
        ctx.fillRect(x - 1.5, y - 1.5, 3, 3);
        connected = true;
    });
    ctx.stroke();
    if (Number.isFinite(values.at(-1))) {
        const x = xAt(values.length - 1), y = yAt(values.at(-1));
        for (const [radius, opacity] of [[9, .18], [4, 1]]) {
            ctx.beginPath();
            ctx.globalAlpha = opacity;
            ctx.arc(x, y, radius, 0, 2 * Math.PI);
            ctx.fill();
        }
        ctx.globalAlpha = 1;
    }
}


function drawMainChart() {
    if ($("servers").hidden) return;
    const css = getComputedStyle(document.documentElement);
    for(const key in COLORS) COLORS[key] = css.getPropertyValue("--" + key).trim();
    const canvas = $("responseChart");
    const currentSamples = samples.slice(-Number($("chartRange").value));
    const series = currentSamples.map(row =>
        row.state === "connected" && Number.isFinite(row.latency_ms) ? row.latency_ms : null);
    const values = series.filter(Number.isFinite);
    $("novaWaiting").hidden = values.length > 0;
    $("novaPlot").hidden = $("novaStats").hidden = !values.length;
    const count = currentSamples.length;
    $("caption").textContent = novaState === "stale" ? "Showing last saved data · Connection lost"
        : count + (count === 1 ? " check" : " checks") + " · " + values.length + " with data";
    if (!values.length) return;
    const metric = (id, value) => {
        $(id).replaceChildren(Number.isFinite(value) ? String(+value.toFixed(1)) : "—");
        if (Number.isFinite(value)) $(id).append(element("small", "", " ms"));
    };
    metric("novaLatest", series.at(-1));
    metric("novaAvg", values.reduce((a, b) => a + b, 0) / values.length);
    metric("novaPeak", Math.max(...values));
    const { ctx, width, height } = setupCanvas(canvas);
    const padding = {
        top: 15,
        right: 15,
        bottom: 32,
        left: 78
    };
    const chartWidth =
        width - padding.left - padding.right;
    const chartHeight =
        height - padding.top - padding.bottom;
    if (chartWidth <= 0 || chartHeight <= 0) {
        return;
    }

    const maxValue = Math.ceil(
        Math.max(1, ...values) * 1.2
    );
    ctx.font = '12px "Segoe UI", Arial';
    ctx.textBaseline = "middle";
    // Horizontal grid
    for (let i = 0; i <= 4; i++) {
        const y = padding.top +
            (chartHeight / 4) * i;
        const value = maxValue -
            (maxValue / 4) * i;
        ctx.beginPath();
        ctx.strokeStyle = COLORS.grid;
        ctx.lineWidth = 1;
        ctx.setLineDash([3, 5]);
        ctx.moveTo(padding.left, y);
        ctx.lineTo(width - padding.right, y);
        ctx.stroke();
        ctx.fillStyle = COLORS.muted;
        ctx.textAlign = "right";
        ctx.fillText(
            `${Number(value.toFixed(1))} ms`,
            padding.left - 10,
            y
        );
    }
    ctx.setLineDash([]);
    // Time labels
    const labelCount = Math.min(
        currentSamples.length,
        Math.max(1, Math.floor(chartWidth / 85))
    );
    for (let i = 0; i < labelCount; i++) {
        const index = labelCount === 1
            ? currentSamples.length - 1
            : Math.round(
                i * (currentSamples.length - 1) /
                (labelCount - 1)
            );
        const x = currentSamples.length === 1
            ? padding.left + chartWidth / 2
            : padding.left +
                (index / (currentSamples.length - 1))
                * chartWidth;
        ctx.fillStyle = COLORS.muted;
        ctx.textAlign = index === currentSamples.length - 1
            && currentSamples.length > 1
            ? "right"
            : "center";
        ctx.fillText(
            currentSamples[index].time,
            x,
            height - 10
        );
    }
    drawLine(ctx, series, COLORS.blue,
             padding.left, padding.top, chartWidth, chartHeight, maxValue);
}

const stream = new EventSource("/api/live");
// SSE frames contain the full rolling window. Keep just the newest while hidden.
let receivedAt = 0;
function stale() {
    clearTimeout(timer);
    lastFrame = "";
    novaState = "stale";
    paintNova();
}
function applyFrame() {
    if (document.hidden) return;
    if (!lastFrame || Date.now() - receivedAt > 16000) return stale();
    try {
        render(JSON.parse(lastFrame));
    } catch {
        stale();
    }
}
stream.onerror = stale;
stream.onmessage = event => {
    lastFrame = event.data;
    receivedAt = Date.now();
    clearTimeout(timer);
    timer = setTimeout(stale, 16000);
    applyFrame();
};
timer = setTimeout(stale, 16000);
document.addEventListener("visibilitychange", applyFrame);
function redraw() {
    if (!document.hidden && samples.length) drawMainChart();
}
$("chartRange").addEventListener("change", redraw);
