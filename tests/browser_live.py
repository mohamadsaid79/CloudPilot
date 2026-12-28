"""Run with python tests/browser_live.py after installing Playwright and Chromium.

Uses an isolated local fixture, no OpenStack account or SSH connection.
"""
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import threading
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


class Lab(SimpleHTTPRequestHandler):
    polls = 0
    streams = 0
    state = "live"
    power = "ACTIVE"

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/live":
            Lab.streams += 1
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                while True:
                    vm = dict(id="one", name="lab-web-01", status=Lab.power, ipv4=["10.0.0.1"])
                    sample = dict(source="openstack", state="connected", latency_ms=10,
                                  servers=[vm], checked_at=datetime.now(timezone.utc).isoformat())
                    self.wfile.write(("data: " + json.dumps([sample] * 60) + "\n\n").encode())
                    self.wfile.flush()
                    time.sleep(0.25)
            except OSError:
                return
        elif path == "/api/traffic":
            Lab.polls += 1
            n = Lab.polls
            now = datetime.now(timezone.utc)
            samples = [dict(at=(now - timedelta(seconds=i*2)).isoformat(),
                            delta=None if i == 7 else {"web-01": i % 4, "web-02": 1, "ok": 2, "failed": 0})
                       for i in reversed(range(150))]
            member = dict(ok=n, failed=0, total=n, status="UP")
            current = dict(at=now.isoformat(), members={"web-01": member, "web-02": member},
                           front=dict(ok=n*2, failed=0, total=n*2), pool=dict(status="UP"))
            payload = dict(state=Lab.state, current=current if Lab.state == "live" else None,
                           incidents=[], samples=samples, links={"web-01": "http://127.0.0.1:9001/"})
            scope = "store" if "group=store" in self.path else "original"
            payload.update(group=scope,groups=[dict(id="original",title="Site A"),dict(id="store",title="Site B")],
                           names={"web-01":scope+" primary","web-02":scope+" secondary"},
                           servers=[] if scope=="store" else ["one"],
                           site="http://192.168.56.10:"+("9202" if scope=="store" else "9000")+"/")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())
        else:
            super().do_GET()


def check(page, url):
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    page.set_default_timeout(8000)
    page.goto(url + "/#overview", wait_until="domcontentloaded")
    page.wait_for_selector("#series svg")
    page.wait_for_function('document.getElementById("summary").textContent === "OpenStack connected"')
    page.evaluate('window.chartRoot = document.querySelector("#series svg")')
    page.wait_for_function('document.querySelector("#kpis strong").textContent === "4"')
    assert page.evaluate('chartRoot === document.querySelector("#series svg")')
    assert page.locator("#series svg *").count() < 50
    assert page.locator(".server-card").count() == 0
    assert page.evaluate('document.querySelector("#series g:nth-child(2) path").getAttribute("d").split("M").length') == 3
    page.locator("#series svg").hover()
    page.wait_for_selector(".plot-tip")
    page.select_option("#range", "60")
    page.click("#nav-servers")
    page.wait_for_selector(".server-card")
    page.evaluate("""() => {
        window.setHidden = value => {
            Object.defineProperty(document, "hidden", {configurable: true, value});
            document.dispatchEvent(new Event("visibilitychange"));
        };
        setHidden(true);
    }""")
    page.wait_for_timeout(300)
    count = Lab.polls
    Lab.power = "SHUTOFF"
    page.wait_for_timeout(2200)
    assert Lab.polls == count
    assert "ACTIVE" in page.locator(".server-card").inner_text()
    page.evaluate("setHidden(false)")
    page.wait_for_function('document.querySelector(".server-card").textContent.includes("SHUTOFF")')
    page.wait_for_function("feed.current.front.total > " + str(2*count))
    assert Lab.streams == 1
    Lab.state = "offline"
    page.click("#nav-traffic")
    page.wait_for_selector("#notice")
    assert page.locator("#httpChart svg").count() == 0
    Lab.state = "live"
    page.wait_for_selector("#httpChart svg")
    page.click("#nav-incidents")
    page.click("#theme")
    page.click("#nav-reports")
    page.wait_for_selector("#reportVM table")
    assert "SHUTOFF" in page.locator("#reportVM").inner_text()
    with page.expect_download() as download:
        page.click("#json")
    assert json.loads(download.value.path().read_text())["nova"][0]["status"] == "SHUTOFF"
    page.select_option("#scopeChoice","store")
    page.wait_for_function("document.querySelector('#reportScope').textContent.includes('Site B')")
    assert "store primary" in page.locator("#reportTraffic").inner_text()
    assert "lab-web-01" not in page.locator("#reportVM").inner_text()
    assert ":9202/" in page.locator("#demoLink").get_attribute("href")
    page.click("#nav-overview")
    page.wait_for_selector("#series svg")
    assert "store primary" in page.locator("#legend").inner_text()
    for width in (375, 1065, 1450):
        page.set_viewport_size({"width": width, "height": 700})
        page.wait_for_timeout(150)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert not errors, errors
    print("Live dashboard smoke test passed")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1] / "frontend"
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Lab, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
            check(browser.new_page(), "http://127.0.0.1:" + str(server.server_port))
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
