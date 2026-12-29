@echo off
setlocal DisableDelayedExpansion
rem Run from the project root. Keep credentials in the ignored .env file.
chcp 65001 >nul
set "PYTHONUTF8=1"
title CloudPilot - Dashboard + Telegram Alerts
echo ==================================================
echo   CloudPilot Dashboard + CloudPilot Alerts
echo   https://t.me/CloudPilotAlertsBot
echo   Telegram webhook via ngrok on port 8787 only
echo   One Ubuntu password login - Nova addresses at startup
echo   Press Ctrl+C to stop
echo ==================================================
cd /d "%~dp0" || goto missing
if not exist ".venv\Scripts\python.exe" goto missing
if not exist "backend\run_nova.py" goto missing
if not exist ".env" goto missing
if not exist "backend\telegram_alerts.py" (
    echo Install CloudPilot-Telegram-Alerts first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -u -c "import sys,pathlib;exec(pathlib.Path(sys.argv[1]).read_text(encoding='ascii').split('# BEGIN PYTHON' + '\n',1)[1])" "%~f0" --lab
if errorlevel 1 goto fail
exit /b
:missing
echo Check the project folder, backend\run_nova.py and .env and .venv\Scripts\python.exe.
:fail
pause
exit /b 1
# BEGIN PYTHON
import os
import socket
import subprocess
import time
import threading
import urllib.request
from backend import run_nova

BASE = "http://127.0.0.1:8080"
URL = BASE + "/#servers"
HOST = "192.168.56.10"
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
        if not token:
            print("[Telegram] Set TELEGRAM_BOT_TOKEN in .env and restart.")
            self.mode="poll"
            return
        if not enabled:
            print("[Telegram] Automatic alerts disabled. Set TELEGRAM_ENABLED=true to enable.")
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
            exe = shutil.which("ngrok.exe",path=os.environ.get("PATH",""))
            if not exe and os.path.isfile(r"C:\ngrok\ngrok.exe"):
                exe = r"C:\ngrok\ngrok.exe"
            if not exe or occupied(4040):
                print("[ngrok] Install ngrok.exe on PATH and close any existing agent using 4040.")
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
proc_lock = threading.Lock()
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

def ssh_args(ssh, mapping):
    args = [ssh, "-NT", "-o", "PubkeyAuthentication=no",
            "-o", "PreferredAuthentications=password", "-o", "PasswordAuthentication=yes",
            "-o", "NumberOfPasswordPrompts=1", "-o", "ExitOnForwardFailure=yes",
            "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
            "-o", "ConnectTimeout=12", "-L", "127.0.0.1:9101:127.0.0.1:9101"]
    for port, uid, ip in mapping:
        args.extend(["-L", f"127.0.0.1:{port}:{ip}:8001"])
    return args + ["mo@" + HOST]

def cleanup_ssh():
    global active_ssh
    with proc_lock:
        if active_ssh is not None and active_ssh.poll() is None:
            active_ssh.terminate()
            try:
                active_ssh.wait(timeout=5)
            except subprocess.TimeoutExpired:
                active_ssh.kill()
                active_ssh.wait()
        active_ssh = None

def manage(ssh):
    global active_ssh
    print("[Nova] Waiting for the first live inventory...")
    changed.wait(30)
    if stop.is_set():
        return
    snapshot = latest or ()
    available = []
    for port,uid,ip in snapshot:
        if occupied(port):
            print("[SSH] Skipping busy port",port)
        else:
            available.append((port,uid,ip))
    if not available:
        print("[Nova] Statistics only. Restart after web VMs have Floating IPs for direct links.")
    with proc_lock:
        if stop.is_set():
            return
        print("[SSH] Enter Ubuntu password once. Input is hidden.")
        active_ssh = tunnel = subprocess.Popen(ssh_args(ssh,available))
    while not stop.is_set() and tunnel.poll() is None and not occupied(9101):
        stop.wait(.4)
    if stop.is_set():
        return
    if tunnel.poll() is not None:
        print("[SSH] Sign-in or forwarding failed. Restart CloudPilot to try again.")
        return
    print("[SSH] Session ready. Statistics on 9101. No automatic re-login.")
    for port,uid,ip in available:
        print(f"[Nova] web{port-9000} ({uid[:8]}) http://127.0.0.1:{port}/ -> {ip}:8001")
    warned = False
    while not stop.wait(1):
        if tunnel.poll() is not None:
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
            os.startfile(URL)
            return
        stop.wait(1)
    print("Dashboard not ready. Check the backend messages above.")


def launch():
    if occupied(8080):
        if dashboard():
            print("Dashboard already running. Close it first to restart Telegram.")
            os.startfile(URL)
            return
        raise SystemExit("Port 8080 is busy. Stop the previous backend and try again.")
    if occupied(9101):
        raise SystemExit("Port 9101 is busy. Close the old SSH tunnel first.")
    print("CloudPilot | Waiting for Ubuntu SSH on " + HOST)
    until = time.monotonic() + 120
    while True:
        try:
            with socket.create_connection((HOST, 22), timeout=3):
                break
        except OSError:
            if time.monotonic() >= until:
                raise SystemExit("Ubuntu SSH is unavailable. Start ubnto in VirtualBox and retry.")
            time.sleep(2)
    ssh = os.path.join(os.environ["SystemRoot"], "System32", "OpenSSH", "ssh.exe")
    if not os.path.isfile(ssh):
        raise SystemExit("Windows OpenSSH Client is missing.")
    nova.describe = collect
    nova.read_inventory = inventory
    print("Dashboard: " + URL + "   |   Ctrl+C to stop")
    threading.Thread(target=open_dashboard,daemon=True).start()
    # Wait for run_nova to finish any credential prompts before asking for SSH.
    def start_tunnels():
        while not stop.is_set() and not occupied(8080):
            stop.wait(.3)
        if not stop.is_set():
            manage(ssh)
    threading.Thread(target=start_tunnels,daemon=True).start()
    try:
        run_nova.main()
    finally:
        stop.set()
        changed.set()
        cleanup_ssh()

try:
    launch()
except KeyboardInterrupt:
    pass
