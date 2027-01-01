#!/usr/bin/env bash
# CloudPilot Linux launcher. Keep this file in the project root.
set -eu
umask 077
cd -- "$(dirname -- "$0")"
if [[ ! -f backend/run_nova.py || ! -f backend/telegram_alerts.py || ! -f .env ]]; then
    echo 'Place this script in the CloudPilot root with backend/ and .env.' >&2
    exit 1
fi
if [[ ! -x .venv/bin/python ]]; then
    echo 'Run python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt' >&2
    exit 1
fi
export PYTHONUTF8=1
exec .venv/bin/python -u -c 'import pathlib,sys; p=pathlib.Path(sys.argv[1]); exec(compile(p.read_text(encoding="utf-8").split("# BEGIN PYTHON"+"\n",1)[1].rsplit("\nEND_CLOUDPILOT",1)[0],str(p),"exec"))' "$0" --lab "$@"
exit 1
: <<'END_CLOUDPILOT'
# BEGIN PYTHON
import os
import socket
import subprocess
import time
import threading
import tempfile
import urllib.request
from backend import run_nova

BASE = "http://127.0.0.1:8080"
URL = BASE + "/#servers"
from urllib.parse import urlsplit
import sys, re, webbrowser
from dotenv import dotenv_values
cfg = dotenv_values(".env", encoding="utf-8-sig", interpolate=False)
auth_url = cfg.get("OS_AUTH_URL") or ""
HOST = urlsplit(auth_url).hostname
USER = cfg.get("CLOUDPILOT_SSH_USER") or "moshelmy"
if not HOST or urlsplit(auth_url).scheme not in ("http", "https") or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*", HOST):
    sys.exit("Check OS_AUTH_URL in .env (Linux lab: http://192.168.122.132/identity/v3).")
if HOST == "192.168.56.10":
    sys.exit("Found the old VirtualBox address. Check virsh domifaddr openstack-lab and update OS_AUTH_URL in .env.")
if not re.fullmatch(r"[a-z_][a-z0-9_-]*", USER):
    sys.exit("Check CLOUDPILOT_SSH_USER in .env.")
for key in ("OS_AUTH_URL", "OS_APPLICATION_CREDENTIAL_ID", "OS_APPLICATION_CREDENTIAL_SECRET", "DEMO_URL"):
    os.environ[key] = cfg.get(key) or ""
print(f"CloudPilot Linux | SSH {USER}@{HOST} | Ctrl+C to stop")
def browse():
    if "--no-browser" not in sys.argv and (os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")):
        try:
            if webbrowser.open(URL):
                return
        except Exception:
            pass
    print("Open", URL)
client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

def occupied(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False

def dashboard():
    try:
        with client.open(BASE + "/login.html", timeout=2) as r:
            return b'<title>Sign in' in r.read(4096) and r.status == 200
    except OSError:
        return False

import asyncio
import contextlib
import json
import re
import secrets
import shutil
import sys
import uvicorn
from fastapi import FastAPI, Request, HTTPException
from backend import telegram_alerts as tg

class LocalServer(uvicorn.Server):
    def capture_signals(self):
        return contextlib.nullcontext()

    def install_signal_handlers(self):
        pass

def receiver(alerts, bot, secret):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)

    @app.post("/telegram/webhook")
    async def incoming(request: Request):
        actual = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not secrets.compare_digest(actual.encode(), secret.encode()):
            raise HTTPException(403)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw)+len(chunk)>65536:
                raise HTTPException(413)
            raw.extend(chunk)
        try:
            msg = json.loads(raw)["message"]
            chat = msg["chat"]
            cid, kind, text = chat["id"], chat["type"], msg.get("text")
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return {}
        if type(cid) is not int or not isinstance(text, str):
            return {}
        c = alerts.challenge
        if (c and c["bot"]==bot and time.monotonic()<c["expires"] and
                text=="/start@"+tg.BOT+" "+c["code"] and
                kind in (("private",) if c["kind"]=="private" else ("group","supergroup"))):
            name = str(chat.get("title") or chat.get("first_name") or kind)[:70]
            c.setdefault("found", dict(id=cid, name=name))
        elif text in ("/ping","/ping@"+tg.BOT):
            if any(t["bot"]==bot and t["id"]==cid for t in alerts.data["targets"].values()):
                return dict(method="sendMessage", chat_id=cid, text="Pong! CloudPilot Alerts via ngrok.")
        return {}
    return app

