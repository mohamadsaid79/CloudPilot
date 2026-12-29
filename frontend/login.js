(() => {
    document.documentElement.dataset.theme = localStorage.getItem("cp-theme") || "dark";
    const form = document.querySelector("#signin");
    const token = document.querySelector("#secret");
    const button = form.querySelector("button");
    const info = form.querySelector('[role="alert"]');
    form.onsubmit = async event => {
        event.preventDefault();
        if (button.disabled) return;
        button.disabled = true;
        info.textContent = "";
        try {
            const body = JSON.stringify({token: token.value.trim()});
            token.value = "";
            const result = await fetch("/api/session/login", {
                method: "POST", redirect: "error", body,
                headers: {"Content-Type": "application/json", "X-CloudPilot": "dashboard"}
            });
            if (result.ok) {
                location.replace("/api/dashboard" + (location.hash || "#servers"));
                return;
            }
            info.textContent = (await result.json()).detail || "Invalid token. Please try again.";
        } catch {
            info.textContent = "Can't connect right now. Please try again.";
        }
        button.disabled = false;
        token.focus();
    };
})();
