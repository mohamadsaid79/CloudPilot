"""Outbound-only notifications for a single CloudPilot worker."""
import asyncio
from datetime import datetime, timezone
from http.client import HTTPSConnection, HTTPException as HTTPError
import json
import logging
import re
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from backend import dashboard_session as auth

router = APIRouter(prefix="/api/settings/telegram", dependencies=[Depends(auth.verify_admin)])
BOT = "CloudPilotAlertsBot"


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def credentials():
    cfg = auth.config()
    token = (cfg.get("TELEGRAM_BOT_TOKEN") or "").strip()
    enabled = (cfg.get("TELEGRAM_ENABLED") or "").lower() in ("1", "true", "yes", "on")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]{25,}", token):
        token = ""
    return token, enabled


class DeliveryError(Exception):
    def __init__(self, message, delay=0):
        super().__init__(message)
        self.delay = delay


def telegram(token, method, params):
    # Avoid HTTP request loggers which may record bot tokens embedded in URLs.
    conn = HTTPSConnection("api.telegram.org", timeout=7)
    try:
        conn.request("POST", "/bot" + token + "/" + method, json.dumps(params).encode(),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        body = json.loads(response.read(4_000_000))
        if response.status == 200 and body.get("ok"):
            return body["result"]
        code = response.status
        if code == 429:
            raise DeliveryError("Telegram rate limit", int(body.get("parameters", {}).get("retry_after", 30)))
        if code == 409:
            raise DeliveryError("Telegram updates unavailable. Check webhook or other bot pollers.")
        if code in (401, 404):
            raise DeliveryError("Check TELEGRAM_BOT_TOKEN in .env.")
        raise DeliveryError("Telegram rejected request (HTTP %s). Check chat access." % code)
    except (OSError, HTTPError, ValueError, AttributeError, KeyError, TypeError):
        raise DeliveryError("No confirmation from Telegram. Check connectivity.") from None
    finally:
        conn.close()


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pair", "find", "link", "remove", "test", "enable", "disable"]
    kind: Literal["private", "group"] = "private"


class Alerts:
    def __init__(self, store):
        self.store = store
        self.data = store.load("telegram", {"targets": {}, "log": []})
        self.challenge = None
        self.lock = asyncio.Lock()
        # Retire only the old synthetic endpoint checks, preserving member state and history.
        for target in self.data["targets"].values():
            for key in list(target["down"]):
                if key.endswith(":endpoint"):
                    del target["down"][key]
            target["pending"] = [item for item in target["pending"]
                                 if not item["text"].partition("\n")[2].startswith("HTTP from dashboard · ")]
        self.observed = 0
        self.error = None
        self.retry_at = 0

    def save(self):
        self.store.save("telegram", self.data)

    def status(self):
        token, enabled = credentials()
        return dict(configured=bool(token), allowed=enabled, error=self.error, listeners=self.observed,
                    targets={k: dict(name=v["name"], enabled=v["enabled"], tested=v["tested"])
                             for k, v in self.data["targets"].items()}, log=self.data["log"][:10])

    async def call(self, token, method, **params):
        if time.monotonic() < self.retry_at:
            raise DeliveryError("Telegram rate limit. Try again shortly.", 5)
        try:
            return await asyncio.to_thread(telegram, token, method, params)
        except DeliveryError as exc:
            if exc.delay:
                self.retry_at = max(self.retry_at, time.monotonic() + exc.delay)
            raise

    async def action(self, body):
        token, allowed = credentials()
        kind, action = body.kind, body.action
        targets = self.data["targets"]
        target = targets.get(kind)
        if action in ("remove", "disable"):
            if action == "remove":
                targets.pop(kind, None)
                self.challenge = None
            elif target:
                target.update(enabled=False, pending=[], down={})
            self.save()
            return {}
        if not token:
            raise HTTPException(400, "Set TELEGRAM_BOT_TOKEN in .env first.")
        if action == "pair":
            me = await self.call(token, "getMe")
            if me.get("username","").lower() != BOT.lower():
                raise HTTPException(409, "Use the token for @" + BOT)
            nonce = secrets.token_hex(10)
            self.challenge = dict(kind=kind, code=nonce, expires=time.monotonic()+300, bot=me["id"])
            return dict(command="/start@" + BOT + " " + nonce)
        if action in ("find", "link"):
            c = self.challenge
            if not c or kind != c["kind"] or time.monotonic() >= c["expires"]:
                raise HTTPException(409, "Pairing expired. Generate a new code.")
            if action == "find":
                updates = await self.call(token, "getUpdates", timeout=0, limit=100)
                for update in reversed(updates):
                    message = update.get("message", {})
                    chat = message.get("chat", {})
                    if message.get("text") != "/start@" + BOT + " " + c["code"]:
                        continue
                    if chat.get("type") not in (("private",) if kind=="private" else ("group","supergroup")):
                        continue
                    c["found"] = dict(id=chat["id"], name=(chat.get("title") or chat.get("first_name") or kind)[:70])
                    return {"candidate":c["found"]["name"]}
                raise HTTPException(409, "Code not found. Send the exact command to the chosen chat and try again.")
            if not c.get("found") or str(c["bot"]) != token.split(":")[0]:
                raise HTTPException(409, "Find and confirm the chat first.")
            targets[kind] = dict(**c["found"], bot=c["bot"], enabled=False, tested=False, down={}, pending=[])
            self.challenge = None
        else:
            if not target or str(target["bot"]) != token.split(":")[0]:
                raise HTTPException(409, "Connect this bot first.")
            if action == "test":
                await self.call(token, "sendMessage", chat_id=target["id"],
                                text="CloudPilot Alerts | TEST ONLY\nExample: demo-01 down for 30s\n"+stamp())
                target["tested"] = True
            elif action == "enable":
                if not allowed or not target["tested"]:
                    raise HTTPException(409, "Set TELEGRAM_ENABLED=true and send a successful test first.")
                target["enabled"] = True
        self.save()
        return {}

    def transition(self, target, key, status, title, now):
        if status not in ("UP", "DOWN"):
            return
        down = target["down"]
        if (status=="DOWN") == (key in down):
            return
        if status=="DOWN":
            down[key] = now
            message = "🔴 DOWN\n" + title
        else:
            elapsed = max(0, int(now-down.pop(key)))
            message = "🟢 RECOVERED\n" + title + f"\nObserved interval: {elapsed}s"
        target["pending"].append({"text":message+"\n"+stamp(), "attempts":0})
        self.save()

    async def deliver(self, token, kind, target):
        if not target["pending"] or time.monotonic() < self.retry_at:
            return
        item = target["pending"][0]
        # Reserve before sending. An ambiguous timeout is logged, never automatically replayed.
        target["pending"].pop(0)
        self.save()
        result = "Sent"
        try:
            await self.call(token, "sendMessage", chat_id=target["id"], text=item["text"])
        except DeliveryError as exc:
            result = str(exc)
            if exc.delay and item["attempts"] < 3:
                item["attempts"] += 1
                target["pending"].insert(0, item)
                self.save()
                return
        self.data["log"].insert(0, dict(at=stamp(), kind=kind, message=item["text"], result=result))
        del self.data["log"][100:]
        self.save()

    async def tick(self, state):
        self.observed = len(state.traffic.groups)
        token, allowed = credentials()
        if not token or not allowed:
            return
        live = {k:v for k,v in self.data["targets"].items()
                if v["enabled"] and str(v["bot"])==token.split(":")[0]}
        if not live:
            return
        inventory = next((r["servers"] for r in reversed(state.history) if r["servers"] is not None), [])
        checks = []
        for gid, g in list(state.traffic.groups.items()):
            report = state.traffic.report(gid, inventory)
            title = f"{g['company']} / {g['name']} · :{g['port']}"
            current = report["current"]
            if current:
                for m in g["members"]:
                    row = current["members"].get(m["id"])
                    if row and not m["drain"]:
                        checks.append((gid+":"+m.get("uuid",m["id"])+":"+m["ip"],row["status"],
                                       "Server · "+report["names"][m["id"]]+"\n"+title))
                # Same fresh HAProxy BACKEND status as /api/traffic. Never request the site.
                checks.append((gid+":pool", current["pool"]["status"], "Load balancer · "+title))
        for kind, target in live.items():
            for key,status,title in checks:
                self.transition(target,key,status,title,time.time())
            await self.deliver(token,kind,target)

    async def worker(self, state):
        while True:
            try:
                async with self.lock:
                    await self.tick(state)
                    self.error=None
            except Exception as exc:
                self.error="Monitoring interrupted. Check local configuration and database."
                logging.warning("Alert cycle failed (%s)",type(exc).__name__)
            await asyncio.sleep(2)


@router.get("")
async def status(request:Request):
    return request.app.state.alerts.status()


@router.post("")
async def change(request:Request, body:Action):
    alerts = request.app.state.alerts
    async with alerts.lock:
        try:
            extra=await alerts.action(body)
            return {**alerts.status(), **extra}
        except DeliveryError as exc:
            raise HTTPException(502,str(exc)) from None