def tunnel_url(name):
    with client.open("http://127.0.0.1:4040/api/tunnels",timeout=1) as r:
        for item in json.loads(r.read(262144))["tunnels"]:
            url = item["public_url"]
            if (item.get("name") in (name,"command_line") and
                item["config"]["addr"].rstrip("/") in ("http://127.0.0.1:8787","127.0.0.1:8787") and
                re.fullmatch(r"https://[a-z0-9-]+\.ngrok(?:-free)?\.(?:app|dev|io)",url)):
                return url+"/telegram/webhook"

class CloudPilotBot(tg.Alerts):
    mode = "starting"

    async def action(self, body):
        if body.action=="find" and self.mode!="poll":
            c = self.challenge
            if self.mode!="ready":
                raise HTTPException(409,"Telegram webhook unavailable. Check Start-CloudPilot-Login.")
            if not c or c["kind"]!=body.kind or time.monotonic()>=c["expires"]:
                raise HTTPException(409,"Generate a new pairing code.")
            if not c.get("found"):
                raise HTTPException(409,"Send the exact command to the chat, then try again.")
            return {"candidate":c["found"]["name"]}
        return await super().action(body)

    async def worker(self,state):
        hook = asyncio.create_task(self.webhook())
        try:
            await super().worker(state)
        finally:
            hook.cancel()
            await asyncio.gather(hook,return_exceptions=True)

    async def webhook(self):
        token, enabled = tg.credentials()
        if not enabled:
            self.mode="poll"
            print("[Telegram] Disabled in .env. No webhook started.")
            return
        if not token:
            print("[Telegram] Set TELEGRAM_BOT_TOKEN in .env and restart.")
            self.mode="poll"
            return
        proc = server = task = sock = url = None
        try:
            me = await self.call(token,"getMe")
            if me["username"].lower()!=tg.BOT.lower():
                print("[Telegram] Wrong bot. Check .env.")
                return
            old = self.data.get("ngrok_url")
            current = (await self.call(token,"getWebhookInfo"))["url"]
            if current and current!=old:
                print("[Telegram] Another webhook exists. Left unchanged.")
                return
            exe = shutil.which("ngrok")
            if not exe:
                self.mode = "poll"
                print("[Telegram] ngrok missing. Using standard pairing without a new webhook.")
                return
            if occupied(4040):
                print("[ngrok] Close any existing agent using 4040.")
                return
            secret = secrets.token_urlsafe(32)
            sock = socket.socket()
            if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            sock.bind(("127.0.0.1",8787))
            config = uvicorn.Config(receiver(self,me["id"],secret),host="127.0.0.1",port=8787,
                proxy_headers=False,ws="none",lifespan="off",log_config=None,access_log=False,
                limit_concurrency=32,timeout_graceful_shutdown=2)
            server = LocalServer(config)
            task = asyncio.create_task(server.serve(sockets=[sock]))
            for _ in range(50):
                if server.started:
                    break
                await asyncio.sleep(.1)
            if not server.started:
                raise RuntimeError()
            name = "cloudpilot-"+secrets.token_hex(6)
            proc = subprocess.Popen([exe,"http","http://127.0.0.1:8787","--inspect=false","--name="+name],
                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
            for _ in range(60):
                if proc.poll() is not None:
                    break
                try:
                    url = await asyncio.to_thread(tunnel_url,name)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                if url:
                    break
                await asyncio.sleep(.5)
            if not url or proc.poll() is not None:
                print("[ngrok] Tunnel failed. Check ngrok v3, authtoken and local API on port 4040.")
                return
            current = (await self.call(token,"getWebhookInfo"))["url"]
            if current and current!=old:
                print("[Telegram] Another webhook exists. Left unchanged.")
                return
            self.data["ngrok_url"]=url
            self.save()
            await self.call(token,"setWebhook",url=url,secret_token=secret,allowed_updates=["message"])
            if (await self.call(token,"getWebhookInfo"))["url"]!=url:
                raise RuntimeError()
            self.mode="ready"
            print("[Telegram] Webhook registered. Link via Settings, then send /ping.")
            while proc.poll() is None and not task.done():
                await asyncio.sleep(2)
            print("[ngrok] Tunnel or listener stopped. Restart CloudPilot.")
        except tg.DeliveryError as e:
            print("[Telegram]",e)
        except Exception as e:
            print("[Telegram] Setup failed:",type(e).__name__,"Check ports 8787 and 4040.")
        finally:
            self.mode="offline"
            try:
                if url and self.data.get("ngrok_url")==url:
                    if (await self.call(token,"getWebhookInfo"))["url"]==url:
                        await self.call(token,"deleteWebhook",drop_pending_updates=False)
                        self.data.pop("ngrok_url",None)
                        self.save()
            except Exception:
                print("[Telegram] Could not confirm webhook removal. Restart with the same database.")
            finally:
                if proc and proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                if server:
                    server.should_exit=True
                if task:
                    await asyncio.gather(task,return_exceptions=True)
                if sock:
                    sock.close()
            print("[Telegram] Webhook offline. Dashboard remains independent.")

tg.Alerts = CloudPilotBot

from backend import nova
from ipaddress import IPv4Address
from collections import Counter

# Reuse the dashboard's authenticated, project-scoped Nova read. Never use
# SQLite history or guessed addresses when deciding where to send traffic.
original_read = nova.read_inventory
original_describe = nova.describe
capture = threading.local()
changed = threading.Event()
stop = threading.Event()
latest = None
active_ssh = None

def collect(server):
    row = original_describe(server)
    if hasattr(capture, "rows"):
        capture.rows.append((row, server.addresses or {}))
    return row

def routes(rows):
    names = Counter()
    owners = Counter()
    choices = {}
    for row, networks in rows:
        floating = set()
        for group in networks.values():
            for item in group:
                if item.get("OS-EXT-IPS:type") != "floating" or str(item.get("version")) != "4":
                    continue
                try:
                    ip = IPv4Address(item.get("addr", ""))
                except ValueError:
                    continue
                if not (ip.is_loopback or ip.is_multicast or ip.is_link_local or ip.is_unspecified
                        or ip.is_reserved or str(ip) == HOST):
                    floating.add(str(ip))
        owners.update(floating)
        match = re.fullmatch(r"(?:cloudpilot[-_])?web[-_]?0*([1-9][0-9]?)",row.get("name") or "",re.I)
        if not match:
            continue
        port = 9000 + int(match[1])
        names[port] += 1
        if row["status"] in ("ACTIVE","REBOOT","HARD_REBOOT") and len(floating) == 1:
            choices[port] = (row["id"], next(iter(floating)))
    return tuple((port, uid, ip) for port,(uid,ip) in sorted(choices.items())
                 if names[port] == 1 and owners[ip] == 1)

def inventory(*args, **kwargs):
    global latest
    capture.rows = []
    try:
        result = original_read(*args, **kwargs)
        current = routes(capture.rows)
        if latest != current:
            latest = current
            changed.set()
        return result
    finally:
        del capture.rows

def ssh_args(ssh, control):
    # SSH owns the foreground terminal before any dashboard/browser/log threads
    # are started. The master remains a child so cleanup can always reap it.
    return [ssh, "-NT", "-M", "-S", control, "-o", "ControlPersist=no",
            "-o", "PubkeyAuthentication=no", "-o", "BatchMode=no",
            "-o", "PreferredAuthentications=password", "-o", "PasswordAuthentication=yes",
            "-o", "NumberOfPasswordPrompts=3", "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
            "-o", "ConnectTimeout=12", "-L", "127.0.0.1:9101:127.0.0.1:9101",
            USER + "@" + HOST]

def mux(ssh, control, action, *options):
    # Never initiate another authentication or prompt from a background thread.
    try:
        return subprocess.run(
            [ssh, "-S", control, "-O", action, "-o", "BatchMode=yes",
             "-o", "ExitOnForwardFailure=yes", *options, USER + "@" + HOST],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False

def authenticate(ssh, control):
    global active_ssh
    print("[SSH] Sign in to Ubuntu now, before the dashboard starts. Password input is hidden.")
    try:
        with open("/dev/tty", "r+b", buffering=0) as tty:
            if os.tcgetpgrp(tty.fileno()) != os.getpgrp():
                raise SystemExit("[SSH] Run the launcher in a foreground terminal, without &.")
            active_ssh = subprocess.Popen(
                ssh_args(ssh, control), stdin=tty, stdout=tty, stderr=tty)
            # Do not time out password input here. sshd enforces its own login grace period.
            while active_ssh.poll() is None:
                if os.path.exists(control) and mux(ssh, control, "check") and occupied(9101):
                    print("[SSH] Session ready. Statistics on 9101. No automatic re-login.")
                    return
                time.sleep(.25)
    except OSError:
        raise SystemExit("[SSH] Cannot open the interactive terminal. Run from a normal terminal window.") from None
    raise SystemExit("[SSH] Sign-in or forwarding failed. Dashboard was not started. Try again.")

def cleanup_ssh():
    global active_ssh
    if active_ssh is not None and active_ssh.poll() is None:
        active_ssh.terminate()
        try:
            active_ssh.wait(timeout=5)
        except subprocess.TimeoutExpired:
            active_ssh.kill()
            active_ssh.wait()
    active_ssh = None

def manage(ssh, control):
    tunnel = active_ssh
    print("[Nova] Waiting for the first live inventory...")
    changed.wait(30)
    if stop.is_set():
        return
    snapshot = latest or ()
    available = []
    for port,uid,ip in snapshot:
        if stop.is_set() or tunnel is None or tunnel.poll() is not None:
            return
        if occupied(port):
            print("[SSH] Skipping busy port",port)
        elif mux(ssh, control, "forward", "-L", f"127.0.0.1:{port}:{ip}:8001"):
            available.append((port,uid,ip))
            print(f"[Nova] web{port-9000} ({uid[:8]}) http://127.0.0.1:{port}/ -> {ip}:8001")
        else:
            print("[SSH] Could not forward port",port)
    if not available:
        print("[Nova] Statistics only. Restart after web VMs have Floating IPs for direct links.")
    warned = False
    while not stop.wait(1):
        if tunnel is None or tunnel.poll() is not None:
            print("[SSH] Ubuntu connection closed. Restart CloudPilot to reconnect.")
            return
        if latest != snapshot and not warned:
            print("[Nova] Inventory changed. SSH stays connected. Restart to refresh direct links if IPs changed.")
            warned = True
        if latest == snapshot:
            warned = False

def open_dashboard():
    for _ in range(180):
        if stop.is_set():
            return
        if dashboard():
            browse()
            return
        stop.wait(1)
    print("Dashboard not ready. Check the backend messages above.")


def launch():
    if occupied(8080):
        if dashboard():
            print("Dashboard already running. Close it first to restart Telegram.")
            browse()
            return
        raise SystemExit("Port 8080 is busy. Stop the previous backend and try again.")
    if occupied(9101):
        raise SystemExit("Port 9101 is busy. Close the old SSH tunnel first.")
    if "--start-lab" in sys.argv:
        if not shutil.which("virsh"):
            sys.exit("virsh not found. Start openstack-lab manually.")
        cmd = ["virsh", "-c", "qemu:///system"]
        state = subprocess.check_output(cmd+["domstate","openstack-lab"], text=True, env=dict(os.environ,LC_ALL="C")).strip()
        if state=="shut off":
            subprocess.run(cmd+["start","openstack-lab"], check=True)
        elif state!="running":
            sys.exit("Check openstack-lab state: "+state)
    print("CloudPilot | Waiting for Ubuntu SSH on " + HOST)
    until = time.monotonic() + 120
    while True:
        try:
            with socket.create_connection((HOST, 22), timeout=3):
                break
        except OSError:
            if time.monotonic() >= until:
                raise SystemExit("Ubuntu SSH is unavailable. Check virsh domifaddr openstack-lab and OS_AUTH_URL.")
            time.sleep(2)
    ssh = shutil.which("ssh")
    if not ssh:
        raise SystemExit("Install openssh-client first.")
    # A private control socket lets us add direct web forwards later, using
    # the same SSH session; only one foreground password challenge is needed.
    with tempfile.TemporaryDirectory(prefix="cp-ssh-", dir="/tmp") as directory:
        control = os.path.join(directory, "master")
        try:
            authenticate(ssh, control)
            nova.describe = collect
            nova.read_inventory = inventory
            print("Dashboard: " + URL + "   |   Ctrl+C to stop")
            threading.Thread(target=open_dashboard, daemon=True).start()
            threading.Thread(target=manage, args=(ssh, control), daemon=True).start()
            run_nova.main()
        finally:
            stop.set()
            changed.set()
            cleanup_ssh()

if "--check" in sys.argv:
    import importlib.util
    if not importlib.util.find_spec("openstack"):
        sys.exit("Missing openstacksdk. Run .venv/bin/python -m pip install -r requirements.txt")
    print("Local imports OK. SSH:", shutil.which("ssh"), "| ngrok:", shutil.which("ngrok"))
    print("Missing settings:", [k for k in ("OS_APPLICATION_CREDENTIAL_ID","OS_APPLICATION_CREDENTIAL_SECRET","CLOUDPILOT_ADMIN_TOKEN") if not cfg.get(k)])
    sys.exit(0)
try:
    launch()
except KeyboardInterrupt:
    pass

END_CLOUDPILOT

