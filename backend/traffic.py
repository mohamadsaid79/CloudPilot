"""Observe the private HAProxy CSV feed independently from Nova and user traffic."""

import asyncio
import csv
import io
import os
import time
from collections import deque
from datetime import datetime, timezone

import httpx

INTERVAL = 2
GAP = 8
FEED = "http://127.0.0.1:9101/stats;csv"


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="milliseconds")


def responses(row):
    def count(field):
        value = int(row[field])
        if value < 0:
            raise ValueError(field)
        return value

    ok = count("hrsp_2xx") + count("hrsp_3xx")
    failed = count("hrsp_4xx") + count("hrsp_5xx")
    return {"ok": ok, "failed": failed, "total": ok + failed}


def parse(text):
    rows = csv.DictReader(io.StringIO(text.lstrip("# ")), strict=True)
    front = None
    states = {}
    for row in rows:
        proxy, name = row["pxname"], row["svname"]
        if proxy == "cloudpilot_frontend" and name == "FRONTEND":
            front = responses(row)
        if proxy != "cloudpilot_servers" or not name:
            continue
        status = row["status"].split()[0]
        states[name] = {
            "status": status if status in ("UP", "DOWN", "DRAIN") else "UNKNOWN",
            "stable": row["status"] == "UP",
            "scur": int(row.get("scur") or 0),
            "age": max(0, int(row["lastchg"])),
            "downs": int(row["chkdown"] or 0),
            **responses(row),
        }
    if not front or "BACKEND" not in states or len(states) < 2:
        raise ValueError("Incomplete HAProxy feed")
    return front, states


class Traffic:
    def __init__(self):
        self.enabled = os.getenv("CLOUDPILOT_LAB") == "1"
        self.start = iso(time.time())
        self.samples = deque(maxlen=150)
        self.incidents = deque(maxlen=100)
        self.active = {}
        self.labels = {}
        self.previous = None
        self.updated = None
        self.current = None
        self.resets = 0

    def disconnect(self):
        # Do not measure an unobserved interval as downtime or a recovery.
        for event in self.active.values():
            event["state"] = "interrupted"
        self.active.clear()
        self.current = None
        self.previous = None

    def observe(self, text, now, tick):
        self.record(*parse(text), now, tick)

    def record(self, front, states, now, tick):
        if self.previous:
            old_front, old = self.previous
            reset = (
                old.keys() != states.keys()
                or any(front[k] < old_front[k] for k in ("ok", "failed"))
                or any(states[n][k] < old[n][k] for n in old for k in ("ok", "failed", "downs"))
            )
            if reset or tick - self.updated > GAP:
                self.disconnect()
                if reset:
                    self.resets += 1
        delta = None
        if self.previous:
            old_front, old = self.previous
            delta = {n: states[n]["total"] - old[n]["total"] for n in states if n != "BACKEND"}
            delta.update({k: front[k] - old_front[k] for k in ("ok", "failed")})
        self.samples.append({"at": iso(now), "delta": delta})
        for name, row in states.items():
            status, age = row["status"], row["age"]
            event = self.active.get(name)
            if event and (status == "UNKNOWN" or row["downs"] != event["downs"]):
                event["state"] = "interrupted"
                self.active.pop(name)
                event = None
            if status == "DOWN" and not event:
                event = {
                    "name": name,
                    "start": iso(now - age),
                    "end": None,
                    "seconds": age,
                    "state": "down",
                    "downs": row["downs"],
                }
                self.active[name] = event
                self.incidents.appendleft(event)
            elif event:
                elapsed = now - datetime.fromisoformat(event["start"]).timestamp()
                if status == "UP":
                    event.update(
                        end=iso(now - min(age, max(0, elapsed))),
                        seconds=max(0, round(elapsed - age, 1)),
                        state="recovered",
                    )
                    self.active.pop(name)
                else:
                    event["seconds"] = max(0, round(elapsed, 1))
        self.previous = front, states
        self.current = {
            "at": iso(now),
            "front": front,
            "pool": states["BACKEND"],
            "members": {name: value for name, value in states.items() if name != "BACKEND"},
        }
        self.updated = tick

    def report(self):
        fresh = self.current and time.monotonic() - self.updated <= GAP
        return {
            "state": "live" if fresh else ("offline" if self.enabled else "disabled"),
            "started": self.start,
            "current": self.current if fresh else None,
            "samples": list(self.samples),
            "incidents": list(self.incidents),
            "resets": self.resets,
            "site": os.getenv("DEMO_URL") or None,
        }

    def restore(self, data):
        self.labels = data.get("labels", {})
        self.samples.extend(data.get("samples", []))
        self.incidents.extend(data.get("incidents", []))
        for event in self.incidents:
            if event["state"] == "down":
                event["state"] = "interrupted"
        self.resets = data.get("resets", 0)

    def checkpoint(self):
        return {"labels":dict(self.labels), "samples": list(self.samples), "incidents": list(self.incidents), "resets": self.resets}

    async def poll(self, store):
        # Fixed loopback target. No browser-supplied URL, redirects or system proxy.
        async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
            while True:
                try:
                    async with asyncio.timeout(4):
                        response = await client.get(FEED)
                        response.raise_for_status()
                        self.observe(response.text, time.time(), time.monotonic())
                except (
                    httpx.HTTPError,
                    TimeoutError,
                    ValueError,
                    KeyError,
                    TypeError,
                    IndexError,
                    AttributeError,
                    csv.Error,
                ):
                    self.disconnect()
                await asyncio.to_thread(store.save, "traffic:original", self.checkpoint())
                await asyncio.sleep(INTERVAL)


