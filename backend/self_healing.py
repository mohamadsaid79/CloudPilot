"""CloudPilot Linux lab add-on. Run with the project .venv Python from the repo root.
install | check | pause | resume | uninstall. Restart the dashboard after install/uninstall.
Only one dashboard process should manage this lab. Pause before guest shutdown or maintenance.
"""
import asyncio
import logging
import os
from pathlib import Path
import sys
import time
from datetime import datetime, timezone

PROJECT = "6119fa535b734513ac7df27e98552df3"
TARGETS = {"913aff39-f8f6-44fc-b79e-95c35845bf79": "cloudpilot-web-01",
           "84b61538-e72e-4279-9d48-d5ae33e1a138": "cloudpilot-web-02"}
SCOPE = "linux-healing-v1"
PAUSE = Path.home() / "CloudPilot" / "pause-healing"
held = {}
log = logging.getLogger("uvicorn.error")


def manual(key, action):
    # Called under the same lock as automated starts, only for confirmed live controls.
    if action in ("stop", "reboot"):
        held[key] = time.monotonic() + (180 if action == "reboot" else 900)
    elif action == "start":
        held.pop(key, None)


def operator_stop(conn, key):
    # Check the recent Nova action trail for an explicit API stop (CLI/Horizon).
    response = conn.compute.get("/servers/" + key + "/os-instance-actions")
    response.raise_for_status()
    actions = response.json()["instanceActions"]
    if not isinstance(actions, list):
        raise ValueError("Invalid Nova action history")
    for row in sorted(actions, key=lambda r: r["start_time"], reverse=True):
        if row["action"] in ("start", "create", "reboot"):
            break
        if row["action"] == "stop":
            when = datetime.fromisoformat(row["start_time"].replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if time.time() - when.timestamp() <= 900 and row["user_id"]:
                return True
    return False


def attempt(store, key):
    from backend import controls, guarded_controls as guard
    if not guard._lock.acquire(blocking=False):
        return "busy"
    try:
        if held.get(key, 0) > time.monotonic() or PAUSE.exists() or not guard.settings()[1]:
            return "manual"
        conn = controls.get_controller()
        try:
            if guard.project_id(conn) != PROJECT:
                return "wrong project"
            vm = guard.server(conn, key)
            if vm.name != TARGETS[key] or vm.status != "SHUTOFF":
                return "state changed"
            if operator_stop(conn, key):
                return "manual"
            if PAUSE.exists() or not guard.settings()[1]:
                return "manual"
            record = store.load(SCOPE, {})
            if time.time() - record.get(key, 0) < 300:
                return "cooldown"
            guard.validate(conn, key, "start")
            # Reserve before dispatch. Never retry an ambiguous timeout automatically.
            record[key] = time.time()
            store.save(SCOPE, record)
            try:
                controls.start_server(conn, key)
            except Exception:
                return "start unconfirmed"
            return "requested"
        finally:
            conn.close()
    finally:
        guard._lock.release()


class Watch:
    def __init__(self):
        self.reset()
        self.waiting = {}

    def reset(self):
        self.up = {}
        self.down = {}

    def observe(self, rows):
        due = []
        by_id = {s["id"]: s for s in rows}
        for key, name in TARGETS.items():
            row = by_id.get(key)
            status = row["status"] if row and row["name"] == name else None
            if status == "ACTIVE":
                self.up[key] = min(2, self.up.get(key, 0) + 1)
                self.down[key] = 0
            elif status == "SHUTOFF" and self.up.get(key) == 2:
                self.down[key] = self.down.get(key, 0) + 1
                if self.down[key] >= 2:
                    due.append(key)
            else:
                self.up[key] = self.down[key] = 0
        return due


async def notify(state, key, message):
    from backend import telegram_alerts as tg
    text = "CloudPilot • " + TARGETS[key] + "\n" + message + "\n" + tg.stamp()
    log.info("%s", text)
    try:
        token, enabled = tg.credentials()
        if not token or not enabled:
            return
        alerts = state.alerts
        async with alerts.lock:
            for target in alerts.data["targets"].values():
                if target["enabled"] and str(target["bot"]) == token.split(":")[0]:
                    target["pending"].append({"text": text, "attempts": 0})
            alerts.save()
    except Exception as exc:
        log.warning("Healing alert queue failed (%s)", type(exc).__name__)


async def cycle(state, watch, rows):
    due = watch.observe(rows)
    for key, deadline in list(watch.waiting.items()):
        if any(r["id"] == key and r["status"] == "ACTIVE" for r in rows):
            del watch.waiting[key]
            await notify(state, key, "🟢 Nova ACTIVE. HAProxy checks website recovery separately.")
        elif time.monotonic() >= deadline:
            del watch.waiting[key]
            await notify(state, key, "⚠️ No ACTIVE confirmation in 180s. Check Nova manually.")
    for key in due:
        try:
            result = await asyncio.to_thread(attempt, state.store, key)
        except Exception as exc:
            result = "checks failed: " + type(exc).__name__
        if result == "busy" and watch.down[key] < 5:
            continue
        watch.up[key] = watch.down[key] = 0
        if result == "manual":
            log.info("Self-healing skipped for %s (manual action or paused)", TARGETS[key])
            continue
        if result == "requested":
            watch.waiting[key] = time.monotonic() + 180
            await notify(state, key, "🛠 SHUTOFF confirmed. Automatic start requested from Nova.")
        else:
            await notify(state, key, "⚠️ Auto-start: " + result + ". Check manually. No automatic retry.")


async def worker(state):
    watch = Watch()
    last = 0
    log.info("CloudPilot self-healing loaded for two Linux lab VMs. Pause file: %s", PAUSE)
    while True:
        await asyncio.sleep(1)
        try:
            if PAUSE.exists() or not state.version or time.monotonic() - state.updated > 15:
                watch.reset()
                last = state.version
                continue
            if state.version == last:
                continue
            if state.version != last + 1:
                watch.reset()
            last = state.version
            row = state.history[-1]
            if row["state"] != "connected" or row["servers"] is None:
                watch.reset()
                continue
            await cycle(state, watch, row["servers"])
        except Exception as exc:
            watch.reset()
            log.warning("Self-healing check skipped (%s)", type(exc).__name__)


def check():
    from backend import controls, guarded_controls as guard, telegram_alerts as tg
    from backend.history import Store
    from dotenv import load_dotenv
    load_dotenv(".env", override=True)
    token, enabled = tg.credentials()
    data = Store().load("telegram", {})
    paired = sum(1 for t in data.get("targets", {}).values()
                 if t["enabled"] and token and str(t["bot"]) == token.split(":")[0])
    print("Telegram enabled:", enabled, "| linked targets:", paired, "| paused:", PAUSE.exists())
    if not guard.settings()[1]:
        sys.exit("CLOUDPILOT_CONTROL_MODE must be live for auto-start.")
    conn = controls.get_controller()
    try:
        if guard.project_id(conn) != PROJECT:
            sys.exit("Unexpected project. Check the Linux .env.")
        for key, name in TARGETS.items():
            vm = guard.server(conn, key)
            if vm.name != name:
                sys.exit("Unexpected VM name for " + key)
            print(name, vm.status, "| recent operator stop:", operator_stop(conn, key))
    finally:
        conn.close()
    print("Read-only checks completed. Both VMs must be ACTIVE before arming.")


def cli():
    cmd = sys.argv[1] if len(sys.argv) == 2 else ""
    if cmd in ("pause", "resume"):
        PAUSE.parent.mkdir(mode=0o700, exist_ok=True)
        if cmd == "pause":
            PAUSE.touch(mode=0o600)
        else:
            PAUSE.unlink(missing_ok=True)
        print("Self-healing:", cmd)
        return
    if cmd not in ("install", "uninstall", "check"):
        sys.exit(__doc__)
    sys.path.insert(0, str(Path.cwd()))
    main = Path("backend/main.py")
    guard = Path("backend/guarded_controls.py")
    module = Path("backend/self_healing.py")
    if not main.is_file() or not guard.is_file():
        sys.exit("Run from the CloudPilot root.")
    if cmd == "check":
        try:
            check()
        except Exception as exc:
            sys.exit("Check failed: " + type(exc).__name__ + ". Check Nova, permissions and the .env file.")
        return
    source = Path(__file__).read_bytes()
    if module.exists() and module.read_bytes() != source:
        sys.exit("Different backend/self_healing.py exists. No files changed.")
    a = '    tasks.append(asyncio.create_task(ssh_trust.monitor(state)))'
    b = '            operations[action](conn, key)'
    hooks = [(main, a, a+'\n    from backend import self_healing\n    tasks.append(asyncio.create_task(self_healing.worker(state)))'),
             (guard, b, '            from backend import self_healing\n            self_healing.manual(key, action)\n'+b)]
    planned = {}
    for path, anchor, full in hooks:
        raw = path.read_bytes()
        nl = '\r\n' if b'\r\n' in raw else '\n'
        text = raw.decode().replace('\r\n','\n')
        if text.count(anchor) != 1 or ('self_healing' in text and full not in text):
            sys.exit("Incompatible source: " + str(path) + ". Nothing changed.")
        new = text.replace(full, anchor)
        if cmd == "install":
            new = new.replace(anchor, full)
        compile(new, str(path), "exec")
        planned[path] = new.replace('\n', nl).encode()
    if cmd == "install":
        module.write_bytes(source)
    for path, raw in planned.items():
        if path.read_bytes() != raw:
            tmp = path.with_suffix(".healing.tmp")
            with tmp.open("xb") as out:
                out.write(raw)
            os.replace(tmp, path)
    if cmd == "uninstall":
        module.unlink(missing_ok=True)
    print(cmd + " complete. Restart the CloudPilot launcher.")


if __name__ == "__main__":
    cli()
