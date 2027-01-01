#!/usr/bin/env python3
"""CloudPilot Linux tests. No VM starts, reboots or changes to maintenance mode."""
import csv
import fcntl
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

ROOT = Path(__file__).resolve().parent
if ROOT.name == "tests":
    ROOT = ROOT.parent
HOME = Path.home() / "CloudPilot"
HOST = "192.168.122.132"
PROJECT = "6119fa535b734513ac7df27e98552df3"
URL = f"http://{HOST}:9000/health"
USER = "moshelmy"
clock = time.monotonic
def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

def require(ok, why):
    if not ok:
        raise RuntimeError(why)

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None

def probe(url=URL):
    start = clock()
    code, name, error = 0, "", ""
    try:
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
        with op.open(url, timeout=3) as r:
            code = r.status
            body = json.loads(r.read(8192))
            name = body.get("instance", "")
            if not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}",name) or body.get("status") != "ok":
                name, error = "", "unexpected health body"
    except urllib.error.HTTPError as exc:
        code, error = exc.code, "HTTPError"
    except Exception as exc:
        error = type(exc).__name__
    return code, name, error, round((clock()-start)*1000, 3)

class Recorder:
    def __init__(self, folder, interval, url=URL):
        self.folder, self.interval, self.limit = folder, interval, 0
        self.url = url
        self.rows, self.events = [], []
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.start = clock()
        self.phase = "baseline"

    def mark(self, phase, detail=""):
        self.phase = phase
        item = dict(utc=utc(), elapsed_s=round(clock()-self.start,3), phase=phase, detail=detail)
        self.events.append(item)
        print(item["utc"], phase, detail, flush=True)
        with (self.folder/"events.jsonl").open("a") as f:
            print(json.dumps(item), file=f)

    def loop(self):
        with (self.folder/"requests.csv").open("w", newline="") as f:
            out = csv.writer(f)
            out.writerow(["utc_start","elapsed_s","phase","http","server","error","ms"])
            while not self.done.is_set() and (not self.limit or len(self.rows)<self.limit):
                stamp, elapsed, phase = utc(), round(clock()-self.start,3), self.phase
                code,name,err,ms = probe(self.url)
                row = (stamp,elapsed,phase,code,name,err,ms)
                out.writerow(row)
                f.flush()
                self.rows.append(row)
                if phase != "ssh_prompt" and not err:
                    print(f"{stamp[11:23]} | {name} | HTTP {code} | {ms:.2f} ms", flush=True)
                if err or code != 200:
                    print(stamp,"Probe failed",code,err)
                self.done.wait(self.interval)

    def report(self, scenario, result):
        self.done.set()
        self.thread.join(timeout=5)
        rows = self.rows[:]
        times = sorted(r[6] for r in rows)
        counts = Counter(r[4] for r in rows if r[3]==200 and not r[5])
        n, ok = len(rows), sum(counts.values())
        report = dict(scenario=scenario, endpoint=self.url, outcome=result, samples=n, successful=ok, failed=n-ok,
                      success_percent=round(ok*100/n,3) if n else None, by_server=dict(counts),
                      http_counts=dict(Counter(r[3] for r in rows)), events=self.events)
        if n:
            report.update(mean_ms=round(statistics.mean(times),3), median_ms=statistics.median(times),
                          p95_ms=times[(95*n-1)//100], max_ms=times[-1])
        (self.folder/"summary.json").write_text(json.dumps(report,indent=2)+"\n")
        print("\n",result,"| requests:",n,"| OK:",ok,"| failed:",n-ok)
        if n:
            print(f"Success {100*ok/n:.2f}% | Mean {report['mean_ms']} ms | P95 {report['p95_ms']} ms | Max {report['max_ms']} ms")
            for server,count in sorted(counts.items()):
                print(f"{server}: {count} ({100*count/ok:.1f}% of OK)")
        print("Files:",self.folder)


def inventory(conn):
    rows=sorted((v for v in conn.compute.servers(details=True) if v.project_id==PROJECT),
                key=lambda v:(v.name,v.id))
    print("\nAll VMs in this OpenStack project")
    for i,v in enumerate(rows,1):
        ips=[ip["addr"] for group in (v.addresses or {}).values()
             for ip in group if str(ip.get("version"))=="4"]
        print(f"{i:2}. {v.name!r} | {v.status} | {', '.join(ips)} | {v.id}")
    if not rows:
        print("No visible VMs.")
    return rows


def choose(conn):
    rows=inventory(conn)
    if not rows:
        return None
    answer=input("VM number (0 = back): ").strip()
    if answer=="0":
        return None
    require(answer.isdecimal() and 1<=int(answer)<=len(rows),"Invalid VM number.")
    return rows[int(answer)-1]


def listener_url(group):
    port = group.get("port")
    require(type(port) is int and (port == 9000 or 9200 <= port <= 9299)
            and group.get("path") == "/health",
            "Test requires a CloudPilot listener on port 9000 or 9200–9299 with /health.")
    return f"http://{HOST}:{port}/health"


def choose_listener(groups):
    allowed = []
    for group in groups:
        try:
            listener_url(group)
        except RuntimeError:
            continue
        allowed.append(group)
    require(allowed, "No configured /health listener is available for this test.")
    if len(allowed) == 1:
        return allowed[0]
    print("\nSelect the website to test")
    for i, group in enumerate(allowed, 1):
        print(f"{i:2}. {group['company']} / {group['name']} | :{group['port']}")
    answer = input("Website number (0 = back): ").strip()
    if answer == "0":
        return None
    require(answer.isdecimal() and 1 <= int(answer) <= len(allowed), "Invalid website number.")
    return allowed[int(answer)-1]


def vm_listeners(conn, vm):
    from backend import guarded_controls as guard
    current = guard.server(conn, str(vm.id))
    require(current.name == vm.name, "VM identity changed.")
    return [group for group, _ in guard.membership(current, str(vm.id))]


def traffic_listener():
    from backend import pools
    try:
        data = pools.remote({"op": "read"})
        return choose_listener([data["original"], *data["groups"]])
    except Exception as exc:
        # Keep the original read-only traffic check available, but never
        # substitute it silently for a managed website.
        from fastapi import HTTPException
        if not isinstance(exc, HTTPException):
            raise
        print("Cannot read the managed listener list. You can probe the original website :9000 separately.")
        if input("Test the original listener? Type YES (Enter cancels): ").strip() == "YES":
            return dict(id="original", port=9000, path="/health")
        return None


def check(conn,vm,auto):
    from backend import guarded_controls as guard
    require(guard.settings()[1],"Live controls are disabled.")
    key=str(UUID(vm.id))
    current=guard.server(conn,key)
    require(current.name==vm.name and current.status=="ACTIVE","Target changed or not ACTIVE.")
    # Use the dashboard's existing safety checks for each attached HAProxy pool.
    guard.validate(conn,key,"stop")
    if auto:
        from backend import self_healing as sh
        from backend.history import Store
        require(sh.configured_targets().get(key)==vm.name,"This VM is not covered by dashboard self-healing. Enroll it from the Self-Healing page or check CLOUDPILOT_SELF_HEAL_TARGETS in .env.")
        require(not sh.PAUSE.exists(),"Healing is paused. No changes made.")
        store=Store()
        remaining=300-(time.time()-store.load(sh.SCOPE,{}).get(key,0))
        require(remaining<=0,f"Cooldown: wait {int(remaining)+1}s.")
        recent=store.load("nova",[])[-2:]
        require(len(recent)==2 and all(r["state"]=="connected" and
                0<=time.time()-datetime.fromisoformat(r["checked_at"]).timestamp()<20 and
                any(s["id"]==key and s["status"]=="ACTIVE" for s in r["servers"])
                for r in recent),"Need two recent ACTIVE readings from the dashboard.")
        return store,sh.SCOPE
    return None


def cut_power(vm):
    # Canonical UUID only. Do not forward user-provided VM names to the remote shell.
    key=str(UUID(vm.id))
    v="sudo virsh -c qemu:///system"
    # domuuid accepts a domain name or numeric ID, not a UUID. Resolve
    # the name from the exact UUID first, then confirm the round-trip.
    cmd=(f'domain=$({v} domname {key}) && test -n "$domain" && '
         f'actual=$({v} domuuid "$domain") && test "$actual" = "{key}" '
         f'|| {{ echo "Libvirt UUID verification failed; no outage requested." >&2; exit 1; }}; '
         f'{v} destroy {key}')
    subprocess.run(["ssh","-t","-o","StrictHostKeyChecking=yes","-o","ConnectTimeout=10",
                    USER+"@"+HOST,cmd],check=True,timeout=100)


def observe(conn,vm,rec,proof,when):
    last=None
    reserved=False
    went_down=False
    until=clock()+360
    while clock()<until:
        require(rec.thread.is_alive(),"Traffic recorder stopped.")
        if proof and not reserved and proof[0].load(proof[1],{}).get(vm.id,0)>=when:
            reserved=True
            rec.mark("dashboard_start_reserved","The dashboard logged an automatic start attempt.")
        current=conn.compute.get_server(vm.id)
        if current.status!=last:
            last=current.status
            rec.mark("Nova_"+last)
        if last=="SHUTOFF":
            went_down=True
        if last=="ACTIVE" and (went_down or reserved):
            rec.mark("active_again","Check HAProxy separately for application readiness.")
            time.sleep(10)
            if proof and not reserved:
                return "ACTIVE again, no dashboard start evidence"
            return "Dashboard attempt and Nova ACTIVE observed" if proof else "Nova ACTIVE again"
        time.sleep(3)
    return "Observation timeout. Check Nova and HAProxy."


def run_vm(choice,conn):
    vm=choose(conn)
    if not vm:
        return
    if choice=="9":
        print("Watching Nova status. Ctrl+C returns to the menu.")
        while True:
            current=conn.compute.get_server(vm.id)
            print(utc(),repr(current.name),current.status,getattr(current,"task_state",None))
            time.sleep(4)
    auto=choice=="3"
    check(conn,vm,auto)
    group=choose_listener(vm_listeners(conn,vm))
    if group is None:
        return
    url=listener_url(group)
    print("Selected:",repr(vm.name),vm.id)
    if choice!="1":
        print("Abrupt power cut: risk of data loss. Only use a disposable lab VM.")
    print("No restart by this script. External self-healing may restart the VM.")
    print("Traffic measures",url,"only. Other pools have independent health.")
    if input("Confirm outage by typing YES (Enter cancels): ").strip()!="YES":
        print("Cancelled.")
        return
    scenario={"1":"nova_stop","2":"sudden_power_loss","3":"self_healing"}[choice]
    rec=recorder(scenario,.5 if choice=="1" else .2,url)
    outcome="INCOMPLETE"
    rec.thread.start()
    try:
        rec.mark("baseline",f"{vm.name} {vm.id} {url}")
        time.sleep(12)
        proof=check(conn,vm,auto)
        require(any(g["id"]==group["id"] and listener_url(g)==url for g in vm_listeners(conn,vm)
                    if g.get("id")==group["id"] and g.get("path")=="/health"),
                "Selected website membership changed. No outage requested.")
        require(rec.thread.is_alive() and len(rec.rows)>=8 and
                all(r[3]==200 and not r[5] for r in rec.rows[-8:]),"Baseline unstable. No outage requested.")
        when=time.time()
        if choice=="1":
            rec.mark("nova_stop_requested")
            conn.compute.stop_server(vm.id)
        else:
            rec.mark("ssh_prompt","Enter SSH or sudo password if prompted.")
            cut_power(vm)
        rec.mark("command_returned","Monitoring only. Ctrl+C ends this test.")
        outcome=observe(conn,vm,rec,proof,when)
    finally:
        rec.report(scenario,outcome)
        print("Check the VM in Servers. The test never starts a VM.")


def recorder(name,interval,url=URL):
    folder=HOME/"test-results"/(datetime.now().strftime("%Y%m%d-%H%M%S-%f")+"-"+name)
    folder.mkdir(parents=True)
    return Recorder(folder,interval,url)


def traffic(choice):
    group=traffic_listener()
    if group is None:
        return
    url=listener_url(group)
    name,limit,interval={"4":("traffic",0,.2),"5":("distribution",100,.2),
                         "6":("latency",30,.5),"7":("stability",0,1)}[choice]
    rec=recorder(name,interval,url)
    rec.limit=limit
    rec.thread.start()
    result="INTERRUPTED"
    try:
        rec.mark(name,url)
        until=clock()+300 if choice=="7" else float("inf")
        while rec.thread.is_alive() and clock()<until:
            time.sleep(.2)
        if (limit and len(rec.rows)==limit) or (choice=="7" and clock()>=until):
            result="FINISHED"
        elif not rec.thread.is_alive():
            result="RECORDER STOPPED"
    except KeyboardInterrupt:
        pass
    finally:
        rec.report(name,result)


def dispatch(choice):
    if choice in ("4","5","6","7"):
        return traffic(choice)
    if choice=="8":
        from backend import guarded_controls as guard, pools, traffic as metrics
        group=traffic_listener()
        if group is None:
            return
        rows=guard.health() if group["id"]=="original" else metrics.managed_rows(group,pools.stats())[1]
        print("Listener:",listener_url(group))
        for member,row in rows.items():
            if group["id"]=="original":
                print(member,row["status"],"| observed downs:",row["downs"])
            else:
                print(member,row["status"],"| active sessions:",row["scur"])
        return
    if choice=="10":
        from backend.history import Store
        entries=Store().load("telegram",{}).get("log",[])[:12]
        print("Local Telegram delivery history (read only)")
        for entry in entries:
            print(entry["at"],entry["result"],entry["message"].splitlines()[0])
        if not entries:
            print("No recorded deliveries.")
        return
    from backend import controls
    with closing(controls.get_controller()) as conn:
        require(conn.session.get_project_id()==PROJECT,"Unexpected OpenStack project.")
        if choice=="11":
            return inventory(conn)
        run_vm(choice,conn)


def main():
    global USER
    os.umask(0o077)
    require((ROOT/"backend/controls.py").is_file(),"Put this file inside CloudPilot/tests or the project root.")
    sys.path.insert(0,str(ROOT))
    from dotenv import dotenv_values
    cfg=dotenv_values(ROOT/".env",encoding="utf-8-sig",interpolate=False)
    require(urlsplit(cfg.get("OS_AUTH_URL") or "").hostname==HOST,"Check Linux lab OS_AUTH_URL in .env.")
    USER=cfg.get("CLOUDPILOT_SSH_USER") or USER
    require(re.fullmatch(r"[a-z_][a-z0-9_-]*",USER),"Invalid SSH user.")
    for k in ("OS_AUTH_URL","OS_APPLICATION_CREDENTIAL_ID"):
        os.environ[k]=cfg.get(k) or ""
    HOME.mkdir(parents=True,exist_ok=True)
    with (HOME/"lab-test.lock").open("a") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Another CloudPilot lab test is running.")
        try:
            dispatch("11")
        except Exception as e:
            print("Inventory unavailable:",type(e).__name__,"| Traffic tests are still available.")
        while True:
            print("""
  CloudPilot | Linux lab | No VM starts
  1  Normal stop             6  Latency: 30 requests
  2  Sudden power loss       7  Stability: 5 minutes
  3  Self-healing test       8  HAProxy health
  4  Live traffic            9  Watch one VM
  5  Load balance: 100      10  Telegram delivery history
                            11  Refresh VM list
  0  Exit
""")
            try:
                choice=input("Test number: ").strip()
                if choice=="0":
                    return
                if choice in map(str,range(1,12)):
                    dispatch(choice)
                else:
                    print("Choose 0 to 11.")
            except KeyboardInterrupt:
                print("Back to menu.")
            except EOFError:
                return
            except Exception as e:
                detail=getattr(e,"detail",None)
                print("Stopped:",str(e) if isinstance(e,RuntimeError) else detail or type(e).__name__)


if __name__=="__main__":
    try:
        main()
    except RuntimeError as exc:
        sys.exit(str(exc))
    except ModuleNotFoundError as exc:
        sys.exit(f"Missing {exc.name}. Use .venv/bin/python from CloudPilot.")
