const $ = (id) => document.getElementById(id);

const requestBtn = $("requestBtn");
const history = [];

function updateChart(value) {
    history.push(value);

    if (history.length > 20) {
        history.shift();
    }

    const max = Math.max(...history, 1) * 1.2;

    const points = history.map((item, index) => {
        const x = history.length === 1
            ? 90
            : 5 + (index / (history.length - 1)) * 170;

        const y = 45 - (item / max) * 40;

        return [x, y];
    });

    $("chart").setAttribute(
        "points",
        points.map(point => point.join(",")).join(" ")
    );

    const last = points[points.length - 1];

    $("chartPoint").setAttribute("cx", last[0]);
    $("chartPoint").setAttribute("cy", last[1]);
    $("chartPoint").setAttribute("visibility", "visible");
}

function updateTime() {
    $("time").textContent =
        new Date().toLocaleTimeString("en-GB");
}

async function checkServer() {
    requestBtn.disabled = true;
    $("buttonText").textContent = "Checking...";

    const controller = new AbortController();

    const timeout = setTimeout(() => {
        controller.abort();
    }, 5000);

    try {
        const start = performance.now();

        const response = await fetch("/health", {
            method: "GET",
            cache: "no-store",
            signal: controller.signal
        });

        if (!response.ok) {
            throw new Error(`HTTP ${response.status}`);
        }

        const data = await response.json();

        const duration = performance.now() - start;

        if (data.status !== "ok" || !data.instance) {
            throw new Error("Invalid health response");
        }

        $("serverName").textContent = data.instance;

        $("responseTime").textContent =
            `${duration.toFixed(1)} ms`;

        $("healthStatus").textContent =
            `${response.status} OK`;

        $("healthStatus").className = "success";

        $("badge").textContent = "Healthy";
        $("badge").className = "badge healthy";

        $("service").className = "service online";
        $("serviceText").textContent = "Service online";

        updateChart(duration);

    } catch (error) {

        $("serverName").textContent = "Unavailable";

        $("responseTime").textContent = "—";

        $("healthStatus").textContent =
            error.name === "AbortError"
                ? "Timeout"
                : error.message.startsWith("HTTP ")
                    ? error.message
                    : "Failed";

        $("healthStatus").className = "error";

        $("badge").textContent = "Offline";
        $("badge").className = "badge offline";

        $("service").className = "service offline";
        $("serviceText").textContent = "Check failed";

        history.length = 0;
        $("chart").setAttribute("points", "");
        $("chartPoint").setAttribute("visibility", "hidden");

    } finally {

        clearTimeout(timeout);

        updateTime();

        requestBtn.disabled = false;

        $("buttonText").textContent =
            "Send another request";
    }
}

requestBtn.addEventListener("click", checkServer);

checkServer();