def managed_rows(group, rows):
    """Managed listeners use the agent's private stats socket, separate from the HTTP tunnel."""
    from fastapi import HTTPException
    proxy = "cp_" + group["id"].replace("-", "")
    try:
        front = next(r for r in rows if r["pxname"] == proxy + "_in" and r["svname"] == "FRONTEND")
        states = {}
        for row in rows:
            if row["pxname"] != proxy:
                continue
            status = row["status"].split()[0]
            states[row["svname"]] = dict(
                status=status if status in ("UP", "DOWN", "DRAIN") else "UNKNOWN",
                stable=row["status"] == "UP", scur=int(row["scur"] or 0),
                age=0, downs=0, **responses(row))
        if set(states) != {"BACKEND", *(m["id"] for m in group["members"])}:
            raise ValueError()
        return responses(front), states
    except (KeyError, ValueError, IndexError, StopIteration, TypeError):
        raise HTTPException(503, f"Incomplete statistics on port {group['port']}.") from None


class Listeners:
    def __init__(self, store):
        self.store = store
        self.monitors = {}
        self.groups = {}
        self.add("original")

    def add(self, gid):
        monitor = Traffic()
        monitor.restore(self.store.load("traffic:" + gid, {}))
        self.monitors[gid] = monitor

    def configure(self, data):
        self.groups = {g["id"]: dict(g, host=g.get("host") or data["host"])
                       for g in [data["original"], *data["groups"]]}
        for gid in self.groups.keys() - self.monitors.keys():
            self.add(gid)
        for gid in self.monitors.keys() - self.groups.keys():
            del self.monitors[gid]

    async def poll(self):
        from backend import pools
        from fastapi import HTTPException
        refresh = 0
        while True:
            try:
                if time.monotonic() >= refresh:
                    self.configure(await asyncio.to_thread(pools.remote, {"op": "read"}))
                    refresh = time.monotonic() + 12
                if len(self.groups) > 1:
                    rows = await asyncio.to_thread(pools.stats)
                    for gid, group in self.groups.items():
                        if gid == "original":
                            continue
                        monitor = self.monitors[gid]
                        try:
                            monitor.record(*managed_rows(group, rows), time.time(), time.monotonic())
                        except HTTPException:
                            monitor.disconnect()
                            refresh = 0
                        await asyncio.to_thread(self.store.save, "traffic:" + gid, monitor.checkpoint())
            except (HTTPException, KeyError, TypeError, ValueError, AttributeError):
                for gid, monitor in self.monitors.items():
                    if gid != "original":
                        monitor.disconnect()
                refresh = 0
            await asyncio.sleep(3)

    def report(self, gid, inventory):
        from fastapi import HTTPException
        if gid not in self.monitors:
            raise HTTPException(404, "Listener unavailable")
        result = self.monitors[gid].report()
        result["groups"] = [dict(id=k, title=f"{g['company']} / {g['name']} · {g['port']}")
                            for k, g in self.groups.items()]
        result.update(group=gid, names={}, servers=[], member_ids={})
        group = self.groups.get(gid)
        if group:
            result["site"] = f"http://{group['host']}:{group['port']}/"
            for member in group["members"]:
                key = member["id"]
                identity = member.get("uuid") if gid == "original" else key
                matches = [v for v in inventory if (
                    v["id"] == identity if identity else member["ip"] in v["ipv4"]
                )]
                # Overlapping networks can reuse an address. Never guess the VM.
                vm = matches[0] if len(matches) == 1 else None
                labels = self.monitors[gid].labels
                if vm:
                    labels[key] = vm["name"]
                result["names"][key] = labels.get(key) or member["ip"]
                if vm:
                    result["servers"].append(vm["id"])
                    result["member_ids"][key] = vm["id"]
            for event in result["incidents"]:
                label = self.monitors[gid].labels.get(event["name"])
                if label:
                    result["names"].setdefault(event["name"],label)
        return result
