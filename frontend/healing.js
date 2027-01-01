(() => {
    const byId = id => document.getElementById(id);
    const root = byId("healingServers");
    const message = byId("healingResult");
    const refreshButton = byId("healingRefresh");
    let busy = false, loading = false, previous = "";
    const visible = () => location.hash === "#self-healing";
    function node(tag, value, cls = "") {
        const el = document.createElement(tag);
        el.textContent = value;
        el.className = cls;
        return el;
    }
    function note(text, error = false) {
        message.textContent = text;
        message.className = error ? "pool-bad" : "muted";
    }
    async function api(path = "", body) {
        const res = await fetch("/api/self-healing" + path, {
            method: body ? "POST" : "GET", cache: "no-store", redirect: "error",
            headers: {"Content-Type": "application/json", "X-CloudPilot": "dashboard"},
            body: body ? JSON.stringify(body) : undefined
        });
        if (res.status === 401) {
            location.replace("/login.html#self-healing");
            throw Error("Sign in again.");
        }
        const data = await res.json();
        if (!res.ok) throw Error(typeof data.detail === "string" ? data.detail : "Check self-healing configuration.");
        return data;
    }
    function card(vm, enrolled, canEnroll, identityChanged = false) {
        const box = node("div", "", "server-card");
        const top = node("div", "", "server-top");
        top.append(node("h3", vm.name, "server-name"),
            node("span", vm.status, "server-status " + (vm.status === "ACTIVE" ? "healthy" : "unknown")));
        box.append(top, node("code", vm.id, "vm-uuid"),
            node("span", enrolled ? "Enrolled" : identityChanged ? "Name changed — remove old enrollment" : "Not enrolled",
                enrolled ? "pool-good" : "muted"));
        const btn = node("button", enrolled ? "Remove enrollment" : "Enable self-healing",
            enrolled ? "button" : "button primary");
        btn.type = "button";
        btn.disabled = !enrolled && !canEnroll;
        btn.onclick = () => change(vm, enrolled ? "remove" : "enroll");
        box.append(btn);
        return box;
    }
    function render(data) {
        byId("healingCount").textContent = Object.keys(data.targets).length;
        byId("healingState").textContent = data.paused ? "Paused" : !data.live ? "Live control disabled" :
            !data.inventory_fresh ? "Waiting for Nova" : "Monitoring";
        const key = JSON.stringify(data);
        if (key === previous) return;
        previous = key;
        const cards = [], matched = new Set();
        for (const vm of data.servers) {
            const enrolled = data.targets[vm.id] === vm.name;
            const identityChanged = Object.hasOwn(data.targets, vm.id) && !enrolled;
            if (enrolled) matched.add(vm.id);
            cards.push(card(vm, enrolled, data.live && vm.status === "ACTIVE" &&
                !identityChanged && Object.keys(data.targets).length < 64, identityChanged));
        }
        for (const [id, name] of Object.entries(data.targets)) {
            if (!matched.has(id)) cards.push(card({id, name, status:"Not verified"}, true, false));
        }
        if (!data.inventory_fresh) cards.unshift(node("p", "Nova inventory unavailable. New enrollments are disabled until it returns.", "muted"));
        root.replaceChildren(...(cards.length ? cards : [node("p", "No OpenStack VMs found.", "muted")]));
    }
    async function refresh() {
        if (!visible() || busy || loading) return;
        loading = true;
        refreshButton.disabled = true;
        try {
            render(await api());
            if (message.dataset.refreshError) {
                note("");
                delete message.dataset.refreshError;
            }
        } catch (e) {
            byId("healingState").textContent = "Unavailable";
            byId("healingCount").textContent = "—";
            root.replaceChildren(node("p", "Cannot verify enrollment. Refresh to try again.", "muted"));
            previous = "";
            note(e.message, true);
            message.dataset.refreshError = "1";
        } finally {
            loading = false;
            refreshButton.disabled = false;
        }
    }
    async function change(vm, action) {
        if (busy || loading) return;
        const prompt = action === "enroll"
            ? "Enable automatic recovery for " + vm.name + "? This VM may be automatically started after a sudden power loss."
            : "Remove " + vm.name + " from automatic recovery? No power command will be sent.";
        if (!window.confirm(prompt)) return;
        busy = true;
        for (const btn of root.querySelectorAll("button")) btn.disabled = true;
        refreshButton.disabled = true;
        try {
            const result = await api("/" + encodeURIComponent(vm.id), {action, name: vm.name});
            delete message.dataset.refreshError;
            note(result.message);
        } catch (e) {
            note(e.message, true);
        } finally {
            previous = "";
            busy = false;
            await refresh();
            refreshButton.disabled = false;
        }
    }
    refreshButton.onclick = refresh;
    window.addEventListener("hashchange", refresh);
    setInterval(refresh, 5000);
    refresh();
})();
